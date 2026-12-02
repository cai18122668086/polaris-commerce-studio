"""手持讲解的合成：按配音裁镜头、裁片头静止、混音、字幕（第一期，E1-B）。

``compose_talk`` 是 E1 和 E3 之间的合同函数（《第一期技术设计》5.3），签名不改。
照小样 ``pilot.py step_compose`` 第二轮的做法，四件事：

1. 每镜裁到配音需要的长度，**只裁不补**。片段略短于配音时整体放慢，上限 6%；
   再短抛 ``EcomVideoError("ECOM_TALK_CLIP_SHORT", …)``。
2. 裁掉片头静止：裁掉的长度 = min(检测到的静止时长, 片段比配音多出的部分,
   ``trim_static_head``)。片段没有富余就不裁。
3. 混音：片段自带的环境音压到 ``ambient``，配音每句按起始时间叠上去，加限幅。
4. 字幕：每句按 ``start``–``end`` 显示，画成透明 PNG 再叠加（不依赖 libass）；
   超过 14 个字的句子分页、按字数分时间。``captions=None`` 就是不要字幕。

整个合成是一次 ffmpeg 调用，同一进程里同时只跑一个（内存紧，见设计 2.7）。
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

from .config import Settings
from .ecom_ref_make import caption_pages, render_caption
from .ecom_video_provider import EcomVideoError

logger = logging.getLogger(__name__)

MAX_STRETCH = 1.06  # 片段不够长时最多放慢这么多
STRETCH_SLACK = 0.04  # 放慢时多留的一点，免得最后差一帧
SHORT_BY = 0.02  # 片段富余不到这么多就算「不够长」
CAPTION_LIMIT = 14  # 一页字幕最多几个字
FREEZE_NOISE = "-60dB"
FREEZE_MIN = 0.2  # 静止不到这么久不算
HEAD_AT = 0.05  # 静止从这个时间点之前开始才算片头静止
FPS = 30
_ONE_AT_A_TIME = threading.Lock()


@dataclass(frozen=True)
class Clip:
    file: Path
    need: float  # 这一镜要播多久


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
) -> Composed:
    """Cut the clips to the voice-over and lay voice and captions over them.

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
            pages: list[tuple[float, float, Path, int, int]] = []
            if captions:
                work.mkdir(exist_ok=True)
                timeline = _caption_timeline(captions, total)
                for number, (start, end, text) in enumerate(timeline):
                    image = work / f"cap-{number:03d}.png"
                    width, height = render_caption(text, size[0], image)
                    pages.append((start, end, image, width, height))
            args = _args(
                settings, clips, plans, voice, pages, size, total, ambient, partial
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
            }
            for plan in plans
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
    head = 0.0
    if found and found[0][0] <= HEAD_AT:
        end = found[0][1]
        head = seconds if end is None else end
    return {
        "seconds": seconds,
        "has_audio": bool(re.search(r"Stream #\S+.*Audio:", text)),
        "freezes": found,
        "head_static": head,
    }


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


def _caption_timeline(
    captions: list[tuple[float, float, str]], total: float
) -> list[tuple[float, float, str]]:
    """``(start, end, line)`` → ``(start, end, page)``: long lines are paged."""
    timeline: list[tuple[float, float, str]] = []
    for start, end, line in captions:
        text = line.strip()
        start, end = max(0.0, start), min(end, total)
        if not text or end - start < 0.05:
            continue
        pages = caption_pages(text, CAPTION_LIMIT) if len(text) > CAPTION_LIMIT else []
        pages = pages or [text]
        chars = sum(len(page) for page in pages)
        cursor = start
        for page in pages:
            share = (end - start) * len(page) / chars
            timeline.append((round(cursor, 3), round(cursor + share, 3), page))
            cursor += share
    return timeline


# ------------------------------------------------------------------ ffmpeg 参数

_AUDIO = "aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo"


def _args(
    settings: Settings,
    clips: list[Clip],
    plans: list[dict[str, Any]],
    voice: list[tuple[Path, float]],
    pages: list[tuple[float, float, Path, int, int]],
    size: tuple[int, int],
    total: float,
    ambient: float,
    target: Path,
) -> list[str]:
    width, height = size
    args = [settings.video_editing_ffmpeg, "-hide_banner", "-nostdin", "-y"]
    filters: list[str] = []
    for index, (clip, plan) in enumerate(zip(clips, plans, strict=True)):
        args += ["-i", str(clip.file)]
        head, used, stretch = plan["trim_head"], plan["used"], plan["stretch"]
        need = clip.need
        slow = f"(PTS-STARTPTS)*{stretch:.5f}" if stretch > 1 else "PTS-STARTPTS"
        filters.append(
            f"[{index}:v]trim=start={head:.3f}:duration={used:.3f},setpts={slow},"
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,fps={FPS},format=yuv420p,"
            f"trim=duration={need:.3f},setpts=PTS-STARTPTS[v{index}]"
        )
        if plan["has_audio"]:
            tempo = f"atempo={1 / stretch:.5f}," if stretch > 1 else ""
            filters.append(
                f"[{index}:a]atrim=start={head:.3f}:duration={used:.3f},"
                f"asetpts=PTS-STARTPTS,{tempo}{_AUDIO},"
                f"apad=whole_dur={need:.3f},atrim=duration={need:.3f}[a{index}]"
            )
        else:
            filters.append(
                f"anullsrc=r=44100:cl=stereo,atrim=duration={need:.3f},"
                f"aformat=sample_fmts=fltp[a{index}]"
            )
    count = len(clips)
    filters.append(
        "".join(f"[v{i}][a{i}]" for i in range(count))
        + f"concat=n={count}:v=1:a=1[base][amb]"
    )
    # 混音：环境音压低，配音每句按起始时间叠上去，限幅
    filters.append(f"[amb]volume={max(0.0, ambient):.3f}[bg]")
    spoken = [(file, start) for file, start in voice if start < total]
    for number, (file, start) in enumerate(spoken):
        args += ["-i", str(file)]
        delay = max(0, round(start * 1000))
        filters.append(f"[{count + number}:a]{_AUDIO},adelay={delay}:all=1[s{number}]")
    if spoken:
        filters.append(
            "[bg]"
            + "".join(f"[s{n}]" for n in range(len(spoken)))
            + f"amix=inputs={len(spoken) + 1}:normalize=0:duration=first,"
            "alimiter=limit=0.95[mix]"
        )
    else:
        filters.append("[bg]alimiter=limit=0.95[mix]")
    last = "base"
    first_page = count + len(spoken)
    for number, (start, end, image, w, h) in enumerate(pages):
        args += ["-i", str(image)]
        x = f"({width}-{w})/2"
        y = f"{round(height * 0.80)}-{h}/2"
        filters.append(
            f"[{last}][{first_page + number}:v]overlay={x}:{y}:"
            f"enable='between(t,{start:.3f},{end:.3f})'[c{number}]"
        )
        last = f"c{number}"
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
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        str(target),
    ]
