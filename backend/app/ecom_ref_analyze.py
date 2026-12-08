"""对标视频拆解：切镜 → 关键帧 → 词级转写 → 音乐 → 看图逐镜描述 → 整体结构。

The result is the shared breakdown every 对标 feature starts from (爆款复刻,
参考同款重拍, 反推提示词). Cut detection uses the same ffmpeg scene score as the
existing 对标 mode (``scale=320, scene>0.32``) but keeps the real cuts: a one-take
video stays one shot instead of being split evenly. Transcription runs the
editing line's local ASR in a subprocess. The vision model sees one shot at a
time (2–3 frames). Every step writes its stage on the row; a failure leaves a
Chinese message and never raises out of :func:`run_analysis`.
"""

from __future__ import annotations

import json
import logging
import math
import re
import subprocess
import sys
import tempfile
import wave
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from . import ecom_video_provider as provider
from .config import Settings
from .ecom_ref_models import EcomRefAnalysisRecord
from .ecom_video_provider import EcomVideoError
from .video_replica_models import VIDEO_REPLICA_ANALYSIS_PREFIX

logger = logging.getLogger(__name__)

MAX_SHOTS = 20
MIN_SHOT = 0.6  # 比这更短的切点并进前一镜（闪白、转场）
SCENE_THRESHOLD = 0.32  # 与现有对标模式一致
ASR_TIMEOUT = 900
ASPECTS = {"9:16": 9 / 16, "3:4": 3 / 4, "1:1": 1.0, "4:3": 4 / 3, "16:9": 16 / 9}
SCALES = ("大远景", "远景", "全景", "中景", "近景", "特写", "大特写")


def ref_dir(settings: Settings, analysis_id: str) -> Path:
    return Path(settings.video_media_dir) / "ecom-ref" / analysis_id


def now() -> datetime:
    return datetime.now(UTC)


def _run(args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, capture_output=True, text=True, timeout=timeout, check=False
    )


# ------------------------------------------------------------------ 媒体信息


def probe(settings: Settings, video: Path, *, mp4_only: bool = False) -> dict[str, Any]:
    """Duration, display size and whether there is sound, from ``ffmpeg -i``.

    Only ffmpeg is required (ffprobe is not installed everywhere).
    """
    args = [settings.video_editing_ffmpeg, "-hide_banner"]
    if mp4_only:
        args += ["-protocol_whitelist", "file,pipe", "-f", "mov", "-enable_drefs", "0"]
    result = _run([*args, "-i", str(video)], 60)
    text = result.stderr
    found = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", text)
    duration = (
        int(found.group(1)) * 3600 + int(found.group(2)) * 60 + float(found.group(3))
        if found
        else 0.0
    )
    size = re.search(r"Stream #\S+.*Video:.*?(\d{2,5})x(\d{2,5})", text)
    if duration <= 0.5 or size is None:
        raise EcomVideoError(
            "ECOM_REF_VIDEO_UNREADABLE", "对标视频读不出来，换一条试试。"
        )
    width, height = int(size.group(1)), int(size.group(2))
    rotation = re.search(r"rotation of (-?\d+(?:\.\d+)?) degrees", text)
    if rotation and round(abs(float(rotation.group(1)))) % 180 == 90:
        width, height = height, width
    return {
        "duration": round(duration, 2),
        "width": width,
        "height": height,
        "aspect": nearest_aspect(width, height),
        "has_audio": bool(re.search(r"Stream #\S+.*Audio:", text)),
    }


def nearest_aspect(width: int, height: int) -> str:
    ratio = width / max(1, height)
    return min(ASPECTS, key=lambda key: abs(math.log(ASPECTS[key] / ratio)))


# ------------------------------------------------------------------ 切镜


def scene_times(settings: Settings, video: Path) -> list[float]:
    result = _run(
        [
            settings.video_editing_ffmpeg,
            "-hide_banner",
            "-i",
            str(video),
            "-vf",
            f"scale=320:-2,select='gt(scene,{SCENE_THRESHOLD})',showinfo",
            "-an",
            "-f",
            "null",
            "-",
        ],
        300,
    )
    return sorted(float(m) for m in re.findall(r"pts_time:([0-9.]+)", result.stderr))


SOFT_FPS = 5
SOFT_THRESHOLD = 0.3  # 相隔 0.8 秒的两帧颜色分布差多少算换镜头


def soft_times(settings: Settings, video: Path, duration: float) -> list[float]:
    """Dissolves, blur wipes and layout changes the scene score misses.

    Colour histograms of tiny frames 0.4 s before and after each moment; a
    local peak above :data:`SOFT_THRESHOLD` is a transition (its middle).
    Camera moves inside one take change the histogram slowly and stay low; the
    last 1.5 seconds are ignored so a fade-out is not counted as a shot.
    """
    import numpy as np

    width, height = 48, 84
    result = subprocess.run(
        [
            settings.video_editing_ffmpeg,
            "-v",
            "error",
            "-i",
            str(video),
            "-vf",
            f"fps={SOFT_FPS},scale={width}:{height}",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ],
        capture_output=True,
        timeout=300,
        check=False,
    )
    size = width * height * 3
    count = len(result.stdout) // size
    if count < 5:
        return []
    frames = np.frombuffer(result.stdout[: count * size], np.uint8).reshape(
        count, height, width, 3
    )
    levels = (frames // 32).astype(np.int32)
    bins = levels[..., 0] * 64 + levels[..., 1] * 8 + levels[..., 2]
    hists = np.stack([np.bincount(f.ravel(), minlength=512) for f in bins]).astype(
        float
    )
    hists /= hists.sum(axis=1, keepdims=True)
    k = SOFT_FPS // 2
    diff = np.zeros(count)
    for t in range(k, count - k):
        diff[t] = 0.5 * np.abs(hists[t - k] - hists[t + k]).sum()
    # 连续超过阈值的一段算一次转场，取这段里最高处的中点（渐变会形成一段平台）
    picked: list[float] = []
    t = 0
    while t < count:
        if diff[t] <= SOFT_THRESHOLD:
            t += 1
            continue
        run_end = t
        while run_end + 1 < count and diff[run_end + 1] > SOFT_THRESHOLD:
            run_end += 1
        top = diff[t : run_end + 1].max()
        high = [i for i in range(t, run_end + 1) if diff[i] >= 0.9 * top]
        at = (high[0] + high[-1]) / 2 / SOFT_FPS
        if duration - at >= 1.5 and all(abs(at - p) >= 1.0 for p in picked):
            picked.append(round(at, 2))
        t = run_end + 1
    return sorted(picked)


def cut_times(settings: Settings, video: Path, duration: float) -> list[float]:
    """Hard cuts (scene score) plus soft transitions not already next to one."""
    hard = scene_times(settings, video)
    soft = [
        t
        for t in soft_times(settings, video, duration)
        if all(abs(t - h) > 0.8 for h in hard)
    ]
    return sorted(hard + soft)


def shots_from_cuts(times: list[float], duration: float) -> list[tuple[float, float]]:
    """Real cut points → ``[(start, end)]``; very short pieces join their neighbour."""
    starts = [0.0]
    for value in times:
        if value - starts[-1] >= MIN_SHOT and duration - value >= MIN_SHOT:
            starts.append(value)
    while len(starts) > MAX_SHOTS:  # 合并最短的一段（并进前一镜）
        ends = starts[1:] + [duration]
        shortest = min(range(len(starts)), key=lambda i: ends[i] - starts[i])
        starts.pop(shortest if shortest > 0 else 1)
    ends = starts[1:] + [duration]
    return [(round(a, 2), round(b, 2)) for a, b in zip(starts, ends, strict=True)]


def _frame(
    settings: Settings, video: Path, at: float, target: Path, width: int
) -> bool:
    _run(
        [
            settings.video_editing_ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            f"{max(0.0, at):.3f}",
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-vf",
            f"scale='min({width},iw)':-2",
            "-q:v",
            "3",
            str(target),
        ],
        120,
    )
    return target.is_file() and target.stat().st_size > 0


def extract_shot_frames(
    settings: Settings, video: Path, directory: Path, spans: list[tuple[float, float]]
) -> list[dict[str, Any]]:
    """Per shot: 2–3 small frames for the vision model and one full first frame."""
    shots: list[dict[str, Any]] = []
    for index, (start, end) in enumerate(spans):
        length = end - start
        marks = (
            (0.5,)
            if length < 0.9
            else (0.2, 0.8)
            if length < 2.0
            else (0.15, 0.5, 0.85)
        )
        frames: list[str] = []
        for order, mark in enumerate(marks):
            name = f"shot-{index + 1:02d}-{order + 1}.jpg"
            if _frame(settings, video, start + length * mark, directory / name, 540):
                frames.append(name)
        first = f"first-{index + 1:02d}.jpg"
        # 首帧取切点后一点点，避开转场残影；保留原分辨率，改帧要用
        has_first = _frame(
            settings, video, start + min(0.12, length * 0.1), directory / first, 1280
        )
        if not frames:
            continue
        shots.append(
            {
                "index": len(shots),
                "start": start,
                "end": end,
                "frame": frames[len(frames) // 2],
                "frames": frames,
                "first_frame": first if has_first else frames[0],
            }
        )
    if not shots:
        raise EcomVideoError(
            "ECOM_REF_VIDEO_UNREADABLE", "对标视频读不出来，换一条试试。"
        )
    return shots


# ------------------------------------------------------------------ 声音


def extract_audio(settings: Settings, video: Path, target: Path) -> bool:
    result = _run(
        [
            settings.video_editing_ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(video),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "wav",
            str(target),
        ],
        300,
    )
    return result.returncode == 0 and target.is_file() and target.stat().st_size > 3200


def transcribe(settings: Settings, audio: Path) -> dict[str, Any]:
    """Run the local ASR subprocess.

    Returns ``{"words", "sentences", "engine"}`` or ``{"error"}``.
    """
    with tempfile.TemporaryDirectory(prefix="ecom-ref-asr-") as work:
        target = Path(work) / "asr.json"
        try:
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "app.ecom_ref_asr",
                    str(audio),
                    str(target),
                    str(settings.video_editing_asr_model),
                    settings.video_editing_asr_device,
                ],
                cwd=str(Path(__file__).resolve().parent.parent),
                capture_output=True,
                timeout=ASR_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"error": "asr_timeout"}
        try:
            payload = json.loads(target.read_text("utf-8"))
        except (OSError, ValueError):
            return {"error": "asr_failed"}
    return payload if isinstance(payload, dict) else {"error": "asr_failed"}


def clean_speech(payload: dict[str, Any], duration: float) -> tuple[list, list]:
    """Keep only well-formed, in-range, non-overlapping words and sentences."""
    words: list[dict[str, Any]] = []
    for item in payload.get("words") or []:
        try:
            word = str(item["word"]).strip()
            start, end = float(item["start"]), float(item["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if not word or not (0 <= start < end <= duration + 0.5):
            continue
        if words and start < words[-1]["end"]:
            start = words[-1]["end"]
            if start >= end:
                continue
        words.append({"word": word, "start": round(start, 3), "end": round(end, 3)})
    sentences = [
        {
            "text": str(s.get("text") or ""),
            "start": round(float(s["start"]), 3),
            "end": round(float(s["end"]), 3),
        }
        for s in payload.get("sentences") or []
        if isinstance(s, dict) and str(s.get("text") or "").strip()
    ]
    return words, sentences


def _levels(audio: Path, hop: float = 0.02) -> tuple[list[float], float]:
    """Per-hop loudness in dBFS of a 16-bit mono wav."""
    import numpy as np

    with wave.open(str(audio), "rb") as stream:
        rate = stream.getframerate()
        samples = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2")
    size = max(1, int(rate * hop))
    count = len(samples) // size
    if count == 0:
        return [], hop
    frames = samples[: count * size].astype(np.float64).reshape(count, size) / 32768
    rms = np.sqrt(np.mean(frames**2, axis=1)) + 1e-9
    return [float(v) for v in 20 * np.log10(rms)], hop


def music_profile(
    audio: Path | None, sentences: list[dict[str, Any]]
) -> dict[str, Any]:
    """Is there a music bed under/between the speech, and roughly how fast.

    A continuous bed keeps the quiet end of the loudness high; plain speech
    drops to near silence in its pauses. Tempo comes from the autocorrelation
    of loudness onsets (an estimate, shown as 快/中/慢).
    """
    if audio is None:
        return {"has_music": False, "tempo": "", "bpm": None}
    import numpy as np

    levels, hop = _levels(audio)
    if len(levels) < 50:
        return {"has_music": False, "tempo": "", "bpm": None}
    values = np.array(levels)
    talk = np.zeros(len(values), dtype=bool)
    for sentence in sentences:
        a = max(0, int((sentence["start"] - 0.15) / hop))
        b = min(len(values), int((sentence["end"] + 0.15) / hop) + 1)
        talk[a:b] = True
    gaps = values[~talk]
    floor = float(np.percentile(values, 20))
    gap_level = float(np.median(gaps)) if len(gaps) >= 40 else floor
    has_music = floor > -42 and gap_level > -45
    if not has_music:
        return {"has_music": False, "tempo": "", "bpm": None}
    onset = np.maximum(np.diff(values), 0)
    onset = onset - onset.mean()
    lags = range(int(60 / 180 / hop), int(60 / 60 / hop) + 1)  # 60–180 BPM
    scores = [
        float(np.dot(onset[:-lag], onset[lag:])) for lag in lags if lag < len(onset)
    ]
    if not scores:
        return {"has_music": True, "tempo": "", "bpm": None}
    best = list(lags)[int(np.argmax(scores))]
    bpm = round(60 / (best * hop))
    tempo = "快" if bpm >= 120 else "中" if bpm >= 90 else "慢"
    return {"has_music": True, "tempo": tempo, "bpm": bpm}


def words_in(words: list[dict[str, Any]], start: float, end: float) -> str:
    """The speech of one shot: words whose middle falls inside it."""
    return "".join(
        w["word"] for w in words if start <= (w["start"] + w["end"]) / 2 < end
    )


# ------------------------------------------------------------------ 看图


SHOT_SYSTEM = (
    "你是电商短视频的拉片师。用户给你同一个镜头里按时间顺序截的 2–3 帧，以及这个镜头"
    "的时长和台词。逐项描述这个镜头本身的拍法，只输出一个 JSON 对象，不要解释。\n"
    f"scale 景别，只能是：{'、'.join(SCALES)}；"
    "camera 运镜（固定、缓慢推近、拉远、左移、右摇、跟拍、手持晃动、环绕等，"
    "按帧间变化判断，看不出就写固定）；subject 画面主体（10 字左右，人物只写身份和"
    "动作部位，如「女主播半身」「手持瓶身」，不写长相）；action 主体在这个镜头里做了"
    "什么（一个动作，20 字以内）；scene 场景与光线（20 字以内）；onscreen_text 画面"
    "上后期加的花字/字幕原文（没有就空字符串，多处用「/」隔开）。\n"
    'JSON：{"scale":"","camera":"","subject":"","action":"","scene":"",'
    '"onscreen_text":""}'
)

SUMMARY_SYSTEM = (
    "你是电商短视频的拉片师。根据逐镜拆解和台词，判断这条带货视频的结构。只输出一个"
    "JSON 对象：\n"
    "roles：数组，与镜头一一对应，每个是这个镜头在整片里的作用，4–6 字，如「开场钩子」"
    "「痛点放大」「产品亮相」「卖点演示」「细节特写」「效果对比」「信任背书」「价格"
    "促销」「行动号召」；\n"
    "summary：一句话概括整片结构（40 字以内，按顺序写几个段落）；\n"
    "hooks：开头 3 秒用了什么手法留人，1–3 条，每条 20 字以内。"
)

REPLICA_SHOT_SYSTEM = (
    "分析同一段视频中按时间排序的画面和声音，观察可恢复的拍法。"
    f"scale 使用 {'、'.join(SCALES)} 中的景别，camera 描述可观察的运镜和方向，"
    "subject 说明主体及其位置，action 按发生顺序记录动作、方向和动作涉及的对象，"
    "scene 记录空间与光线，onscreen_text 记录可见的字幕或叠加文字。"
    '只返回 JSON {"scale":"","camera":"","subject":"","action":"","scene":"","'
    'onscreen_text":""}。'
)

REPLICA_SUMMARY_SYSTEM = (
    "概括视频的叙事、动作或画面节奏。为每个镜头写一个简短的用途，"
    "例如环境建立、步骤展示、动作过渡、细节观察或结尾。"
    '只返回 JSON {"roles":["与每个镜头对应的用途"],'
    '"summary":"整片结构概述","hooks":["开头可观察的表现手法"]}。'
)


def describe_shot(
    settings: Settings,
    directory: Path,
    shot: dict[str, Any],
    *,
    universal: bool = False,
) -> dict[str, str]:
    text = (
        f"镜头 {shot['index'] + 1}：{shot['start']:.1f}–{shot['end']:.1f} 秒"
        f"（{shot['end'] - shot['start']:.1f} 秒）\n"
        f"这一段的台词：{shot.get('speech') or '（无人声）'}"
    )
    answer = provider.chat(
        settings,
        REPLICA_SHOT_SYSTEM if universal else SHOT_SYSTEM,
        text,
        [directory / name for name in shot["frames"]],
        timeout=150,
    )
    data = provider.parse_json(answer)
    scale = str(data.get("scale") or "").strip()
    return {
        "scale": scale if scale in SCALES else (scale[:6] or "中景"),
        "camera": str(data.get("camera") or "固定").strip()[:20],
        "subject": str(data.get("subject") or "").strip()[:30],
        "action": str(data.get("action") or "").strip()[:60],
        "scene": str(data.get("scene") or "").strip()[:60],
        "onscreen_text": str(data.get("onscreen_text") or "").strip()[:120],
    }


def summarize(
    settings: Settings, shots: list[dict[str, Any]], *, universal: bool = False
) -> dict[str, Any]:
    listing = "\n".join(
        f"镜头{s['index'] + 1}（{s['start']:.1f}–{s['end']:.1f}秒）{s['scale']}·"
        f"{s['camera']}｜{s['subject']}：{s['action']}｜{s['scene']}"
        f"｜台词：{s.get('speech') or '无'}｜花字：{s.get('onscreen_text') or '无'}"
        for s in shots
    )
    data = provider.parse_json(
        provider.chat(
            settings,
            REPLICA_SUMMARY_SYSTEM if universal else SUMMARY_SYSTEM,
            listing,
            timeout=150,
        )
    )
    roles = [str(r).strip()[:12] for r in data.get("roles") or []]
    hooks = [str(h).strip()[:40] for h in data.get("hooks") or [] if str(h).strip()]
    return {
        "roles": roles,
        "summary": str(data.get("summary") or "").strip()[:120],
        "hooks": hooks[:3],
    }


# ------------------------------------------------------------------ 整体


def _stage(factory: sessionmaker[Session], analysis_id: str, stage: str) -> None:
    with factory() as session:
        row = session.get(EcomRefAnalysisRecord, analysis_id)
        if row is not None and row.status == "running":
            row.stage = stage
            session.commit()


def analyze(
    settings: Settings,
    video: Path,
    directory: Path,
    on_stage: Any = None,
    *,
    universal: bool = False,
) -> dict[str, Any]:
    """The full breakdown of one reference video (no database access)."""

    def stage(name: str) -> None:
        if on_stage is not None:
            on_stage(name)

    stage("cutting")
    info = probe(settings, video)
    duration = info["duration"]
    spans = shots_from_cuts(cut_times(settings, video, duration), duration)
    shots = extract_shot_frames(settings, video, directory, spans)

    stage("transcribing")
    words: list[dict[str, Any]] = []
    sentences: list[dict[str, Any]] = []
    speech_note = ""
    audio = directory / "audio.wav"
    has_audio = info["has_audio"] and extract_audio(settings, video, audio)
    if has_audio:
        payload = transcribe(settings, audio)
        if payload.get("error"):
            logger.warning("ecom ref asr: %s", payload["error"])
            speech_note = "语音识别暂不可用，台词留空，可在下一步手动补充。"
        else:
            words, sentences = clean_speech(payload, duration)
            if not words:
                speech_note = "没有识别到人声（可能只有背景音乐）。"
    else:
        speech_note = "视频没有声音。"
    music = music_profile(audio if has_audio else None, sentences)
    audio.unlink(missing_ok=True)
    for shot in shots:
        shot["speech"] = words_in(words, shot["start"], shot["end"])

    prompt_options = {"universal": True} if universal else {}
    stage("describing")
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(describe_shot, settings, directory, shot, **prompt_options)
            for shot in shots
        ]
        failures = 0
        for shot, future in zip(shots, futures, strict=True):
            try:
                shot.update(future.result())
            except Exception as exc:  # noqa: BLE001 - 单镜失败不拖垮整条
                failures += 1
                logger.warning("ecom ref describe shot %s: %s", shot["index"], exc)
                shot.update(
                    {
                        "scale": "",
                        "camera": "",
                        "subject": "",
                        "action": "",
                        "scene": "",
                        "onscreen_text": "",
                    }
                )
    if failures == len(shots):
        raise EcomVideoError("ECOM_REF_VISION_FAILED", "看图模型暂时不可用，请重试。")

    stage("summarizing")
    try:
        overall = summarize(settings, shots, **prompt_options)
    except EcomVideoError:
        overall = {"roles": [], "summary": "", "hooks": []}
    for shot in shots:
        roles = overall["roles"]
        shot["role"] = roles[shot["index"]] if shot["index"] < len(roles) else ""
    return {
        "duration": duration,
        "aspect": info["aspect"],
        "width": info["width"],
        "height": info["height"],
        "has_audio": bool(has_audio),
        "shots": shots,
        "speech": words,
        "sentences": sentences,
        "speech_note": speech_note,
        "music": music,
        "summary": overall["summary"],
        "hooks": overall["hooks"],
    }


def run_analysis(
    factory: sessionmaker[Session], settings: Settings, analysis_id: str
) -> None:
    with factory() as session:
        # 只有抢到 queued → running 的那一个去跑
        # （上传时排的任务与等它的复刻任务可能同时到）
        claimed = session.execute(
            update(EcomRefAnalysisRecord)
            .where(
                EcomRefAnalysisRecord.id == analysis_id,
                EcomRefAnalysisRecord.status == "queued",
            )
            .values(status="running", stage="cutting", error=None, started_at=now())
            .execution_options(synchronize_session=False)
        )
        session.commit()
        if claimed.rowcount != 1:  # type: ignore[attr-defined]
            return
        row = session.get(EcomRefAnalysisRecord, analysis_id)
        if row is None:
            return
        video_file = row.video_file
    directory = ref_dir(settings, analysis_id)
    error: str | None = None
    result: dict[str, Any] = {}
    options = (
        {"universal": True}
        if analysis_id.startswith(VIDEO_REPLICA_ANALYSIS_PREFIX)
        else {}
    )
    try:
        result = analyze(
            settings,
            directory / video_file,
            directory,
            lambda name: _stage(factory, analysis_id, name),
            **options,
        )
    except EcomVideoError as exc:
        error = exc.message
    except Exception:
        logger.exception("ecom ref analysis failed id=%s", analysis_id)
        error = "拆解失败，请重试。"
    with factory() as session:
        row = session.get(EcomRefAnalysisRecord, analysis_id)
        if row is None:
            return
        row.stage, row.finished_at = None, now()
        if error is not None:
            row.status, row.error = "failed", error
        else:
            row.status, row.error, row.result = "ready", None, result
        session.commit()


# ------------------------------------------------------------------ 反推提示词

PROMPT_SYSTEM = (
    "你根据一条带货视频的逐镜拆解，反推出可以直接交给 AI 视频模型的中文提示词，供"
    "用户改成自己的商品后重新生成。只输出一个 JSON 对象，不要解释。\n"
    "要求：\n"
    "1. 不照搬原视频的品牌、商品名、Logo、人物长相和台词原文：商品写成「[商品]」"
    "并描述它的形态类别（如「白色按压瓶」），人物只写身份与动作（如「年轻女性」），"
    "台词只写意思不写原话。\n"
    "2. overall：整片一份，按时间线写节拍，格式「0–3 秒：…；3–7 秒：…」，每个节拍写"
    "景别、主体动作、运镜、场景光线，节拍与镜头对应；结尾写整体风格。200–500 字。\n"
    "3. shots：每个镜头一份，按「景别与构图 → 主体与动作 → 运镜 → 场景光线 → 结束"
    "画面」写，50–140 字，数量与镜头数一致，顺序一致。\n"
    'JSON：{"overall":"","shots":[""]}'
)


def write_prompts(settings: Settings, result: dict[str, Any]) -> dict[str, Any]:
    shots = result.get("shots") or []
    music = result.get("music") or {}
    music_text = (
        f"有，节奏{music.get('tempo') or '不明'}" if music.get("has_music") else "无"
    )
    listing = "\n".join(
        f"镜头{s['index'] + 1}（{s['start']:.1f}–{s['end']:.1f}秒，"
        f"{s.get('role') or ''}）"
        f"{s.get('scale', '')}·{s.get('camera', '')}｜{s.get('subject', '')}："
        f"{s.get('action', '')}｜{s.get('scene', '')}"
        f"｜台词：{s.get('speech') or '无'}"
        for s in shots
    )
    text = (
        f"画幅 {result.get('aspect')}，总长 {result.get('duration')} 秒，"
        f"共 {len(shots)} 个镜头。整片结构：{result.get('summary') or '（无）'}\n"
        f"开头留人手法：{'；'.join(result.get('hooks') or []) or '（无）'}\n"
        f"背景音乐：{music_text}\n\n"
        f"{listing}"
    )
    data = provider.parse_json(
        provider.chat(settings, PROMPT_SYSTEM, text, timeout=200)
    )
    overall = str(data.get("overall") or "").strip()
    raw = [str(p).strip() for p in data.get("shots") or []]
    if not overall or not raw:
        raise EcomVideoError("ECOM_VIDEO_LLM_INVALID", "提示词没有生成成功，请重试。")
    per_shot = [raw[i] if i < len(raw) else "" for i in range(len(shots))]
    return {"overall": overall[:3000], "shots": [p[:1500] for p in per_shot]}
