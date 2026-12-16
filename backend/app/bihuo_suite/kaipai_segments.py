"""Render an open-shoot (kaipai) video in time segments (``kaipai-segments/1``).

The kaipai renderer draws every frame from the frame's clock, the cue it falls
in and the plan, in one process (12-13: 300-470 s for a 90 s video, the
largest part of a user's wait). Here the frame range is cut into contiguous
segments, each drawn by the unchanged ``render`` in its own process (video
only), then joined without re-encoding and given the source audio exactly as
the renderer does.

Every frame is a function of its clock, the cue it falls in and the plan, so
a segment draws exactly the frames of one process when:

* a cue that spans a cut is given to both segments with its own times (its
  entrance and reveals are timed from its own start); only the renderer's
  plan check is told the segment bounds;
* no cut falls inside a material clip (its decoder reads the clip from the
  start);
* the title keeps the whole plan's start (``motion_v2.title`` reads it).

If no such cut exists, or anything fails, the video is drawn in one process
as before. The kaipai engine files (and so the bundle identity) are unchanged.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

VERSION = "kaipai-segments/1"
MIN_SEGMENT_SECONDS = 8.0


def cuts(plan: dict[str, Any], style: int, fps: int, segments: int) -> list[int]:
    """Frame numbers where segments may start (excluding 0), at most segments-1."""
    start, end = float(plan["start"]), float(plan["end"])
    total = round((end - start) * fps)
    cues = []
    for item in plan["captions"]:
        cue = {**item, **item.get("byStyle", {}).get(str(style), {})}
        if not cue.get("drop"):
            cues.append(cue)
    busy = [(row["start_frame"], row["end_frame"]) for row in plan.get("materials", [])]
    allowed = [
        frame for frame in range(1, total) if not any(a < frame < b for a, b in busy)
    ]
    chosen: list[int] = []
    minimum = round(MIN_SEGMENT_SECONDS * fps)
    for k in range(1, segments):
        ideal = total * k / segments
        candidates = [
            f
            for f in allowed
            if f - (chosen[-1] if chosen else 0) >= minimum and total - f >= minimum
        ]
        if not candidates:
            break
        best = min(candidates, key=lambda f: abs(f - ideal))
        if abs(best - ideal) > total / segments / 2:
            continue
        chosen.append(best)
    return chosen


def segment_plan(
    plan: dict[str, Any], style: int, fps: int, lo: int, hi: int, total: int
) -> dict[str, Any]:
    start = float(plan["start"])
    seg_start = start + lo / fps
    seg_end = float(plan["end"]) if hi == total else start + hi / fps
    captions = []
    for item in plan["captions"]:
        cue = {**item, **item.get("byStyle", {}).get(str(style), {})}
        if cue.get("drop"):
            continue
        # Every cue shown in the segment, with its own (whole-plan) times.
        if float(cue["start"]) < seg_end and float(cue["end"]) > seg_start:
            captions.append(item)
    materials = [
        {
            **row,
            "start_frame": row["start_frame"] - lo,
            "end_frame": row["end_frame"] - lo,
        }
        for row in plan.get("materials", [])
        if lo <= row["start_frame"] < hi
    ]
    return {
        **plan,
        "start": seg_start,
        "end": seg_end,
        "captions": captions,
        "materials": materials,
        "mute": True,
        "_title_start": start,
    }


def _workers(frames: int) -> tuple[int, list[int]]:
    from . import parallel_frames

    if os.environ.get("POLARIS_KAIPAI_SEGMENTS") == "off":
        return 1, []
    wanted = parallel_frames.planned_workers(frames)
    if wanted < 2:
        return 1, []
    held = parallel_frames.acquire_slots(wanted)
    if len(held) < 1:
        parallel_frames.release_slots(held)
        return 1, []
    # The renderer process only waits meanwhile: it lends its own share.
    return len(held) + 1, held


@contextmanager
def execution(module: Any, payload: dict[str, Any]) -> Iterator[dict[str, Any]]:
    receipt: dict[str, Any] = {"version": VERSION, "segments": 1}
    # The style modules forward to kaipai.runtime.render_mp4, which looks up
    # ``render`` in its own module when it runs.
    entry = getattr(module, "render_mp4", None)
    namespace = getattr(entry, "__globals__", None)
    original = namespace.get("render") if isinstance(namespace, dict) else None
    if (
        not str(payload.get("template_id", "")).startswith("kaipai-")
        or not isinstance(namespace, dict)
        or namespace.get("__name__") != "app.bihuo_suite.kaipai.runtime"
        or not callable(original)
    ):
        yield receipt
        return

    def segmented(
        recipe: dict[str, Any],
        plan: dict[str, Any],
        source: Path,
        output: Path,
        ffmpeg: str,
        width: int,
        fps: int,
        fonts: dict[str, str],
    ) -> int:
        try:
            return _segmented(
                original,
                recipe,
                plan,
                source,
                output,
                ffmpeg,
                width,
                fps,
                fonts,
                receipt,
            )
        except _Fallback as reason:
            receipt["fallback"] = str(reason)[:300]
            return int(
                original(recipe, plan, source, output, ffmpeg, width, fps, fonts)
            )

    namespace["render"] = segmented
    try:
        yield receipt
    finally:
        namespace["render"] = original


class _Fallback(Exception):
    pass


def _segmented(
    original: Any,
    recipe: dict[str, Any],
    plan: dict[str, Any],
    source: Path,
    output: Path,
    ffmpeg: str,
    width: int,
    fps: int,
    fonts: dict[str, str],
    receipt: dict[str, Any],
) -> int:
    from .kaipai.render import validate_plan

    style = recipe["n"]
    drawn = []
    for item in plan["captions"]:
        cue = {**item, **item.get("byStyle", {}).get(str(style), {})}
        if not cue.get("drop"):
            drawn.append(cue)
    # The whole plan is checked first: what the renderer refuses fails as before.
    validate_plan({**plan, "captions": drawn})
    start, end = float(plan["start"]), float(plan["end"])
    total = round((end - start) * fps)
    count, held = _workers(total)
    from . import parallel_frames

    try:
        boundaries = cuts(plan, style, fps, count) if count > 1 else []
        if not boundaries:
            raise _Fallback("no safe cut")
        edges = [0, *boundaries, total]
        work = output.with_name(output.stem + "-segments")
        work.mkdir(parents=True, exist_ok=True)
        procs = []
        parts = []
        for k, (lo, hi) in enumerate(zip(edges, edges[1:], strict=False)):
            part_plan = segment_plan(plan, style, fps, lo, hi, total)
            spec = work / f"segment-{k}.json"
            part = work / f"segment-{k}.mp4"
            spec.write_text(
                json.dumps(
                    {
                        "recipe": recipe,
                        "plan": part_plan,
                        "source": str(source),
                        "output": str(part),
                        "ffmpeg": ffmpeg,
                        "width": width,
                        "fps": fps,
                        "fonts": fonts,
                        "frames": hi - lo,
                        "first_frame": lo,
                    }
                )
            )
            parts.append(part)
            env = dict(os.environ)
            env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
            procs.append(
                subprocess.Popen(
                    [sys.executable, "-B", "-m", __name__, str(spec)],
                    stdout=subprocess.DEVNULL,
                    stderr=(work / f"segment-{k}.log").open("wb"),
                    stdin=subprocess.DEVNULL,
                    env=env,
                )
            )
        try:
            codes = [p.wait() for p in procs]
        finally:
            for p in procs:
                if p.poll() is None:
                    p.kill()
                    p.wait()
        if any(codes):
            logs = [
                (work / f"segment-{k}.log").read_text(errors="replace")[-400:]
                for k, code in enumerate(codes)
                if code
            ]
            # A plan the renderer itself refuses fails the same way in one
            # process; anything else draws it again there.
            raise _Fallback(" | ".join(logs))
    finally:
        parallel_frames.release_slots(held)
    listing = work / "segments.txt"
    listing.write_text("".join(f"file '{p.name}'\n" for p in parts))
    temporary = output.with_name(output.stem + ".partial.mp4")
    args = [
        ffmpeg,
        "-nostdin",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(listing),
    ]
    audio: list[str] = []
    if not plan.get("mute"):
        args += ["-ss", str(start), "-i", str(source)]
        audio = ["-map", "1:a:0", "-c:a", "aac", "-b:a", "160k"]
    args += [
        "-map",
        "0:v:0",
        "-c:v",
        "copy",
        *audio,
        "-t",
        str(total / fps),
        "-movflags",
        "+faststart",
        str(temporary),
    ]
    if subprocess.run(args, check=False).returncode != 0:
        temporary.unlink(missing_ok=True)
        raise _Fallback("join failed")
    probe = subprocess.run(
        [
            str(Path(ffmpeg).with_name("ffprobe")) if "/" in ffmpeg else "ffprobe",
            "-v",
            "error",
            "-count_packets",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=nb_read_packets",
            "-of",
            "csv=p=0",
            str(temporary),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.stdout.strip() != str(total):
        temporary.unlink(missing_ok=True)
        raise _Fallback(f"joined {probe.stdout.strip()} of {total} frames")
    temporary.replace(output)
    for item in work.iterdir():
        item.unlink(missing_ok=True)
    work.rmdir()
    receipt.update(segments=len(parts), cuts=boundaries)
    return total


def _segment(spec_path: str) -> None:
    for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ.setdefault(key, "1")
    import cv2

    cv2.setNumThreads(1)
    from .kaipai import motion_v2
    from .kaipai import render as renderer

    spec = json.loads(Path(spec_path).read_text())
    plan = spec["plan"]
    title_start = plan.pop("_title_start")
    drawn = motion_v2.title

    def title(
        img: Any, paint: Any, style: int, p: dict, cue: dict, clock: float
    ) -> Any:
        return drawn(img, paint, style, {**p, "start": title_start}, cue, clock)

    motion_v2.title = title  # type: ignore[assignment]
    checked = renderer.validate_plan

    def segment_check(p: dict[str, Any]) -> tuple[float, float]:
        # Cues spanning a cut keep their own times; check them within bounds.
        lo, hi = float(p["start"]), float(p["end"])
        inside = [
            {**c, "start": max(float(c["start"]), lo), "end": min(float(c["end"]), hi)}
            for c in p["captions"]
        ]
        return checked({**p, "captions": inside})

    renderer.validate_plan = segment_check  # type: ignore[assignment]

    first = int(spec["first_frame"])

    class _FromStart:
        """``subprocess`` for the renderer: its source decoder starts where one
        process starts and drops the frames before this segment.

        Seeking the decoder to the segment instead picks a different source
        frame for its first output frame when the rates differ (dev 12-13,
        25 fps source drawn at 30 fps: the first frame of each segment was
        the next source frame). After the rate filter, frame for frame, the
        pictures are those of one process (checked on all 2804 frames).
        """

        def __getattr__(self, name: str) -> Any:
            return getattr(subprocess, name)

        @staticmethod
        def Popen(args: list[str], *rest: Any, **options: Any) -> Any:  # noqa: N802
            if "-ss" in args and "pipe:1" in args and "-an" in args and first:
                args = list(args)
                args[args.index("-ss") + 1] = str(title_start)
                at = args.index("-vf") + 1
                rate, _, rest_chain = args[at].partition(",")
                if not rate.startswith("fps="):
                    raise RuntimeError("unexpected kaipai decoder filter")
                args[at] = f"{rate},trim=start_frame={first},{rest_chain}"
                # Keep every frame the rate filter made, with its own time (the
                # default output timing drops its duplicates after a trim).
                args.insert(args.index("-an") + 1, "passthrough")
                args.insert(args.index("-an") + 1, "-fps_mode")
            return subprocess.Popen(args, *rest, **options)

    renderer.subprocess = _FromStart()  # type: ignore[assignment]
    frames = renderer.render(
        spec["recipe"],
        plan,
        Path(spec["source"]),
        Path(spec["output"]),
        spec["ffmpeg"],
        spec["width"],
        spec["fps"],
        spec["fonts"],
    )
    if frames != spec["frames"]:
        raise SystemExit(f"segment drew {frames} of {spec['frames']} frames")


if __name__ == "__main__":
    _segment(sys.argv[1])
