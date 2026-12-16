"""12-16 用户反馈：视频复刻成片的声音、字幕、画面里人说的话三样对不上；同一个
原镜头拆成几段并发生成，后一段没有接上一段的尾帧，人和商品前后不一致。"""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import ecom_ref_analyze as analyze
from app import ecom_ref_make as make
from app import ecom_video_engine as scheduler
from app import ecom_video_pipeline as pipeline
from app import gen_provider
from app import video_replica_routes as routes
from app.ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from tests.test_ecom_ref import _make_video, _png, ref  # noqa: F401
from tests.test_gen_project_billing import set_balance
from tests.test_video_replica import replica, update_material, upload  # noqa: F401

SENTENCES = [(0.5, 3.0, "第一句原话，"), (3.0, 7.5, "第二句原话，"), (12.0, 15.0, "最后一句。")]


def test_captions_are_the_words_that_are_heard():
    voiced = [(0.0, 9.0, "改写的台词")]
    # 保留原片声音：字幕就是原片原话，按原片时间，超出成片的去掉
    assert make.heard_lines("source", voiced, SENTENCES, 13.0) == [
        (0.5, 3.0, "第一句原话，"),
        (3.0, 7.5, "第二句原话，"),
        (12.0, 13.0, "最后一句。"),
    ]
    # 片段原声是视频模型自己出的声：不配改写台词的字幕
    assert make.heard_lines("clips", voiced, SENTENCES, 13.0) == []
    # AI 配音念的就是台词
    assert make.heard_lines("voiceover", voiced, SENTENCES, 13.0) == voiced
    assert make.segment_speech(SENTENCES, 0.0, 9.0) == "第一句原话，第二句原话，"
    assert make.segment_speech(SENTENCES, 9.0, 18.0) == "最后一句。"
    assert make.source_sentences(
        {"sentences": [{"text": " 好 ", "start": 1, "end": 2}, {"text": "坏"}, "x"]}
    ) == [(1.0, 2.0, "好")]


def _project(audio="voiceover"):
    return SimpleNamespace(
        mode="video_replica",
        settings={"ref": {"audio": audio}},
        analysis={
            "ref_map": [
                {"shot_id": "a", "part": 1, "parts": 2, "target": 9.02},
                {"shot_id": "b", "part": 2, "parts": 2, "target": 9.01},
                {"shot_id": "c", "target": 4.0},  # 新的原镜头（真切镜）
            ]
        },
    )


def test_later_parts_of_one_original_shot_chain_on_the_cut_point():
    project = _project()
    assert pipeline.chained(project) == {"b"}
    # 成片只用到每段前 target 秒：接的是那一刻的画面，不是 15 秒片子的最后一帧
    assert pipeline.replica_tail_at(project, "a") == pytest.approx(8.97)
    shot = SimpleNamespace(id="b", video_prompt="接着展示")
    prompt = pipeline.clip_prompt(project, shot)
    assert pipeline.REPLICA_CHAIN_GUARD in prompt and "人物不说话" in prompt
    first = pipeline.clip_prompt(project, SimpleNamespace(id="a", video_prompt="展示"))
    assert pipeline.REPLICA_CHAIN_GUARD not in first
    source = pipeline.clip_prompt(_project("source"), shot)
    assert "口型和说话节奏跟随参考视频" in source and "人物不说话" not in source


def test_a_part_waiting_for_its_previous_part_counts_as_producing():
    version = SimpleNamespace(plan_status="planned", final_status="idle")
    shots = [
        SimpleNamespace(image_status="ready", video_status="ready"),
        SimpleNamespace(image_status="ready", video_status="waiting"),
    ]
    assert routes._status(version, shots) == "producing"


def test_source_audio_replica_chains_parts_and_keeps_one_script(replica, monkeypatch):  # noqa: F811
    env = replica
    env["source"] = _make_video(env["tmp"] / "long.mp4", [("black", 20.0)], True).read_bytes()
    monkeypatch.setattr(
        analyze,
        "transcribe",
        lambda s, a: {
            "words": [
                {"word": text, "start": start, "end": end}
                for start, end, text in SENTENCES
            ],
            "sentences": [
                {"text": text, "start": start, "end": end}
                for start, end, text in SENTENCES
            ],
            "engine": "test",
        },
    )
    client, root, app = env["client"], env["root"], env["app"]
    draft = upload(env).json()
    path = f"{root}/projects/{draft['id']}"
    draft = update_material(client, path, draft, "person", _png())
    response = client.post(
        f"{path}/plans",
        json={
            "revision": draft["revision"],
            "title": draft["title"],
            "requirement": "把视频中的人物替换为图片中的人物，其他都不变",
            "audio": "source",
        },
    )
    assert response.status_code == 200, response.text
    review = client.get(path).json()
    assert review["status"] == "review", review
    version = review["version"]["id"]
    assert len(review["shots"]) == 2  # 20 秒一个镜头，拆成两段

    factory = app.state.session_factory
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, version)
        lines = [item["line"] for item in project.analysis["ref_map"]]
    # 保留原片声音：方案里的台词就是原片这一段说的话，不是改写稿
    assert lines == ["第一句原话，第二句原话，", "最后一句。"]

    submitted: list[tuple[str, str]] = []
    real_submit = gen_provider.submit_video

    def record(settings, spec, **kwargs):
        frame = kwargs.get("first_frame")
        with factory() as session:
            shot = session.scalars(
                select(EcomVideoShotRecord).where(
                    EcomVideoShotRecord.project_id == version,
                    EcomVideoShotRecord.image_file == frame.name,
                )
            ).first()
        submitted.append((shot.id if shot else "?", frame.name))
        return real_submit(settings, spec, **kwargs)

    monkeypatch.setattr(gen_provider, "submit_video", record)
    set_balance(app, env["ledger"], 1000)
    produce = client.post(
        f"{path}/versions/{version}/produce",
        json={"revision": review["revision"], "credits": review["credits"]},
    )
    assert produce.status_code == 200, produce.text
    shots = client.get(path).json()["shots"]
    assert [s["video_status"] for s in shots] == ["running", "waiting"]

    monkeypatch.setattr(scheduler, "POLL_EVERY", timedelta())
    settings = env["settings"].model_copy(update={"ecom_video_mock_seconds": 0})
    engine = scheduler.EcomVideoEngine(factory, settings)
    monkeypatch.setattr(engine.net, "submit", lambda job, *args: job(*args))
    monkeypatch.setattr(engine, "submit_job", app.state.ecom_video_engine.submit_job)
    try:
        for _ in range(12):
            if engine.tick() == 0:
                break
    finally:
        engine.stop()

    completed = client.get(path).json()
    assert completed["status"] == "ready", completed
    first, second = (s["id"] for s in completed["shots"])
    # 第二段在第一段出片之后才提交，首帧是第一段的尾帧
    assert [shot for shot, _ in submitted] == [first, second]
    assert submitted[0][1].startswith("swap-")
    assert submitted[1][1].startswith("tail-")
    directory = pipeline.project_dir(settings, version)
    # 片段里视频模型自己出的声去掉了；成片放原片声音
    clips = sorted(directory.glob("clip-*.mp4"))
    assert len(clips) == 2
    assert not any(analyze.probe(settings, clip)["has_audio"] for clip in clips)
    film = env["tmp"] / "film.mp4"
    film.write_bytes(client.get(f"{path}/versions/{version}/film").content)
    info = analyze.probe(settings, film)
    assert info["has_audio"]
    assert info["duration"] == pytest.approx(20.0, abs=0.3)
