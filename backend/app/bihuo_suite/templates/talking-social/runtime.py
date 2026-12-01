"""Independent renderer for the portrait talking-head template."""

from bisect import bisect_left, bisect_right
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryFile

import cv2
import numpy as np

from .composition import Composition


SCHEMA = "tengli.talking-social/1"
SIZE = (1080, 1920)
FPS = 25
SECTION_LABEL = re.compile(r"^(第[一二三四五六七八九十0-9]+[步点项条]?|例如|比如|接下来|再看|最后)$")
MIN_SECTION_GAP = 0.54


def _caption_rows(resolved, duration):
    tokens = resolved.get("tokens", [])
    positions = {token["id"]: index for index, token in enumerate(tokens)}
    rows = []
    for cue in resolved.get("captions", []):
        start, end = map(float, cue["time"])
        if not 0 <= start < end <= duration + 0.05:
            raise ValueError("Caption does not fit the source clock")
        raw_lines = cue.get("lines") or [{"text": cue["text"]}]
        first = positions.get(cue.get("first_token_id"))
        token_boundaries = {}
        if first is not None:
            offset = 0
            for token in tokens[first:positions[cue["last_token_id"]] + 1]:
                token_boundaries[offset] = token["start_ms"] / 1000
                offset += len(token["text"])
        lines = []
        offset = 0
        for line in raw_lines:
            text = line["text"]
            if text.strip():
                onset = token_boundaries.get(offset, start)
                spans = line.get("emphasis_spans", [])
                item = {"text": text, "start": max(start, min(onset, end)), "spans": spans}
                clean = text.strip(" ，。！？；、：,.!?;:")
                if len(raw_lines) == 1 and SECTION_LABEL.fullmatch(clean):
                    item["variant"] = "badge"
                elif len(raw_lines) == 1 and 3 <= len(clean) <= 8 and any(b-a >= 3 for a,b in spans):
                    item["variant"] = "pop"
                lines.append(item)
            offset += len(text)
        if not lines:
            continue
        if len(lines) > 2:
            raise ValueError("Talking Social accepts up to two planned caption lines")
        style = "single"
        if len(lines) == 2:
            # The host chose the semantic emphasis and line breaks. The
            # template only chooses how to hand the reading focus across them.
            style = "relay" if lines[1]["spans"] else "stagger"
        rows.append({"start": start, "end": min(end, duration), "lines": lines, "style": style})
    if not rows:
        raise ValueError("Source-clock captions are required")
    for row, after in zip(rows, rows[1:]):
        row["end"] = min(row["end"], after["start"])
    return rows


def _section_transitions(resolved, duration):
    if duration < 10:
        return []
    chapter_times = sorted({float(row["time"]) for row in resolved.get("chapters", [])
                            if duration * .17 <= float(row["time"]) <= duration * .94})
    if not chapter_times:
        return []
    body = [time for time in chapter_times if duration * .31 <= time <= duration * .76]
    split = min(body, key=lambda t: abs(t - duration * .48)) if body else None
    transitions = []
    if split is not None:
        transitions.append({"start": max(0, split - .63), "end": min(duration, split + .60), "mode": "split"})
    side_cuts = [t for t in chapter_times if split is None or abs(t - split) >= 2.7]
    for cut in dict.fromkeys([side_cuts[0], side_cuts[-1]] if side_cuts else []):
        transitions.append({"start": max(0, cut - .265), "end": min(duration, cut + .102), "mode": "slide"})
    return sorted(transitions, key=lambda row: row["start"])


def _reserve_transitions(shots, transitions):
    regular = []
    for shot in shots:
        conflicts = [cut for cut in transitions if cut["start"] < shot["end"] and cut["end"] > shot["start"]]
        if conflicts:
            first = conflicts[0]
            if first["start"] - shot["start"] < .25:
                continue
            shot = {**shot, "end": first["start"]}
        regular.append(shot)
    return sorted([*regular, *transitions], key=lambda row: row["start"])


def _shots(resolved, captions, duration):
    """Bind circle, push-in, and panel hand-offs to source-clock speech."""
    starts = [row["start"] for row in captions]
    cuts = [(float(point["start"]), float(point["end"])) for field in ("points", "features")
            for point in resolved.get(field, [])]
    if resolved.get("opening_end"):
        intro = float(resolved["opening_end"])
        cuts.append((intro, intro))
    shots = []
    next_free = 0.25
    for cut, spoken_end in sorted(cuts):
        if cut < next_free or cut >= duration - 0.35:
            continue
        index = max(0, bisect_right(starts, cut) - 1)
        if captions[index]["end"] <= cut:
            index += 1
        if index >= len(captions):
            break
        current = captions[index]
        if current["start"] < next_free:
            index = bisect_left(starts, next_free, lo=index + 1)
            if index >= len(captions):
                break
            current = captions[index]
        end = current["end"]
        bound = min(duration, current["start"] + min(8.65, max(2.2, spoken_end - cut + 2.2)))
        for continuation in captions[index + 1:]:
            if continuation["start"] - end > MIN_SECTION_GAP or continuation["end"] > bound:
                break
            end = continuation["end"]
        if end - current["start"] < 0.35:
            continue
        shots.append({"start": current["start"], "end": end, "mode": "circle"})
        zoom_end = min(duration, end + 2.4)
        if zoom_end > end + 0.25:
            shots.append({"start": end, "end": zoom_end, "mode": "zoom"})
        next_free = end + 3.2
    return _reserve_transitions(shots, _section_transitions(resolved, duration))


def _material_windows(resolved, duration):
    windows = []
    for row in resolved.get("materials", []):
        if row["kind"] != "image":
            raise ValueError("The timed-material adapter must prepare video frames")
        start = float(row["start"])
        spoken_end = float(row.get("spoken_span", {}).get("end", row["end"]))
        end = min(duration, float(row["end"]), start + 8.0, max(start + 1.35, spoken_end + .28))
        if not 0 <= start < end:
            raise ValueError("Material window has no time on the source clock")
        windows.append({"asset_id": row["asset_id"], "path": row["path"], "sha256": row["sha256"],
                        "start": start, "end": end})
    if any(first["end"] > second["start"] for first, second in zip(windows, windows[1:])):
        raise ValueError("Material windows overlap")
    return windows


def compile_request(resolved, *, source_path, fonts, creative_options, ffmpeg="ffmpeg", size=SIZE, music="off"):
    source = Path(source_path)
    if tuple(size) != SIZE or not source.is_file():
        raise ValueError("Talking Social needs a readable source and 1080×1920 output")
    duration = float(resolved["duration"])
    if not math.isfinite(duration) or duration < 0.12:
        raise ValueError("Source duration is invalid")
    captions = _caption_rows(resolved, duration)
    options = creative_options or {}
    heading = [str(options.get(role) or resolved.get(role) or "").strip().replace("\n", " ")
               for role in ("title", "subtitle")]
    materials = _material_windows(resolved, duration)
    return {"schema": SCHEMA, "source_path": str(source.resolve()), "source_in": 0,
            "duration": duration, "fps": FPS, "size": list(SIZE), "ffmpeg": str(ffmpeg),
            "fonts": fonts, "heading": heading, "captions": captions, "music": music,
            "shots": _shots(resolved, captions, duration), "materials": materials,
            "actual_image_asset_ids": [row["asset_id"] for row in materials]}


def _probe(ffmpeg, source):
    sibling = Path(ffmpeg).with_name("ffprobe" + Path(ffmpeg).suffix)
    ffprobe = str(sibling) if sibling.is_file() else shutil.which("ffprobe")
    if ffprobe is None:
        raise RuntimeError("ffprobe was not found")
    result = subprocess.check_output([ffprobe, "-v", "error", "-select_streams", "v:0",
                                     "-show_entries", "stream=width,height:stream_side_data=rotation",
                                     "-of", "json", source], encoding="utf-8")
    info = json.loads(result)["streams"][0]
    width, height = info["width"], info["height"]
    rotation = next((row.get("rotation", 0) for row in info.get("side_data_list", [])), 0)
    if int(rotation) % 180 == 90:
        width, height = height, width
    return round(height * 720 / width / 2) * 2


def _diagnostic(log):
    log.seek(0)
    return log.read().decode("utf-8", errors="replace").strip()


def render_frame(config, number, compositor, frame, *, with_geometry=False):
    # The suite's timed-material adapter substitutes the decoded frame at
    # this entry point. Still images retain their original immutable path.
    materials = config.get("materials", [])
    time = number / FPS
    material = next((row for row in materials if row["start"] <= time < row["end"]), None)
    return compositor.render(frame, time, with_geometry=with_geometry, material=material)


def render_mp4(config, output_dir):
    if config["schema"] != SCHEMA or tuple(config["size"]) != SIZE or config["fps"] != FPS:
        raise ValueError("Unexpected Talking Social render contract")
    cv2.setNumThreads(1)
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=False)
    target = directory / "final.mp4"
    temporary = directory / "encoding.mp4"
    ffmpeg, source = config["ffmpeg"], config["source_path"]
    source_in = str(config["source_in"])
    duration = config["duration"]
    frames = round(duration * FPS)
    for material in config.get("materials", []):
        with Path(material["path"]).open("rb") as media:
            if hashlib.file_digest(media, "sha256").hexdigest() != material["sha256"]:
                raise ValueError("Material changed before render")
    height = _probe(ffmpeg, source)
    compositor = Composition(config)
    geometry = []
    source_input = ["-ss", source_in, "-i", source]
    decode = [ffmpeg, "-v", "error", "-nostdin", "-threads", "2", *source_input,
              "-map", "0:v:0", "-an", "-filter_threads", "2", "-vf",
              f"fps={FPS},scale=720:{height},tpad=stop_mode=clone:stop_duration=0.08",
              "-threads:v", "1", "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"]
    encode = [ffmpeg, "-v", "error", "-nostdin", "-f", "rawvideo", "-pix_fmt", "rgb24",
              "-s", "1080x1920", "-framerate", str(FPS), "-i", "pipe:0", *source_input,
              "-map", "0:v:0", "-map", "1:a:0?", "-t", str(duration),
              "-c:v", "libx264", "-threads:v", "3", "-preset", "veryfast", "-crf", "18",
              "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
              str(temporary)]
    with TemporaryFile() as decode_log, TemporaryFile() as encode_log:
        reader = subprocess.Popen(decode, stdout=subprocess.PIPE, stderr=decode_log)
        writer = None
        try:
            writer = subprocess.Popen(encode, stdin=subprocess.PIPE, stderr=encode_log)
            stride = 720 * height * 3
            for number in range(frames):
                data = reader.stdout.read(stride)
                if len(data) != stride:
                    raise RuntimeError("Source video ended before the requested duration. " + _diagnostic(decode_log))
                frame = np.frombuffer(data, dtype=np.uint8).reshape(height, 720, 3)
                if config.get("measure_geometry"):
                    picture, bounds, caption = render_frame(config, number, compositor, frame, with_geometry=True)
                    geometry.append({"frame": number, "presenterAlphaBox": bounds,
                                     "canvas": list(SIZE), "textVisible": caption})
                else:
                    picture = render_frame(config, number, compositor, frame)
                writer.stdin.write(picture.tobytes())
            writer.stdin.close()
            if writer.wait() != 0:
                raise RuntimeError("Portrait encoding failed. " + _diagnostic(encode_log))
        except BrokenPipeError as error:
            raise RuntimeError("Portrait encoder closed its input. " + _diagnostic(encode_log)) from error
        finally:
            for process in (reader, writer):
                if process is not None and process.poll() is None:
                    process.kill()
                    process.wait()
            reader.stdout.close()
            if writer is not None and not writer.stdin.closed:
                writer.stdin.close()
    temporary.rename(target)
    with target.open("rb") as media:
        digest = hashlib.file_digest(media, "sha256").hexdigest()
    receipt = {"schema": SCHEMA, "output_sha256": digest, "duration": duration,
               "frames": frames, "caption_count": len(config["captions"]), "shots": config["shots"]}
    receipt["materials"] = [
        {"asset_id": row["asset_id"], "start": row["start"], "end": row["end"],
         "kind": "video" if row["asset_id"] in config.get("actual_video_asset_ids", []) else "image"}
        for row in config.get("materials", [])
    ]
    (directory / "render-receipt.json").write_text(json.dumps(receipt, indent=2), "utf-8")
    if geometry:
        (directory / "geometry.json").write_text(json.dumps(geometry, indent=2), "utf-8")
    return target
