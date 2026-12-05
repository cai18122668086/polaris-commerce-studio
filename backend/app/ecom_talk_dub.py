"""换声音与对齐：人物对镜头说话的镜头，去掉视频模型自己的声音，换成我们的配音。

口播带货的人物镜头由视频模型自己说台词（口型自然），但它的声音不能用（念的内容和
音色不归我们管）。这里做的事：量出片段原声里人声的起止（能量检测，不做语音识别），
把我们的配音一句一句对到它的人声上——句间停顿照它的来，句内停顿对得上的逐段对，
每段配音只在小范围内变速；对不上的尾巴留给下一个镜头（手持特写，只放配音）。

做法和参数来自小样 ``ruler/koubo.py``（12-03，三条小样的人声起止偏差见交接文档）。
这里只有「量」和「排」，以及把排好的结果切成合成要的文件；编排在 ``ecom_talk_flow``。
"""

from __future__ import annotations

import array
import logging
import math
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path
from typing import Any
from uuid import uuid4

from .config import Settings
from .ecom_video_provider import EcomVideoError

logger = logging.getLogger(__name__)

Span = tuple[float, float]

RATE = 16000  # 量人声用的采样率
HOP = 160  # 一格 10 毫秒
FRAMES = RATE // HOP  # 每秒几格
MIN_PAUSE = 0.18  # 比这短的无声算同一段
MIN_SPEECH = 0.08  # 比这短的有声不算
STRAY = (0.35, 0.4)  # 末尾不到 0.35 秒、且和前面隔 0.4 秒以上的声音是杂音，不算说话
SENTENCE_PAUSE = 0.3  # 两句之间的停顿至少这么长
SENTENCE_OFF = 0.2  # 分句处「停顿前有声时间占比」和「第一句字数占比」最多差这么多
# 听起来的语速（配音语速档 × 事后变速）只在这个范围里，再快再慢听得出来
# （12-03 总控定；原来重配语速档放到 0.75–1.5）
TEMPO = (0.9, 1.15)
RESPEAK = (0.96, 1.06)  # 需要的变速在这个范围内就不重配
RESPEAK_SPEED = TEMPO  # 重配时语速档的范围
PAIR_RATIO = (0.6, 1.6)  # 配音的一段和它对上的那段人声，长度比在这个范围内才算对得上
JOIN = 0.04  # 并段时两段配音之间留的空
GAP = 0.15  # 句间空隙（秒）
LEAD = 0.3  # 人物镜头开口前最多留多少画面
AFTER = 0.35  # 人声结束后多久切走
TAIL = 0.5  # 全片最后一句说完后留的时间
# 话说完以后隔了很久又冒出来的一小段：多半是模型多说的字（不在台词里）
EXTRA_GAP = 0.9  # 和前面的人声至少隔这么久
EXTRA_MAX = 0.9  # 这一小段最长这么长
FASTEST = 7.5  # 前面的人声要装得下全部台词：字数 ÷ 有声秒数不超过这个数
EARLY = 0.15  # 原声没说完而配音先说完时，配音结束后多久切走
CUT_END = 0.12  # 人声离片尾不到这么近：模型的话多半没说完
SLOW = 1.15  # 特写片段不够长时最多放慢这么多
CLIP_SPARE = 0.04  # 裁出来的片段比要用的多留一点，合成时不会再放慢


@dataclass(frozen=True)
class Spoken:
    """一句配音：文件、时长、有声段、配的语速档。"""

    file: Path
    seconds: float
    segments: list[Span]
    speed: float


@dataclass(frozen=True)
class Piece:
    """配音的一段：从 ``file`` 的 ``cut`` 裁出来，变速 ``tempo``，放在 ``at``。

    ``speech`` 是这一段里人声在成片时间轴上的起止。时间在排镜头时是镜头自己的时间
    （还没裁片头），``retime`` 返回时已经换成成片时间。
    """

    line: int
    file: Path
    cut: Span
    tempo: float
    at: float
    speech: Span


@dataclass
class Retimed:
    clips: list[tuple[Path, float]]  # 裁好的片段和它在成片里放多久
    voice: list[tuple[Path, float]]  # 配音的每一段和它的起始时间
    lines: list[Span]  # 每句口播在成片里的起止（字幕用）
    total: float
    report: list[dict[str, Any]] = field(default_factory=list)  # 每镜怎么对的
    made: list[Path] = field(default_factory=list)  # 这次生成的中间文件


# ------------------------------------------------------------------ 量人声


def envelope(
    settings: Settings, file: Path, start: float = 0.0, seconds: float | None = None
) -> list[float]:
    """每 10 毫秒一格的音量（人声频段，平滑过）。没有声音返回空表。"""
    cut = ["-ss", f"{start:.3f}"] if start > 0 else []
    cut += ["-t", f"{seconds:.3f}"] if seconds is not None else []
    done = subprocess.run(
        [
            settings.video_editing_ffmpeg,
            "-v",
            "error",
            "-nostdin",
            *cut,
            "-i",
            str(file),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(RATE),
            "-af",
            "highpass=f=150,lowpass=f=3800",
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
        timeout=120,
        check=False,
    )
    samples = array.array("h")
    samples.frombytes(done.stdout[: len(done.stdout) // 2 * 2])
    count = len(samples) // HOP
    raw = []
    for index in range(count):
        chunk = samples[index * HOP : (index + 1) * HOP]
        raw.append(math.sqrt(sum(value * value for value in chunk) / HOP) / 32768)
    smooth = []
    for index in range(count):
        window = raw[max(0, index - 2) : index + 3]
        smooth.append(sum(window) / 5)
    return smooth


def _percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * share
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def voiced(levels: list[float]) -> list[Span]:
    """有人声的时间段。门限取底噪的 3 倍和高位音量的 8% 里较大的。"""
    if not levels or max(levels) < 0.005:
        return []
    loud = _percentile(levels, 0.95)
    # 底噪按最轻的一成估；整段几乎都在说话时这个估计会偏高，所以封顶
    threshold = max(min(_percentile(levels, 0.10) * 3, loud * 0.25), loud * 0.08, 0.004)
    spans: list[list[float]] = []
    index = 0
    while index < len(levels):
        if levels[index] <= threshold:
            index += 1
            continue
        end = index
        while end < len(levels) and levels[end] > threshold:
            end += 1
        if spans and index / FRAMES - spans[-1][1] < MIN_PAUSE:
            spans[-1][1] = end / FRAMES
        else:
            spans.append([index / FRAMES, end / FRAMES])
        index = end
    return [(round(a, 2), round(b, 2)) for a, b in spans if b - a >= MIN_SPEECH]


def speech(spans: list[Span]) -> list[Span]:
    """去掉话说完以后零星的短声音（气声、杂音）。"""
    kept = list(spans)
    while (
        len(kept) > 1
        and kept[-1][1] - kept[-1][0] < STRAY[0]
        and kept[-1][0] - kept[-2][1] >= STRAY[1]
    ):
        kept.pop()
    return kept


def trailing_extra(spans: list[Span], chars: int) -> bool:
    """最后一段人声是不是台词以外多说的字。

    条件：和前面隔得久、本身很短，而且前面的人声按正常语速装得下全部台词。
    这样的一段不参与对齐，镜头在它之前就切走。
    """
    if len(spans) < 2:
        return False
    gap = spans[-1][0] - spans[-2][1]
    length = spans[-1][1] - spans[-1][0]
    before = sum(b - a for a, b in spans[:-1])
    return (
        gap >= EXTRA_GAP
        and length <= EXTRA_MAX
        and before > 0
        and chars / before <= FASTEST
    )


def split_sentences(spans: list[Span], shares: list[float]) -> list[list[Span]] | None:
    """把片段里的人声段按句子分组；``shares`` 是每句字数占比。分不出来返回 None。

    一句：全部是它。两句：在停顿够长、且停顿前的有声时间占比最接近第一句字数占比的
    地方分。三句及以上：依次分（先分出第一句，剩下的再分）。
    """
    if len(shares) == 1:
        return [spans]
    if len(spans) < len(shares):
        return None
    total = sum(b - a for a, b in spans)
    best: tuple[float, int] | None = None
    seen = 0.0
    for index in range(len(spans) - 1):
        seen += spans[index][1] - spans[index][0]
        pause = spans[index + 1][0] - spans[index][1]
        off = abs(seen / total - shares[0])
        if pause >= SENTENCE_PAUSE and off <= SENTENCE_OFF:
            score = pause - 2.5 * off
            if best is None or score > best[0]:
                best = (score, index)
    if best is None:
        return None
    rest_share = sum(shares[1:])
    rest = split_sentences(
        spans[best[1] + 1 :], [share / rest_share for share in shares[1:]]
    )
    return None if rest is None else [spans[: best[1] + 1], *rest]


def pair_up(
    ours: list[Span], theirs: list[Span]
) -> list[tuple[list[int], list[int]]] | None:
    """配音的有声段和片段人声的有声段配对（一句之内）。

    段数相同一一对应；不同就把多的一边切成和少的一边一样多的连续组，取各组时长占比
    最接近的切法。某一对长度差太多就是配不上，返回 None。
    """

    def groups(count: int, parts: int) -> list[list[list[int]]]:
        if count == parts:
            return [[[index] for index in range(count)]]
        return [
            [list(range(a, b)) for a, b in zip((0, *cuts), (*cuts, count), strict=True)]
            for cuts in combinations(range(1, count), parts - 1)
        ]

    parts = min(len(ours), len(theirs))
    if parts == 0:
        return None
    lengths = [b - a for a, b in ours]
    best: tuple[float, list[tuple[list[int], list[int]]]] | None = None
    for mine in groups(len(ours), parts):
        for other in groups(len(theirs), parts):
            a = [sum(lengths[i] for i in group) for group in mine]
            b = [theirs[group[-1]][1] - theirs[group[0]][0] for group in other]
            if not all(
                PAIR_RATIO[0] <= y / x <= PAIR_RATIO[1]
                for x, y in zip(a, b, strict=True)
            ):
                continue
            cost = sum(abs(x / sum(a) - y / sum(b)) for x, y in zip(a, b, strict=True))
            if best is None or cost < best[0]:
                best = (cost, list(zip(mine, other, strict=True)))
    return best[1] if best else None


# ------------------------------------------------------------------ 排一个人物镜头


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _tempo(value: float, speeds: list[float]) -> float:
    """事后变速 ``value`` 收进范围：乘上这几句配音的语速档，听起来仍在
    ``TEMPO`` 里。"""
    low = max(TEMPO[0] / speed for speed in speeds if speed > 0) if speeds else TEMPO[0]
    high = (
        min(TEMPO[1] / speed for speed in speeds if speed > 0) if speeds else TEMPO[1]
    )
    if low > high:  # 几句的语速档差得太多：不变速
        return 1.0
    return _clamp(value, low, high)


def _span(spoken: Spoken) -> float:
    return spoken.segments[-1][1] - spoken.segments[0][0]


def plan_speaking(
    lines: list[int],
    chars: list[int],
    spoken: dict[int, Spoken],
    heard: list[Span],
    clip_seconds: float,
    respeak: Callable[[int, float], Spoken | None] | None = None,
) -> tuple[list[Piece], dict[str, Any]] | None:
    """一个人物镜头：每句配音放在哪、变速多少。时间是片段自己的时间。

    ``heard``：片段原声里的人声段。``respeak(句子序号, 语速档)``：需要的变速超出小
    范围时按量到的时长重配这一句（比事后变速自然）；不给就只做事后变速。
    片段里没量到人声返回 None。
    """
    body = speech(heard)
    if not body:
        return None
    total = sum(chars)
    extra = trailing_extra(body, total)
    if extra:
        body = body[:-1]
    cut_short = body[-1][1] >= clip_seconds - CUT_END
    groups = split_sentences(body, [count / total for count in chars])
    units = [[line] for line in lines] if groups else [list(lines)]
    if groups is None:
        groups = [body]
    pieces: list[Piece] = []
    sentences: list[dict[str, Any]] = []
    tempo = 1.0
    for group, unit in zip(groups, units, strict=True):
        begin, end = group[0][0], group[-1][1]
        open_end = cut_short and unit[-1] == lines[-1]
        if len(unit) == 1 and not open_end and respeak is not None:
            line = unit[0]
            need = _span(spoken[line]) / (end - begin)
            if not RESPEAK[0] <= need <= RESPEAK[1]:
                speed = round(_clamp(spoken[line].speed * need, *RESPEAK_SPEED), 2)
                if abs(speed - spoken[line].speed) >= 0.03:
                    again = respeak(line, speed)
                    if again is not None and again.segments:
                        spoken[line] = again
        ours = spoken[unit[0]].segments if len(unit) == 1 else []
        pairs = (
            pair_up(ours, group)
            if ours and not open_end and max(len(ours), len(group)) > 1
            else None
        )
        made: list[Piece] = []
        if pairs:
            line = unit[0]
            source = spoken[line]
            for mine, other in pairs:
                start, stop = group[other[0]][0], group[other[-1]][1]
                length = sum(ours[i][1] - ours[i][0] for i in mine)
                length += JOIN * (len(mine) - 1)
                tempo = _tempo(length / (stop - start), [source.speed])
                at = start
                for index in mine:
                    a, b = ours[index]
                    cut = (max(0.0, a - 0.04), min(source.seconds, b + 0.05))
                    made.append(
                        Piece(
                            line=line,
                            file=source.file,
                            cut=cut,
                            tempo=tempo,
                            at=at - (a - cut[0]) / tempo,
                            speech=(at, at + (b - a) / tempo),
                        )
                    )
                    at += (b - a + JOIN) / tempo
            how = f"句内逐段（配音 {len(ours)} 段，原声 {len(group)} 段）"
        else:
            if not open_end:
                length = sum(_span(spoken[line]) for line in unit)
                length += sum(
                    spoken[a].seconds
                    - spoken[a].segments[-1][1]
                    + spoken[b].segments[0][0]
                    + GAP
                    for a, b in zip(unit, unit[1:], strict=False)
                )
                tempo = _tempo(
                    length / (end - begin), [spoken[line].speed for line in unit]
                )
            at = begin
            for line in unit:
                source = spoken[line]
                a, b = source.segments[0][0], source.segments[-1][1]
                cut = (max(0.0, a - 0.06), min(source.seconds, b + 0.1))
                made.append(
                    Piece(
                        line=line,
                        file=source.file,
                        cut=cut,
                        tempo=tempo,
                        at=at - (a - cut[0]) / tempo,
                        speech=(at, at + (b - a) / tempo),
                    )
                )
                at += (b - a + (source.seconds - b) + GAP) / tempo
            how = "整句" if len(unit) == 1 else "整段（没分出句子）"
            if open_end:
                how += "，原声没说完，尾巴由下一镜接"
        pieces += made
        said_end = max(piece.speech[1] for piece in made)
        sentences.append(
            {
                "lines": unit,
                "heard": [round(begin, 2), round(end, 2)],
                "start_off": round(min(p.speech[0] for p in made) - begin, 2),
                "end_off": None if open_end else round(said_end - end, 2),
                "how": how,
            }
        )
    offs = [
        abs(value)
        for item in sentences
        for value in (item["start_off"], item["end_off"])
        if value is not None
    ]
    return pieces, {
        "heard": [list(span) for span in body],
        "cut_short": cut_short,
        "extra": extra,
        "sentences": sentences,
        "worst_off": max(offs) if offs else None,
        "speeds": [spoken[line].speed for line in lines],
        "tempos": sorted({round(piece.tempo, 3) for piece in pieces}),
    }


# ------------------------------------------------------------------ 排整条片子


def retime(
    settings: Settings,
    *,
    directory: Path,
    clips: list[Path],
    speaking: list[bool],
    shot_lines: list[list[int]],
    chars: list[int],
    spoken: dict[int, Spoken],
    respeak: Callable[[int, float], Spoken | None] | None = None,
    seconds_of: Callable[[Path], float],
) -> Retimed:
    """按片段里实际的人声重排整条片子的时间，并切好合成要的文件。

    ``speaking[i]``：第 i 镜是不是人物对镜头说话。人物镜头照片段里的人声排配音，镜头
    在人声结束后切走；别的镜头配音是画外音，接在上一镜的配音后面顺着放。
    某个人物镜头里没量到人声（或配音没有声音）就按画外音处理，并在 report 里记一笔。
    """
    placed: list[Piece] = []
    cuts: list[tuple[int, float, float, float]] = []  # 镜头、片头裁掉、用多久、放慢
    report: list[dict[str, Any]] = []
    film = 0.0  # 这一镜在成片里从哪开始
    carry = 0.0  # 上一镜的配音还要占这一镜开头多久
    last = len(clips) - 1
    for index, clip in enumerate(clips):
        have = seconds_of(clip)
        lines = shot_lines[index]
        plan = None
        if speaking[index] and all(spoken[line].segments for line in lines):
            heard = voiced(envelope(settings, clip))
            plan = plan_speaking(
                lines, [chars[line] for line in lines], spoken, heard, have, respeak
            )
        if plan is not None:
            pieces, info = plan
            first = min(piece.speech[0] for piece in pieces)
            said_end = max(piece.speech[1] for piece in pieces)
            heard_end = float(info["heard"][-1][1])
            head = max(0.0, first - LEAD)
            stop = min(have, heard_end + AFTER)
            if info["cut_short"] and index != last and said_end + EARLY < stop:
                # 原声没说完、而配音先说完了：配音一完就切走，不留嘴还在动却没声音的画面
                stop = said_end + EARLY
            if index == last:
                stop = min(have, max(stop, said_end + TAIL))
            # 上一镜的配音还没放完时，这一镜多留一点开口前的画面给它
            head = max(0.0, head - carry)
            shift = film - head
            placed += [
                Piece(
                    line=piece.line,
                    file=piece.file,
                    cut=piece.cut,
                    tempo=piece.tempo,
                    at=piece.at + shift,
                    speech=(piece.speech[0] + shift, piece.speech[1] + shift),
                )
                for piece in pieces
            ]
            used = stop - head
            cuts.append((index, head, used, 1.0))
            report.append(
                {
                    "shot": index,
                    "speaking": True,
                    "trim_head": round(head, 2),
                    "tail": round(max(0.0, said_end - stop), 2),
                    **info,
                }
            )
            carry = max(0.0, said_end + GAP - stop)
            film += used
            continue
        at = film + carry
        for line in lines:
            source = spoken[line]
            a, b = (
                (source.segments[0][0], source.segments[-1][1])
                if source.segments
                else (0.0, source.seconds)
            )
            placed.append(
                Piece(
                    line=line,
                    file=source.file,
                    cut=(0.0, source.seconds),
                    tempo=1.0,
                    at=at,
                    speech=(at + a, at + b),
                )
            )
            at += source.seconds + GAP
        used = at - GAP + (TAIL if index == last else 0.1) - film
        slow = 1.0
        if used > have - CLIP_SPARE:
            slow = _clamp(used / (have - CLIP_SPARE), 1.0, SLOW)
            used = min(used, (have - CLIP_SPARE) * slow)
        cuts.append((index, 0.0, used, slow))
        report.append(
            {
                "shot": index,
                "speaking": False,
                "carry_in": round(carry, 2),
                "slow": round(slow, 3),
                **({"problem": "片段里没量到人声"} if speaking[index] else {}),
            }
        )
        carry = 0.0
        film += used
    tag = uuid4().hex[:6]
    result = Retimed(clips=[], voice=[], lines=[], total=round(film, 3), report=report)
    try:
        for index, head, used, slow in cuts:
            target = directory / f"dubtmp-{tag}-clip-{index}.mp4"
            result.made.append(target)
            _cut_clip(settings, clips[index], target, head, used, slow)
            result.clips.append((target, round(used, 3)))
        for number, piece in enumerate(placed):
            if piece.at >= film:
                continue
            whole = (
                piece.tempo == 1.0
                and piece.cut[0] == 0.0
                and abs(piece.cut[1] - spoken[piece.line].seconds) < 1e-6
            )
            if whole:
                result.voice.append((piece.file, round(max(0.0, piece.at), 3)))
                continue
            target = directory / f"dubtmp-{tag}-say-{number:02d}.wav"
            result.made.append(target)
            _cut_voice(settings, piece, target)
            result.voice.append((target, round(max(0.0, piece.at), 3)))
    except Exception:
        discard(result.made)
        raise
    for line in sorted(spoken):
        mine = [piece for piece in placed if piece.line == line]
        result.lines.append(
            (
                round(min(piece.speech[0] for piece in mine), 2),
                round(min(film, max(piece.speech[1] for piece in mine)), 2),
            )
        )
    return result


_TIME = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")


def picture_seconds(settings: Settings, file: Path) -> float:
    """片段的画面有多长（解一遍画面；容器头里的时长可能是声音的）。"""
    done = subprocess.run(
        [
            settings.video_editing_ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-i",
            str(file),
            "-map",
            "0:v:0",
            "-an",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    found = _TIME.findall(done.stderr)
    if not found:
        raise EcomVideoError(
            "ECOM_VIDEO_COMPOSE_FAILED", "有一个镜头的视频读不出来，请重新生成它。"
        )
    hours, minutes, rest = found[-1]
    return int(hours) * 3600 + int(minutes) * 60 + float(rest)


def discard(files: list[Path]) -> None:
    for file in files:
        file.unlink(missing_ok=True)


def _ffmpeg(settings: Settings, args: list[str], what: str) -> None:
    done = subprocess.run(
        [settings.video_editing_ffmpeg, "-v", "error", "-nostdin", "-y", *args],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    if done.returncode != 0:
        logger.warning("ecom talk dub %s failed: %s", what, done.stderr[-400:])
        raise EcomVideoError("ECOM_VIDEO_COMPOSE_FAILED", "成片合成失败，请重试。")


def _cut_clip(
    settings: Settings,
    source: Path,
    target: Path,
    head: float,
    used: float,
    slow: float,
) -> None:
    """裁出这一镜要用的那一段画面，不带声音（原声整条去掉）。"""
    take = used / slow + CLIP_SPARE
    pts = f"setpts=(PTS-STARTPTS)*{slow:.5f}" if slow > 1 else "setpts=PTS-STARTPTS"
    _ffmpeg(
        settings,
        [
            "-ss",
            f"{head:.3f}",
            "-t",
            f"{take:.3f}",
            "-i",
            str(source),
            "-an",
            "-vf",
            pts,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "17",
            str(target),
        ],
        "clip",
    )


def _cut_voice(settings: Settings, piece: Piece, target: Path) -> None:
    tempo = f"atempo={piece.tempo:.4f}," if abs(piece.tempo - 1) > 1e-3 else ""
    _ffmpeg(
        settings,
        [
            "-i",
            str(piece.file),
            "-af",
            f"atrim=start={piece.cut[0]:.3f}:end={piece.cut[1]:.3f},"
            f"asetpts=PTS-STARTPTS,{tempo}afade=t=in:d=0.02",
            "-ar",
            "44100",
            "-ac",
            "1",
            str(target),
        ],
        "voice",
    )
