"""Transparent acceleration around the unchanged, frozen suite renderer.

The template/planner identity stays unchanged so saved responses and plans can
continue. The receipt separately binds the accelerator's actual source bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from .bihuo_suite import (
    conditional_layout,
    filter_cache,
    frame_policy,
    kaipai_segments,
    layer_timeline,
    opening_card,
    paper_fast,
    parallel_frames,
    raster_cache,
    video_materials,
    window_crop,
)
from .bihuo_suite.registry import runtime
from .bihuo_suite.render import render as native_render


def _opening(record: Any, pool: Any) -> dict | None:
    """The opening-card receipt; with workers, their counts are the real ones."""
    if record is None:
        return None
    value = record.receipt()
    for row in pool.stats if pool is not None else []:
        other = row.get("opening") or {}
        value["frames"] += other.get("frames", 0)
        for key in ("title_y", "skipped"):
            if value.get(key) is None and other.get(key) is not None:
                value[key] = other[key]
    return value


def render(payload: dict, output: Path) -> Path:
    # Match the native entry point before importing any native bundle.
    for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ.setdefault(key, "1")
    import cv2

    cv2.setNumThreads(1)
    module = runtime(payload["template_id"])
    started = time.monotonic()
    frames = parallel_frames.frame_count(payload.get("config"))
    workers = (
        parallel_frames.planned_workers(frames)
        if frames is not None and parallel_frames.entry_point(module)
        else 0
    )
    try:
        return _render(payload, output, module, workers, started, None)
    except parallel_frames.ParallelFramesError as error:
        # Never fail a render over the accelerator: draw it again in one process.
        shutil.rmtree(output, ignore_errors=True)
        reason = str(error)[:300]
        return _render(payload, output, module, 0, started, reason)


def _render(
    payload: dict,
    output: Path,
    module: Any,
    workers: int,
    started: float,
    fallback: str | None,
) -> Path:
    with (
        filter_cache.execution() as filters,
        raster_cache.native_raster_cache(module) as rasters,
        conditional_layout.execution(module, payload),
        video_materials.execution(module, payload),
        opening_card.execution(module, payload) as opening,
        paper_fast.execution(module, payload) as paper,
        window_crop.execution(module, payload) as cropping,
        (
            parallel_frames.execution(module, payload, output, workers)
            if workers
            else nullcontext()
        ) as pool,
        # Inside the timeline so it records the layers actually shown.
        frame_policy.execution(module, payload) as framing,
        layer_timeline.recording(module) as timeline,
        # 12-13: open-shoot styles render in time segments (one process each).
        kaipai_segments.execution(module, payload) as segments,
    ):
        final = native_render(payload, output)
    timeline_receipt = timeline.write(output)
    # 12-12: supplement pictures for suites without a picture slot (else None),
    # then W4 MG (only when frozen), kept clear of the pictures' time.
    from .mg.overlay import apply_supplement_mg
    from .video_editing_picture_overlay import apply_supplement_pictures, busy_windows

    supplement_pictures = apply_supplement_pictures(payload, output, final)
    if windows := busy_windows(supplement_pictures):
        payload = {**payload, "supplement_pictures_busy": windows}
    supplement_mg = apply_supplement_mg(payload, output, final)
    framing_receipt = (
        framing.write(output)
        if framing is not None
        else frame_policy.unsupported(payload, module)
    )
    receipt = output / "render-receipt.json"
    value = json.loads(receipt.read_text("utf-8"))
    value.update(
        conditional_layout=payload["config"].get("conditional_layout"),
        video_materials=payload["config"].get("video_materials"),
        sync_policy=(payload["config"].get("sync_policy") or {}).get("version"),
        layer_timeline=timeline_receipt,
        frame_policy=framing_receipt,
        source_reframe=payload["config"].get("source_reframe"),
        opening_card=_opening(opening, pool),
        window_crop=cropping,
        render_seconds=round(time.monotonic() - started, 3),
        kaipai_segments=segments,
        raster_cache_hits=rasters.hits
        + sum(row["raster_hits"] for row in (pool.stats if pool else [])),
        raster_cache_misses=rasters.misses
        + sum(row["raster_misses"] for row in (pool.stats if pool else [])),
        filter_cache={
            **filters.receipt(),
            "hits": filters.hits
            + sum(row.get("filter_hits", 0) for row in (pool.stats if pool else [])),
            "misses": filters.misses
            + sum(row.get("filter_misses", 0) for row in (pool.stats if pool else [])),
        },
        parallel_render={
            "version": parallel_frames.VERSION,
            "workers": pool.workers if pool is not None and pool.next else 0,
            "inline_frames": pool.inline if pool is not None else 0,
            "stopped": pool.broken if pool is not None else None,
            "reused_reductions": pool.reduced if pool is not None else 0,
            "worker_composited": pool.composed if pool is not None else 0,
            "paper_fast": [
                row.get("paper_fast") for row in (pool.stats if pool else [])
            ]
            + [paper.receipt() if paper is not None else None],
            "fallback": fallback,
        },
        execution_accelerator={
            "version": "native-glyph-cache/1",
            "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "cache_sha256": hashlib.sha256(
                Path(raster_cache.__file__).read_bytes()
            ).hexdigest(),
            "filter_sha256": hashlib.sha256(
                Path(filter_cache.__file__).read_bytes()
            ).hexdigest(),
            "parallel_sha256": hashlib.sha256(
                Path(parallel_frames.__file__).read_bytes()
            ).hexdigest(),
        },
    )
    if supplement_pictures is not None:
        value["supplement_pictures"] = supplement_pictures
        if supplement_pictures.get("status") == "applied":
            value["final_sha256"] = supplement_pictures["final_sha256"]
    if supplement_mg is not None:
        value["supplement_mg"] = supplement_mg
        if supplement_mg.get("status") == "applied":
            value["final_sha256"] = supplement_mg["final_sha256"]
    receipt.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return final


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    render(json.loads(args.input.read_text("utf-8")), args.output)


if __name__ == "__main__":
    main()
