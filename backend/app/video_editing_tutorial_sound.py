"""Place verified library cues on a recording's final tutorial clock."""

import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .motion_library import inside, read_json, sha256
from .video_editing_pipeline import run
from .video_editing_screen_clicks import detect_screen_clicks
from .video_editing_sfx_rights import own_assets, own_file, playable
from .video_editing_template_audio import SCREEN_CLICK, SoundSlice
from .video_editing_tutorial_plan import frame_at, playback_elapsed_ms

RATE = 48_000
VERSION = "tengli.tutorial-sound/4"


def _cue_wave(
    cue: SoundSlice, root: Path, settings: Any, guard: Callable[[], None]
) -> np.ndarray:
    asset_id, start, duration, target = cue
    if asset_id in own_assets():
        source = own_file(asset_id)  # E3: platform-own CC0 sound
    else:
        package = settings.video_editing_library_dir
        assets = read_json(package / "asset-manifest.json")["assets"]
        item = next(row for row in assets if row["id"] == asset_id)
        source = inside(package, item["path"])
        if item["kind"] != "sfx" or sha256(source) != item["sha256"]:
            raise ValueError("Recording cue asset changed")
    target_file = root / f"{asset_id}.f32"
    run(
        [
            settings.video_editing_ffmpeg,
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-ss",
            str(start),
            "-i",
            str(source),
            "-t",
            str(duration),
            "-ac",
            "1",
            "-ar",
            str(RATE),
            "-f",
            "f32le",
            str(target_file),
        ],
        root,
        settings,
        guard,
        "decode_tutorial_cue",
    )
    samples = np.fromfile(target_file, "<f4")
    peak = float(np.max(np.abs(samples), initial=0))
    if not np.isfinite(samples).all() or peak < 0.001:
        raise ValueError("Recording cue has no usable signal")
    audible = np.flatnonzero(np.abs(samples) >= peak * 0.12)[0]
    samples = samples[max(0, audible - 96) :].copy() * (10 ** (target / 20) / peak)
    tail = min(len(samples) // 2, 960)
    if tail:
        samples[-tail:] *= np.linspace(1, 0, tail)
    return samples


def write_cue_track(
    output: Path,
    duration_ms: int,
    events: list[tuple[int, SoundSlice]],
    settings: Any,
    guard: Callable[[], None],
) -> None:
    # E3 (decision 5): only CC0 / own sounds are published; others are silent.
    events = [
        (at, played) for at, cue in events if (played := playable(cue)) is not None
    ]
    sounds = {
        cue: _cue_wave(cue, output.parent, settings, guard)
        for cue in dict.fromkeys(cue for _, cue in events)
    }
    total = round(duration_ms * RATE / 1000)
    cues = [(round(at * RATE / 1000), sounds[cue]) for at, cue in events]
    with wave.open(str(output), "wb") as writer:
        writer.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        for start in range(0, total, RATE):
            guard()
            block = np.zeros(min(RATE, total - start), dtype=np.float32)
            stop = start + len(block)
            for position, cue in cues:
                first, last = max(start, position), min(stop, position + len(cue))
                if first < last:
                    block[first - start : last - start] += cue[
                        first - position : last - position
                    ]
            writer.writeframesraw(
                np.round(np.clip(block, -1, 1) * 32767).astype("<i2").tobytes()
            )


def recording_sound(
    clock: dict,
    assets: dict,
    root: Path,
    settings: Any,
    guard: Callable[[], None],
) -> tuple[Path, dict]:
    events: list[dict] = []
    for step in clock["steps"]:
        asset_id = step["asset_id"]
        entry_frame = frame_at(step["start_ms"])
        visible_ms = round(entry_frame * 1000 / 30)
        entry_index = len(events)
        events.append(
            {
                "asset_id": asset_id,
                "at_ms": visible_ms,
                "evidence": "recording_entry",
            }
        )
        try:
            clicks = detect_screen_clicks(
                Path(assets[asset_id]["path"]), step["source_out_ms"], guard
            )
        except cv2.error:
            clicks = []
        for click in clicks:
            if not step["source_in_ms"] <= click["source_ms"] < step["source_out_ms"]:
                continue
            elapsed = playback_elapsed_ms(step["playback_segments"], click["source_ms"])
            at = round((entry_frame + round(elapsed * 30 / 1000)) * 1000 / 30)
            event = {"asset_id": asset_id, "at_ms": at, **click}
            if at == visible_ms:
                events[entry_index] = event
            else:
                events.append(event)
    selections = [(event["at_ms"], SCREEN_CLICK) for event in events]
    output = root / "recording-fx.wav"
    write_cue_track(output, clock["duration_ms"], selections, settings, guard)
    return output, {
        "version": VERSION,
        "native_mix_retained": True,
        "events": events,
        "detected_clicks": sum("source_ms" in event for event in events),
        "fx_sha256": sha256(output),
    }
