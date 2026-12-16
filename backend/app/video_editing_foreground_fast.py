"""Faster presenter mattes for full suites (``foreground-fast/1``, 12-13).

``bihuo_suite.foreground.prepare`` runs the 176 MB U2Net on every frame of the
source in one process: about 1.2 s a frame, so a 90 s upload spent 40 minutes
here (production 12-13, bihuo-33), even when the template reads no matte at
all (bihuo-33 only uses it with materials). That module is part of every
suite's bundle identity, so this one works around it and fills the very same
source-bound cache (same directory, file names and ``cache.json``):

* ``FrameProbe`` is handed to a dry compile of the template in place of the
  cache. It records which frames the template asks for; only those are made.
* Only every ``KEY_STEP``-th frame runs the model; the frames between take a
  linear blend of the two neighbouring raw mattes (a talking presenter moves
  little in 0.16 s). Frames already in the cache are kept as they are.
* The work is split into contiguous chunks, one process each (one model
  thread per process: two threads only saved 10% a frame).

Any failure falls back to the exact one-process preparation.

``foreground-fast/2`` (12-13, owner-approved "降低精度" for the five-minute
target): key frames every ``KEY_STEP`` = 8 frames (0.32 s). Where the two
mattes around a gap differ in more than ``REFINE_SHARE`` of their pixels
(the presenter moved), the frame halfway (``REFINE_STEP``) runs the model too,
so moving stretches keep the former 4-frame spacing. Matte processes wait for
free worker slots rather than running alone.
"""

from __future__ import annotations

import bisect
import contextlib
import fcntl
import hashlib
import json
import math
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

VERSION = "foreground-fast/2"
KEY_STEP = 8
REFINE_STEP = 4
REFINE_DELTA = 0.25  # a pixel "moved" when its matte changes by more than this
# Refine a gap when more than this share of pixels moved. 12-13 eval on 800
# frames against every-frame mattes: the top ~10% of gaps; 113 instead of 201
# model runs, mean error 4.6 instead of 3.6 of 255 (worst frame the same).
REFINE_SHARE = 0.08
MAX_WORKERS = 5
SIZE = (1080, 1920)
INPUT = 320


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class _AskedFrames(dict[str, Any]):
    """``cache["frames"]`` during the dry compile: records every frame asked."""

    def __init__(self, ref: dict[str, str]) -> None:
        super().__init__()
        self.ref = ref
        self.asked: set[int] = set()

    def _note(self, key: Any) -> dict[str, str]:
        with contextlib.suppress(TypeError, ValueError):
            self.asked.add(int(key))
        return dict(self.ref)

    def get(self, key: Any, default: Any = None) -> Any:
        return self._note(key)

    def __getitem__(self, key: Any) -> Any:
        return self._note(key)

    def __contains__(self, key: object) -> bool:
        self._note(key)
        return True


class FrameProbe(dict[str, Any]):
    """Stands in for the foreground cache while the template is dry-compiled."""

    def __init__(self, source: Path, scratch: Path) -> None:
        from .bihuo_suite.foreground import MODEL_SHA, PREPROCESS

        scratch.mkdir(parents=True, exist_ok=True)
        dummy = scratch / "foreground-probe.png"
        if not dummy.is_file():
            from PIL import Image

            Image.new("L", (2, 2)).save(dummy)
        self.frames = _AskedFrames({"path": str(dummy), "sha256": _sha(dummy)})
        super().__init__(
            source_sha256=_sha(source),
            model_sha256=MODEL_SHA,
            preprocessing=PREPROCESS,
            fps=25,
            size=list(SIZE),
            frames=self.frames,
        )
        self.source = source

    @property
    def asked(self) -> set[int]:
        return self.frames.asked


def _model_path(settings: Any) -> str:
    from .bihuo_suite.foreground import MODEL_ID, MODEL_SHA
    from .motion_library import sha256
    from .motion_local_dependencies import (
        read_dependency_manifest,
        resolve_local_binding,
    )

    bindings = read_dependency_manifest(settings.video_editing_native_bindings_file)
    path = resolve_local_binding(
        settings.video_editing_native_bindings_file,
        bindings.get("resources", {}).get(MODEL_ID),
    )
    if not path or not Path(path).is_file() or sha256(Path(path)) != MODEL_SHA:
        raise ValueError("Installed presenter matte model is unavailable")
    return str(path)


def _workers() -> int:
    from .bihuo_suite.parallel_frames import cpu_quota

    configured = os.environ.get("POLARIS_FOREGROUND_WORKERS")
    if configured and configured.isdigit():
        return max(1, int(configured))
    return max(1, min(MAX_WORKERS, int(cpu_quota()) - 1))


def plan_chunks(
    needed: list[int], count: int, workers: int
) -> list[dict[str, list[int]]]:
    """Contiguous chunks of ``needed`` with the key frames each one infers."""
    if not needed:
        return []
    size = math.ceil(len(needed) / max(1, workers))
    chunks = []
    for i in range(0, len(needed), size):
        frames = needed[i : i + size]
        keys: set[int] = set()
        for n in frames:
            a = n - n % KEY_STEP
            keys.add(a)
            if n != a:
                keys.add(min(a + KEY_STEP, count - 1))
        chunks.append({"frames": frames, "keys": sorted(keys)})
    return chunks


def prepare(
    source: Path,
    duration: float,
    settings: Any,
    guard: Callable[..., None],
    frames: Iterable[int] | None = None,
) -> dict[str, Any]:
    """The foreground cache with at least ``frames`` (default: every frame)."""
    import logging

    from .bihuo_suite import foreground

    log = logging.getLogger(__name__)
    # 12-13 dev: a matte process killed for memory sent the whole matte to the
    # exact one-process path (40 minutes). Try once more in one process first.
    for single in (False, True):
        try:
            return _prepare(source, duration, settings, guard, frames, single)
        except Exception:  # noqa: BLE001 — the exact path still produces a cache
            log.warning(
                "foreground_fast_failed source=%s single=%s",
                source.name,
                single,
                exc_info=True,
            )
    return foreground.prepare(source, duration, settings, guard)


def _prepare(
    source: Path,
    duration: float,
    settings: Any,
    guard: Callable[..., None],
    frames: Iterable[int] | None,
    single: bool = False,
) -> dict[str, Any]:
    from .bihuo_suite.foreground import MODEL_SHA, PREPROCESS
    from .motion_library import atomic_json, read_json

    model = _model_path(settings)
    source_sha = _sha(source)
    count = round(duration * 25)
    if count < 1 or not math.isfinite(duration):
        raise ValueError("Invalid foreground source duration")
    root = settings.video_editing_tasks_dir / "_foreground" / source_sha / MODEL_SHA
    root.mkdir(parents=True, exist_ok=True)
    receipt = root / "cache.json"
    wanted = sorted(
        {n for n in (range(count) if frames is None else frames)} & set(range(count))
    )
    with (root / ".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cache: dict[str, Any] = (
            read_json(receipt)
            if receipt.is_file()
            else {
                "source_sha256": source_sha,
                "model_sha256": MODEL_SHA,
                "preprocessing": PREPROCESS,
                "fps": 25,
                "size": list(SIZE),
                "frames": {},
            }
        )
        for key, value in {
            "source_sha256": source_sha,
            "model_sha256": MODEL_SHA,
            "preprocessing": PREPROCESS,
            "fps": 25,
            "size": list(SIZE),
        }.items():
            if cache.get(key) != value:
                raise ValueError("Foreground cache belongs to a different input")
        have = cache["frames"]
        needed = [
            n
            for n in wanted
            if str(n) not in have or not Path(have[str(n)]["path"]).is_file()
        ]
        if needed:
            started = time.monotonic()
            results = _run(source, model, root, needed, count, settings, guard, single)
            interpolated = set(cache.get("interpolated_frames", []))
            for row in results:
                have[str(row["n"])] = {"path": row["path"], "sha256": row["sha256"]}
                if row["interpolated"]:
                    interpolated.add(row["n"])
                else:
                    interpolated.discard(row["n"])
            cache["interpolated_frames"] = sorted(interpolated)
            cache["fast"] = {
                "version": VERSION,
                "key_step": KEY_STEP,
                "refine_step": REFINE_STEP,
                "frames_made": len(results),
                "seconds": round(time.monotonic() - started, 1),
            }
            atomic_json(receipt, cache)
    if _sha(source) != source_sha:
        raise ValueError("Foreground source changed during preparation")
    return cache


def _run(
    source: Path,
    model: str,
    root: Path,
    needed: list[int],
    count: int,
    settings: Any,
    guard: Callable[..., None],
    single: bool = False,
) -> list[dict[str, Any]]:
    from .bihuo_suite import parallel_frames

    # The same worker slots as parallel renders (12-13 dev: five matte
    # processes beside a render took the 7 GiB worker to 6 GiB). This task's
    # own share always runs one.
    held = (
        []
        if single
        else parallel_frames.wait_for_slots(
            max(0, _workers() - 1), 1, tick=lambda: guard("preparing_foreground")
        )
    )
    chunks = plan_chunks(needed, count, len(held) + 1)
    work = root / f".work-{os.getpid()}-{time.monotonic_ns()}"
    work.mkdir()
    procs = []
    try:
        for i, chunk in enumerate(chunks):
            spec = {
                "source": str(source),
                "model": model,
                "root": str(root),
                "ffmpeg": str(getattr(settings, "video_editing_ffmpeg", "ffmpeg")),
                "out": str(work / f"chunk-{i}.json"),
                "count": count,
                **chunk,
            }
            path = work / f"chunk-{i}.spec.json"
            path.write_text(json.dumps(spec))
            env = {**os.environ, "OMP_NUM_THREADS": "1"}
            procs.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "app.video_editing_foreground_fast",
                        str(path),
                    ],
                    cwd=str(Path(__file__).resolve().parent.parent),
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=(work / f"chunk-{i}.log").open("wb"),
                )
            )
        while any(p.poll() is None for p in procs):
            guard("preparing_foreground")
            time.sleep(1)
        if any(p.returncode != 0 for p in procs):
            logs = " | ".join(
                (work / f"chunk-{i}.log").read_text(errors="replace")[-300:]
                for i, p in enumerate(procs)
                if p.returncode != 0
            )
            raise RuntimeError(f"foreground worker failed: {logs}")
        results = []
        for i in range(len(chunks)):
            results += json.loads((work / f"chunk-{i}.json").read_text())
        if sorted(r["n"] for r in results) != needed:
            raise RuntimeError("foreground workers missed frames")
        return results
    finally:
        parallel_frames.release_slots(held)
        for p in procs:
            if p.poll() is None:
                p.kill()
        for item in work.iterdir():
            item.unlink(missing_ok=True)
        work.rmdir()


def _worker(spec_path: str) -> None:
    import cv2
    import numpy as np
    import onnxruntime as ort

    cv2.setNumThreads(1)

    spec = json.loads(Path(spec_path).read_text())
    keys: list[int] = spec["keys"]
    root = Path(spec["root"])
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False
    session = ort.InferenceSession(
        spec["model"], options, providers=["CPUExecutionProvider"]
    )
    name = session.get_inputs()[0].name
    lo, hi = keys[0], keys[-1]
    wanted = set(keys)
    decoder = subprocess.Popen(
        [
            spec["ffmpeg"],
            "-v",
            "error",
            "-threads",
            "1",
            "-i",
            spec["source"],
            "-vf",
            f"select='between(n\\,{lo}\\,{hi})',scale={INPUT}:{INPUT}:flags=lanczos",
            "-vsync",
            "0",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ],
        stdout=subprocess.PIPE,
    )
    assert decoder.stdout is not None
    raw: dict[int, Any] = {}
    held: dict[int, bytes] = {}  # refine candidates between key frames
    mean = np.array([0.485, 0.456, 0.406], np.float32)
    std = np.array([0.229, 0.224, 0.225], np.float32)
    frame_bytes = INPUT * INPUT * 3

    def infer(data: bytes) -> Any:
        rgb = np.frombuffer(data, np.uint8).reshape(INPUT, INPUT, 3).astype(np.float32)
        rgb /= max(float(rgb.max()), 1)
        rgb = (rgb - mean) / std
        out = session.run(None, {name: rgb.transpose(2, 0, 1)[None]})[0][0, 0]
        return (out - out.min()) / max(float(out.max() - out.min()), 1e-8)

    n = lo
    while n <= hi:
        data = decoder.stdout.read(frame_bytes)
        if len(data) < frame_bytes:
            break
        if n in wanted:
            raw[n] = infer(data)
        elif n % REFINE_STEP == 0 and n - n % KEY_STEP in wanted:
            held[n] = data
        n += 1
    decoder.stdout.close()
    decoder.wait()
    if set(raw) != wanted:
        raise SystemExit(f"decoded {len(raw)} of {len(wanted)} key frames")
    refined = 0
    for a, b in zip(keys, keys[1:], strict=False):
        if not REFINE_STEP < b - a <= KEY_STEP:
            continue  # adjacent key frames only
        moved = float((np.abs(raw[a] - raw[b]) > REFINE_DELTA).mean())
        if moved <= REFINE_SHARE:
            continue
        for m in range(a + REFINE_STEP, b, REFINE_STEP):
            if m in held:
                raw[m] = infer(held[m])
                refined += 1
    held.clear()
    known = sorted(raw)
    results = []
    for n in spec["frames"]:
        if n in raw:
            matte, interpolated = raw[n], False
        else:
            i = bisect.bisect_left(known, n)
            a, b = known[i - 1], known[i]
            t = (n - a) / max(1, b - a)
            matte, interpolated = raw[a] * (1 - t) + raw[b] * t, True
        # 12-13: bilinear upscale + OpenCV RLE PNG (65 instead of 95 ms a
        # frame; the matte is a soft 320 px mask either way).
        image = cv2.resize(
            np.asarray(np.clip(matte, 0, 1) * 255, dtype=np.uint8),
            SIZE,
            interpolation=cv2.INTER_LINEAR,
        )
        target = root / f"f{n:06d}.png"
        temporary = root / f"f{n:06d}.{os.getpid()}.pending.png"
        ok, encoded = cv2.imencode(
            ".png",
            image,
            [
                cv2.IMWRITE_PNG_COMPRESSION,
                1,
                cv2.IMWRITE_PNG_STRATEGY,
                cv2.IMWRITE_PNG_STRATEGY_RLE,
            ],
        )
        if not ok:
            raise SystemExit(f"could not encode matte {n}")
        temporary.write_bytes(encoded.tobytes())
        temporary.replace(target)
        results.append(
            {
                "n": n,
                "path": str(target),
                "sha256": _sha(target),
                "interpolated": interpolated,
            }
        )
    print(f"refined {refined} frames", file=sys.stderr)
    Path(spec["out"]).write_text(json.dumps(results))


if __name__ == "__main__":
    _worker(sys.argv[1])
