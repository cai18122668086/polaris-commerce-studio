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
    # 超过 14 个字的那一句折成两行，整句时间里都在：字幕占的高度比单行的那句高

    def caption_height(at: float) -> int:
        a = frame(with_captions.file, at, tmp_path / "a.png")
        b = frame(without.file, at, tmp_path / "b.png")
        box = (
            ImageChops.difference(a, b)
            .convert("L")
            .point(lambda value: 255 if value > 60 else 0)
            .getbbox()
        )
        assert box is not None
        # 不出画，也不压到画面中部的商品
        assert box[0] >= 0 and box[2] <= SIZE[0] and box[1] > SIZE[1] * 0.6
        assert box[3] <= SIZE[1] * 0.92
        return box[3] - box[1]

    single = caption_height(1.2)
    assert caption_height(2.9) > single * 1.6
    assert caption_height(4.05) > single * 1.6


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


# ------------------------------------------------------------------ 修复轮


def test_caption_rows_fold_long_lines_in_two_and_never_overflow(tmp_path):
    rows = gen_compose.caption_lines
    assert rows("喜欢可以去看看") == ["喜欢可以去看看"]
    assert rows("好，行。") == ["好 行"]
    # 有标点：在最靠中间的标点处折行
    assert rows("奶白色头戴式蓝牙耳机，选它是图什么？") == [
        "奶白色头戴式蓝牙耳机",
        "选它是图什么",
    ]
    assert rows("推开以后几秒钟就吸收了，一点也不黏，秋冬天用刚好") == [
        "推开以后几秒钟就吸收了",
        "一点也不黏 秋冬天用刚好",
    ]
    # 没有合适的标点：从中间折，两行差不多长，不把英文词拆开
    two = rows("没想到这只手提包还能腾出我的手真的很方便日常通勤")
    assert len(two) == 2 and abs(len(two[0]) - len(two[1])) <= 4
    assert rows("我特意看了一下是USB-C口还挺方便的")[0].endswith("USB-C")
    for text in ("没想到这只手提包还能腾出我的手真的很方便日常通勤", "长" * 61):
        assert all(len(row) <= gen_compose.CAPTION_LIMIT for row in rows(text))
        assert "".join(rows(text)) == text
    # 两行放不下才分页，按字数分时间
    pages = gen_compose._caption_timeline([(1.0, 7.0, "长" * 42)], 10.0)
    assert [page.count("\n") + 1 for _, _, page in pages] == [2, 1]
    assert pages[0][0] == 1.0 and pages[-1][1] == pytest.approx(7.0)
    assert pages[0][1] == pytest.approx(5.0)  # 28 个字占 6 秒里的 4 秒
    assert gen_compose._caption_timeline([(1.0, 3.0, "，。")], 10.0) == []


def _has_cjk_font() -> bool:
    from app import ecom_ref_make

    return ecom_ref_make.caption_font() is not None


@pytest.mark.skipif(not _has_cjk_font(), reason="no CJK font installed")
def test_caption_is_six_percent_wide_like_the_reference_remake(tmp_path):
    from app import ecom_ref_make

    width = 720
    theirs = ecom_ref_make.render_caption("选它是图什么", width, tmp_path / "a.png")
    ours = gen_compose.render_caption(["选它是图什么"], width, tmp_path / "b.png")
    assert ours == theirs  # 单行和对标做同款的字幕一模一样大
    # 一个字约是画面宽度的 6%
    assert ours[0] / 6 == pytest.approx(width * 0.06, rel=0.2)
    # 带描边：字的外面有一圈深色
    with Image.open(tmp_path / "b.png") as image:
        colors = {color for _, color in image.convert("RGBA").getcolors(1 << 20)}
    assert (255, 255, 255, 255) in colors and (20, 20, 20, 230) in colors
    # 两行：更高，宽度不超过画面
    full = ["这" * gen_compose.CAPTION_LIMIT, "那" * gen_compose.CAPTION_LIMIT]
    two = gen_compose.render_caption(full, width, tmp_path / "c.png")
    assert two[1] > ours[1] * 1.8 and two[0] <= width * gen_compose.CAPTION_MAX_WIDTH
    # 比画面宽的一行会缩字号，不出画
    wide = gen_compose.render_caption(["宽" * 30], width, tmp_path / "d.png")
    assert wide[0] <= width * gen_compose.CAPTION_MAX_WIDTH and wide[1] < ours[1]
    # 位置：中心在 80%，下沿不低于 90%
    assert gen_compose.caption_top(1280, 60) == 994
    assert gen_compose.caption_top(1280, 400) == 1152 - 400


def test_head_static_reads_real_clip_measurements():
    head = gen_compose.head_static
    # 下面几组是真实 Muse 片段在 -50dB 下量到的静止段（修复轮的离线测量）
    assert head([(0.0, 0.21), (0.21, 0.46)], 8.0) == 0.46  # 中间隔一帧噪点，算一段
    assert head([(0.12, 0.54), (3.67, 3.92)], 8.0) == 0.54  # 先动了三帧才停住
    assert head([(0.0, 0.25)], 10.0) == 0.25
    # 不在片头的静止不算；镜头中段、末尾的更不算
    assert head([(0.33, 0.54)], 8.0) == 0.0
    assert head([(6.5, 6.75), (7.67, None)], 8.0) == 0.0
    assert head([], 8.0) == 0.0
    # 整段都不动
    assert head([(0.0, None)], 8.0) == 8.0
    assert gen_compose.FREEZE_NOISE == "-50dB"


def test_noisy_frozen_head_is_cut_but_the_picture_never_ends_before_the_voice(
    settings, material, tmp_path
):
    # 真实片段的片头静止带编码噪点：-60dB 量不到，-50dB 量得到
    noisy = tmp_path / "noisy.mp4"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        f"{MOVING}:d=2.6,tpad=start_mode=clone:start_duration=0.6,noise=alls=3:allf=t:all_seed=7",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-t",
        "3.2",
        str(noisy),
    )
    strict = ffmpeg(
        "-i", str(noisy), "-vf", "freezedetect=n=-60dB:d=0.2", "-an", "-f", "null", "-"
    )
    assert "freeze_start" not in strict
    found = gen_compose.freezes(settings, noisy)
    assert found and found[0][0] <= gen_compose.HEAD_AT

    def one(need):
        return compose_talk(
            settings,
            clips=[Clip(noisy, need)],
            voice=[],
            captions=None,
            size=SIZE,
            target=tmp_path / "one.mp4",
        )

    cut = one(2.0)
    assert cut.clips[0]["trim_head"] == pytest.approx(0.5, abs=0.06)
    # 富余只有 0.2 秒：只裁 0.2 秒，成片仍然和配音一样长，没有放慢也没有补帧
    tight = one(3.0)
    assert tight.clips[0]["trim_head"] == pytest.approx(0.2, abs=0.04)
    assert tight.clips[0]["stretch"] == 1.0
    assert tight.seconds == pytest.approx(3.0, abs=0.1)
    assert not [f for f in gen_compose.freezes(settings, tight.file) if f[1] is None]


def loudness(video: Path) -> tuple[float, float]:
    """(integrated LUFS, peak dB) of the film's sound."""
    text = ffmpeg("-i", str(video), "-vn", "-af", "ebur128", "-f", "null", "-")
    found = re.findall(r"I:\s+(-?[\d.]+) LUFS", text)
    assert found, text[-400:]
    return float(found[-1]), loudest(video, 0.0, 600.0)


@pytest.mark.parametrize("gain", [0.3, 3.0])
def test_voice_is_brought_to_short_video_loudness(settings, material, tmp_path, gain):
    # 配音原本很小声（真实通道平均约 -27 dB）或很大声，成片都规整到约 -16 LUFS
    voice = tmp_path / "voice.wav"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "anoisesrc=d=5.6:c=pink:a=0.5:r=44100,"
        f"volume='{gain}*(0.6+0.4*sin(2*PI*3*t))':eval=frame",
        str(voice),
    )
    composed = compose_talk(
        settings,
        clips=[Clip(material["plain"], 2.9), Clip(material["still_head"], 2.9)],
        voice=[(voice, 0.1)],
        captions=None,
        size=SIZE,
        target=tmp_path / "loud.mp4",
    )
    integrated, peak = loudness(composed.file)
    assert (
        gen_compose.VOICE_LOUDNESS - 2.0
        <= integrated
        <= gen_compose.VOICE_LOUDNESS + 2.0
    )
    assert peak <= gen_compose.VOICE_PEAK + 0.2


def test_voice_gain_is_measured_once_and_safe_when_there_is_nothing_to_measure(
    settings, material, tmp_path
):
    # 没有配音、模拟通道的静音文件：不加增益，照样出片
    assert gen_compose.voice_gain(settings, [], 5.0) == 0.0
    silent = tmp_path / "silent.wav"
    gen_compose_voice = __import__("app.gen_voice", fromlist=["write_silence"])
    gen_compose_voice.write_silence(silent, 2.0)
    assert gen_compose.voice_gain(settings, [(silent, 0.0)], 5.0) == 0.0
    assert (
        gen_compose.voice_gain(settings, [(tmp_path / "missing.mp3", 0.0)], 5.0) == 0.0
    )
    # 起始时间在成片之外的句子不算
    assert gen_compose.voice_gain(settings, [(material["line-0"], 9.0)], 5.0) == 0.0
    # 响的往下压、轻的往上提，都在限定范围里；固定增益，开头不会冲高
    loud = gen_compose.voice_gain(settings, [(material["line-0"], 0.0)], 5.0)
    assert gen_compose.VOICE_GAIN_RANGE[0] <= loud < 0
    composed = compose_talk(
        settings,
        clips=[Clip(material["plain"], 2.9)],
        voice=[(material["line-0"], 0.0)],
        captions=None,
        size=SIZE,
        target=tmp_path / "start.mp4",
    )
    assert loudest(composed.file, 0.0, 0.5) <= gen_compose.VOICE_PEAK + 0.2


@pytest.mark.parametrize("volume", [0.03, 0.05, 4.0])
def test_film_without_a_voice_keeps_the_clips_own_sound_at_a_low_level(
    settings, tmp_path, volume
):
    # 不加配音的片子：只有片段自带的环境声，原来很小或很大都规整到约 -26 LUFS。
    # 0.03 约 -50 LUFS，和 12-03 真实片段（-48～-53）一样小：原来最多加 6 dB，
    # 成片只有 -43 左右
    clips = []
    for number in range(2):
        clip = tmp_path / f"amb-{number}.mp4"
        ffmpeg(
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=360x640:r=24:d=3",
            "-f",
            "lavfi",
            "-i",
            f"anoisesrc=d=3:c=pink:a=0.5:r=44100,volume={volume}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(clip),
        )
        clips.append(Clip(clip, 2.8))
    composed = compose_talk(
        settings,
        clips=clips,
        voice=[],
        captions=None,
        size=SIZE,
        target=tmp_path / "ambient.mp4",
        ambient_only=True,
    )
    assert abs(composed.seconds - 5.6) < 0.15
    integrated, peak = loudness(composed.file)
    as_is = compose_talk(
        settings,
        clips=clips,
        voice=[],
        captions=None,
        size=SIZE,
        target=tmp_path / "as-is.mp4",
        ambient=1.0,
    )
    if volume < 0.04:
        assert loudness(as_is.file)[0] < gen_compose.AMBIENT_LOUDNESS - 18
    assert abs(integrated - gen_compose.AMBIENT_LOUDNESS) <= 2.0
    assert peak <= gen_compose.VOICE_PEAK + 0.2


def test_ambient_gain_reaches_the_target_but_watches_the_peak():
    target, ceiling = gen_compose.AMBIENT_LOUDNESS, gen_compose.VOICE_PEAK
    room = gen_compose.AMBIENT_PEAK_ROOM
    low, high = gen_compose.AMBIENT_GAIN_RANGE
    # 12-03 半身裙：-45 LUFS、峰值 -25 → 加 19 dB 到 -26，峰值 -6，限幅器不用动
    assert gen_compose.ambient_gain(-45.0, -25.0) == target + 45.0
    # 再小也最多加到上限
    assert gen_compose.ambient_gain(-58.0, -40.0) == high
    # 很小但有一声很响的：加到峰值超出上限 room dB 为止
    assert gen_compose.ambient_gain(-45.0, -8.0) == ceiling + room + 8.0
    # 峰值已经顶格：不加，也不因为峰值反过来压低
    assert gen_compose.ambient_gain(-40.0, 2.0) == 0.0
    # 太响照常往下压；没量到峰值时只看响度
    assert gen_compose.ambient_gain(-10.0, -0.5) == target + 10.0
    assert gen_compose.ambient_gain(-80.0, None) == high
    assert gen_compose.ambient_gain(20.0, None) == low


def test_ambient_share_is_one_when_there_is_nothing_to_measure(settings, material):
    plan = {"trim_head": 0.0, "used": 2.0, "stretch": 1.0, "has_audio": False}
    clips = [Clip(material["short"], 2.0)]
    assert gen_compose.ambient_share(settings, clips, [plan]) == 1.0
