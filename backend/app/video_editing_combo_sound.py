"""Mix platform-synthesised sounds onto a validated combination-template cut.

The native mix is produced by the byte-pinned original runtime, which can only
play library assets. Combination templates replace unlicensed library cues by
own-made CC0 sounds (``audio-plan.json`` ``own_fx``, timed by the same word
bindings as the original cue). This step adds those cues to the delivered audio
with FFmpeg; the video stream is copied unchanged.
"""

from __future__ import annotations

import json
import math
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .config import Settings
from .motion_library import read_json, sha256
from .video_editing_sfx_rights import own_assets, own_file

COMBO_SOUND_VERSION = "tengli.combo-own-sfx/2"
# Short-video delivery loudness (EBU R128 integrated / true peak).
TARGET_LUFS = -16.0
TARGET_TRUE_PEAK = -1.5
_OWN_PEAK_DBFS = 20 * math.log10(0.89)  # generate_own_sfx normalises to 0.89
_MAX_CUES = 120


def own_cues(root: Path) -> list[dict[str, Any]]:
    path = root / "audio-plan.json"
    if not path.is_file():
        return []
    cues = read_json(path).get("own_fx") or []
    if len(cues) > _MAX_CUES:
        raise ValueError("Too many own sound cues")
    for cue in cues:
        row = own_assets()[cue["asset_id"]]
        if cue["asset_sha256"] != row["sha256"]:
            raise ValueError("Own sound identity changed")
        if not (
            float(cue["anchor_seconds"]) >= 0 and -60 <= cue["target_peak_dbfs"] <= 0
        ):
            raise ValueError("Own sound cue out of range")
    return cues


def filter_graph(cues: list[dict[str, Any]]) -> str:
    loudness = f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TRUE_PEAK}:LRA=11"
    if not cues:
        return f"[0:a]{loudness}[mix]"
    parts = []
    for index, cue in enumerate(cues, start=1):
        gain = float(cue["target_peak_dbfs"]) - _OWN_PEAK_DBFS
        delay = max(0, round(float(cue["anchor_seconds"]) * 1000))
        parts.append(
            f"[{index}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
            f"volume={gain:.2f}dB,adelay={delay}|{delay}[c{index}]"
        )
    inputs = "[0:a]" + "".join(f"[c{i}]" for i in range(1, len(cues) + 1))
    parts.append(
        f"{inputs}amix=inputs={len(cues) + 1}:duration=first:normalize=0,"
        f"{loudness}[mix]"
    )
    return ";".join(parts)


def _duration(settings: Settings, path: Path) -> float:
    ffprobe = getattr(settings, "video_editing_ffprobe", None) or "ffprobe"
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        check=True,
        timeout=120,
    )
    return float(json.loads(result.stdout)["format"]["duration"])


def picture_rows(root: Path) -> list[dict[str, Any]]:
    from .video_editing_combo_templates import COMBO_PICTURE_INSERTS

    path = root / COMBO_PICTURE_INSERTS
    if not path.is_file():
        return []
    rows = read_json(path).get("inserts") or []
    for row in rows:
        if sha256(Path(row["path"])) != row["sha256"]:
            raise ValueError("Picture insert source changed")
        if not 0 <= row["start_seconds"] < row["end_seconds"]:
            raise ValueError("Picture insert window invalid")
    return rows


def _frame(settings: Settings, path: Path) -> tuple[int, int]:
    ffprobe = getattr(settings, "video_editing_ffprobe", None) or "ffprobe"
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        check=True,
        timeout=120,
    )
    stream = json.loads(result.stdout)["streams"][0]
    return int(stream["width"]), int(stream["height"])


def picture_graph(
    pictures: list[dict[str, Any]], first_input: int, width: int, height: int
) -> str:
    """Card above the caption lane: white edge, fade in/out, slight settle."""
    if not pictures:
        return "[0:v]null[vout]"
    box_w, box_h = round(width * 0.84) // 2 * 2, round(height * 0.56) // 2 * 2
    edge = max(4, round(width * 0.008))
    top = round(height * 0.09)
    parts, label = [], "[0:v]"
    for i, row in enumerate(pictures):
        k = first_input + i
        a, b = row["start_seconds"], row["end_seconds"]
        fade = 0.18
        parts.append(
            f"[{k}:v]scale=w={box_w - 2 * edge}:h={box_h - 2 * edge}:"
            "force_original_aspect_ratio=decrease,"
            f"pad=iw+{2 * edge}:ih+{2 * edge}:{edge}:{edge}:color=white,"
            "format=rgba,"
            f"fade=t=in:st={a:.3f}:d={fade}:alpha=1,"
            f"fade=t=out:st={max(a, b - fade):.3f}:d={fade}:alpha=1[p{i}]"
        )
        out = f"[v{i}]"
        parts.append(
            f"{label}[p{i}]overlay=x=(W-w)/2:y={top}:"
            f"enable='between(t,{a:.3f},{b:.3f})'{out}"
        )
        label = out
    parts.append(f"{label}null[vout]")
    return ";".join(parts)


def mix_own_sounds(
    final: Path,
    root: Path,
    validation: dict[str, Any],
    settings: Settings,
    guard: Callable[[], None],
    run: Callable[[list[str], Path, Settings, Callable[[], None], str], Path],
) -> tuple[Path, dict[str, Any]]:
    cues = own_cues(root)
    pictures = picture_rows(root)
    swipe = own_assets()["own-swipe"]
    cues = [
        *cues,
        *(
            {
                "asset_id": "own-swipe",
                "asset_sha256": swipe["sha256"],
                "anchor_seconds": row["start_seconds"],
                "target_peak_dbfs": -24.0,
            }
            for row in pictures
        ),
    ]
    output = final.with_name(final.stem + "-own-sfx.mp4")
    arguments = [settings.video_editing_ffmpeg, "-nostdin", "-y", "-i", str(final)]
    for cue in cues:
        arguments += ["-i", str(own_file(cue["asset_id"]))]
    first_picture = 1 + len(cues)
    total = _duration(settings, final)
    for row in pictures:
        arguments += ["-loop", "1", "-t", f"{total:.3f}", "-i", row["path"]]
    width, height = _frame(settings, final)
    video = (
        ["-map", "0:v", "-c:v", "copy"]
        if not pictures
        else [
            "-map",
            "[vout]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
        ]
    )
    graph = filter_graph(cues)
    if pictures:
        graph += ";" + picture_graph(pictures, first_picture, width, height)
    arguments += [
        "-filter_complex",
        graph,
        *video,
        "-map",
        "[mix]",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        "48000",
        "-movflags",
        "+faststart",
        str(output),
    ]
    run(arguments, root, settings, guard, "combo_own_sfx")
    before, after = _duration(settings, final), _duration(settings, output)
    if abs(before - after) > 0.1:
        raise ValueError("Own sound mix changed the delivery duration")
    receipt = {
        "version": COMBO_SOUND_VERSION,
        "base_sha256": validation["sha256"],
        "sha256": sha256(output),
        "cues": [
            {
                key: cue[key]
                for key in (
                    "asset_id",
                    "replaces_asset_id",
                    "group_id",
                    "anchor_seconds",
                )
                if key in cue
            }
            for cue in cues
        ],
        "picture_inserts": [
            {
                key: row[key]
                for key in ("material_id", "start_seconds", "end_seconds", "sentence")
            }
            for row in pictures
        ],
        "license": "CC0-1.0",
        "loudness": {"integrated_lufs": TARGET_LUFS, "true_peak_db": TARGET_TRUE_PEAK},
    }
    (root / "own-sfx-receipt.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    return output, {
        **validation,
        "sha256": receipt["sha256"],
        "own_sound_mix": {k: receipt[k] for k in ("version", "base_sha256", "license")}
        | {"cue_count": len(cues)},
    }
