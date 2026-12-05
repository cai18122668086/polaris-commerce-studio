"""手持讲解的配音：逐句合成、校语速、排时间（第一期，E1-A）。

``speak_lines`` 是 E1 和 E3 之间的合同函数（《第一期技术设计》5.3），签名不改。

* 逐句调视频创作板块的 ``video_tts.synthesize``，量出每句的真实时长；
* 三个条件都满足才算校进：成片时长和目标差 2.2 秒内、语速 5.1–6.3 字每秒、
  每镜配音不超过 ``shot_limits`` 里给的上限；不满足就换语速档把所有句子重配，
  最多 3 轮（每一轮都要花配音的钱）；
* 时间线和小样一致：句间空 0.12 秒，结尾留 0.4 秒；
* 模拟通道（``ecom_video_mock``）不调真实配音，按字数 ÷ 5.4 出等长的静音 WAV。

``shot_limits`` 是每镜配音的硬上限，调用方自己留余量（设计 2.4：已定档位减
0.3 秒；换音色时是已有片段的长度）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import subprocess
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import video_tts
from .config import Settings
from .ecom_video_provider import EcomVideoError
from .errors import ApiError
from .video_cosyvoice import CosyVoice

logger = logging.getLogger(__name__)

GAP = 0.12  # 句间空隙（秒）
TAIL = 0.4  # 最后一句说完后留的时间（秒）
ROUNDS = 3  # 最多配几轮
DEFAULT_SPEED = 1.2  # 没有记录时的起步语速档（小样的默认值）
SPEED_RANGE = (0.9, 1.7)
CHARS_PER_SECOND = 5.4  # 估时长用的语速；模拟通道的静音文件也按它出
TOTAL_TOLERANCE = 2.2  # 成片时长和目标最多差几秒
RATE_RANGE = (5.1, 6.3)  # 字每秒
LIMIT_MARGIN = 0.3  # 超出镜头上限后重配时，往回多收这么多
MOCK_SAMPLE_RATE = 16000
# 一轮里同时配几句：逐句串行时 10 句要 25–32 秒（12-03 实测每句 2.1–2.8 秒，
# 不是轮询在等），同时配能压到 10 秒左右
PARALLEL = 4
# ``voice`` 以它开头的是用户的克隆音色（后面是声音通道里的音色 id），走克隆时用的
# 通道合成；其余是 MiniMax 系统音色的 voice_id
CLONE_CHANNEL = "cosyvoice:"

_PUNCTUATION = re.compile(r"[\s，。、！？；：,.!?;:“”\"'（）()…—-]")


@dataclass(frozen=True)
class Line:  # 一句口播
    text: str
    shot: int


@dataclass(frozen=True)
class Spoken:  # 配好的一句
    file: str
    seconds: float
    start: float
    end: float


@dataclass(frozen=True)
class VoiceTrack:
    lines: list[Spoken]
    speed: float
    total: float
    rate: float
    shot_seconds: list[float]  # 每镜配音需要的秒数
    tempo: float = 1.0  # 为贴合镜头做的变速里最大的一档（没做是 1）
    tempo_lines: int = 0  # 做了变速的句数


def spoken_chars(text: str) -> int:
    """How many characters are actually spoken (punctuation and spaces dropped)."""
    return len(_PUNCTUATION.sub("", text))


def speak_lines(
    settings: Settings,
    *,
    voice: str,
    lines: list[Line],
    directory: Path,
    target_seconds: float,
    shot_limits: list[float],
    start_speed: float | None = None,
    max_tempo: float = 1.0,
) -> VoiceTrack:
    """逐句配音并校语速（最多 3 轮）。

    ``max_tempo`` 大于 1（换音色时）：某一镜的配音比上限长一点，就把这一镜的句子
    小幅加快（不超过 ``max_tempo`` 倍，ffmpeg atempo，音高不变）去贴合，
    超出这个幅度才算放不进。

    校不进去抛 ``EcomVideoError("ECOM_TALK_VOICE_FIT", 中文原因)``；配音通道
    本身失败抛 ``EcomVideoError("ECOM_TALK_VOICE_FAILED", …)``。两种情况都不留
    下这次新配的文件。返回的 ``Spoken.file`` 是 ``directory`` 里的文件名。
    """
    if not lines:
        raise ValueError("speak_lines needs at least one line")
    shots = len(shot_limits)
    if any(not 0 <= line.shot < shots for line in lines) or any(
        a.shot > b.shot for a, b in zip(lines, lines[1:], strict=False)
    ):
        raise ValueError("lines must be ordered by shot and fit shot_limits")
    mock = bool(settings.ecom_video_mock)
    directory.mkdir(parents=True, exist_ok=True)
    chars = sum(spoken_chars(line.text) for line in lines)
    low, high = SPEED_RANGE
    speed = start_speed
    if speed is None and not mock:
        speed = _remembered(settings, voice)
    speed = round(min(high, max(low, float(speed or DEFAULT_SPEED))), 2)

    made: list[Path] = []  # 这次新写的文件：失败或换了语速档就删
    kept: list[str] = []
    problem = ""
    try:
        for attempt in range(ROUNDS):
            targets = [
                directory / _file_name(index, voice, line.text, speed, mock)
                for index, line in enumerate(lines)
            ]
            missing = [
                (line.text, target)
                for line, target in zip(lines, targets, strict=True)
                if not target.is_file()
            ]
            made.extend(target for _text, target in missing)
            _speak_all(settings, voice, speed, missing, mock)
            names = [target.name for target in targets]
            seconds = [media_seconds(settings, target) for target in targets]
            per_shot = _shot_seconds(lines, seconds, shots)
            total = sum(per_shot)
            rate = chars / total if total > 0 else 0.0
            problem = _problem(total, rate, per_shot, target_seconds, shot_limits)
            tempo, tempo_lines = 1.0, 0
            factors = (
                _tempo_factors(lines, seconds, per_shot, shot_limits, max_tempo)
                if problem and max_tempo > 1.0
                else None
            )
            if factors is not None:
                # 只差一点：把超了的镜头里的句子小幅加快，再照实际时长检查一遍
                fitted = list(targets)
                for index, line in enumerate(lines):
                    factor = factors[line.shot]
                    if factor <= 1.0:
                        continue
                    quick = targets[index].with_name(
                        f"{targets[index].stem}-t{round(factor * 100)}"
                        f"{targets[index].suffix}"
                    )
                    if not quick.is_file():
                        _tempo(settings, targets[index], quick, factor, mock)
                        made.append(quick)
                    fitted[index] = quick
                    tempo_lines += 1
                quick_seconds = [media_seconds(settings, file) for file in fitted]
                quick_shots = _shot_seconds(lines, quick_seconds, shots)
                quick_total = sum(quick_shots)
                quick_rate = chars / quick_total if quick_total > 0 else 0.0
                # 加快过的配音不再卡语速范围（它本来就是为了贴合片段）
                if not _problem(
                    quick_total, None, quick_shots, target_seconds, shot_limits
                ):
                    names = [file.name for file in fitted]
                    seconds, per_shot = quick_seconds, quick_shots
                    total, rate, problem = quick_total, quick_rate, ""
                    tempo = max(factors)
                else:
                    tempo_lines = 0
            logger.info(
                "talk voice round=%s speed=%s total=%.2f rate=%.2f shots=%s%s",
                attempt + 1,
                speed,
                total,
                rate,
                [round(value, 2) for value in per_shot],
                " mock" if mock else "",
            )
            if not problem:
                kept = names
                break
            wanted = _next_speed(
                speed, total, chars, per_shot, target_seconds, shot_limits
            )
            if wanted == speed:
                break  # 语速档已经到头，再配一轮也是同一个结果
            speed = wanted
        if not kept:
            if max_tempo > 1.0:
                # 换音色：片段和句子都已经定了，说清是新音色放不进，不让用户去改句子
                raise EcomVideoError(
                    "ECOM_TALK_VOICE_FIT",
                    f"这个音色的配音放不进现有的镜头（{problem}；"
                    f"已经试过加快到 {max_tempo:g} 倍）。可以换一个音色再试。",
                )
            raise EcomVideoError(
                "ECOM_TALK_VOICE_FIT",
                f"配音没对上镜头时长，请重试或把句子改短（{problem}）。",
            )
    finally:
        for file in made:
            if file.name not in kept:
                file.unlink(missing_ok=True)
    if not mock:
        _remember(settings, voice, speed)
    spoken: list[Spoken] = []
    cursor = 0.0
    for name, length in zip(kept, seconds, strict=True):
        spoken.append(
            Spoken(name, round(length, 3), round(cursor, 2), round(cursor + length, 2))
        )
        cursor += length + GAP
    return VoiceTrack(
        lines=spoken,
        speed=speed,
        total=round(total, 2),
        rate=round(rate, 2),
        shot_seconds=[round(value, 2) for value in per_shot],
        tempo=round(tempo, 2),
        tempo_lines=tempo_lines,
    )


# ------------------------------------------------------------------ 校语速


def _shot_seconds(lines: list[Line], seconds: list[float], shots: int) -> list[float]:
    """Each shot's share of the timeline; together they are the film's length.

    A line owns the gap after it; the last line owns the tail instead.
    """
    per_shot = [0.0] * shots
    for line, length in zip(lines, seconds, strict=True):
        per_shot[line.shot] += length + GAP
    per_shot[lines[-1].shot] += TAIL - GAP
    return per_shot


def _problem(
    total: float,
    rate: float | None,
    per_shot: list[float],
    target_seconds: float,
    shot_limits: list[float],
) -> str:
    """Why this round does not fit, in Chinese; empty when it does."""
    for index, (need, limit) in enumerate(zip(per_shot, shot_limits, strict=True)):
        if need > limit + 1e-6:
            return f"第 {index + 1} 镜配音 {need:.1f} 秒，最多 {limit:.1f} 秒"
    if abs(total - target_seconds) > TOTAL_TOLERANCE:
        return f"配音共 {total:.1f} 秒，目标 {target_seconds:.0f} 秒"
    if rate is not None and not RATE_RANGE[0] <= rate <= RATE_RANGE[1]:
        return f"语速每秒 {rate:.1f} 个字，不在 {RATE_RANGE[0]}–{RATE_RANGE[1]} 之间"
    return ""


def _tempo_factors(
    lines: list[Line],
    seconds: list[float],
    per_shot: list[float],
    shot_limits: list[float],
    max_tempo: float,
) -> list[float] | None:
    """每镜的句子要加快到几倍才放得进上限（不用加快的是 1）。

    句间空隙和收尾不压，只压句子本身。哪一镜要超过 ``max_tempo`` 就返回 None
    （这一轮不靠变速，换语速档再配）。没有哪一镜超也返回 None。
    """
    factors = [1.0] * len(shot_limits)
    for shot, (need, limit) in enumerate(zip(per_shot, shot_limits, strict=True)):
        if need <= limit + 1e-6:
            continue
        speech = sum(
            length
            for line, length in zip(lines, seconds, strict=True)
            if line.shot == shot
        )
        room = limit - (need - speech) - 0.03  # 变速后的实际时长会差几毫秒
        if speech <= 0 or room <= 0:
            return None
        factor = math.ceil(speech / room * 100) / 100
        if factor > max_tempo + 1e-6:
            return None
        factors[shot] = max(1.0, factor)
    return factors if max(factors) > 1.0 else None


def _next_speed(
    speed: float,
    total: float,
    chars: int,
    per_shot: list[float],
    target_seconds: float,
    shot_limits: list[float],
) -> float:
    """The speed step to try next (same rule as the pilot's ``step_tts3``)."""
    wanted = min(
        target_seconds + 1.5, max(target_seconds - 2.0, chars / CHARS_PER_SECOND)
    )
    for need, limit in zip(per_shot, shot_limits, strict=True):
        if need <= 0:
            continue
        # 超了的镜头往回多收一点；没超的也不能因为放慢而超（否则两轮来回摆）
        room = limit - (LIMIT_MARGIN if need > limit else 0.05)
        if need > limit or need * wanted / total > limit:
            wanted = min(wanted, total * max(0.1, room) / need)
    low, high = SPEED_RANGE
    return round(min(high, max(low, speed * total / max(wanted, 0.1))), 2)


# ------------------------------------------------------------------ 合成一句


def _file_name(index: int, voice: str, text: str, speed: float, mock: bool) -> str:
    # 文件名带音色和文字的指纹：改了句子或换了音色不会误用旧文件；
    # 同一句同一档已经配过（比如进程重启后重跑）就不再花钱
    mark = hashlib.sha1(f"{voice}\n{text}".encode()).hexdigest()[:8]
    suffix = "wav" if mock else "mp3"
    return f"line-{index:02d}-{mark}-s{round(speed * 100)}.{suffix}"


def selection(settings: Settings, voice: str, speed: float) -> dict[str, Any]:
    """``video_tts.synthesize`` 要的音色参数（和小样的 ``VOICE`` 同形状）。"""
    return {
        "provider": "tao",
        "model": settings.video_tao_tts_model,
        "voice_id": voice,
        "voice_name": "",
        "emotion": None,
        "language_boost": "Chinese",
        "speed": speed,
    }


def _speak(
    settings: Settings, voice: str, speed: float, text: str, target: Path, mock: bool
) -> None:
    if mock:
        length = max(1, spoken_chars(text)) / CHARS_PER_SECOND * DEFAULT_SPEED / speed
        write_silence(target, length)
        return
    try:
        if voice.startswith(CLONE_CHANNEL):
            CosyVoice(settings).synthesize(
                {
                    "voice_id": voice[len(CLONE_CHANNEL) :],
                    "speed": speed,
                    "language_boost": "Chinese",
                },
                text,
                target,
            )
        else:
            video_tts.synthesize(
                settings, selection(settings, voice, speed), text, target
            )
    except ApiError as exc:
        logger.warning("talk voice synth failed code=%s", exc.code)
        raise EcomVideoError(
            "ECOM_TALK_VOICE_FAILED", "配音没有生成成功，请稍后重试。"
        ) from None


def _speak_all(
    settings: Settings,
    voice: str,
    speed: float,
    jobs: list[tuple[str, Path]],
    mock: bool,
) -> None:
    """把这一轮还没有的句子配出来，几句同时配。

    同时配时没成的句子（通道可能嫌并发多）再一句一句配一遍，仍不成才算失败。
    """
    if mock or len(jobs) < 2:
        for text, target in jobs:
            _speak(settings, voice, speed, text, target, mock)
        return
    failed: list[tuple[str, Path]] = []

    def one(job: tuple[str, Path]) -> None:
        try:
            _speak(settings, voice, speed, job[0], job[1], mock)
        except EcomVideoError:
            failed.append(job)

    with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
        list(pool.map(one, jobs))
    for text, target in failed:
        _speak(settings, voice, speed, text, target, mock)


def _tempo(
    settings: Settings, source: Path, target: Path, factor: float, mock: bool
) -> None:
    """把一句配音加快到 ``factor`` 倍（音高不变），写到 ``target``。"""
    if mock:
        write_silence(target, media_seconds(settings, source) / factor)
        return
    partial = target.with_name(f"{target.stem}.part{target.suffix}")
    try:
        result = subprocess.run(
            [
                settings.video_editing_ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-y",
                "-i",
                str(source),
                "-vn",
                "-filter:a",
                f"atempo={factor:.3f}",
                str(partial),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if result.returncode != 0 or not partial.is_file():
            raise EcomVideoError(
                "ECOM_TALK_VOICE_FAILED", "配音变速没有成功，请稍后重试。"
            )
        partial.replace(target)
    except (OSError, subprocess.TimeoutExpired):
        raise EcomVideoError(
            "ECOM_TALK_VOICE_FAILED", "配音变速没有成功，请稍后重试。"
        ) from None
    finally:
        partial.unlink(missing_ok=True)


def write_silence(target: Path, seconds: float) -> None:
    """A silent mono WAV of exactly ``seconds`` (no ffmpeg needed)."""
    frames = max(1, round(seconds * MOCK_SAMPLE_RATE))
    partial = target.with_name(target.name + ".part")
    with wave.open(str(partial), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(MOCK_SAMPLE_RATE)
        out.writeframes(b"\x00\x00" * frames)
    partial.replace(target)


_TIME = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")


def media_seconds(settings: Settings, file: Path) -> float:
    """How long an audio file really plays.

    WAV is read directly. Anything else is decoded once with ffmpeg: the
    duration in an MP3 header is only an estimate, and the timeline is built
    from these numbers.
    """
    with file.open("rb") as handle:
        head = handle.read(12)
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        with wave.open(str(file), "rb") as source:
            return source.getnframes() / float(source.getframerate() or 1)
    try:
        result = subprocess.run(
            [
                settings.video_editing_ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-i",
                str(file),
                "-vn",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        result = None
    found = _TIME.findall(result.stderr) if result is not None else []
    if not found:
        raise EcomVideoError("ECOM_TALK_VOICE_FAILED", "配音文件读不出来，请稍后重试。")
    hours, minutes, rest = found[-1]
    return int(hours) * 3600 + int(minutes) * 60 + float(rest)


# ------------------------------------------------------------------ 语速档记忆


def _speed_file(settings: Settings) -> Path:
    return settings.video_media_dir / "ecom-video" / "voice-speed.json"


def _remembered(settings: Settings, voice: str) -> float | None:
    """The speed step this voice last fitted with (so most runs fit in one round)."""
    try:
        value = json.loads(_speed_file(settings).read_text("utf-8")).get(voice)
        return float(value) if value else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _remember(settings: Settings, voice: str, speed: float) -> None:
    path = _speed_file(settings)
    try:
        try:
            known = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            known = {}
        if not isinstance(known, dict):
            known = {}
        if known.get(voice) == speed:
            return
        known[voice] = speed
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".part")
        partial.write_text(json.dumps(known, ensure_ascii=False), "utf-8")
        partial.replace(path)
    except OSError:
        logger.warning("talk voice speed memory not saved", exc_info=True)
