"""Supplement pictures for templates without a native picture slot (12-12).

Every template accepts supplement material. Templates with their own picture
slots place it through planning; the others (apple-minimal, bihuo-34/36, the
motion-library styles such as the paper typewriter) used to drop it, and the
editor greyed the material step out. Here each added image or clip appears as
a picture-in-picture card while its sentence is spoken, after the unchanged
template render (the same post-process position as MG):

* time: the sentence the material is about (``alignment_input``: AI and stock
  pictures carry their sentence, uploads their name and description); a
  material without a match takes the next free sentence, spread over the
  video; 2.0-4.5 s on screen, never two at once, not over the first 0.6 s;
* space: centred, up to 68 % of the frame width, in the upper part of the
  frame, clear of the measured face where there is room and always above
  the caption band; it rises into place while fading in;
* clock: frame count, duration and the audio stream are unchanged.

Any failure keeps the clean render and records why: pictures never fail a cut.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from fractions import Fraction
from pathlib import Path
from typing import Any

VERSION = "supplement-pictures/1"
MIN_MS, MAX_MS, GAP_MS, LEAD_MS = 2000, 4500, 400, 600
CARD_WIDTH = 0.68  # of the frame width
CARD_MAX_HEIGHT = 0.36  # of the frame height
# Lowest card edge (of the frame height): unmeasured layouts keep clear of the
# lower band where every template draws captions; with the template's
# recorded layer boxes (captions, cards) those are avoided exactly instead.
CAPTION_TOP, MEASURED_BOTTOM = 0.69, 0.86
TOP_MARGIN = 0.08
FACE_GAP = 20
MIN_SCALE = 0.6
BORDER, RADIUS, FADE = 12, 34, 0.18
PREFIX = "material-"
Box = tuple[int, int, int, int]


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def plan_pictures(
    transcript: Any, assets: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    """Timed picture cues for the selected supplement materials, or None."""
    from .video_editing_material_alignment import alignment_input

    cards = [
        {"id": key, **value}
        for key, value in sorted(assets.items())
        if key.startswith(PREFIX)
        and value.get("kind") in {"image", "video"}
        and value.get("path")
    ]
    if not cards or not transcript.tokens:
        return None
    alignment = alignment_input(
        transcript,
        [
            {
                key: card.get(key)
                for key in ("id", "kind", "sha256", "semantic_use", "viewed_identity")
            }
            for card in cards
        ],
    )
    clocks = {token.id: token for token in transcript.tokens}
    duration = transcript.duration_ms
    sentences = [
        (clocks[row["first_token_id"]].start_ms, clocks[row["last_token_id"]].end_ms)
        for row in alignment["sentences"]
    ]
    by_id = {card["id"]: card for card in cards}
    taken: list[tuple[int, int]] = []

    def window(start: int, end: int) -> tuple[int, int] | None:
        """The sentence's time on screen; it ends early for a later card."""
        start = max(start, LEAD_MS)
        if any(a - GAP_MS < start < b + GAP_MS for a, b in taken):
            return None
        end = min(max(end, start + MIN_MS), start + MAX_MS, duration - 200)
        for a, _ in taken:
            if a >= start:
                end = min(end, a - GAP_MS)
        if end - start < MIN_MS * 0.75:
            return None
        return start, end

    cues: list[dict[str, Any]] = []
    unmatched: list[str] = []
    rows = sorted(
        alignment["materials"],
        key=lambda row: -(row["candidates"][0]["score"] if row["candidates"] else 0),
    )
    for row in rows:
        placed = None
        for candidate in row["candidates"] if row["status"] != "unmatched" else []:
            placed = window(
                clocks[candidate["first_token_id"]].start_ms,
                clocks[candidate["last_token_id"]].end_ms,
            )
            if placed:
                break
        if placed is None:
            unmatched.append(row["material_id"])
            continue
        taken.append(placed)
        cues.append(
            {"material_id": row["material_id"], "matched": True, "window": placed}
        )
    # Materials without a matching sentence: spread over the free sentences.
    if unmatched and sentences:
        step = max(1, len(sentences) // (len(unmatched) + 1))
        order = list(range(step, len(sentences))) + list(range(0, step))
        for material_id in unmatched:
            placed = None
            while order and placed is None:
                start, end = sentences[order.pop(0)]
                placed = window(start, end)
                if placed:
                    for _ in range(min(step - 1, len(order))):
                        order.pop(0)
            if placed is None:
                continue
            taken.append(placed)
            cues.append(
                {"material_id": material_id, "matched": False, "window": placed}
            )
    if not cues:
        return None
    result = []
    for cue in sorted(cues, key=lambda row: row["window"][0]):
        card = by_id[cue["material_id"]]
        result.append(
            {
                "material_id": cue["material_id"],
                "kind": card["kind"],
                "path": card["path"],
                "sha256": card["sha256"],
                "start_ms": cue["window"][0],
                "end_ms": cue["window"][1],
                "matched_sentence": cue["matched"],
            }
        )
    return {"version": VERSION, "cues": result}


def _probe(ffprobe: str, path: Path) -> dict[str, Any]:
    from .mg.overlay import probe

    return probe(ffprobe, path)


def _card(image: Any, width: int, height: int) -> Any:
    """Rounded white-bordered card with a soft shadow, fitted into width×height."""
    from PIL import Image, ImageDraw, ImageFilter

    image = image.convert("RGBA")
    inner_w, inner_h = width - 2 * BORDER, height - 2 * BORDER
    scale = min(inner_w / image.width, inner_h / image.height)
    size = (max(2, round(image.width * scale)), max(2, round(image.height * scale)))
    image = image.resize(size, Image.Resampling.LANCZOS)
    card_w, card_h = size[0] + 2 * BORDER, size[1] + 2 * BORDER
    pad = 28
    canvas = Image.new("RGBA", (card_w + 2 * pad, card_h + 2 * pad), (0, 0, 0, 0))
    shadow = Image.new("L", canvas.size, 0)
    ImageDraw.Draw(shadow).rounded_rectangle(
        (pad, pad + 8, pad + card_w, pad + card_h + 8), RADIUS, fill=110
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(14))
    canvas.paste((0, 0, 0, 255), (0, 0), shadow)
    frame = Image.new("RGBA", (card_w, card_h), (255, 255, 255, 255))
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, size[0] - 1, size[1] - 1), max(4, RADIUS - BORDER), fill=255
    )
    frame.paste(image, (BORDER, BORDER), mask)
    outer = Image.new("L", (card_w, card_h), 0)
    ImageDraw.Draw(outer).rounded_rectangle(
        (0, 0, card_w - 1, card_h - 1), RADIUS, fill=255
    )
    canvas.paste(frame, (pad, pad), outer)
    return canvas


def _first_frame(ffmpeg: str, path: Path, target: Path) -> Path:
    subprocess.run(
        [ffmpeg, "-v", "error", "-y", "-i", str(path), "-frames:v", "1", str(target)],
        check=True,
        capture_output=True,
        timeout=120,
    )
    return target


def _overlaps(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _place(
    card_w: int,
    card_h: int,
    size: tuple[int, int],
    blocked: list[Box],
    bottom: float = 0.69,
) -> tuple[int, float]:
    """(top, scale) of a centred card: the largest free band above or below
    the measured face, between the top margin and the caption band; the card
    shrinks to fit (never below MIN_SCALE). Without room it keeps the face's
    upper part clear and sits on the caption band's edge."""
    width, height = size
    first, last = round(height * TOP_MARGIN), round(height * bottom)
    left, right = (width - card_w) // 2, (width + card_w) // 2
    # The card may cover the lowest part of a face box (its chin padding).
    blocked = [(x0, y0, x1, y1 - round((y1 - y0) * 0.12)) for x0, y0, x1, y1 in blocked]
    spans = sorted(
        (max(first, face[1]), min(last, face[3]))
        for face in blocked
        if face[0] < right and left < face[2] and face[1] < last and face[3] > first
    )
    free, cursor = [], first
    for a, b in spans:
        if a - cursor > 0:
            free.append((cursor, a))
        cursor = max(cursor, b)
    if last - cursor > 0:
        free.append((cursor, last))
    best = max(free, key=lambda band: band[1] - band[0], default=None)
    if best is not None:
        room = best[1] - best[0] - 2 * FACE_GAP
        scale = min(1.0, room / card_h)
        if scale >= MIN_SCALE:
            shown = round(card_h * scale)
            # Upper band: close to the face; lower band: just under the face.
            top = best[1] - FACE_GAP - shown if best[0] == first else best[0] + FACE_GAP
            return max(first, top), scale
    scale = MIN_SCALE
    return max(first, last - round(card_h * scale)), scale


def apply_supplement_pictures(
    payload: dict[str, Any],
    output: Path,
    final: Path,
    *,
    ffmpeg: str | None = None,
    ffprobe: str | None = None,
) -> dict[str, Any] | None:
    """Overlay ``payload['supplement_pictures']`` onto ``final`` in place."""
    request = payload.get("supplement_pictures")
    if not request or not request.get("cues"):
        return None
    started = time.monotonic()
    ffmpeg = ffmpeg or request.get("ffmpeg") or "ffmpeg"
    ffprobe = ffprobe or request.get("ffprobe") or "ffprobe"
    receipt: dict[str, Any] = {
        "version": VERSION,
        "requested": len(request["cues"]),
        "applied": [],
        "warnings": [],
    }
    work = output / "picture-work"
    try:
        from PIL import Image

        from .mg.overlay import faces, load_timeline, occupancy

        info = _probe(ffprobe, final)
        timeline = load_timeline(output)
        frames_scale = (
            len(timeline) / info["frames"] if timeline and info["frames"] else 1.0
        )
        size = (info["width"], info["height"])
        rate: Fraction = info["rate"]
        receipt["video"] = {
            "fps": f"{rate.numerator}/{rate.denominator}",
            "width": size[0],
            "height": size[1],
            "base_sha256": _sha(final),
        }
        work.mkdir(parents=True, exist_ok=True)
        planned = []
        for index, cue in enumerate(request["cues"]):
            source = Path(cue["path"])
            if not source.is_file() or _sha(source) != cue["sha256"]:
                receipt["warnings"].append(f"{cue['material_id']}:changed")
                continue
            start = cue["start_ms"] / 1000
            end = min(cue["end_ms"], info["duration_ms"] - 100) / 1000
            if end - start < 1.0:
                receipt["warnings"].append(f"{cue['material_id']}:too_short")
                continue
            still = (
                source
                if cue["kind"] == "image"
                else _first_frame(ffmpeg, source, work / f"first{index:02d}.png")
            )
            with Image.open(still) as opened:
                aspect = opened.width / max(1, opened.height)
            box_w = round(size[0] * CARD_WIDTH)
            box_h = min(round(size[1] * CARD_MAX_HEIGHT), round(box_w / aspect))
            box_w = min(box_w, round(box_h * aspect))
            found = faces(
                ffmpeg, final, [start + 0.1, (start + end) / 2, end - 0.1], size
            )
            layers = occupancy(
                timeline,
                round(start * info["fps"]),
                min(info["frames"] - 1, round(end * info["fps"])),
                frames_scale,
            )
            top, scale = _place(
                box_w,
                box_h,
                size,
                [*found, *layers["boxes"]],
                MEASURED_BOTTOM if layers["known"] else CAPTION_TOP,
            )
            box_w, box_h = round(box_w * scale), round(box_h * scale)
            center = (size[0] // 2, top + box_h // 2)
            entry: dict[str, Any] = {
                **cue,
                "start": start,
                "end": end,
                "box": [box_w, box_h],
                "center": list(center),
                "face_avoided": bool(found),
                "layers_measured": bool(layers["known"]),
            }
            if cue["kind"] == "image":
                with Image.open(source) as opened:
                    card = _card(opened, box_w, box_h)
                path = work / f"card{index:02d}.png"
                card.save(path)
                entry["card"] = str(path)
            planned.append(entry)
        if not planned:
            receipt["status"] = "nothing_to_apply"
            return receipt
        target = output / ".pictures-final.mp4"
        _composite(ffmpeg, final, planned, rate, target)
        after = _probe(ffprobe, target)
        if (
            after["frames"] != info["frames"]
            or abs(after["duration_ms"] - info["duration_ms"]) > 80
        ):
            target.unlink(missing_ok=True)
            raise ValueError("Picture overlay changed the clock")
        os.replace(target, final)
        receipt["final_sha256"] = _sha(final)
        receipt["applied"] = [
            {
                key: row[key]
                for key in (
                    "material_id",
                    "kind",
                    "start_ms",
                    "end_ms",
                    "matched_sentence",
                    "box",
                    "center",
                    "face_avoided",
                    "layers_measured",
                )
            }
            for row in planned
        ]
        receipt["status"] = "applied"
    except Exception as error:  # noqa: BLE001 — keep the clean render
        receipt["status"] = "failed"
        receipt["error"] = f"{type(error).__name__}: {str(error)[:300]}"
    finally:
        receipt["seconds"] = round(time.monotonic() - started, 2)
        for path in work.glob("*") if work.exists() else []:
            path.unlink(missing_ok=True)
        if work.exists():
            work.rmdir()
    return receipt


def _composite(
    ffmpeg: str,
    final: Path,
    planned: list[dict[str, Any]],
    rate: Fraction,
    target: Path,
) -> None:
    fps = f"{rate.numerator}/{rate.denominator}"
    command = [ffmpeg, "-v", "error", "-y", "-i", str(final)]
    graph, label = [], "0:v"
    for index, cue in enumerate(planned, start=1):
        length = cue["end"] - cue["start"]
        if cue["kind"] == "image":
            command += ["-loop", "1", "-framerate", fps, "-t", f"{length:.3f}"]
            command += ["-i", cue["card"]]
            prepare = f"[{index}:v]format=rgba"
        else:
            command += ["-t", f"{length:.3f}", "-i", cue["path"]]
            width, height = cue["box"]
            inner_w, inner_h = width - 2 * BORDER, height - 2 * BORDER
            prepare = (
                f"[{index}:v]fps={fps},scale={inner_w}:{inner_h}:"
                "force_original_aspect_ratio=decrease:force_divisible_by=2,"
                f"pad=iw+{2 * BORDER}:ih+{2 * BORDER}:{BORDER}:{BORDER}:white,"
                "format=rgba"
            )
        out_at = max(0.0, length - FADE)
        graph.append(
            f"{prepare},"
            f"fade=t=in:st=0:d={FADE}:alpha=1,"
            f"fade=t=out:st={out_at:.3f}:d={FADE}:alpha=1,"
            f"setpts=PTS-STARTPTS+{cue['start']:.6f}/TB[p{index}]"
        )
        cx, cy = cue["center"]
        # Rises 36 px into place over the first 0.24 s while fading in.
        rise = f"36*max(0,1-(t-{cue['start']:.6f})/0.24)"
        graph.append(
            f"[{label}][p{index}]overlay=x='{cx}-overlay_w/2':y='{cy}-overlay_h/2+{rise}':"
            f"eof_action=pass:eval=frame:"
            f"enable='between(t,{cue['start']:.6f},{cue['end']:.6f})'[v{index}]"
        )
        label = f"v{index}"
    command += [
        "-filter_complex",
        ";".join(graph),
        "-map",
        f"[{label}]",
        "-map",
        "0:a?",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-r",
        fps,
        "-c:a",
        "copy",
        "-movflags",
        "+faststart",
        str(target),
    ]
    subprocess.run(command, check=True, capture_output=True, timeout=1800)


def record(receipt_path: Path, pictures: dict[str, Any] | None) -> None:
    """Add the picture receipt (and the new final digest) to a render receipt."""
    if pictures is None:
        return
    value = json.loads(receipt_path.read_text("utf-8"))
    value["supplement_pictures"] = pictures
    if pictures.get("status") == "applied":
        value["final_sha256"] = pictures["final_sha256"]
    receipt_path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )


def _request(
    transcript: Any, assets: dict[str, dict[str, Any]], settings: Any
) -> dict[str, Any] | None:
    planned = plan_pictures(transcript, assets)
    if planned is None:
        return None
    return {
        **planned,
        "ffmpeg": settings.video_editing_ffmpeg,
        "ffprobe": settings.video_editing_ffprobe,
    }


def suite_request(
    template_id: str,
    transcript: Any,
    assets: dict[str, dict[str, Any]],
    settings: Any,
) -> dict[str, Any] | None:
    """Pictures for a full-suite template without its own picture slot."""
    from .bihuo_suite.registry import definition
    from .bihuo_suite.video_materials import capabilities

    if "images" in capabilities(definition(template_id)):
        return None  # the template places the pictures itself
    return _request(transcript, assets, settings)


def native_request(
    native_plan: dict[str, Any], transcript: Any, settings: Any
) -> dict[str, Any] | None:
    """Pictures for a motion-library style that only organises speech.

    Material a planned scene already shows is left to that scene.
    """
    from .video_editing_template_styles import STYLES

    template_id = str((native_plan.get("recipes") or {}).get("overlay_template_id"))
    if (STYLES.get(template_id) or {}).get("material_mode") != "speech":
        return None
    used: set[str] = set()
    for beat in (native_plan.get("semantic") or {}).get("beats") or []:
        used.update(beat.get("asset_ids") or [])
        used.update(anchor.get("asset_id") for anchor in beat.get("native_media") or [])
        for item in beat.get("relation_items") or []:
            used.update(item.get("asset_ids") or [])
    assets = {
        key: value
        for key, value in (native_plan.get("asset_files") or {}).items()
        if key not in used
    }
    return _request(transcript, assets, settings)


def busy_windows(receipt: dict[str, Any] | None) -> list[list[int]]:
    """Applied picture windows (ms), for MG to keep clear of."""
    if not receipt or receipt.get("status") != "applied":
        return []
    return [[row["start_ms"], row["end_ms"]] for row in receipt["applied"]]


def apply_to_delivery(
    final: Path, root: Path, validation: dict[str, Any], request: dict[str, Any]
) -> tuple[Path, dict[str, Any]]:
    """Motion-library delivery: overlay in place and carry the new digest."""
    receipt = apply_supplement_pictures({"supplement_pictures": request}, root, final)
    if receipt is None:
        return final, validation
    (root / "supplement-pictures.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    summary = {
        key: receipt.get(key) for key in ("version", "status", "requested", "error")
    } | {"applied": len(receipt.get("applied") or [])}
    if receipt.get("status") == "applied":
        return final, {
            **validation,
            "sha256": receipt["final_sha256"],
            "supplement_pictures": summary,
        }
    return final, {**validation, "supplement_pictures": summary}
