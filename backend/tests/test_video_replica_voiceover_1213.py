"""12-13: video_replica writes voice-over lines, speaks them, checks edited frames."""

import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import ecom_ref_analyze as analyze
from app import ecom_ref_make as make
from app import ecom_video_engine as scheduler
from app import ecom_video_provider as provider
from tests.test_ecom_ref import _count, _png, ref  # noqa: F401
from tests.test_gen_project_billing import set_balance
from tests.test_video_replica import replica, update_material, upload  # noqa: F401


def test_voice_line_fits_its_segment():
    assert make.voice_line("  早八出门 也能好气色 ", 3.0) == "早八出门也能好气色"
    # 3 秒最多 15 个字：在能放下的最后一个逗号处断开
    assert (
        make.voice_line("乳霜质地，徒手就能推开，一点都不难", 3.0)
        == "乳霜质地，徒手就能推开"
    )
    assert len(make.voice_line("一二三四五六七八九十一二三四五", 2.0)) == 10
    assert make.voice_line("太短了", 0.3) == ""
    assert make.voice_line(None, 5) == ""


def test_short_lines_are_rewritten_once_at_a_set_length(monkeypatch):
    asked = []

    def chat(settings, system, text, images=None, **kwargs):
        asked.append(text)
        return json.dumps(
            {"lines": [{"index": 1, "line": "早八出门只想省事，一支就能把底妆搞定"}]}
        )

    monkeypatch.setattr(provider, "chat", chat)
    rows = [
        {"segment": {"target": 8.0}, "line": "早八省事"},
        {"segment": {"target": 4.0}, "line": "乳霜质地，徒手推开很轻松，敏肌友好"},
        {"segment": {"target": 1.5}, "line": "试试"},
    ]
    make.fill_lines(None, rows, "卖点")
    assert len(asked) == 1 and "第1段：现在 4 字，扩写到 33–41 字" in asked[0]
    assert "第2段" not in asked[0].split("要扩写的段")[1]  # 够长的段不动
    assert rows[0]["line"] == "早八出门只想省事，一支就能把底妆搞定"
    assert rows[2]["line"] == "试试"

    def broken(*args, **kwargs):
        raise provider.EcomVideoError("ECOM_VIDEO_LLM_UNAVAILABLE", "busy")

    monkeypatch.setattr(provider, "chat", broken)
    rows[0]["line"] = "早八省事"
    make.fill_lines(None, rows, "卖点")
    assert rows[0]["line"] == "早八省事"


def test_voiceover_mixes_each_line_at_its_start(tmp_path):
    settings = type("S", (), {"video_editing_ffmpeg": "ffmpeg"})()
    clips = [(tmp_path / "a.mp4", 2.0, True), (tmp_path / "b.mp4", 3.0, True)]
    voices = [(0.0, tmp_path / "v0.mp3"), (2.0, tmp_path / "v1.mp3")]
    args = make.compose_args(
        settings,
        clips,
        (720, 1280),
        [],
        tmp_path / "out.mp4",
        audio=make.VOICEOVER,
        voices=voices,
    )
    graph = args[args.index("-filter_complex") + 1]
    assert "[0:a]" not in graph and "[1:a]" not in graph  # 片段自带的声音不用
    assert "adelay=2000|2000" in graph and "amix=inputs=2" in graph
    assert args[args.index("[avoice]") - 1] == "-map"
    assert str(tmp_path / "v1.mp3") in args


@pytest.fixture
def voiced(replica, monkeypatch):  # noqa: F811
    asked = {"checks": 0, "plans": []}
    fake = provider.chat

    def chat(settings, system, text, images=None, **kwargs):
        if system == make.REPLICA_SYSTEM:
            asked["plans"].append(text)
            return json.dumps(
                {
                    "summary": "换成用户的面霜。",
                    "shots": [
                        {
                            "edit": "把软管换成商品图",
                            "motion": "手持商品缓慢推近",
                            "line": f"第{i}段的口播",
                        }
                        for i in range(_count(text))
                    ],
                }
            )
        if system == make.LINE_FILL_SYSTEM:
            asked["fills"] = asked.get("fills", 0) + 1
            return json.dumps({"lines": [{"index": 1, "line": "扩写" * 6}]})
        if system == make.FRAME_CHECK_SYSTEM:
            asked["checks"] += 1
            bad = asked["checks"] == 1  # 第一张首帧还留着原商品
            return json.dumps(
                {"other_products": bad, "overlay_text": False, "what": "左下还有旧软管"}
            )
        return fake(settings, system, text, images, **kwargs)

    monkeypatch.setattr(provider, "chat", chat)
    replica["asked"] = asked
    return replica


def _produce(env, monkeypatch, audio):
    client, root, app = env["client"], env["root"], env["app"]
    draft = upload(env).json()
    path = f"{root}/projects/{draft['id']}"
    draft = update_material(client, path, draft, "product", _png())
    response = client.post(
        f"{path}/plans",
        json={
            "revision": draft["revision"],
            "title": draft["title"],
            "requirement": "换成我的面霜，讲清徒手好推开",
            "audio": audio,
        },
    )
    assert response.status_code == 200, response.text
    review = client.get(path).json()
    assert review["status"] == "review", review
    assert review["audio"] == audio
    version = review["version"]["id"]
    set_balance(app, env["ledger"], 1000)
    produce = client.post(
        f"{path}/versions/{version}/produce",
        json={"revision": review["revision"], "credits": review["credits"]},
    )
    assert produce.status_code == 200, produce.text
    monkeypatch.setattr(scheduler, "POLL_EVERY", timedelta())
    settings = env["settings"].model_copy(update={"ecom_video_mock_seconds": 0})
    engine = scheduler.EcomVideoEngine(app.state.session_factory, settings)
    monkeypatch.setattr(engine.net, "submit", lambda job, *args: job(*args))
    monkeypatch.setattr(engine, "submit_job", app.state.ecom_video_engine.submit_job)
    try:
        for _ in range(8):
            if engine.tick() == 0:
                break
    finally:
        engine.stop()
    return client.get(path).json(), path, version, settings


def test_replica_plans_lines_speaks_them_and_redoes_a_bad_frame(voiced, monkeypatch):
    plan_body = voiced["asked"]
    completed, path, version, settings = _produce(voiced, monkeypatch, "voiceover")
    assert completed["status"] == "ready", completed
    assert plan_body["plans"], "the replica planner was not asked"
    assert plan_body.get("fills") == 1  # 「第0段的口播」太短：扩写一次
    shots = completed["shots"]
    # 第一张首帧被查出旧商品：多画一次；其余各查一次
    assert plan_body["checks"] == len(shots)  # 重画的那张不再查
    assert len(voiced["edits"]) == len(shots) + 1
    assert all(make.FRAME_RULES in prompt for prompt, _n in voiced["edits"])
    assert "上一版的问题：画面里还有别的商品或包装" in voiced["edits"][1][0]
    film = voiced["tmp"] / "voiced.mp4"
    film.write_bytes(voiced["client"].get(f"{path}/versions/{version}/film").content)
    assert analyze.probe(settings, film)["has_audio"]
    folders = list(Path(voiced["tmp"]).rglob("voiceover"))
    assert folders and any(folder.glob("vo-*.wav") for folder in folders)


def test_compose_caps_ffmpeg_threads(tmp_path):
    """Prod video-api allows 256 threads; ffmpeg's per-input default (CPU count)
    with dozens of caption pictures went over it (12-13)."""
    settings = SimpleNamespace(video_editing_ffmpeg="ffmpeg")
    clips = [(tmp_path / f"c{i}.mp4", 5.0, True) for i in range(4)]
    captions = [
        (i * 0.5, i * 0.5 + 0.5, tmp_path / f"t{i}.png", 100, 40) for i in range(40)
    ]
    voices = [(i * 5.0, tmp_path / f"v{i}.mp3") for i in range(4)]
    args = make.compose_args(
        settings,
        clips,
        (720, 1280),
        captions,
        tmp_path / "out.mp4",
        audio=make.VOICEOVER,
        voices=voices,
    )
    inputs = [i for i, arg in enumerate(args) if arg == "-i"]
    assert len(inputs) == 48
    assert all(args[i - 2] == "-threads" for i in inputs)
    assert all(int(args[i - 1]) <= make.COMPOSE_CLIP_THREADS for i in inputs)
    assert args[args.index("-filter_complex_threads") + 1] == "2"
    assert args[args.index("libx264") + 1 : args.index("libx264") + 3] == [
        "-threads",
        "4",
    ]
