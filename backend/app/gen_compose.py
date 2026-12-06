"""手持讲解的合成：按配音裁镜头、裁片头静止、混音、字幕（第一期，E1-B）。

``compose_talk`` 是 E1 和 E3 之间的合同函数（《第一期技术设计》5.3），签名不改。
照小样 ``pilot.py step_compose`` 第二轮的做法，四件事：

1. 每镜裁到配音需要的长度，**只裁不补**。片段略短于配音时整体放慢，上限 6%；
   再短抛 ``EcomVideoError("ECOM_TALK_CLIP_SHORT", …)``。
2. 裁掉片头静止：裁掉的长度 = min(检测到的静止时长, 片段比配音多出的部分,
   ``trim_static_head``)。片段没有富余就不裁，所以画面永远不短于配音。
   静止的判定见 ``FREEZE_NOISE`` 旁边的说明（按 16 个真实片段量出来的）。
3. 混音：先量一遍整条配音的响度，整体加一个固定增益规整到 ``VOICE_LOUDNESS``
   （约 −16 LUFS，短视频常见的响度；固定增益不会像动态规整那样在开头冲高），
   再叠上压到 ``ambient`` 的片段环境音，限幅到 −1.5 dB 以内。
4. 字幕：每句按 ``start``–``end`` 显示，画成透明 PNG 再叠加（不依赖 libass）。
   字号是画面宽度的 6%（和 ``ecom_ref_make.render_caption`` 一致），带描边；
   一行最多 14 个字，长句折成两行居中，两行还放不下才分页、按字数分时间；
   渲染出来比画面宽就缩字号，不会出画。``captions=None`` 就是不要字幕。
5. 顶部标题条（可选，桌拍带货用）：``title`` 最多两行，第一行白字、第二行黄字，
   带描边，从头到尾压在画面顶部（``TITLE_TOP``），不压到中下部的手和商品。

合成是一次 ffmpeg 调用（之前量响度的那一遍只解码配音），同一进程里同时只跑
一个（内存紧，见设计 2.7）。
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont

from .config import Settings
from .ecom_ref_make import caption_font
from .ecom_video_provider import EcomVideoError

logger = logging.getLogger(__name__)

MAX_STRETCH = 1.06  # 片段不够长时最多放慢这么多
STRETCH_SLACK = 0.04  # 放慢时多留的一点，免得最后差一帧
SHORT_BY = 0.02  # 片段富余不到这么多就算「不够长」
CAPTION_LIMIT = 14  # 字幕一行最多几个字（6% 字号时约占画面宽度的 84%）
CAPTION_LINES = 2  # 一页最多几行
CAPTION_SIZE = 0.06  # 字号 = 画面宽度的 6%，和 ecom_ref_make.render_caption 一致
CAPTION_MAX_WIDTH = 0.92  # 字幕图最宽占画面宽度的多少，再宽就缩字号
CAPTION_CENTER = 0.80  # 字幕块的中心在画面高度的哪里（画面主体多在中部，不压住）
CAPTION_FLOOR = 0.90  # 字幕块的下沿最低到画面高度的哪里
# 画面下部有不能压住的东西（稳定性口播：商品摆在主播面前的桌上）时，字幕挪到它
# 上方：下沿最低到这里（12-06 总控定约 68%），并且离它在画面里的上沿至少留这么多。
# 按裁切推近以后的画面算（``Clip.clear_from``、``caption_bottom``）
CAPTION_CLEAR_BOTTOM = 0.68
CAPTION_CLEAR_GAP = 0.04
# 片头静止的判定。拿预览站 4 条真实成片的 16 个 Muse 片段量过（修复轮，
# ~/work/ecomvideo/fix-run/freeze-measure.json）：真实片段有编码噪点，
# -60dB 只有 1 个片段量得到片头静止；-50dB 有 5 个（0.21–0.5 秒），同时
# 镜头中段被判成静止的只有 1 处 0.25 秒；-45dB 片头多量到 2 个，但中段正常的
# 慢动作有 9 处被判成静止，分不开了。所以取 -50dB。
FREEZE_NOISE = "-50dB"
FREEZE_MIN = 0.2  # 静止不到这么久不算
HEAD_AT = 0.15  # 静止从这个时间点之前开始才算片头静止（真实片段常先动两三帧）
HEAD_JOIN = 0.1  # 片头静止中间隔着一两帧噪点时，接着算同一段
VOICE_LOUDNESS = -16.0  # 配音规整到的响度（LUFS），短视频平台常见水平
VOICE_PEAK = -1.5  # 成片峰值上限（dB）
VOICE_GAIN_RANGE = (-20.0, 25.0)  # 规整响度时最多减、加多少 dB
# 不配音的片子只留片段自带的环境声：规整到这个响度（比配音低 10 LU，听得见但不抢）
AMBIENT_LOUDNESS = -26.0
# 最多减、加多少 dB。片段自带的声音很小：12-03 穿搭上身半身裙 4 段是 -48～-53 LUFS
# （混成立体声后约 -45），峰值 -25～-35 dBFS。原来最多只加 6 dB，成片只有 -43 LUFS；
# 要加到 20 dB 左右才到目标，所以上限放到 24 dB，响的那头由下面的峰值把关
AMBIENT_GAIN_RANGE = (-30.0, 24.0)
# 往上加时，峰值最多超出成片峰值上限（VOICE_PEAK）这么多 dB，超出的部分交给限幅器
# （偶尔一声磕碰）；再多就少加一点，不让限幅器长时间压着、听起来发闷或破
AMBIENT_PEAK_ROOM = 3.0
# 顶部标题条：第一行字号是画面宽度的 8%、第二行 6.5%，块的上沿在画面高度的 7%
TITLE_SIZES = (0.08, 0.065)
TITLE_COLORS = ((255, 255, 255, 255), (255, 225, 0, 255))
TITLE_TOP = 0.07
FPS = 30
_ONE_AT_A_TIME = threading.Lock()
# 合成那条 ffmpeg 的线程数。不限的话它按机器的核数开：预览站容器看得到 8 个核，
# 一条 30 秒的片子开 250 多个线程、常驻内存 585MB（12-03 稳定性验收量的），
# 加上接口进程自己的 700 多 MB 就顶到容器 1.5G 的上限。容器只给 1.5 个核，
# 多开线程也不会更快；限成 2 个以后同一条命令是 300MB 左右，画面和时长不变。
FFMPEG_THREADS = 2


@dataclass(frozen=True)
class Clip:
    file: Path
    need: float  # 这一镜要播多久
    # 一镜切成几个画面（桌拍 / 口播的稳定性 full：特写从同一镜裁切推近）：
    # ((从这一镜第几秒起, 放大倍数, 中心 x, 中心 y), ...)，中心按画面比例（0–1）；
    # 第一个切点之前是原画面。空 = 整镜一个画面（和原来一样）
    cuts: tuple[tuple[float, float, float, float], ...] = ()
    # 原画面里从这个高度（比例，0–1）往下有字幕不能压住的东西（口播桌上的商品）；
    # 这一镜的字幕挪到它上方。None = 字幕照常
    clear_from: float | None = None


@dataclass(frozen=True)
class Composed:
    file: Path
    seconds: float
    clips: list[dict]  # 每镜 {used, trim_head, stretch}


def compose_talk(
    settings: Settings,
    *,
    clips: list[Clip],
    voice: list[tuple[Path, float]],
    captions: list[tuple[float, float, str]] | None,
    size: tuple[int, int],
    target: Path,
    ambient: float = 0.10,
    trim_static_head: float = 0.5,
    ambient_only: bool = False,
    title: list[str] | None = None,
) -> Composed:
    """Cut the clips to the voice-over and lay voice and captions over them.

    ``title``: up to two rows shown at the top for the whole film (桌拍带货的
    标题条); None or empty = no title bar.

    ``ambient_only``: a film without a voice-over (不加配音). The clips' own
    sound is the only track, so instead of the fixed ``ambient`` share it is
    measured once and brought to ``AMBIENT_LOUDNESS``.

    ``voice`` = ``(file, start)`` per line; ``captions`` = ``(start, end,
    text)`` per line, or None for no captions; times are seconds on the film's
    timeline. The film is as long as the clips' ``need`` added up.

    Per clip the result says: ``used`` (seconds taken from the source),
    ``trim_head`` (seconds of frozen picture cut off its start) and
    ``stretch`` (1.0, or up to 1.06 when it was slowed down). A clip is never
    padded with a held frame.
    """
    if not clips:
        raise EcomVideoError("ECOM_VIDEO_NO_CLIPS", "还没有生成好的镜头。")
    work = target.parent / f"talk-compose-{uuid4().hex[:8]}"
    partial = target.with_name(f"{target.stem}.part{target.suffix}")
    with _ONE_AT_A_TIME:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            plans = [
                _plan(settings, index, clip, trim_static_head)
                for index, clip in enumerate(clips)
            ]
            total = sum(clip.need for clip in clips)
            pages: list[tuple[float, float, Path, int, int, float | None]] = []
            if captions:
                work.mkdir(exist_ok=True)
                timeline = _caption_timeline(captions, total)
                for number, (start, end, text) in enumerate(timeline):
                    image = work / f"cap-{number:03d}.png"
                    width, height = render_caption(text.split("\n"), size[0], image)
                    bottom = page_bottom(clips, start, end)
                    pages.append((start, end, image, width, height, bottom))
            banner: tuple[Path, int, int] | None = None
            rows = [row.strip() for row in title or [] if row.strip()][:2]
            if rows:
                work.mkdir(exist_ok=True)
                image = work / "title.png"
                width, height = render_title(rows, size[0], image)
                banner = (image, width, height)
            gain = voice_gain(settings, voice, total)
            if ambient_only:
                ambient = ambient_share(settings, clips, plans)
            args = _args(
                settings,
                clips,
                plans,
                voice,
                pages,
                size,
                total,
                ambient,
                partial,
                gain=gain,
                banner=banner,
            )
            _run(args, 1200, "compose")
            if not partial.is_file():
                raise EcomVideoError(
                    "ECOM_VIDEO_COMPOSE_FAILED", "成片合成失败，请重试。"
                )
            seconds = _inspect(settings, partial, freezes=False)["seconds"]
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
            shutil.rmtree(work, ignore_errors=True)
    return Composed(
        file=target,
        seconds=round(seconds, 2),
        clips=[
            {
                "used": round(plan["used"], 3),
                "trim_head": round(plan["trim_head"], 3),
                "stretch": round(plan["stretch"], 4),
                **({"cuts": [list(cut) for cut in clip.cuts]} if clip.cuts else {}),
            }
            for plan, clip in zip(plans, clips, strict=True)
        ],
    )


# ------------------------------------------------------------------ 每镜怎么裁


def _plan(
    settings: Settings, index: int, clip: Clip, trim_static_head: float
) -> dict[str, Any]:
    """How one clip is cut: where it starts, how much is used, how much slowed."""
    if clip.need <= 0:
        raise ValueError("a clip needs a positive play time")
    info = _inspect(settings, clip.file, freezes=trim_static_head > 0)
    have = info["seconds"]
    spare = have - clip.need
    stretch, trim_head = 1.0, 0.0
    if spare < SHORT_BY:
        # 不用最后一帧补时长：整体放慢一点点，再短就是镜头秒数定错了
        stretch = (clip.need + STRETCH_SLACK) / have if have > 0 else 99.0
        if stretch > MAX_STRETCH:
            raise EcomVideoError(
                "ECOM_TALK_CLIP_SHORT",
                f"第 {index + 1} 个镜头只有 {have:.1f} 秒，配音要 {clip.need:.1f} 秒，"
                "差得太多，请重新生成这个镜头。",
            )
        stretch = max(1.0, stretch)
    elif trim_static_head > 0:
        trim_head = max(0.0, min(info["head_static"], spare, trim_static_head))
    return {
        "used": clip.need / stretch,
        "trim_head": trim_head,
        "stretch": stretch,
        "has_audio": info["has_audio"],
        "have": have,
    }


_TIME = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")
_DURATION = re.compile(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)")
_FREEZE_START = re.compile(r"freeze_start: (-?\d+(?:\.\d+)?)")
_FREEZE_END = re.compile(r"freeze_end: (-?\d+(?:\.\d+)?)")


def _clock(parts: tuple[str, str, str]) -> float:
    return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])


def freezes(settings: Settings, video: Path) -> list[tuple[float, float | None]]:
    """Frozen stretches of the picture as ``(start, end)``; end None = to the end."""
    return list(_inspect(settings, video, freezes=True)["freezes"])


def _inspect(settings: Settings, video: Path, *, freezes: bool) -> dict[str, Any]:
    """Picture length, whether there is sound and frozen stretches, in one pass.

    The picture is decoded once: the length in the container header may be the
    sound track's, and the cut must follow the picture. Only ffmpeg is needed
    (ffprobe is not installed everywhere).
    """
    args = [settings.video_editing_ffmpeg, "-hide_banner", "-nostdin", "-i", str(video)]
    args += ["-map", "0:v:0"]
    if freezes:
        args += ["-vf", f"freezedetect=n={FREEZE_NOISE}:d={FREEZE_MIN}"]
    args += ["-an", "-f", "null", "-"]
    text = _run(args, 300, "inspect").stderr
    times = _TIME.findall(text)
    header = _DURATION.search(text)
    seconds = _clock(times[-1]) if times else 0.0
    if seconds <= 0 and header:
        seconds = _clock((header.group(1), header.group(2), header.group(3)))
    if seconds <= 0:
        raise EcomVideoError(
            "ECOM_VIDEO_COMPOSE_FAILED", "有一个镜头的视频读不出来，请重新生成它。"
        )
    starts = [float(value) for value in _FREEZE_START.findall(text)]
    ends = [float(value) for value in _FREEZE_END.findall(text)]
    found = [
        (start, ends[index] if index < len(ends) else None)
        for index, start in enumerate(starts)
    ]
    return {
        "seconds": seconds,
        "has_audio": bool(re.search(r"Stream #\S+.*Audio:", text)),
        "freezes": found,
        "head_static": head_static(found, seconds),
    }


def head_static(found: list[tuple[float, float | None]], seconds: float) -> float:
    """Where the frozen picture at the very start ends; 0.0 when it starts moving.

    Stretches separated by a frame or two of noise count as one.
    """
    if not found or found[0][0] > HEAD_AT:
        return 0.0
    reach = 0.0
    for index, (start, end) in enumerate(found):
        if index and start - reach > HEAD_JOIN:
            break
        if end is None:
            return seconds
        reach = end
    return reach


def _run(args: list[str], timeout: int, what: str) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        logger.exception("talk %s could not run ffmpeg", what)
        raise EcomVideoError(
            "ECOM_VIDEO_COMPOSE_FAILED", "成片合成失败，请重试。"
        ) from None
    if result.returncode != 0:
        logger.error("talk %s: %s", what, result.stderr[-1500:])
        raise EcomVideoError("ECOM_VIDEO_COMPOSE_FAILED", "成片合成失败，请重试。")
    return result


# ------------------------------------------------------------------ 字幕


_BREAK = re.compile(r"[，,。！？!?；;、：:\s]+")
_WORD = re.compile(r"[A-Za-z0-9.+\-]")
_AFTER = "的了呢吧啊嘛"  # 折行优先落在这些字后面，少把词拆开


def _halves(text: str, parts: int) -> list[str]:
    """Cut ``text`` into ``parts`` nearly equal pieces, not inside a Latin word."""
    pieces: list[str] = []
    rest = text
    for left in range(parts, 1, -1):
        middle = round(len(rest) / left)
        best = middle
        for shift in (0, -1, 1, -2, 2):
            at = middle + shift
            if not 0 < at < len(rest):
                continue
            if _WORD.match(rest[at - 1]) and _WORD.match(rest[at]):
                continue
            if rest[at - 1] in _AFTER or shift == 0:
                best = at
                if rest[at - 1] in _AFTER:
                    break
        else:
            while (
                0 < best < len(rest)
                and _WORD.match(rest[best - 1])
                and _WORD.match(rest[best])
            ):
                best += 1
        pieces.append(rest[:best])
        rest = rest[best:]
    pieces.append(rest)
    return [piece for piece in pieces if piece]


def caption_lines(text: str, limit: int = CAPTION_LIMIT) -> list[str]:
    """One spoken line → on-screen rows of at most ``limit`` characters.

    Punctuation is dropped (a space is left inside a row). Up to two rows are
    balanced: the break goes to the punctuation nearest the middle, otherwise
    to the middle of the text.
    """
    clauses = [clause for clause in _BREAK.split(text.strip()) if clause]
    if not clauses:
        return []
    joined = " ".join(clauses)
    if len(joined) <= limit:
        return [joined]
    best: tuple[int, list[str]] | None = None
    for cut in range(1, len(clauses)):
        first, second = " ".join(clauses[:cut]), " ".join(clauses[cut:])
        if len(first) <= limit and len(second) <= limit:
            gap = abs(len(first) - len(second))
            if best is None or gap < best[0]:
                best = (gap, [first, second])
    if best is not None:
        return best[1]
    if len(joined) <= limit * 2:
        halves = [half.strip() for half in _halves(joined, 2)]
        if len(halves) == 2 and all(0 < len(half) <= limit for half in halves):
            return halves
    rows: list[str] = []
    for clause in clauses:
        for piece in _halves(clause, -(-len(clause) // limit)):
            if rows and piece == clause and len(rows[-1]) + 1 + len(piece) <= limit:
                rows[-1] += " " + piece
            else:
                rows.append(piece)
    return rows


def _caption_timeline(
    captions: list[tuple[float, float, str]], total: float
) -> list[tuple[float, float, str]]:
    """``(start, end, line)`` → ``(start, end, page)``; a page is 1–2 rows.

    Rows of a page are joined with a newline. A line that needs more than two
    rows is paged, and the pages share its time by their length.
    """
    timeline: list[tuple[float, float, str]] = []
    for start, end, line in captions:
        start, end = max(0.0, start), min(end, total)
        rows = caption_lines(line)
        if not rows or end - start < 0.05:
            continue
        pages = [
            rows[at : at + CAPTION_LINES] for at in range(0, len(rows), CAPTION_LINES)
        ]
        chars = sum(len(row) for row in rows)
        cursor = start
        for page in pages:
            share = (end - start) * sum(len(row) for row in page) / chars
            timeline.append(
                (round(cursor, 3), round(cursor + share, 3), "\n".join(page))
            )
            cursor += share
    return timeline


def render_caption(rows: list[str], width: int, target: Path) -> tuple[int, int]:
    """One caption page (1–2 centred rows) as a transparent PNG; returns its size.

    Same look as ``ecom_ref_make.render_caption``: white, dark outline, 6% of the
    picture's width. Shrinks the type when the page would not fit the picture.
    """
    font_path = caption_font()
    text = "\n".join(rows)
    size = max(24, round(width * CAPTION_SIZE))
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    while True:
        font = (
            ImageFont.truetype(font_path, size)
            if font_path
            else ImageFont.load_default(size=size)
        )
        stroke = max(2, size // 9)
        spacing = round(size * 0.28)
        left, top, right, bottom = (
            int(value)
            for value in probe.multiline_textbbox(
                (0, 0),
                text,
                font=font,
                stroke_width=stroke,
                spacing=spacing,
                align="center",
            )
        )
        w, h = right - left + 8, bottom - top + 8
        if w <= width * CAPTION_MAX_WIDTH or size <= 16:
            break
        size = max(16, int(size * 0.92))
    image = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(image).multiline_text(
        (4 - left, 4 - top),
        text,
        font=font,
        fill=(255, 255, 255, 255),
        stroke_width=stroke,
        stroke_fill=(20, 20, 20, 230),
        spacing=spacing,
        align="center",
    )
    image.save(target, "PNG")
    return w, h


def render_title(rows: list[str], width: int, target: Path) -> tuple[int, int]:
    """The title bar (1–2 centred rows: white, then yellow) as a transparent PNG.

    Same outline as the captions; each row shrinks until it fits the picture.
    """
    font_path = caption_font()
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    drawn: list[tuple[str, Any, int, tuple[int, int, int, int]]] = []
    for number, row in enumerate(rows[:2]):
        size = max(20, round(width * TITLE_SIZES[min(number, 1)]))
        while True:
            font = (
                ImageFont.truetype(font_path, size)
                if font_path
                else ImageFont.load_default(size=size)
            )
            stroke = max(2, size // 9)
            left, top, right, bottom = (
                int(value)
                for value in probe.textbbox((0, 0), row, font=font, stroke_width=stroke)
            )
            if right - left + 8 <= width * CAPTION_MAX_WIDTH or size <= 16:
                break
            size = max(16, int(size * 0.92))
        drawn.append((row, font, stroke, (left, top, right, bottom)))
    gap = round(width * 0.012)
    w = max(box[2] - box[0] for _row, _font, _stroke, box in drawn) + 8
    h = sum(box[3] - box[1] + 8 for _row, _font, _stroke, box in drawn)
    h += gap * (len(drawn) - 1)
    image = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    y = 0
    for number, (row, font, stroke, box) in enumerate(drawn):
        row_w = box[2] - box[0] + 8
        draw.text(
            ((w - row_w) // 2 + 4 - box[0], y + 4 - box[1]),
            row,
            font=font,
            fill=TITLE_COLORS[min(number, 1)],
            stroke_width=stroke,
            stroke_fill=(20, 20, 20, 230),
        )
        y += box[3] - box[1] + 8 + gap
    image.save(target, "PNG")
    return w, h


# ------------------------------------------------------------------ ffmpeg 参数

_AUDIO = "aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo"


_LOUDNESS = re.compile(r"I:\s+(-?\d+(?:\.\d+)?) LUFS")
_TRUE_PEAK = re.compile(r"True peak:\s+Peak:\s+(-?\d+(?:\.\d+)?|-inf) dBFS")


def voice_gain(
    settings: Settings, voice: list[tuple[Path, float]], total: float
) -> float:
    """How many dB the whole voice-over is turned up (or down) to ``VOICE_LOUDNESS``.

    One audio-only pass measures the integrated loudness of the lines laid on
    the timeline. 0.0 when there is nothing to measure (no voice, silence, the
    mock's silent files) or the measurement fails: the film is still made.
    """
    spoken = [(file, start) for file, start in voice if start < total]
    if not spoken:
        return 0.0
    args = [settings.video_editing_ffmpeg, "-hide_banner", "-nostdin"]
    filters: list[str] = []
    for number, (file, start) in enumerate(spoken):
        args += ["-i", str(file)]
        delay = max(0, round(start * 1000))
        filters.append(f"[{number}:a]{_AUDIO},adelay={delay}:all=1[s{number}]")
    filters.append(
        "".join(f"[s{n}]" for n in range(len(spoken)))
        + f"amix=inputs={len(spoken)}:normalize=0:duration=longest,ebur128[out]"
    )
    args += ["-filter_complex", ";".join(filters), "-map", "[out]", "-f", "null", "-"]
    try:
        found = _LOUDNESS.findall(_run(args, 300, "loudness").stderr)
    except EcomVideoError:
        return 0.0
    if not found or float(found[-1]) < -60:
        return 0.0
    low, high = VOICE_GAIN_RANGE
    return round(min(high, max(low, VOICE_LOUDNESS - float(found[-1]))), 2)


def _clip_audio(index: int, clip: Clip, plan: dict[str, Any]) -> str:
    """One clip's own sound, cut the same way as its picture (``[a{index}]``)."""
    head, used, stretch = plan["trim_head"], plan["used"], plan["stretch"]
    need = clip.need
    if not plan["has_audio"]:
        return (
            f"anullsrc=r=44100:cl=stereo,atrim=duration={need:.3f},"
            f"aformat=sample_fmts=fltp[a{index}]"
        )
    tempo = f"atempo={1 / stretch:.5f}," if stretch > 1 else ""
    return (
        f"[{index}:a]atrim=start={head:.3f}:duration={used:.3f},"
        f"asetpts=PTS-STARTPTS,{tempo}{_AUDIO},"
        f"apad=whole_dur={need:.3f},atrim=duration={need:.3f}[a{index}]"
    )


def ambient_share(
    settings: Settings, clips: list[Clip], plans: list[dict[str, Any]]
) -> float:
    """The volume factor that brings the clips' own sound to ``AMBIENT_LOUDNESS``.

    One audio-only pass over the clips as they will be cut. 1.0 when there is
    nothing to measure (no sound, silence) or the measurement fails.
    """
    args = [settings.video_editing_ffmpeg, "-hide_banner", "-nostdin"]
    for clip in clips:
        args += ["-i", str(clip.file)]
    filters = [
        _clip_audio(index, clip, plan)
        for index, (clip, plan) in enumerate(zip(clips, plans, strict=True))
    ]
    filters.append(
        "".join(f"[a{i}]" for i in range(len(clips)))
        + f"concat=n={len(clips)}:v=0:a=1,ebur128=peak=true[out]"
    )
    args += ["-filter_complex", ";".join(filters), "-map", "[out]", "-f", "null", "-"]
    try:
        stderr = _run(args, 300, "loudness").stderr
    except EcomVideoError:
        return 1.0
    found = _LOUDNESS.findall(stderr)
    if not found or float(found[-1]) < -60:
        return 1.0
    peaks = [float(value) for value in _TRUE_PEAK.findall(stderr) if value != "-inf"]
    gain = ambient_gain(float(found[-1]), peaks[-1] if peaks else None)
    return round(10 ** (gain / 20), 4)


def ambient_gain(integrated: float, peak: float | None) -> float:
    """dB to add to the clips' own sound (integrated LUFS, true peak dBFS).

    Toward ``AMBIENT_LOUDNESS`` within ``AMBIENT_GAIN_RANGE``; when turning
    up, no more than leaves the peak ``AMBIENT_PEAK_ROOM`` dB over the film's
    ceiling (the limiter takes that much off a rare knock, not more).
    """
    low, high = AMBIENT_GAIN_RANGE
    gain = min(high, max(low, AMBIENT_LOUDNESS - integrated))
    if peak is not None and gain > 0:
        gain = max(0.0, min(gain, VOICE_PEAK + AMBIENT_PEAK_ROOM - peak))
    return round(gain, 2)


# 裁切放大的上限（12-05 用户定）：1.5 倍时小字明显变软，1.35 倍在手机上看不出糊
ZOOM_MAX = 1.35


def cut_spans(
    cuts: tuple[tuple[float, float, float, float], ...], need: float
) -> list[tuple[float, float, float, float, float]]:
    """切点 → 每段画面 (开始, 结束, 放大倍数, 中心 x, 中心 y)。第一个切点之前是原画面；
    切点按时间排好，不在 (0, need) 里的丢掉（0 可以：从头就放大）；放大最多
    ``ZOOM_MAX`` 倍。"""
    points = sorted(
        (max(0.0, at), min(ZOOM_MAX, max(1.0, zoom)), cx, cy)
        for at, zoom, cx, cy in cuts
        if at < need
    )
    spans: list[tuple[float, float, float, float, float]] = []
    edge, zoom, cx, cy = 0.0, 1.0, 0.5, 0.5
    for at, next_zoom, next_cx, next_cy in points:
        if at > edge:
            spans.append((edge, at, zoom, cx, cy))
        edge, zoom, cx, cy = at, next_zoom, next_cx, next_cy
    spans.append((edge, need, zoom, cx, cy))
    return spans


def _even(value: float) -> int:
    return max(2, int(value) // 2 * 2)


def cut_filters(index: int, clip: Clip, width: int, height: int) -> list[str]:
    """``[r{index}]`` 按 ``clip.cuts`` 切成几段、各自裁切放大回整幅，
    再接成 ``[v{index}]``。
    放大 = 从中心附近裁出 1/倍数 大小的一块（不出画面边界）再缩放回原尺寸。"""
    spans = cut_spans(clip.cuts, clip.need)
    filters = [
        f"[r{index}]split={len(spans)}"
        + "".join(f"[r{index}s{k}]" for k in range(len(spans)))
    ]
    for k, (start, end, zoom, cx, cy) in enumerate(spans):
        chain = (
            f"[r{index}s{k}]trim=start={start:.3f}:end={end:.3f},setpts=PTS-STARTPTS"
        )
        if zoom > 1.0:
            w, h = _even(width / zoom), _even(height / zoom)
            x = min(max(0, round(cx * width - w / 2)), width - w)
            y = min(max(0, round(cy * height - h / 2)), height - h)
            chain += f",crop={w}:{h}:{x}:{y},scale={width}:{height},setsar=1"
        filters.append(f"{chain}[r{index}c{k}]")
    filters.append(
        "".join(f"[r{index}c{k}]" for k in range(len(spans)))
        + f"concat=n={len(spans)}:v=1:a=0[v{index}]"
    )
    return filters


def crop_top(zoom: float, cy: float) -> float:
    """裁切推近时裁切框上沿在原画面的高度（比例），算法同 ``cut_filters``。"""
    if zoom <= 1.0:
        return 0.0
    return min(max(0.0, cy - 0.5 / zoom), 1.0 - 1.0 / zoom)


def caption_bottom(clips: list[Clip], at: float) -> float | None:
    """成片第 ``at`` 秒的字幕下沿最低到画面高度的哪里；None = 照默认位置。

    这一镜有 ``clear_from`` 时：按此刻的裁切（放大倍数、中心）算出那条线在画面里
    的高度，字幕下沿在它上方 ``CAPTION_CLEAR_GAP``，最低 ``CAPTION_CLEAR_BOTTOM``。
    """
    start = 0.0
    for number, clip in enumerate(clips):
        if at < start + clip.need or number == len(clips) - 1:
            if clip.clear_from is None:
                return None
            zoom, cy = 1.0, 0.5
            for begin, end, span_zoom, _cx, span_cy in cut_spans(clip.cuts, clip.need):
                if begin <= at - start < end:
                    zoom, cy = span_zoom, span_cy
                    break
            line = (clip.clear_from - crop_top(zoom, cy)) * zoom
            return min(CAPTION_CLEAR_BOTTOM, line - CAPTION_CLEAR_GAP)
        start += clip.need
    return None


def page_bottom(clips: list[Clip], start: float, end: float) -> float | None:
    """一页字幕的下沿限制：开头和结尾两个时刻里更靠上的那个（跨镜、跨裁切都不压）。"""
    found = [
        bottom
        for bottom in (
            caption_bottom(clips, start),
            caption_bottom(clips, max(start, end - 0.01)),
        )
        if bottom is not None
    ]
    return min(found) if found else None


def caption_y(height: int, caption_height: int, bottom: float | None) -> int:
    """字幕图上沿的 y：没有限制照 ``caption_top``；有限制就让下沿落在 ``bottom``。"""
    if bottom is None:
        return caption_top(height, caption_height)
    return max(0, round(height * bottom) - caption_height)


def caption_top(height: int, caption_height: int) -> int:
    """Top edge of a caption page: centred at 80% of the height, never too low."""
    top = round(height * CAPTION_CENTER - caption_height / 2)
    return max(0, min(top, round(height * CAPTION_FLOOR) - caption_height))


def _args(
    settings: Settings,
    clips: list[Clip],
    plans: list[dict[str, Any]],
    voice: list[tuple[Path, float]],
    pages: list[tuple[float, float, Path, int, int, float | None]],
    size: tuple[int, int],
    total: float,
    ambient: float,
    target: Path,
    *,
    gain: float = 0.0,
    banner: tuple[Path, int, int] | None = None,
) -> list[str]:
    width, height = size
    threads = str(FFMPEG_THREADS)
    args = [
        settings.video_editing_ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-filter_complex_threads",
        threads,
    ]
    filters: list[str] = []
    for index, (clip, plan) in enumerate(zip(clips, plans, strict=True)):
        args += ["-threads", threads, "-i", str(clip.file)]
        head, used, stretch = plan["trim_head"], plan["used"], plan["stretch"]
        need = clip.need
        slow = f"(PTS-STARTPTS)*{stretch:.5f}" if stretch > 1 else "PTS-STARTPTS"
        label = f"r{index}" if clip.cuts else f"v{index}"
        filters.append(
            f"[{index}:v]trim=start={head:.3f}:duration={used:.3f},setpts={slow},"
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,fps={FPS},format=yuv420p,"
            f"trim=duration={need:.3f},setpts=PTS-STARTPTS[{label}]"
        )
        if clip.cuts:
            filters += cut_filters(index, clip, width, height)
        filters.append(_clip_audio(index, clip, plan))
    count = len(clips)
    filters.append(
        "".join(f"[v{i}][a{i}]" for i in range(count))
        + f"concat=n={count}:v=1:a=1[base][amb]"
    )
    # 混音：配音每句按起始时间叠好、整体规整响度，再叠上压低的环境音，限幅
    filters.append(f"[amb]volume={max(0.0, ambient):.3f}[bg]")
    spoken = [(file, start) for file, start in voice if start < total]
    for number, (file, start) in enumerate(spoken):
        args += ["-threads", threads, "-i", str(file)]
        delay = max(0, round(start * 1000))
        filters.append(f"[{count + number}:a]{_AUDIO},adelay={delay}:all=1[s{number}]")
    # 限幅留一点余量：AAC 编码后的峰值会比限幅值略高
    ceiling = 10 ** ((VOICE_PEAK - 0.5) / 20)
    limit = f"alimiter=limit={ceiling:.3f}:level=disabled"
    if spoken:
        said = "".join(f"[s{n}]" for n in range(len(spoken)))
        filters.append(
            f"{said}amix=inputs={len(spoken)}:normalize=0:duration=longest,"
            f"volume={gain:.2f}dB[said]"
        )
        filters.append(
            f"[bg][said]amix=inputs=2:normalize=0:duration=first,{limit}[mix]"
        )
    else:
        filters.append(f"[bg]{limit}[mix]")
    last = "base"
    first_page = count + len(spoken)
    for number, (start, end, image, w, h, bottom) in enumerate(pages):
        args += ["-threads", threads, "-i", str(image)]
        x = f"({width}-{w})/2"
        y = str(caption_y(height, h, bottom))
        filters.append(
            f"[{last}][{first_page + number}:v]overlay={x}:{y}:"
            f"enable='between(t,{start:.3f},{end:.3f})'[c{number}]"
        )
        last = f"c{number}"
    if banner is not None:
        image, w, _h = banner
        args += ["-threads", threads, "-i", str(image)]
        filters.append(
            f"[{last}][{first_page + len(pages)}:v]overlay=({width}-{w})/2:"
            f"{round(height * TITLE_TOP)}[title]"
        )
        last = "title"
    return [
        *args,
        "-filter_complex",
        ";".join(filters),
        "-map",
        f"[{last}]",
        "-map",
        "[mix]",
        "-t",
        f"{total:.3f}",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-threads",
        threads,
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        str(target),
    ]
