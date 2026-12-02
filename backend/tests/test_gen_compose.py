"""第一期手持讲解 E1-B：``gen_compose.compose_talk`` 真跑 ffmpeg。

片段都是几秒的合成测试画面（360×640），每次只起一个 ffmpeg 进程。
"""

import math
import re
import struct
import subprocess
import wave
from pathlib import Path

import pytest
from PIL import Image, ImageChops

from app import gen_compose
from app.config import Settings
from app.ecom_video_provider import EcomVideoError
from app.gen_compose import Clip, compose_talk
from app.gen_voice import Line, speak_lines
from tests.test_ecom_video_scenarios import FFMPEG

pytestmark = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")

SIZE = (360, 640)
MOVING = "testsrc2=s=360x640:r=30"  # 每一帧都在变的测试画面


def ffmpeg(*args: str) -> str:
    result = subprocess.run(
        [str(FFMPEG), "-hide_banner", "-nostdin", "-y", *args],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-800:]
    return result.stderr


def make_clip(
    target: Path, seconds: float, *, still_head: float = 0.0, sound: bool = True
) -> Path:
    """A moving clip; ``still_head`` holds its first frame that long at the start."""
    picture = f"{MOVING}:d={seconds - still_head:.3f}"
    if still_head:
        picture += f",tpad=start_mode=clone:start_duration={still_head:.3f}"
    args = ["-f", "lavfi", "-i", picture]
    if sound:
        args += ["-f", "lavfi", "-i", f"sine=f=330:d={seconds:.3f}"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if sound:
        args += ["-c:a", "aac", "-shortest"]
    ffmpeg(*args, "-t", f"{seconds:.3f}", str(target))
    return target


def make_tone(target: Path, seconds: float) -> Path:
    """A loud tone standing in for one spoken line (so the mix can be heard)."""
    rate = 16000
    with wave.open(str(target), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(
            b"".join(
                struct.pack("<h", round(16000 * math.sin(2 * math.pi * 880 * n / rate)))
                for n in range(round(seconds * rate))
            )
        )
    return target


def loudest(video: Path, start: float, seconds: float) -> float:
    """Peak level (dB) of a stretch of the film's sound."""
    text = ffmpeg(
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{seconds:.3f}",
        "-i",
        str(video),
        "-vn",
        "-af",
        "volumedetect",
        "-f",
        "null",
        "-",
    )
    found = re.search(r"max_volume: (-?[\d.]+|-inf) dB", text)
    assert found, text[-400:]
    return float(found.group(1).replace("-inf", "-200"))


def frame(video: Path, at: float, target: Path) -> Image.Image:
    ffmpeg("-ss", f"{at:.3f}", "-i", str(video), "-frames:v", "1", str(target))
    with Image.open(target) as image:
        return image.convert("RGB")


def differs(a: Image.Image, b: Image.Image) -> bool:
    """Whether two frames differ clearly somewhere (not just coding noise)."""
    difference = ImageChops.difference(a, b).convert("L")
    return (
        difference.point(lambda value: 255 if value > 60 else 0).getbbox() is not None
    )


@pytest.fixture(scope="module")
def settings() -> Settings:
    return Settings(video_editing_ffmpeg=str(FFMPEG))


@pytest.fixture(scope="module")
def material(tmp_path_factory) -> dict[str, Path]:
    root = tmp_path_factory.mktemp("talk-clips")
    return {
        "root": root,
        # 比配音长 0.5 秒，带环境音
        "plain": make_clip(root / "plain.mp4", 3.0),
        # 开头 0.6 秒是静止画面
        "still_head": make_clip(root / "still-head.mp4", 3.2, still_head=0.6),
        # 没有声音，比配音略短
        "short": make_clip(root / "short.mp4", 2.0, sound=False),
        "line-0": make_tone(root / "line-0.wav", 1.2),
        "line-1": make_tone(root / "line-1.wav", 1.5),
        "line-2": make_tone(root / "line-2.wav", 1.0),
    }


# 三个镜头：2.5 + 2.8 + 2.05 = 7.35 秒，就是配音的总长
NEEDS = (2.5, 2.8, 2.05)
TOTAL = sum(NEEDS)
CAPTIONS = [
    (0.6, 1.8, "这瓶身体乳我用到第三瓶了"),
    (2.7, 4.2, "推开以后几秒钟就吸收了，一点也不黏，秋冬天用刚好"),  # 要分页
    (5.5, 6.5, "喜欢可以去看看"),
]


def film(settings, material, target, **changes):
    arguments = {
        "clips": [
            Clip(material["plain"], NEEDS[0]),
            Clip(material["still_head"], NEEDS[1]),
            Clip(material["short"], NEEDS[2]),
        ],
        "voice": [
            (material["line-0"], 0.6),
            (material["line-1"], 2.7),
            (material["line-2"], 5.5),
        ],
        "captions": CAPTIONS,
        "size": SIZE,
        "target": target,
    }
    return compose_talk(settings, **{**arguments, **changes})


def test_film_is_as_long_as_the_voice_and_no_shot_ends_frozen(
    settings, material, tmp_path
):
    composed = film(settings, material, tmp_path / "final.mp4")
    assert composed.file == tmp_path / "final.mp4" and composed.file.is_file()
    # 成片时长 = 配音总长 ± 0.1 秒
    assert composed.seconds == pytest.approx(TOTAL, abs=0.1)
    plain, still_head, short = composed.clips
    # 够长的片段：原速，从头用起
    assert plain == {"used": 2.5, "trim_head": 0.0, "stretch": 1.0}
    # 片头静止 0.6 秒，片段只比配音多 0.4 秒：裁掉 0.4 秒
    assert still_head["trim_head"] == pytest.approx(0.4, abs=0.04)
    assert still_head["stretch"] == 1.0 and still_head["used"] == 2.8
    # 略短的片段：放慢不超过 6%，没有用最后一帧补
    assert 1.0 < short["stretch"] <= 1.06 and short["trim_head"] == 0.0
    assert short["used"] == pytest.approx(2.05 / short["stretch"], abs=0.002)
    # 镜头末尾没有静止画面（切点前 1 秒内）
    frozen = gen_compose.freezes(settings, composed.file)
    cuts = [sum(NEEDS[: n + 1]) for n in range(len(NEEDS))]
    for start, end in frozen:
        for cut in cuts:
            assert not (start < cut and (end or TOTAL) > cut - 1.0), (frozen, cut)
    # 只留下成片，没有临时文件
    assert [p.name for p in tmp_path.iterdir()] == ["final.mp4"]


def test_voice_is_laid_over_quiet_ambient_sound(settings, material, tmp_path):
    composed = film(settings, material, tmp_path / "final.mp4", captions=None)
    # 第一句 0.6 秒开始：之前只有压低的环境音（原片约 -18 dB，压到一成约 -38 dB）
    before = loudest(composed.file, 0.05, 0.45)
    assert -50 < before < -30
    # 配音在：比环境音响得多
    assert loudest(composed.file, 0.7, 1.0) > -15
    # 第三句叠在没有声音的片段上，时间对得上
    assert loudest(composed.file, 5.6, 0.8) > -15
    assert loudest(composed.file, 6.75, 0.5) < -60
    # 环境音可以关掉
    silent = film(
        settings, material, tmp_path / "silent.mp4", captions=None, ambient=0.0
    )
    assert loudest(silent.file, 0.05, 0.45) < -60


def test_captions_can_be_on_or_off(settings, material, tmp_path):
    with_captions = film(settings, material, tmp_path / "on.mp4")
    without = film(settings, material, tmp_path / "off.mp4", captions=None)
    assert with_captions.seconds == pytest.approx(TOTAL, abs=0.1)
    assert without.seconds == pytest.approx(TOTAL, abs=0.1)
    assert with_captions.clips == without.clips
    # 有字幕的那一版在字幕的时间段里画面不同，字幕之外一样
    for at, shown in [(1.2, True), (3.0, True), (4.0, True), (2.2, False)]:
        a = frame(with_captions.file, at, tmp_path / "a.png")
        b = frame(without.file, at, tmp_path / "b.png")
        assert differs(a, b) is shown, at
    # 超过 14 个字的那一句分了页：前后两页的字不一样
    early = frame(with_captions.file, 2.9, tmp_path / "a.png")
    late = frame(with_captions.file, 4.05, tmp_path / "b.png")
    band = (0, 440, 360, 580)  # 字幕所在的横条
    plain_early = frame(without.file, 2.9, tmp_path / "c.png")
    plain_late = frame(without.file, 4.05, tmp_path / "d.png")
    page_one = ImageChops.difference(early.crop(band), plain_early.crop(band))
    page_two = ImageChops.difference(late.crop(band), plain_late.crop(band))
    assert differs(page_one, page_two)


def test_frozen_head_is_cut_only_as_far_as_the_clip_can_spare(
    settings, material, tmp_path
):
    source = material["still_head"]  # 3.2 秒，开头 0.6 秒静止
    head = gen_compose.freezes(settings, source)
    assert head and head[0][0] <= 0.05 and head[0][1] == pytest.approx(0.6, abs=0.07)

    def one(need, **changes):
        arguments = {"clips": [Clip(source, need)], "voice": [], "captions": None}
        return film(
            settings, material, tmp_path / "one.mp4", **{**arguments, **changes}
        )

    # 富余 1.2 秒：按上限 0.5 秒裁
    composed = one(2.0)
    assert composed.clips[0]["trim_head"] == 0.5
    assert composed.seconds == pytest.approx(2.0, abs=0.1)
    # 裁完开头不再是一段静止画面（剩下的 0.1 秒不到检测下限）
    assert not [f for f in gen_compose.freezes(settings, composed.file) if f[0] < 0.3]
    # 富余 0.2 秒：只裁 0.2 秒
    assert one(3.0).clips[0]["trim_head"] == pytest.approx(0.2, abs=0.04)
    # 上限可以调，0 就是不裁
    assert one(2.0, trim_static_head=0.3).clips[0]["trim_head"] == 0.3
    kept = one(2.0, trim_static_head=0)
    assert kept.clips[0]["trim_head"] == 0.0
    assert [f for f in gen_compose.freezes(settings, kept.file) if f[0] < 0.3]
    # 没有片头静止的片段不裁
    plain = one(2.0, clips=[Clip(material["plain"], 2.0)])
    assert plain.clips[0]["trim_head"] == 0.0


def test_clip_far_too_short_is_refused_not_padded(settings, material, tmp_path):
    with pytest.raises(EcomVideoError) as caught:
        film(
            settings,
            material,
            tmp_path / "final.mp4",
            clips=[Clip(material["plain"], 2.5), Clip(material["short"], 2.3)],
        )
    assert caught.value.code == "ECOM_TALK_CLIP_SHORT"
    assert "第 2 个镜头" in caught.value.message
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(EcomVideoError) as empty:
        film(settings, material, tmp_path / "final.mp4", clips=[])
    assert empty.value.code == "ECOM_VIDEO_NO_CLIPS"


def test_broken_clip_fails_with_the_compose_error(settings, material, tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video")
    with pytest.raises(EcomVideoError) as caught:
        film(settings, material, tmp_path / "final.mp4", clips=[Clip(broken, 2.0)])
    assert caught.value.code == "ECOM_VIDEO_COMPOSE_FAILED"
    assert not (tmp_path / "final.mp4").exists()


def test_mock_voice_track_goes_straight_into_the_film(settings, material, tmp_path):
    """配音（模拟通道）→ 合成：E3 的编排就是这么接的。"""
    lines = [
        Line("这瓶身体乳我已经用到第三瓶", 0),
        Line("一打开就是很淡的白茶香味", 0),
        Line("推开以后几秒钟就吸收了哦", 1),
        Line("喜欢的话可以点链接去看看", 1),
    ]
    mock = settings.model_copy(
        update={"ecom_video_mock": True, "video_media_dir": tmp_path / "media"}
    )
    track = speak_lines(
        mock,
        voice="any",
        lines=lines,
        directory=tmp_path,
        target_seconds=9,
        shot_limits=[4.7, 4.7],  # 两个 5 秒镜头，各留 0.3 秒
    )
    clips = [
        Clip(make_clip(tmp_path / f"clip-{n}.mp4", 5.0), need)
        for n, need in enumerate(track.shot_seconds)
    ]
    composed = compose_talk(
        settings,
        clips=clips,
        voice=[(tmp_path / line.file, line.start) for line in track.lines],
        captions=[
            (spoken.start, spoken.end, line.text)
            for spoken, line in zip(track.lines, lines, strict=True)
        ],
        size=SIZE,
        target=tmp_path / "final.mp4",
    )
    assert composed.seconds == pytest.approx(track.total, abs=0.1)
    assert [clip["stretch"] for clip in composed.clips] == [1.0, 1.0]
    assert [clip["used"] for clip in composed.clips] == track.shot_seconds
