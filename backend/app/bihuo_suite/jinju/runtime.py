"""金句口播：衬线白字字幕、金色重点词、开场标题、序号要点和镜头推近。

The text layer is drawn by the headless browser (``layer.html``) as
transparent frames; the presenter picture, punch-in framing, full-screen
materials, own-made sounds and the approved music bed are composed by FFmpeg.
The narration clock is never changed: the output is as long as the source.
"""

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import wave
from collections.abc import Sequence
from pathlib import Path
from typing import Any

SCHEMA = "tengli.jinju-koubo/1"
FPS = 25
MAX_LINE = 12
HERE = Path(__file__).resolve().parent
_MARKS = re.compile(r"[\s，,。！!？?；;：:、“”\"‘’'「」『』（）()…—～~·]")
_SENTENCE_END = "。！!？?\n"
_PARTICLES = "的了是在也都就把呢吧啊"
_CAPTION_FONT = "Source_Han_Serif_SC_Heavy--152bc1c4535b.ttf"
_LABEL_FONT = "思源宋体_Bold--706b8c0de2de.otf"
_NUMBER_FONT = HERE / "PlayfairDisplay-Italic.ttf"
_FACE_MODEL = HERE.parent / "models" / "face_detection_yunet_2023mar.onnx"
_SOUNDS = HERE.parent.parent / "data" / "sfx-own"
# 平台已在成套模板里使用的配乐（原包056 · 舒缓叙事）
_MUSIC = (
    "原包056 · 舒缓叙事",
    "library-056.mp3",
    "14525300f13dbab6db6a807d31771ef0ee56cfbf24e61e00de32e3e473da7367",
    5.0,
)
_MUSIC_BELOW_LU = 17
_SFX = {
    "enter-big": ("own-whoosh.wav", -15),
    "enter": ("own-swipe.wav", -18),
    "land": ("own-thump.wav", -15),
    "type": ("own-typing.wav", -22),
}


def _strip(text: str) -> str:
    return _MARKS.sub("", text)


def _q(seconds: float) -> float:
    return round(seconds * FPS) / FPS


def _characters(tokens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per spoken character, with the punctuation that follows it."""
    rows: list[dict[str, Any]] = []
    for index, token in enumerate(tokens):
        text = token["text"]
        spoken = [c for c in text if not _MARKS.match(c)]
        if not spoken:
            if rows:
                rows[-1]["clause_end"] = True
                if any(c in _SENTENCE_END for c in text):
                    rows[-1]["sentence_end"] = True
            continue
        start, end = token["start_ms"] / 1000, token["end_ms"] / 1000
        seen = 0
        for position, char in enumerate(text):
            if _MARKS.match(char):
                if seen:
                    rows[-1]["clause_end"] = True
                    if char in _SENTENCE_END:
                        rows[-1]["sentence_end"] = True
                continue
            rows.append(
                {
                    "char": char,
                    "token": index,
                    "start": start + (end - start) * seen / len(spoken),
                    "end": start + (end - start) * (seen + 1) / len(spoken),
                    "clause_end": False,
                    "sentence_end": False,
                }
            )
            seen += 1
            del position
    return rows


def _lines(
    chars: list[dict[str, Any]], rows: list[tuple[int, int]]
) -> list[dict[str, Any]]:
    """Caption lines of at most MAX_LINE characters, cut at spoken clauses."""
    lines: list[dict[str, Any]] = []
    for first, last in rows:
        clauses: list[list[int]] = []
        begin = first
        for i in range(first, last + 1):
            if chars[i]["clause_end"] or i == last:
                clauses.append([begin, i])
                begin = i + 1
        packed: list[list[int]] = []
        for a, b in clauses:
            previous = packed[-1] if packed else None
            if (
                previous is not None
                and not chars[previous[1]]["sentence_end"]
                and b - previous[0] + 1 <= MAX_LINE
                and (previous[1] - previous[0] + 1 < 5 or b - a + 1 < 4)
            ):
                previous[1] = b
            else:
                packed.append([a, b])
        index = 0
        while index < len(packed):
            a, b = packed[index]
            length = b - a + 1
            if length <= MAX_LINE:
                index += 1
                continue
            middle = a + round(length / 2)
            cut = middle
            for delta in (0, 1, -1, 2, -2):
                point = middle + delta
                if (
                    a < point <= b
                    and chars[point - 1]["char"] in _PARTICLES
                    and chars[point - 1]["token"] != chars[point]["token"]
                ):
                    cut = point
                    break
            packed[index : index + 1] = [[a, cut - 1], [cut, b]]
        for a, b in packed:
            lines.append(
                {
                    "first": a,
                    "last": b,
                    "text": "".join(c["char"] for c in chars[a : b + 1]),
                    "speech_start": chars[a]["start"],
                    "speech_end": chars[b]["end"] + 0.02,
                    "sentence_end": chars[b]["sentence_end"],
                }
            )
    return lines


def _face(source: Path) -> dict[str, float]:
    """Normalised face centre and size, measured on a few frames."""
    fallback = {"x": 0.5, "y": 0.36, "w": 0.4, "h": 0.28}
    try:
        import cv2

        capture = cv2.VideoCapture(str(source))
        count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        detector = cv2.FaceDetectorYN.create(
            str(_FACE_MODEL), "", (width, height), 0.6, 0.3, 50
        )
        found = []
        for step in range(1, 6):
            capture.set(cv2.CAP_PROP_POS_FRAMES, count * step // 6)
            ok, frame = capture.read()
            if not ok:
                continue
            _, faces = detector.detect(frame)
            if faces is None or not len(faces):
                continue
            x, y, w, h = max(faces, key=lambda row: row[2] * row[3])[:4]
            found.append(
                ((x + w / 2) / width, (y + h / 2) / height, w / width, h / height)
            )
        capture.release()
        if not found:
            return fallback
        found.sort(key=lambda row: row[2])
        x, y, w, h = found[len(found) // 2]
        return {
            "x": round(float(min(0.8, max(0.2, x))), 4),
            "y": round(float(min(0.7, max(0.15, y))), 4),
            "w": round(float(min(0.8, max(0.15, w))), 4),
            "h": round(float(min(0.8, max(0.1, h))), 4),
        }
    except Exception:  # noqa: BLE001 - framing falls back to a centred face
        return fallback


def _media_size(path: Path, video: bool) -> tuple[int, int]:
    if video:
        import cv2

        capture = cv2.VideoCapture(str(path))
        size = (
            int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)),
            int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)),
        )
        capture.release()
        return size
    from PIL import Image, ImageOps

    with Image.open(path) as image:
        return ImageOps.exif_transpose(image).size


def _wav(path: Path) -> dict[str, float]:
    import numpy as np

    with wave.open(str(path), "rb") as stream:
        if stream.getsampwidth() != 2:
            raise ValueError("Own sounds are 16-bit")
        rate, channels = stream.getframerate(), stream.getnchannels()
        data = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2")
    mono = np.abs(data.reshape(-1, channels)[:, 0].astype(np.int32))
    peak = int(mono.max()) or 1
    return {
        "peak_db": 20 * math.log10(peak / 32768),
        "transient": float(np.argmax(mono >= peak * 0.5)) / rate,
    }


def _title_lines(title: str) -> list[str]:
    text = title.strip().strip("。！!？?，,；;：:")
    plain = _strip(text)
    if len(plain) <= 11:
        return [text]
    parts = [p for p in re.split(r"[，,。！!？?；;：:\s]+", text) if p]
    if len(parts) >= 2:
        best = min(
            range(1, len(parts)),
            key=lambda i: abs(len("".join(parts[:i])) - len("".join(parts[i:]))),
        )
        return ["".join(parts[:best]), "".join(parts[best:])]
    half = math.ceil(len(text) / 2)
    return [text[:half], text[half:]]


def compile_request(
    resolved: dict[str, Any],
    *,
    source_path: str | Path,
    fonts: dict[str, str],
    creative_options: dict[str, Any],
    ffmpeg: str = "ffmpeg",
    size: Sequence[int] = (1080, 1920),
) -> dict[str, Any]:
    del fonts, creative_options
    from app.config import Settings

    settings = Settings()
    library = Path(settings.video_editing_library_dir)
    source = Path(source_path)
    if tuple(size) != (1080, 1920) or not source.is_file():
        raise ValueError("金句口播需要 1080 × 1920 的口播原片")
    width, height = 1080, 1920
    duration = float(resolved["duration"])
    total = round(duration * FPS)
    tokens = resolved["tokens"]
    positions = {token["id"]: i for i, token in enumerate(tokens)}
    chars = _characters(tokens)
    if not chars:
        raise ValueError("口播里没有可显示的字")
    by_token: dict[int, list[int]] = {}
    for i, row in enumerate(chars):
        by_token.setdefault(row["token"], []).append(i)

    def char_range(first_id: str, last_id: str) -> tuple[int, int] | None:
        a, b = positions.get(first_id), positions.get(last_id)
        if a is None or b is None:
            return None
        inside = [i for t in range(a, b + 1) for i in by_token.get(t, [])]
        return (inside[0], inside[-1]) if inside else None

    ranges: list[tuple[int, int]] = []
    wanted: list[str] = []
    for row in resolved.get("captions") or []:
        found = char_range(row["first_token_id"], row["last_token_id"])
        if found and (not ranges or found[0] > ranges[-1][1]):
            ranges.append(found)
        wanted.extend(str(row.get("emphasis") or "").split())
    if not ranges or ranges[0][0] != 0 or ranges[-1][1] != len(chars) - 1:
        ranges = [(0, len(chars) - 1)]
    lines = _lines(chars, ranges)
    wanted += [row["text"] for row in resolved.get("features") or []]
    wanted += [row["text"] for row in resolved.get("emphasis") or []]
    words = [w for w in dict.fromkeys(_strip(w) for w in wanted) if 2 <= len(w) <= 6]

    captions: list[dict[str, Any]] = []
    for index, line in enumerate(lines):
        start = max(0.0, line["speech_start"] - 0.1)
        if captions:
            start = max(start, captions[-1]["start"] + 1 / FPS)
        following = lines[index + 1] if index + 1 < len(lines) else None
        end = (
            max(0.0, following["speech_start"] - 0.1)
            if following
            else line["speech_end"] + 0.3
        )
        if end - line["speech_end"] > 0.5:
            end = line["speech_end"] + 0.25
        caption: dict[str, Any] = {
            "id": f"c{index + 1:03d}",
            "start": _q(start),
            "end": _q(min(max(end, start + 0.2), duration)),
            "text": line["text"],
        }
        word = next((w for w in words if w in line["text"]), None)
        # 重点词不连着两行都标，否则满屏金字就没有重点了
        if (
            word
            and len(word) < len(line["text"])
            and not (captions and "emphasis" in captions[-1])
        ):
            caption["emphasis"] = {"text": word, "tone": "gold"}
        captions.append(caption)
    closing = resolved.get("conclusion") or {}
    for part in (closing.get("first"), closing.get("second")):
        if not part:
            continue
        for caption in captions:
            if caption["start"] < part["end"] and part["start"] < caption["end"] - 0.2:
                caption["tone"] = "gold"
                caption.pop("emphasis", None)

    face = _face(source)
    events: list[dict[str, Any]] = []
    sounds: list[dict[str, Any]] = []
    top: list[tuple[float, float]] = []

    def free(start: float, end: float) -> bool:
        return all(end <= a or start >= b for a, b in top)

    points = []
    for index, row in enumerate(resolved.get("points") or []):
        text = _strip(row["text"])
        if not text or len(text) > 16:
            continue
        points.append((float(row["start"]), float(row["end"]), text, index + 1))
    for order, (start, spoken_end, text, number) in enumerate(points):
        limit = points[order + 1][0] - 0.1 if order + 1 < len(points) else duration
        end = min(limit, max(spoken_end + 1.2, start + 2.0))
        if end - start < 1.2:
            continue
        start, end = _q(start), _q(end)
        events.append(
            {
                "component": "numbered_point",
                "start": start,
                "end": end,
                "index": number,
                "text": text,
            }
        )
        top.append((start, end))
        sounds.append({"t": start + 0.2, "kind": "land", "pri": 3})
        sounds.append({"t": start + 0.3, "kind": "type", "pri": 2})
    for row in resolved.get("chapters") or []:
        text = _strip(row["text"])
        start = _q(float(row["time"]))
        end = _q(min(duration, start + 2.6))
        if not 2 <= len(text) <= 9 or end - start < 1.5 or not free(start, end):
            continue
        events.append(
            {"component": "section_label", "start": start, "end": end, "text": text}
        )
        top.append((start, end))
        sounds.append({"t": start, "kind": "enter", "pri": 3})
    title = str(resolved.get("title") or "").strip()
    if title:
        first_top = min((a for a, _ in top), default=duration)
        end = _q(min(max(float(resolved.get("opening_end") or 0), 1.8), 6.0, first_top))
        if end >= 1.2:
            rows = _title_lines(title)
            longest = max(len(row) for row in rows)
            font = min(76, int(980 / (1.04 * longest)))
            subtitle = str(resolved.get("subtitle") or "").strip()
            if len(subtitle) > 18:
                subtitle = ""
            block = len(rows) * round(font * 1.2) + (72 if subtitle else 0)
            face_top = (face["y"] - face["h"] / 2) * height
            events.append(
                {
                    "component": "hook_block",
                    "start": 0.12,
                    "end": end,
                    "lines": rows,
                    "size": font,
                    "sub": subtitle,
                    "top": round(min(258, max(90, face_top - block - 40))),
                }
            )
            sounds.append({"t": 0.12, "kind": "enter-big", "pri": 3})

    inserts: list[dict[str, Any]] = []
    starts = [caption["start"] for caption in captions]
    for row in resolved.get("materials") or []:
        path = Path(row["path"])
        video = row["kind"] == "video"
        start = _q(float(row["start"]))
        spoken = float((row.get("spoken_span") or {}).get("end", start))
        end = min(float(row["end"]), start + 4.0, max(start + 1.2, spoken + 0.3))
        if video and row.get("duration"):
            end = min(end, start + float(row["duration"]))
        near = sorted(s for s in starts if s >= end - 0.06 and s - end <= 0.4)
        end = _q(min(near[0] if near else end, duration))
        if inserts:
            start = max(start, inserts[-1]["end_frame"] / FPS)
        if end - start < 1.0:
            continue
        media_width, media_height = _media_size(path, video)
        inserts.append(
            {
                "asset_id": row["asset_id"],
                "path": str(path),
                "sha256": row.get("sha256"),
                "video": video,
                "fit": "cover" if media_width / media_height <= 0.8 else "blur",
                "start_frame": round(start * FPS),
                "end_frame": round(end * FPS),
            }
        )
        events.append({"component": "broll", "start": start, "end": end})
        sounds.append({"t": start, "kind": "enter", "pri": 2})
    events.sort(key=lambda row: row["start"])

    # 景别只在一句话说完的地方换，并且每个景别至少保持 6 秒
    sentence_starts = [
        round(captions[i]["start"] * FPS)
        for i in range(1, len(lines))
        if lines[i - 1]["sentence_end"]
    ]

    def covered(frame: int) -> bool:
        return any(row["start_frame"] < frame < row["end_frame"] for row in inserts)

    boundaries = [0]
    for frame in sentence_starts:
        gap = frame - boundaries[-1]
        if total - frame < 2 * FPS:
            continue
        if gap >= (2 * FPS if covered(frame) else 6 * FPS):
            boundaries.append(frame)
    close = min(1.32, max(1.12, 0.5 / face["w"]))
    zoom = {"wide": 1.0, "mid": round(1 + (close - 1) / 2, 3), "close": round(close, 3)}
    cycle = (
        ["wide", "close"]
        if close < 1.2
        else ["wide", "mid", "close", "mid", "wide", "close"]
    )
    shots = []
    previous = None
    turn = 0
    for index, frame in enumerate(boundaries):
        if index == 0:
            level = "wide" if close < 1.2 or face["w"] > 0.38 else "mid"
        else:
            level = cycle[turn % len(cycle)]
            turn += 1
            if level == previous:
                level = cycle[turn % len(cycle)]
                turn += 1
        previous = level
        z = zoom[level]
        w, h = width / z, height / z
        x0 = min(width - w, max(0.0, face["x"] * width - 0.5 * w))
        y0 = min(height - h, max(0.0, face["y"] * height - face["y"] * h))
        shots.append(
            {
                "level": level,
                "z": z,
                "x": round(x0 * z),
                "y": round(y0 * z),
                "start_frame": frame,
                "end_frame": boundaries[index + 1]
                if index + 1 < len(boundaries)
                else total,
            }
        )

    sfx: list[dict[str, Any]] = []
    meta: dict[str, dict[str, float]] = {}
    for want in sorted(sounds, key=lambda row: (-row["pri"], row["t"])):
        tight = want["kind"] == "type"
        if any(abs(row["hit"] - want["t"]) < (0.22 if tight else 0.45) for row in sfx):
            continue
        name, peak = _SFX[want["kind"]]
        path = _SOUNDS / name
        if not path.is_file():
            continue
        info = meta.setdefault(name, _wav(path))
        begin = (
            want["t"]
            if want["kind"] in ("enter-big", "enter", "type")
            else want["t"] - info["transient"]
        )
        sfx.append(
            {
                "file": name,
                "kind": want["kind"],
                "hit": round(want["t"], 3),
                "start": round(max(0.0, begin), 3),
                "gain": round(10 ** ((peak - info["peak_db"]) / 20), 4),
            }
        )
    sfx.sort(key=lambda row: row["start"])
    return {
        "schema": SCHEMA,
        "source": str(source),
        "ffmpeg": ffmpeg,
        "fps": FPS,
        "size": [width, height],
        "duration": duration,
        "total_frames": total,
        "face": face,
        "shots": shots,
        "inserts": inserts,
        "sfx": sfx,
        "music": {
            "title": _MUSIC[0],
            "path": str(
                Path(settings.video_editing_tasks_dir) / "_template-audio" / _MUSIC[1]
            ),
            "sha256": _MUSIC[2],
        },
        "fonts": {
            "__CAP__": str(library / "assets/fonts" / _CAPTION_FONT),
            "__LABEL__": str(library / "assets/fonts" / _LABEL_FONT),
            "__NUM__": str(_NUMBER_FONT),
        },
        "inputs": {"fps": FPS, "captions": captions, "events": events},
    }


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed program, generated arguments
        arguments, capture_output=True, text=True, check=False
    )


def _layer(config: dict[str, Any], work: Path) -> dict[str, int]:
    """Transparent text frames; a frame equal to an earlier one is linked."""
    from playwright.sync_api import sync_playwright

    fonts = {key: Path(value) for key, value in config["fonts"].items()}
    page_text = (HERE / "layer.html").read_text("utf-8")
    for key, path in fonts.items():
        if not path.is_file():
            raise ValueError(f"金句口播缺少字体：{path.name}")
        page_text = page_text.replace(key, path.as_uri())
    page_file = work / "layer.html"
    page_file.write_text(page_text, "utf-8")
    frames = work / "frames"
    frames.mkdir()
    shots = 0
    with sync_playwright() as play:
        browser = play.chromium.launch(
            headless=True,
            args=[
                "--allow-file-access-from-files",
                "--disable-gpu",
                "--font-render-hinting=none",
            ],
        )
        try:
            page = browser.new_page(
                viewport={"width": 1080, "height": 1920}, device_scale_factor=1
            )
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(page_file.as_uri())
            page.evaluate("(inputs) => window.init(inputs)", config["inputs"])
            seen: dict[str, Path] = {}
            last_signature, last_file = None, None
            for frame in range(config["total_frames"]):
                signature = page.evaluate(f"window.renderFrame({frame})")
                target = frames / f"{frame:05d}.png"
                reuse = (
                    last_file if signature == last_signature else seen.get(signature)
                )
                if reuse is not None:
                    try:
                        os.link(reuse, target)
                    except OSError:
                        shutil.copyfile(reuse, target)
                else:
                    page.screenshot(
                        path=str(target),
                        omit_background=True,
                        clip={"x": 0, "y": 0, "width": 1080, "height": 1920},
                    )
                    shots += 1
                    if len(signature) < 4000:
                        seen[signature] = target
                last_signature, last_file = signature, reuse or target
            if errors:
                raise ValueError("金句口播文字层出错：" + errors[0][:200])
        finally:
            browser.close()
    return {"frames": config["total_frames"], "screenshots": shots}


def _loudness(ffmpeg: str, path: Path, before: list[str]) -> float | None:
    result = _run(
        [ffmpeg, "-hide_banner", "-nostdin", *before, "-i", str(path), "-vn"]
        + ["-af", "ebur128", "-f", "null", "-"]
    )
    found = re.findall(r"I:\s+(-?[\d.]+) LUFS", result.stderr)
    return float(found[-1]) if found else None


def render_mp4(config: dict[str, Any], output_dir: str | Path) -> Path:
    if config.get("schema") != SCHEMA:
        raise ValueError("Unknown 金句口播 render input")
    ffmpeg = config["ffmpeg"]
    source = Path(config["source"])
    for item in config["inserts"]:
        if item.get("sha256") and _digest(Path(item["path"])) != item["sha256"]:
            raise ValueError("源素材发生变化，请重新选择并编排。")
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    work = output / "work"
    work.mkdir()
    layer = _layer(config, work)

    fps, (width, height) = config["fps"], config["size"]
    total, duration = config["total_frames"], config["duration"]
    even = lambda value: 2 * round(value / 2)  # noqa: E731
    graph: list[str] = []
    shots = config["shots"]
    graph.append(
        f"[0:v]fps={fps},scale={width}:{height},setsar=1,"
        f"split={len(shots)}" + "".join(f"[v{i}]" for i in range(len(shots)))
    )
    for i, shot in enumerate(shots):
        sw, sh = even(width * shot["z"]), even(height * shot["z"])
        graph.append(
            f"[v{i}]trim=start_frame={shot['start_frame']}:"
            f"end_frame={shot['end_frame']},setpts=PTS-STARTPTS,"
            f"scale={sw}:{sh}:flags=bicubic,"
            f"crop={width}:{height}:{min(shot['x'], sw - width)}:"
            f"{min(shot['y'], sh - height)},setsar=1[s{i}]"
        )
    graph.append(
        "".join(f"[s{i}]" for i in range(len(shots)))
        + f"concat=n={len(shots)}:v=1:a=0,fps={fps},"
        f"tpad=stop_mode=clone:stop_duration=2,trim=end_frame={total},"
        "setpts=PTS-STARTPTS[base]"
    )
    arguments = [ffmpeg, "-y", "-hide_banner", "-nostdin", "-loglevel", "error"]
    arguments += ["-i", str(source)]
    arguments += ["-framerate", str(fps), "-i", str(work / "frames" / "%05d.png")]
    sfx = config["sfx"]
    for i, sound in enumerate(sfx):
        arguments += ["-i", str(_SOUNDS / sound["file"])]
        graph.append(
            f"[{i + 2}:a]aresample=48000,"
            "aformat=sample_rates=48000:channel_layouts=stereo,"
            f"volume={sound['gain']},"
            f"adelay={round(sound['start'] * 1000)}:all=1[x{i}]"
        )
    last = "base"
    for j, item in enumerate(config["inserts"]):
        index = 2 + len(sfx) + j
        count = item["end_frame"] - item["start_frame"]
        if item["video"]:
            arguments += ["-t", str(count / fps + 1), "-i", item["path"]]
        else:
            arguments += ["-loop", "1", "-framerate", str(fps)]
            arguments += ["-t", str(count / fps + 0.2), "-i", item["path"]]
        bw, bh = (width, height) if item["video"] else (width * 2, height * 2)
        cover = f"scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh}"
        chain = f"[{index}:v]fps={fps}," if item["video"] else f"[{index}:v]"
        if item["fit"] == "cover":
            chain += cover
        else:
            sigma = 24 if item["video"] else 48
            graph.append(f"{chain}split[q{j}a][q{j}b]")
            graph.append(
                f"[q{j}a]{cover},gblur=sigma={sigma},eq=brightness=-0.07[q{j}bg]"
            )
            graph.append(f"[q{j}b]scale={bw}:-2[q{j}fg]")
            chain = f"[q{j}bg][q{j}fg]overlay=(W-w)/2:(H-h)/2"
        if not item["video"]:
            chain += (
                f",zoompan=z='1+0.05*on/{count}':x='iw/2-(iw/zoom/2)':"
                f"y='ih/2-(ih/zoom/2)':d=1:s={width}x{height}:fps={fps}"
            )
        graph.append(
            f"{chain},trim=end_frame={count},"
            f"setpts=PTS-STARTPTS+{item['start_frame']}/({fps}*TB),"
            f"setsar=1,format=yuv420p[b{j}]"
        )
        begin = item["start_frame"] / fps - 0.001
        finish = (item["end_frame"] - 1) / fps + 0.001
        graph.append(
            f"[{last}][b{j}]overlay=0:0:"
            f"enable='between(t,{begin:.3f},{finish:.3f})':eof_action=pass[o{j}]"
        )
        last = f"o{j}"
    graph.append(
        f"[{last}][1:v]overlay=0:0:format=auto:eof_action=pass,format=yuv420p[vout]"
    )
    graph.append(
        "[0:a]aresample=48000,aformat=sample_rates=48000:channel_layouts=stereo[voice]"
    )
    voice, bed, mixed = "[voice]", "", len(sfx) + 1
    music = None
    track = Path(config["music"]["path"])
    if (
        track.is_file()
        and not track.is_symlink()
        and _digest(track) == config["music"]["sha256"]
    ):
        speech = _loudness(ffmpeg, source, [])
        level = _loudness(ffmpeg, track, ["-ss", str(_MUSIC[3]), "-t", "60"])
        if speech is not None and level is not None and math.isfinite(speech):
            gain = round(10 ** ((speech - _MUSIC_BELOW_LU - level) / 20), 4)
            index = 2 + len(sfx) + len(config["inserts"])
            arguments += ["-stream_loop", "-1", "-ss", str(_MUSIC[3])]
            arguments += ["-t", str(duration + 0.5), "-i", str(track)]
            graph.append("[voice]asplit[voice1][vkey]")
            graph.append(
                f"[{index}:a]aresample=48000,"
                "aformat=sample_rates=48000:channel_layouts=stereo,"
                f"volume={gain},afade=t=in:d=0.4,"
                f"afade=t=out:st={max(0.0, duration - 1.2):.2f}:d=1.2[mraw]"
            )
            graph.append(
                "[mraw][vkey]sidechaincompress=threshold=0.02:ratio=4:"
                "attack=15:release=400[mduck]"
            )
            voice, bed, mixed = "[voice1]", "[mduck]", mixed + 1
            music = {"title": _MUSIC[0], "sha256": config["music"]["sha256"]}
    graph.append(
        voice
        + bed
        + "".join(f"[x{i}]" for i in range(len(sfx)))
        + f"amix=inputs={mixed}:normalize=0:duration=first,"
        "loudnorm=I=-16:TP=-1.5:LRA=11,"
        "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
        f"apad,atrim=duration={total / fps:.3f}[aout]"
    )
    script = work / "filter.txt"
    script.write_text(";\n".join(graph), "utf-8")
    final = output / "final.mp4"
    arguments += ["-filter_complex_script", str(script)]
    arguments += ["-map", "[vout]", "-map", "[aout]"]
    arguments += ["-c:v", "libx264", "-preset", "medium", "-crf", "18"]
    arguments += ["-pix_fmt", "yuv420p", "-r", str(fps)]
    arguments += ["-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart"]
    arguments += [str(final)]
    result = _run(arguments)
    if result.returncode != 0 or not final.is_file():
        raise ValueError("金句口播合成失败：" + result.stderr[-600:])
    shutil.rmtree(work, ignore_errors=True)
    receipt = {
        "schema": SCHEMA,
        "frames": total,
        "fps": fps,
        "size": [width, height],
        "final_sha256": _digest(final),
        "original_audio": True,
        "text_layer": layer,
        "shots": len(shots),
        "sounds": len(sfx),
        "music": music,
        "materials": [
            {
                key: item[key]
                for key in ("asset_id", "sha256", "start_frame", "end_frame")
            }
            for item in config["inserts"]
        ],
    }
    (output / "render-receipt.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    return final
