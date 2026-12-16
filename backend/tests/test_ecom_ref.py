"""对标做同款：拆解数据结构与边界、归段、字幕时间轴、复刻/重拍/反推提示词接口。"""

import io
import json
import math
import re
import shutil
import subprocess
import wave
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import ecom_ref_analyze as analyze
from app import ecom_ref_asr as asr
from app import ecom_ref_make as make
from app import ecom_video_provider as provider
from app import gen_catalog
from app.ecom_ref_models import EcomRefAnalysisRecord
from app.ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from app.main import create_app
from tests.test_auth_external import (
    FakeExternalAuthBackend,
    external_settings,
    verified_identity,
)


def _ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # type: ignore[import-not-found]

        return str(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        return None


FFMPEG = _ffmpeg()
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")


def _make_video(target: Path, colors: list[tuple[str, float]], tone: bool) -> Path:
    """Hard cuts between solid colours (each a real shot), optional 440 Hz tone."""
    assert FFMPEG
    args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y"]
    for color, seconds in colors:
        args += ["-f", "lavfi", "-i", f"color=c={color}:s=360x640:r=25:d={seconds}"]
    filters = "".join(f"[{i}:v]" for i in range(len(colors)))
    filters += f"concat=n={len(colors)}:v=1:a=0[v]"
    if tone:
        total = sum(s for _c, s in colors)
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={total}"]
    args += ["-filter_complex", filters, "-map", "[v]"]
    if tone:
        args += ["-map", f"{len(colors)}:a", "-c:a", "aac"]
    args += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(target)]
    subprocess.run(args, check=True, timeout=120)
    return target


def _png(color=(200, 180, 150), size=(600, 600)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "PNG")
    return out.getvalue()


# ------------------------------------------------------------------ 切镜


def test_real_cuts_are_kept_and_flashes_join_the_previous_shot():
    spans = analyze.shots_from_cuts([2.0, 2.3, 5.0, 9.7], 10.0)
    # 2.3 离 2.0 不到 0.6 秒（闪切）并进前一镜；9.7 离结尾太近
    assert spans == [(0.0, 2.0), (2.0, 5.0), (5.0, 10.0)]


@needs_ffmpeg
def test_dissolve_is_a_cut_but_a_fade_out_at_the_end_is_not(tmp_path):
    settings = external_settings(tmp_path).model_copy(
        update={"video_editing_ffmpeg": FFMPEG}
    )
    video = tmp_path / "x.mp4"
    subprocess.run(
        [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x2050c0:s=360x640:r=25:d=4",
            "-f",
            "lavfi",
            "-i",
            "color=c=0xe0c040:s=360x640:r=25:d=5",
            "-filter_complex",
            "[0:v][1:v]xfade=transition=fade:duration=0.8:offset=3.2,fade=t=out:st=7.4:d=0.8",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(video),
        ],
        check=True,
        timeout=120,
    )
    assert analyze.scene_times(settings, video) == []  # 渐变硬切检测抓不到
    times = analyze.cut_times(settings, video, 8.2)
    assert len(times) == 1 and 2.6 <= times[0] <= 4.4


def test_single_long_take_stays_one_shot():
    assert analyze.shots_from_cuts([], 42.0) == [(0.0, 42.0)]


def test_too_many_cuts_merge_the_shortest_down_to_the_cap():
    times = [i * 1.0 for i in range(1, 40)]
    spans = analyze.shots_from_cuts(times, 40.0)
    assert len(spans) == analyze.MAX_SHOTS
    assert spans[0][0] == 0.0 and spans[-1][1] == 40.0
    for (_a, b), (c, _d) in zip(spans, spans[1:], strict=False):
        assert b == c  # 首尾相接，不丢时间


@pytest.mark.parametrize(
    ("width", "height", "aspect"),
    [
        (720, 1280, "9:16"),
        (1920, 1080, "16:9"),
        (1080, 1080, "1:1"),
        (1080, 1440, "3:4"),
    ],
)
def test_nearest_aspect(width, height, aspect):
    assert analyze.nearest_aspect(width, height) == aspect


# ------------------------------------------------------------------ 转写


def test_characters_merge_into_words_with_their_own_times():
    units = ["新", "品", "上", "架", "OK"]
    stamps = [(0.1, 0.2), (0.2, 0.4), (0.4, 0.5), (0.5, 0.7), (0.8, 1.0)]
    words = asr.merge_units(units, stamps, lambda text: ["新品", "上架", "OK"])
    assert words == [
        {"word": "新品", "start": 0.1, "end": 0.4},
        {"word": "上架", "start": 0.4, "end": 0.7},
        {"word": "OK", "start": 0.8, "end": 1.0},
    ]


def test_segmenter_disagreement_falls_back_to_characters():
    units, stamps = ["你", "好"], [(0.0, 0.2), (0.2, 0.4)]
    words = asr.merge_units(units, stamps, lambda text: ["你好啊"])
    assert [w["word"] for w in words] == ["你", "好"]


def test_funasr_rows_become_words_and_sentences():
    row = {
        "sentence_info": [
            {
                "text": "新品上架，",
                "raw_text": "新 品 上 架",
                "timestamp": [[90, 150], [150, 390], [390, 449], [449, 700]],
            },
            {"text": "坏", "raw_text": "坏 了", "timestamp": [[1, 2]]},  # 对不上，丢掉
        ]
    }
    out = asr.from_funasr(row)
    assert out["sentences"] == [{"text": "新品上架，", "start": 0.09, "end": 0.7}]
    assert "".join(w["word"] for w in out["words"]) == "新品上架"
    assert out["words"][0]["start"] == 0.09 and out["words"][-1]["end"] == 0.7


def test_clean_speech_drops_out_of_range_and_overlaps():
    words, sentences = analyze.clean_speech(
        {
            "words": [
                {"word": "一", "start": 0.0, "end": 0.5},
                {"word": "二", "start": 0.4, "end": 0.9},  # 与上一个重叠：起点后移
                {"word": "坏", "start": 3.0, "end": 2.0},
                {"word": "远", "start": 99.0, "end": 99.5},
                {"word": "", "start": 1.0, "end": 1.2},
            ],
            "sentences": [{"text": "一二", "start": 0, "end": 0.9}, {"text": " "}],
        },
        10.0,
    )
    assert words == [
        {"word": "一", "start": 0.0, "end": 0.5},
        {"word": "二", "start": 0.5, "end": 0.9},
    ]
    assert sentences == [{"text": "一二", "start": 0.0, "end": 0.9}]


def test_each_word_goes_to_the_shot_holding_its_middle():
    words = [
        {"word": "前", "start": 1.8, "end": 2.1},  # 中点 1.95 → 第一镜
        {"word": "后", "start": 1.9, "end": 2.4},  # 中点 2.15 → 第二镜
    ]
    assert analyze.words_in(words, 0.0, 2.0) == "前"
    assert analyze.words_in(words, 2.0, 5.0) == "后"


def _wav(path: Path, samples: list[float], rate: int = 16000) -> Path:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(
            b"".join(
                int(max(-1, min(1, v)) * 32767).to_bytes(2, "little", signed=True)
                for v in samples
            )
        )
    return path


def test_music_bed_is_told_apart_from_plain_speech(tmp_path):
    rate = 16000
    # 「人声」：0.4 秒有声、0.6 秒静音交替
    talk = [
        0.3 * math.sin(2 * math.pi * 220 * i / rate) if (i // 6400) % 5 < 2 else 0.0
        for i in range(rate * 6)
    ]
    speech = analyze.music_profile(_wav(tmp_path / "talk.wav", talk), [])
    assert speech["has_music"] is False
    # 持续的音乐底，每 0.5 秒一个重拍（120 BPM）
    beat = [
        0.15
        * math.sin(2 * math.pi * 330 * i / rate)
        * (1.0 if (i % 8000) < 1600 else 0.5)
        for i in range(rate * 6)
    ]
    music = analyze.music_profile(_wav(tmp_path / "music.wav", beat), [])
    assert music["has_music"] is True
    assert music["bpm"] is not None and 100 <= music["bpm"] <= 140
    assert analyze.music_profile(None, []) == {
        "has_music": False,
        "tempo": "",
        "bpm": None,
    }


# ------------------------------------------------------------------ 归段


def _shots(*lengths: float) -> list[dict[str, Any]]:
    out, cursor = [], 0.0
    for index, length in enumerate(lengths):
        out.append({"index": index, "start": cursor, "end": cursor + length})
        cursor += length
    return out


MUSE = (3, 4, 5, 6, 8, 10)


def test_short_model_keeps_one_segment_per_shot_and_merges_flashes():
    segments = make.group_shots(_shots(4.0, 1.0, 1.5, 6.0, 2.0), MUSE)
    assert [s["sources"] for s in segments] == [[0], [1, 2], [3], [4]]
    assert segments[-1]["seconds"] == 3  # 2 秒的镜头按 3 秒生成，合成时裁回 2 秒
    for segment in segments:
        assert segment["seconds"] in MUSE
        assert segment["seconds"] >= segment["length"] - 0.05


def test_long_shot_is_split_into_equal_parts():
    segments = make.group_shots(_shots(25.0), MUSE)
    assert [s["sources"] for s in segments] == [[0], [0], [0]]
    assert [(s["part"], s["parts"]) for s in segments] == [(1, 3), (2, 3), (3, 3)]
    assert segments[0]["start"] == 0.0 and segments[-1]["end"] == 25.0
    assert all(s["seconds"] == 10 for s in segments)


def test_long_one_shot_model_packs_shots_up_to_its_length():
    segments = make.group_shots(_shots(4, 5, 4, 3, 6, 2), (15,))
    assert [s["sources"] for s in segments] == [[0, 1, 2], [3, 4, 5]]
    assert all(s["seconds"] == 15 for s in segments)


def test_trailing_stub_joins_the_previous_segment():
    segments = make.group_shots(_shots(4.0, 3.0, 1.0), MUSE)
    assert segments[-1]["end"] == 8.0
    assert all(s["length"] >= 1.0 for s in segments)


def test_generation_seconds_covers_the_play_time():
    assert make.generation_seconds(2.1, MUSE) == 3
    assert make.generation_seconds(6.5, MUSE) == 8
    assert make.generation_seconds(12, MUSE) == 10


# ------------------------------------------------------------------ 字幕


def test_caption_pages_break_at_punctuation_then_length():
    pages = make.caption_pages(
        "这瓶身体乳，一抹就化开，二十四小时都不干不紧绷的感觉真的很舒服"
    )
    assert pages[0] == "这瓶身体乳" and pages[1] == "一抹就化开"
    assert all(len(p) <= 14 for p in pages)
    assert "".join(pages).replace("，", "") == (
        "这瓶身体乳一抹就化开二十四小时都不干不紧绷的感觉真的很舒服"
    )


def test_caption_timeline_stays_inside_each_shot():
    timeline = make.caption_timeline(
        [
            (0.0, 3.0, "第一句，很短"),
            (3.0, 7.0, "第二句话稍微长一点点"),
            (7.0, 7.2, "太短"),
        ]
    )
    assert [t[2] for t in timeline] == ["第一句", "很短", "第二句话稍微长一点点"]
    for start, end, _page in timeline:
        assert start < end
    assert timeline[1][1] <= 3.0 and timeline[2][0] >= 3.0 and timeline[2][1] <= 7.0


@pytest.mark.skipif(make.caption_font() is None, reason="no CJK font installed")
def test_caption_is_rendered_with_a_cjk_font(tmp_path):
    w, h = make.render_caption("换成你的商品", 720, tmp_path / "c.png")
    image = Image.open(tmp_path / "c.png")
    assert image.mode == "RGBA" and (w, h) == image.size
    assert 150 < w < 720 and 30 < h < 120
    assert image.getbbox() is not None


# ------------------------------------------------------------------ 真 ffmpeg 拆解


def _fake_describe(settings, directory, shot):
    return {
        "scale": "特写",
        "camera": "缓慢推近",
        "subject": f"主体{shot['index']}",
        "action": "拿起",
        "scene": "台面",
        "onscreen_text": "",
    }


@needs_ffmpeg
def test_breakdown_of_a_silent_three_shot_video(tmp_path, monkeypatch):
    settings = external_settings(tmp_path).model_copy(
        update={"video_editing_ffmpeg": FFMPEG}
    )
    video = _make_video(
        tmp_path / "v.mp4", [("black", 2), ("white", 3), ("0x606060", 2.5)], False
    )
    monkeypatch.setattr(analyze, "describe_shot", _fake_describe)
    monkeypatch.setattr(
        analyze,
        "summarize",
        lambda s, shots: {
            "roles": ["开场钩子", "产品亮相", "行动号召"],
            "summary": "三段",
            "hooks": ["色块"],
        },
    )
    stages: list[str] = []
    result = analyze.analyze(settings, video, tmp_path, stages.append)
    assert stages == ["cutting", "transcribing", "describing", "summarizing"]
    assert result["aspect"] == "9:16" and abs(result["duration"] - 7.5) < 0.2
    assert [round(s["start"]) for s in result["shots"]] == [0, 2, 5]
    assert [s["role"] for s in result["shots"]] == ["开场钩子", "产品亮相", "行动号召"]
    for shot in result["shots"]:
        assert 2 <= len(shot["frames"]) <= 3
        assert (tmp_path / shot["first_frame"]).is_file()
        assert shot["speech"] == ""
    assert result["speech"] == [] and result["has_audio"] is False
    assert result["speech_note"] == "视频没有声音。"
    assert result["music"]["has_music"] is False
    assert set(result) >= {
        "duration",
        "aspect",
        "shots",
        "speech",
        "music",
        "summary",
        "hooks",
    }


@needs_ffmpeg
def test_breakdown_of_a_single_long_take_with_sound_but_no_voice(tmp_path, monkeypatch):
    settings = external_settings(tmp_path).model_copy(
        update={"video_editing_ffmpeg": FFMPEG}
    )
    video = _make_video(tmp_path / "v.mp4", [("gray", 24)], True)
    monkeypatch.setattr(analyze, "describe_shot", _fake_describe)
    monkeypatch.setattr(
        analyze, "transcribe", lambda s, a: {"words": [], "sentences": []}
    )
    monkeypatch.setattr(
        analyze, "summarize", lambda s, shots: {"roles": [], "summary": "", "hooks": []}
    )
    result = analyze.analyze(settings, video, tmp_path)
    assert len(result["shots"]) == 1
    assert result["shots"][0]["end"] == result["duration"]
    assert result["has_audio"] is True and result["speech"] == []
    assert result["speech_note"].startswith("没有识别到人声")
    assert result["music"]["has_music"] is True
    assert not (tmp_path / "audio.wav").exists()
    # 重拍时一镜 24 秒拆成三段，每段 8 秒左右
    parts = make.group_shots(result["shots"], MUSE)
    assert len(parts) == 3 and all(
        p["seconds"] == 8 or p["seconds"] == 10 for p in parts
    )


@needs_ffmpeg
def test_asr_failure_keeps_the_breakdown(tmp_path, monkeypatch):
    settings = external_settings(tmp_path).model_copy(
        update={"video_editing_ffmpeg": FFMPEG}
    )
    video = _make_video(tmp_path / "v.mp4", [("white", 3)], True)
    monkeypatch.setattr(analyze, "describe_shot", _fake_describe)
    monkeypatch.setattr(
        analyze, "transcribe", lambda s, a: {"error": "asr_unavailable"}
    )
    result = analyze.analyze(settings, video, tmp_path)
    assert result["speech"] == [] and "语音识别暂不可用" in result["speech_note"]


# ------------------------------------------------------------------ 接口


class InlineEngine:
    def __init__(self) -> None:
        self.jobs: list[str] = []

    def submit_job(self, job: Any, *args: Any) -> None:
        self.jobs.append(job.__name__)
        job(*args)

    def stop(self) -> None:
        return None


def _count(text: str) -> int:
    found = re.search(r"正好 (\d+) 项", text)
    return int(found.group(1)) if found else 1


@pytest.fixture
def ref(tmp_path, monkeypatch):
    if FFMPEG is None:
        pytest.skip("ffmpeg not available")
    auth = FakeExternalAuthBackend(
        identity=verified_identity(email="1474953130@qq.com")
    )
    settings = external_settings(tmp_path).model_copy(
        update={
            "ecom_video_enabled": True,
            "ecom_reference_enabled": True,
            "ecom_video_mock": True,
            "video_media_dir": tmp_path / "media",
            "video_editing_ffmpeg": FFMPEG,
        }
    )
    calls: list[tuple[str, str, int]] = []
    words: dict[str, list] = {"value": []}

    def chat(_settings, system, text, images=None, *, timeout=240):
        calls.append((system[:12], text, len(images or [])))
        if system == analyze.SHOT_SYSTEM:
            return json.dumps(
                {
                    "scale": "近景",
                    "camera": "固定",
                    "subject": "手持瓶身",
                    "action": "拧开瓶盖",
                    "scene": "浴室",
                    "onscreen_text": "原花字",
                }
            )
        if system == analyze.SUMMARY_SYSTEM:
            return json.dumps(
                {
                    "roles": ["开场钩子", "卖点演示", "行动号召"],
                    "summary": "钩子-演示-收口",
                    "hooks": ["结果先行"],
                }
            )
        if system == analyze.PROMPT_SYSTEM:
            n = text.count("镜头") - 1
            return json.dumps(
                {"overall": "0–2 秒：…", "shots": [f"提示词{i}" for i in range(n)]}
            )
        if system == make.MAP_SYSTEM:
            return json.dumps(
                {
                    "style": "暖光",
                    "notes": [],
                    "shots": [
                        {
                            "role": f"段{i}",
                            "keep": "保留推近",
                            "change": "换成耳机",
                            "image_prompt": f"画面{i}",
                            "video_prompt": f"运动{i}",
                            "line": f"第{i}句改写过的台词，很好用",
                            "caption": "",
                        }
                        for i in range(_count(text))
                    ],
                }
            )
        if system == make.FRAME_CHECK_SYSTEM:
            return json.dumps({"other_products": False, "overlay_text": False})
        if system.startswith("你在做「参考同款重拍」"):
            return json.dumps(
                {
                    "shots": [
                        {"edit": f"把瓶子换成商品图{i}", "motion": f"转动{i}"}
                        for i in range(_count(text))
                    ]
                }
            )
        raise AssertionError(system[:30])

    edits: list[tuple[str, int]] = []

    def storyboard_image(_settings, prompt, references, aspect, model, *, timeout=300):
        edits.append((prompt, len(references)))
        size = (1024, 1536) if aspect == "9:16" else (1536, 1024)
        return _png(size=size), None

    monkeypatch.setattr(provider, "chat", chat)
    monkeypatch.setattr(provider, "storyboard_image", storyboard_image)
    monkeypatch.setenv("POLARIS_ECOM_REF_GENERATE", "true")
    monkeypatch.setattr(
        analyze,
        "transcribe",
        lambda s, a: {"words": words["value"], "sentences": [], "engine": "test"},
    )
    app = create_app(settings, auth)
    with TestClient(app) as client:
        real = getattr(app.state, "ecom_video_engine", None)
        if real is not None:
            real.stop()
        app.state.ecom_video_engine = InlineEngine()
        ws = client.get("/api/v1/workspaces").json()[0]["id"]
        root = f"/api/v1/ecom-video/workspaces/{ws}/reference"
        yield {
            "client": client,
            "root": root,
            "app": app,
            "calls": calls,
            "edits": edits,
            "tmp": tmp_path,
            "words": words,
            "settings": settings,
        }


def _upload(
    env, colors=(("black", 2), ("white", 3), ("0x606060", 2.5)), tone=True, consent=True
):
    video = _make_video(env["tmp"] / f"in-{len(colors)}.mp4", list(colors), tone)
    return env["client"].post(
        env["root"] + "/analyses",
        data={"consent": "true" if consent else "false", "title": "对标一"},
        files={"video": ("ref.mp4", video.read_bytes(), "video/mp4")},
    )


def test_upload_needs_consent_and_a_video(ref):
    response = _upload(ref, consent=False)
    assert response.status_code == 422
    assert "我确认有权参考该视频" in response.json()["error"]["message"]
    bad = ref["client"].post(
        ref["root"] + "/analyses",
        data={"consent": "true"},
        files={"video": ("x.txt", b"hello", "text/plain")},
    )
    assert bad.status_code == 422


def test_analysis_runs_and_speech_is_split_by_shot(ref):
    ref["words"]["value"] = [
        {"word": "今天", "start": 0.2, "end": 0.6},
        {"word": "试试", "start": 2.5, "end": 2.9},
    ]
    created = _upload(ref)
    assert created.status_code == 200, created.text
    body = ref["client"].get(ref["root"] + f"/analyses/{created.json()['id']}").json()
    assert body["status"] == "ready" and body["stage"] is None
    assert [s["speech"] for s in body["shots"]] == ["今天", "试试", ""]
    assert body["speech"][0] == {"word": "今天", "start": 0.2, "end": 0.6}
    assert (
        body["shots"][0]["scale"] == "近景" and body["shots"][2]["role"] == "行动号召"
    )
    assert body["summary"] == "钩子-演示-收口" and body["hooks"] == ["结果先行"]
    frame = ref["client"].get(
        ref["root"] + f"/analyses/{body['id']}/files/{body['shots'][0]['frame']}"
    )
    assert frame.status_code == 200 and frame.headers["content-type"] == "image/jpeg"
    assert (
        ref["client"]
        .get(ref["root"] + f"/analyses/{body['id']}/files/..%2Fx")
        .status_code
        == 404
    )
    listing = ref["client"].get(ref["root"] + "/analyses").json()
    assert listing[0]["shot_count"] == 3 and listing[0]["cover"]


def test_prompts_are_written_and_editable(ref):
    analysis = _upload(ref).json()
    url = ref["root"] + f"/analyses/{analysis['id']}/prompts"
    assert ref["client"].post(url).json()["prompts"]["status"] == "running"
    body = (
        ref["client"].get(ref["root"] + f"/analyses/{analysis['id']}").json()["prompts"]
    )
    assert body["status"] == "ready" and body["overall"] and len(body["shots"]) == 3
    edited = ref["client"].patch(
        url, json={"overall": " 改过 ", "shots": ["a", "b", "c"]}
    )
    assert edited.json()["prompts"]["overall"] == "改过"
    wrong = ref["client"].patch(url, json={"overall": "x", "shots": ["a"]})
    assert wrong.status_code == 422


def _clip(target: Path, seconds: float) -> None:
    subprocess.run(
        [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=s=720x1280:r=24:d={seconds}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=330:duration={seconds}",
            "-shortest",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(target),
        ],
        check=True,
        timeout=120,
    )


def _ready_all_clips(env, project_id: str) -> None:
    factory = env["app"].state.session_factory
    directory = Path(env["settings"].video_media_dir) / "ecom-video" / project_id
    with factory() as session:
        for shot in session.query(EcomVideoShotRecord).filter_by(project_id=project_id):
            name = f"clip-{shot.id[:6]}.mp4"
            _clip(directory / name, shot.seconds)
            shot.video_status, shot.video_file = "ready", name
        session.commit()


def _duration(path: Path) -> float:
    out = subprocess.run(
        [FFMPEG, "-hide_banner", "-i", str(path)], capture_output=True, text=True
    ).stderr
    h, m, s = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out).groups()  # type: ignore[union-attr]
    return int(h) * 3600 + int(m) * 60 + float(s)


def test_replicate_maps_shots_rewrites_lines_and_burns_captions(ref):
    ref["words"]["value"] = [{"word": "今天", "start": 0.2, "end": 0.6}]
    analysis = _upload(ref).json()
    response = ref["client"].post(
        ref["root"] + "/replicate",
        data={
            "analysis_id": analysis["id"],
            "requirement": "推一款降噪耳机",
            "market": "cn",
            "video_model": "muse-video",
        },
        files=[("images", ("p.png", _png(), "image/png"))],
    )
    assert response.status_code == 200, response.text
    project = response.json()
    pid = project["project"]["id"]
    body = ref["client"].get(ref["root"] + f"/projects/{pid}").json()
    assert body["kind"] == "replicate" and body["project"]["plan_status"] == "planned"
    shots, mapping = body["project"]["shots"], body["map"]
    # 一镜一段；不足 3 秒的按 3 秒生成、按原时长播放
    assert [m["sources"] for m in mapping] == [[0], [1], [2]]
    assert mapping[0]["start"] == 0 and abs(mapping[-1]["end"] - 7.5) < 0.2
    assert [round(m["target"], 1) for m in mapping] == [2.0, 3.0, 2.5]
    assert [m["shot_id"] for m in mapping] == [s["id"] for s in shots]
    assert all(s["video_model"] == "muse-video" and s["seconds"] in MUSE for s in shots)
    assert all(s["reference_frame"] for s in shots)  # 现有项目页也能显示对标关键帧
    assert mapping[0]["line"].startswith("第0句") and mapping[0]["keep"] == "保留推近"
    map_call = next(c for c in ref["calls"] if c[0] == make.MAP_SYSTEM[:12])
    assert (
        "推一款降噪耳机" in map_call[1] and "台词：" in map_call[1] and map_call[2] >= 2
    )
    # 改台词
    edited = (
        ref["client"]
        .patch(
            ref["root"] + f"/projects/{pid}/lines/{shots[0]['id']}",
            json={"line": "  新台词，  好用 "},
        )
        .json()
    )
    assert edited["map"][0]["line"] == "新台词， 好用"
    # 出分镜图：第一镜只参考商品图，其余镜头再加第一镜成图，保持同一个人
    drawn = ref["client"].post(ref["root"] + f"/projects/{pid}/frames", json={})
    assert drawn.status_code == 200, drawn.text
    prompts = ref["edits"]
    assert [count for _p, count in prompts] == [1, 2, 2]
    assert "只用来保持出镜人物一致" in prompts[1][0] and "画面1" in prompts[1][0]
    assert "只用来保持" not in prompts[0][0]
    shots = (
        ref["client"].get(ref["root"] + f"/projects/{pid}").json()["project"]["shots"]
    )
    assert all(
        s["image_status"] == "ready" and s["image_file"].startswith("shot-")
        for s in shots
    )
    assert all(s["video_status"] == "idle" for s in shots)  # 没要求自动出片
    # 出片（模拟）→ 带字幕合成
    _ready_all_clips(ref, pid)
    done = (
        ref["client"]
        .post(ref["root"] + f"/projects/{pid}/compose", json={"subtitles": True})
        .json()
    )
    done = ref["client"].get(ref["root"] + f"/projects/{pid}").json()
    assert done["project"]["final_status"] == "ready", done["project"]["final_error"]
    final = (
        Path(ref["settings"].video_media_dir)
        / "ecom-video"
        / pid
        / done["project"]["final_file"]
    )
    assert abs(_duration(final) - sum(m["target"] for m in mapping)) < 0.3
    assert not list(final.parent.glob("captions-*"))
    # 参考视频有人声：不能保留原声
    music = ref["client"].post(
        ref["root"] + f"/projects/{pid}/compose", json={"audio": "original_music"}
    )
    assert (
        music.status_code == 422
        and music.json()["error"]["code"] == "ECOM_REF_MUSIC_HAS_SPEECH"
    )


def test_generation_switch_off_keeps_breakdown_and_prompts(ref, monkeypatch):
    monkeypatch.delenv("POLARIS_ECOM_REF_GENERATE", raising=False)
    catalog = ref["client"].get(ref["root"] + "/catalog").json()
    assert catalog["generate_enabled"] is False
    # 模型取登记表，默认排第一，不再只限 Muse
    ids = [m["id"] for m in catalog["video_models"]]
    # 启用清单里能用首帧的模型，按清单顺序（第一个即默认）；不再写死模型名
    # （12-03 主通道全开后，启用清单里有只按文字出片的型号，这里不会列出它们）
    assert ids == [
        m.id
        for m in provider.enabled_video_models()
        if gen_catalog.for_upstream("video", m.id).caps.first_frame
        # 「即将上线」的型号不能选
        and gen_catalog.is_available(gen_catalog.for_upstream("video", m.id))
    ]
    assert ids[0] == provider.default_video_model()
    analysis = _upload(ref).json()
    assert (
        ref["client"]
        .post(ref["root"] + f"/analyses/{analysis['id']}/prompts")
        .status_code
        == 200
    )
    for path, data, files in (
        (
            "/replicate",
            {"analysis_id": analysis["id"], "requirement": "x"},
            [("images", ("p.png", _png(), "image/png"))],
        ),
        (
            "/remake",
            {"analysis_id": analysis["id"], "kind": "product"},
            [("product", ("p.png", _png(), "image/png"))],
        ),
    ):
        response = ref["client"].post(ref["root"] + path, data=data, files=files)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "ECOM_REF_GENERATE_PAUSED"


def test_remake_requires_the_images_of_its_kind(ref):
    analysis = _upload(ref).json()
    response = ref["client"].post(
        ref["root"] + "/remake",
        data={"analysis_id": analysis["id"], "kind": "person_product"},
        files={"product": ("p.png", _png(), "image/png")},
    )
    assert response.status_code == 422 and "人物" in response.json()["error"]["message"]


def test_remake_edits_first_frames_then_queues_muse_and_keeps_music(ref):
    analysis = _upload(
        ref, colors=(("black", 2), ("white", 3), ("0x606060", 12)), tone=True
    ).json()
    analysis = ref["client"].get(ref["root"] + f"/analyses/{analysis['id']}").json()
    assert analysis["status"] == "ready"
    response = ref["client"].post(
        ref["root"] + "/remake",
        data={
            "analysis_id": analysis["id"],
            "kind": "person_product",
            "note": "人物换成短发",
            "auto": "true",
        },
        files={
            "person": ("a.png", _png((90, 90, 90)), "image/png"),
            "product": ("p.png", _png(), "image/png"),
        },
    )
    assert response.status_code == 200, response.text
    pid = response.json()["project"]["id"]
    body = ref["client"].get(ref["root"] + f"/projects/{pid}").json()
    assert body["kind_label"] == "换人物＋产品" and body["can_keep_music"] is True
    shots, mapping = body["project"]["shots"], body["map"]
    # 12 秒的第三镜超过 Muse 10 秒上限，拆成两段，各自有原片首帧
    assert [m["sources"] for m in mapping] == [[0], [1], [2], [2]]
    assert [m["part"] for m in mapping] == [None, None, 1, 2]
    assert len({m["first_frame"] for m in mapping}) == 4
    assert all(s["video_model"] == "muse-video" for s in shots)
    # 改帧：原帧 + 人物 + 商品；第一镜之后再加第一镜改好的帧做一致性参考
    prompts = ref["edits"]
    assert prompts[0][1] == 3 and all(count == 4 for _p, count in prompts[1:])
    assert (
        "图2 是用户的人物图" in prompts[0][0] and "去掉原画面上的字幕" in prompts[0][0]
    )
    assert all(
        s["image_status"] == "ready" and s["video_status"] == "running" for s in shots
    )
    # 重改一镜
    again = ref["client"].post(
        ref["root"] + f"/projects/{pid}/frames", json={"shot_ids": [shots[1]["id"]]}
    )
    assert again.status_code == 409  # 还在出片
    # 片子好了：按原片时长裁剪拼接，保留原片背景声
    _ready_all_clips(ref, pid)
    done = (
        ref["client"]
        .post(
            ref["root"] + f"/projects/{pid}/compose",
            json={"subtitles": False, "audio": "original_music"},
        )
        .json()
    )
    done = ref["client"].get(ref["root"] + f"/projects/{pid}").json()
    assert done["project"]["final_status"] == "ready", done["project"]["final_error"]
    assert done["audio"] == "original_music"
    final = (
        Path(ref["settings"].video_media_dir)
        / "ecom-video"
        / pid
        / done["project"]["final_file"]
    )
    assert abs(_duration(final) - 17.0) < 0.3


def test_remake_rejects_videos_over_a_minute(ref, monkeypatch):
    analysis = _upload(ref).json()
    factory = ref["app"].state.session_factory
    with factory() as session:
        row = session.get(EcomRefAnalysisRecord, analysis["id"])
        row.result = {**row.result, "duration": 75.0}
        session.commit()
    response = ref["client"].post(
        ref["root"] + "/remake",
        data={"analysis_id": analysis["id"], "kind": "product"},
        files={"product": ("p.png", _png(), "image/png")},
    )
    assert (
        response.status_code == 422 and "60 秒" in response.json()["error"]["message"]
    )


def test_projects_of_other_lines_are_not_reference_projects(ref):
    factory = ref["app"].state.session_factory
    analysis = _upload(ref).json()
    with factory() as session:
        row = session.get(EcomRefAnalysisRecord, analysis["id"])
        project = EcomVideoProjectRecord(
            id="11111111-1111-1111-1111-111111111111",
            workspace_id=row.workspace_id,
            owner_user_id=row.owner_user_id,
            mode="benchmark",
            title="旧对标",
            product={},
            settings={},
            files={},
            analysis={},
        )
        session.add(project)
        session.commit()
    assert (
        ref["client"]
        .get(ref["root"] + "/projects/11111111-1111-1111-1111-111111111111")
        .status_code
        == 404
    )
    assert ref["client"].get(ref["root"] + "/projects").json() == []
