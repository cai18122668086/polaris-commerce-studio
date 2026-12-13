"""Render a suite's frames in parallel worker processes (``bihuo-parallel/1``).

The installed runtime's ``render_frame(cfg, n)`` (or, in runtimes that
composite in their own loop, ``render_layers(cfg, n)``) is a pure function of
the compiled config and the frame number (previews already call it for single,
non-sequential frames). That part is about 85% of a full render. Here it runs
in ``workers`` fresh processes, frame ``n`` in worker ``n % workers``, while
everything that depends on earlier frames -- the frame policy (face safety,
dissolves), the layer timeline and the template's own encoder loop -- still
runs in the renderer process, in frame order, on exactly the same results.

Workers are spawned, not forked: they share no open decoders or file offsets
with the renderer. Each one re-enters the same pure render hooks (glyph
cache, conditional layout, video materials, opening card) on the renderer's
already adjusted config. A stride of at most five frames keeps every video
reader on its sequential ``grab`` path, so decoded pictures are the same as in
one process.

Renders in one container share a fixed number of worker slots, sized from
its CPU and memory limits (12-12 dev: two renders with four workers each ran
the 7 GiB container out of memory). If a worker stops (killed, broken pipe),
the renderer draws the remaining frames itself and keeps everything already
delivered. Pixels never depend on the worker count.

12-13 (``bihuo-parallel/4``): the seven renderer bundles (bihuo-11/16/19/26/33/34/40)
have no such entry point: their own ``encode`` loop decodes the source and
calls ``render(raw, c, n)`` in the renderer module. That call is served the
same way (``RAW_ENTRY``); each worker decodes the source itself with the
loop's exact frame mapping, so every pixel is the same as in one process.

Workers also shrink each RGBA role by the factors the frame policy and the
layer timeline compare (``REDUCTIONS``); the renderer reuses those for the
very same, unchanged image objects (12-12: 35% of the renderer's time).

12-13 (``bihuo-parallel/5``, the five-minute target): one render takes every
free slot instead of half of them, and a render that finds fewer than two free
waits for them (up to ``WAIT_SECONDS``) instead of drawing 2000+ frames alone
-- the render ahead of it finishes sooner than one process would. Workers and
the renderer also paint through ``fast_paint``: compositing skips the fully
transparent part of a layer (no pixel changes) and full-frame affine warps use
bilinear instead of bicubic sampling (owner-approved 12-13 "降低精度": mean 0.05,
max 10 of 255 on bihuo-33; 24% less time a frame together). The renderer
bundles' own x264 encode runs ``ENCODER_PRESET`` instead of veryfast: 31% less
encoder CPU (a whole core of six at 25 frames/s) at the same SSIM (0.9952 vs
0.9950, crf 18 kept), for a 64% larger master.
"""

from __future__ import annotations

import fcntl
import importlib
import io
import os
import pickle
import queue
import re
import struct
import subprocess
import sys
import tempfile
import threading
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from functools import wraps
from pathlib import Path
from typing import Any, BinaryIO

VERSION = "bihuo-parallel/6"
MAX_WORKERS = 5  # stride <= 5 keeps media readers on their sequential path
WAIT_SECONDS = 300.0  # longest wait for free slots before drawing alone
WAIT_STEP = 2.0
WARP_LINEAR_PIXELS = 1_000_000  # bicubic -> bilinear only for full frames
ENCODER_PRESET = "superfast"
MIN_FRAMES = 200  # shorter renders are not worth the worker start-up
# Measured 12-12: one worker holds about 0.7 GiB (bihuo-15, materials on);
# renderer processes, the encoder and Celery keep about 2.5 GiB of the limit.
WORKER_BYTES = 900 * 1024 * 1024
RESERVED_BYTES = 2560 * 1024 * 1024
REDUCED = "_polaris_reduced"  # instance attribute on a delivered role
PIPE_BYTES = 1 << 20


def reductions() -> tuple[int, ...]:
    from . import frame_policy, layer_timeline

    return tuple(sorted({frame_policy.GRID, layer_timeline.CELL}))


HEADER = struct.Struct("<cQ")  # kind (F frame, E error, S stats), length
# Pure per-frame entry points, in order of preference, and the config keys the
# runtimes use for their frame count.
ENTRY_POINTS = ("render_frame", "render_layers")
COUNT_KEYS = ("frame_count", "frames", "total_frames")


class ParallelFramesError(RuntimeError):
    """The parallel path could not deliver a frame; render in one process."""


def cpu_quota() -> float:
    """CPUs this container may use (cgroup v2/v1 quota, else affinity)."""
    try:
        limit, window = Path("/sys/fs/cgroup/cpu.max").read_text().split()[:2]
        if limit != "max":
            return int(limit) / int(window)
    except (OSError, ValueError):
        pass
    try:
        quota = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read_text())
        period = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read_text())
        if quota > 0 and period > 0:
            return quota / period
    except (OSError, ValueError):
        pass
    return float(len(os.sched_getaffinity(0)))


def memory_limit() -> int:
    """Bytes this container may use (cgroup v2/v1 limit, else host memory)."""
    for path in (
        "/sys/fs/cgroup/memory.max",
        "/sys/fs/cgroup/memory/memory.limit_in_bytes",
    ):
        try:
            value = Path(path).read_text().strip()
            if value != "max" and int(value) < 1 << 50:
                return int(value)
        except (OSError, ValueError):
            pass
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def total_slots(quota: float | None = None, memory: int | None = None) -> int:
    """Worker processes all renders of this container may run at once."""
    cpus = int((cpu_quota() if quota is None else quota) - 1)
    room = (memory_limit() if memory is None else memory) - RESERVED_BYTES
    return max(0, min(cpus, room // WORKER_BYTES))


def entry_point(module: Any) -> str | None:
    found = next((name for name in ENTRY_POINTS if hasattr(module, name)), None)
    return found or (RAW_ENTRY if raw_namespace(module) is not None else None)


RAW_ENTRY = "raw:render"
RAW_ENCODE_SHA = "49ce017c"  # md5 prefix of the shared encode loop (LF)


def raw_namespace(module: Any) -> dict[str, Any] | None:
    """The renderer globals of bundles whose encoder calls render(raw, c, n)."""
    import hashlib
    import inspect

    encode = getattr(module, "encode", None)
    if encode is None:
        return None
    namespace = getattr(encode, "__globals__", None)
    if not isinstance(namespace, dict):
        return None
    if not callable(namespace.get("render")) or not {"SIZE", "Image", "cv2"} <= set(
        namespace
    ):
        return None
    try:
        params = list(inspect.signature(namespace["render"]).parameters)[:3]
        source = inspect.getsource(encode)
    except (TypeError, ValueError, OSError):
        return None
    # Only the exact loop this module replays (frame mapping, colour, size).
    if params != ["raw", "c", "n"]:
        return None
    if hashlib.md5(source.replace("\r", "").encode()).hexdigest()[:8] != RAW_ENCODE_SHA:
        return None
    return namespace


class RawFrames:
    """The source picture the bundle's own encode loop passes for frame n."""

    def __init__(self, cfg: dict[str, Any], namespace: dict[str, Any]) -> None:
        self.cfg, self.ns = cfg, namespace
        self.cap = namespace["cv2"].VideoCapture(cfg["source_path"])
        self.idx = -1
        self.raw: Any = None
        self.raw_idx = -2

    def at(self, n: int) -> Any:
        c, cv2 = self.cfg, self.ns["cv2"]
        target = min(
            int(n * c["native_fps"] / 25),
            round(c["frames"] * c["native_fps"] / 25) - 1,
        )
        if target < self.idx:
            raise ParallelFramesError("raw frames requested out of order")
        while self.idx < target:
            if not self.cap.grab():
                raise RuntimeError(f"Source decode ended at {self.idx + 1}")
            self.idx += 1
        if self.raw_idx != self.idx:
            ok, bgr = self.cap.retrieve()
            if not ok:
                raise RuntimeError(f"Source decode ended at {self.idx}")
            image = self.ns["Image"].fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
            self.raw = image.resize(self.ns["SIZE"]).convert("RGBA")
            self.raw_idx = self.idx
        return self.raw

    def close(self) -> None:
        self.cap.release()


def frame_count(cfg: Any) -> int | None:
    if not isinstance(cfg, dict):
        return None
    for key in COUNT_KEYS:
        value = cfg.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return None


def planned_workers(
    frames: int, quota: float | None = None, memory: int | None = None
) -> int:
    """Most workers one render asks for; 0 = render in one process.

    Every slot of the container: a render that starts meanwhile waits for
    them (``wait_for_slots``) and is still done sooner than one alone.
    """
    if os.environ.get("POLARIS_BIHUO_PARALLEL") == "off" or frames < MIN_FRAMES:
        return 0
    count = min(MAX_WORKERS, total_slots(quota, memory))
    return count if count >= 2 else 0


def slot_dir() -> Path:
    return Path(
        os.environ.get("POLARIS_BIHUO_SLOT_DIR")
        or Path(tempfile.gettempdir()) / "polaris-bihuo-slots"
    )


def acquire_slots(wanted: int, total: int | None = None) -> list[int]:
    """Lock up to ``wanted`` free slots; the kernel frees them with the process."""
    folder = slot_dir()
    folder.mkdir(parents=True, exist_ok=True)
    held: list[int] = []
    for index in range(total_slots() if total is None else total):
        if len(held) >= wanted:
            break
        fd = os.open(folder / f"slot-{index}", os.O_RDWR | os.O_CREAT, 0o666)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            continue
        held.append(fd)
    return held


def wait_for_slots(
    wanted: int,
    minimum: int = 2,
    total: int | None = None,
    patience: float | None = None,
    tick: Callable[[], None] | None = None,
) -> list[int]:
    """``acquire_slots``; waits while fewer than ``minimum`` slots are free.

    Waits at most ``patience`` seconds (default ``WAIT_SECONDS``).

    Returns whatever it holds at the end (maybe fewer than ``minimum``).
    """
    import random
    import time

    limit = WAIT_SECONDS if patience is None else patience
    deadline = time.monotonic() + limit
    while True:
        held = acquire_slots(wanted, total)
        if len(held) >= min(minimum, wanted) or time.monotonic() >= deadline:
            return held
        # Give everything back while waiting: two waiters never split the slots.
        release_slots(held)
        if tick is not None:
            tick()
        time.sleep(WAIT_STEP + random.random())


@contextmanager
def fast_paint() -> Iterator[None]:
    """Paint faster in this process (see the module notes)."""
    import cv2
    from PIL import Image

    composite = Image.Image.alpha_composite
    warp = cv2.warpAffine

    def alpha_composite(
        self: Any, im: Any, dest: Any = (0, 0), source: Any = (0, 0)
    ) -> Any:
        if (
            tuple(dest) == (0, 0)
            and tuple(source) == (0, 0)
            and getattr(im, "mode", None) == "RGBA"
            and getattr(self, "mode", None) == "RGBA"
            and im.size == self.size
        ):
            box = im.getbbox()
            if box is None:
                return None  # fully transparent: compositing changes nothing
            if box != (0, 0, *im.size):
                return composite(self, im.crop(box), dest=box[:2])
        return composite(self, im, dest, source)

    def warp_affine(src: Any, *args: Any, **kwargs: Any) -> Any:
        shape = getattr(src, "shape", (0, 0))
        if (
            kwargs.get("flags") == cv2.INTER_CUBIC
            and len(shape) >= 2
            and shape[0] * shape[1] >= WARP_LINEAR_PIXELS
        ):
            kwargs["flags"] = cv2.INTER_LINEAR
        return warp(src, *args, **kwargs)

    if os.environ.get("POLARIS_BIHUO_FAST_PAINT") == "off":
        yield
        return
    Image.Image.alpha_composite = alpha_composite  # type: ignore[method-assign]
    cv2.warpAffine = warp_affine
    try:
        yield
    finally:
        Image.Image.alpha_composite = composite  # type: ignore[method-assign]
        cv2.warpAffine = warp


class _FasterEncoder:
    """A renderer's ``subprocess``; its x264 pipe encode uses ``ENCODER_PRESET``."""

    def __init__(self, real: Any) -> None:
        self._real = real

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def Popen(self, cmd: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: N802
        if (
            isinstance(cmd, list)
            and "libx264" in cmd
            and "pipe:0" in cmd
            and "-preset" in cmd
            and cmd.index("-preset") + 1 < len(cmd)
        ):
            cmd = list(cmd)
            cmd[cmd.index("-preset") + 1] = ENCODER_PRESET
        return self._real.Popen(cmd, *args, **kwargs)


def release_slots(held: list[int]) -> None:
    for fd in held:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
    held.clear()


# ----------------------------------------------------------------- transport


def _send(stream: BinaryIO, kind: bytes, value: Any) -> None:
    data = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
    stream.write(HEADER.pack(kind, len(data)))
    stream.write(data)
    stream.flush()


def _read(stream: io.BufferedReader, size: int) -> memoryview:
    buffer = bytearray(size)
    view = memoryview(buffer)
    got = 0
    while got < size:
        chunk = stream.readinto(view[got:])
        if not chunk:
            raise ParallelFramesError("render worker stopped early")
        got += chunk
    return view


class Composited(dict):
    """A frame a worker already composited: one opaque layer, ``frame``.

    12-13: ``render_layers`` suites drew ~17 full-frame RGBA layers per frame
    in the workers and sent all of them (about 140 MB) to the parent, which
    then stacked them alone: the parent was the bottleneck (one core busy,
    five workers at 40%). Now the worker runs the suite's own compositor and
    sends one opaque frame; the parent's compositor hands it back unchanged.
    A plain alpha-stack compositor gives the same pixels from it anyway.
    """


def compositor(module: Any) -> tuple[Any, list[dict[str, Any]]] | None:
    """The function the encode loop stacks ``render_layers`` roles with.

    Returns it and the namespaces that will hand it to the loop (the runtime,
    and its ``core`` when the loop lives there), or None when unclear.
    """
    import inspect

    runtime_ns = vars(module)
    core = runtime_ns.get("core")
    spaces = [runtime_ns] + ([vars(core)] if core is not None else [])
    try:
        source = inspect.getsource(module)
    except (OSError, TypeError):
        return None
    found = re.search(r"core\.composite\s*=\s*(\w+)", source)
    if found is not None:
        fn = runtime_ns.get(found.group(1))
    elif core is not None and callable(getattr(core, "composite", None)):
        fn = core.composite
    else:
        fn = runtime_ns.get("composite")
    if not callable(fn) or "composite(roles)" not in _loop_source(module):
        return None
    return fn, spaces


def _loop_source(module: Any) -> str:
    import inspect

    parts = []
    for owner in (module, vars(module).get("core")):
        fn = getattr(owner, "render_mp4", None) if owner is not None else None
        if fn is not None:
            with suppress(OSError, TypeError):
                parts.append(inspect.getsource(fn))
    return "".join(parts).replace(" ", "")


def _roles(result: Any) -> dict[str, Any]:
    if isinstance(result, tuple) and len(result) >= 2 and isinstance(result[1], dict):
        return result[1]
    return {}


def _shrink(result: Any, factors: tuple[int, ...]) -> dict[str, dict[int, Any]]:
    from PIL import Image

    return {
        name: {factor: image.reduce(factor) for factor in factors}
        for name, image in _roles(result).items()
        if isinstance(image, Image.Image) and image.mode == "RGBA"
    }


@contextmanager
def reused_reductions(pool: Pool) -> Iterator[None]:
    """Serve ``reduce`` of a delivered, unchanged role from its worker's copy."""
    from PIL import Image

    reduce, mutable, thumbnail = (
        Image.Image.reduce,
        Image.Image._ensure_mutable,
        Image.Image.thumbnail,
    )

    def reused(self: Image.Image, factor: Any, box: Any = None) -> Image.Image:
        ready = self.__dict__.get(REDUCED)
        if ready is not None and box is None and type(factor) is int:
            small = ready.get(factor)
            if small is not None:
                pool.reduced += 1
                return small.copy()
        return reduce(self, factor, box)

    # Every in-place change goes through _ensure_mutable (paste, putalpha,
    # ImageDraw, alpha_composite); thumbnail replaces the pixels directly.
    def changing(self: Image.Image) -> None:
        self.__dict__.pop(REDUCED, None)
        mutable(self)

    def shrinking(self: Image.Image, *args: Any, **kwargs: Any) -> Any:
        self.__dict__.pop(REDUCED, None)
        return thumbnail(self, *args, **kwargs)

    Image.Image.reduce = reused  # type: ignore[method-assign]
    Image.Image._ensure_mutable = changing  # type: ignore[method-assign]
    Image.Image.thumbnail = shrinking  # type: ignore[method-assign]
    try:
        yield
    finally:
        Image.Image.reduce = reduce  # type: ignore[method-assign]
        Image.Image._ensure_mutable = mutable  # type: ignore[method-assign]
        Image.Image.thumbnail = thumbnail  # type: ignore[method-assign]


def _receive(stream: io.BufferedReader) -> tuple[bytes, Any]:
    try:
        head = _read(stream, HEADER.size)
        kind, size = HEADER.unpack(head)
        return kind, pickle.loads(_read(stream, size))
    except ParallelFramesError:
        raise
    except Exception as error:  # a broken stream is the accelerator's problem
        raise ParallelFramesError(f"{type(error).__name__}: {error}"[:300]) from error


# -------------------------------------------------------------------- pool


class Pool:
    def __init__(self, spec: Path, workers: int, frames: int, log_dir: Path) -> None:
        self.workers = workers
        self.frames = frames
        self.next = 0
        self.stats: list[dict[str, Any]] = []
        self.inline = 0
        self.closed = False
        self.broken: str | None = None
        self.reduced = 0
        env = dict(os.environ)
        env["POLARIS_BIHUO_WORKER"] = "1"
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
        self.procs = []
        for index in range(workers):
            log = (log_dir / f"parallel-worker-{index}.log").open("wb")
            self.procs.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        "-B",
                        "-X",
                        "utf8",
                        "-m",
                        __name__,
                        str(spec),
                        str(index),
                        str(workers),
                    ],
                    stdout=subprocess.PIPE,
                    stderr=log,
                    stdin=subprocess.DEVNULL,
                    env=env,
                )
            )
            log.close()
            # Fewer, larger pipe transfers for full-canvas layers.
            stdout = self.procs[-1].stdout
            if stdout is not None:
                with suppress(AttributeError, OSError):
                    fcntl.fcntl(stdout, fcntl.F_SETPIPE_SZ, PIPE_BYTES)

    composed = 0  # frames the workers composited (render_layers suites)

    def take(self, n: int) -> Any:
        """The result for frame ``n``; frames come strictly in order."""
        if self.closed:
            raise ParallelFramesError("pool closed")
        while self.next <= n:
            proc = self.procs[self.next % self.workers]
            assert proc.stdout is not None
            kind, value = _receive(proc.stdout)  # type: ignore[arg-type]
            if kind == b"E":
                raise ParallelFramesError(f"worker failed: {value}"[:2000])
            if kind != b"F" or value[0] != self.next:
                raise ParallelFramesError("worker sent frames out of order")
            current = self.next
            self.next += 1
            if current == n:
                if isinstance(value[1], tuple) and isinstance(value[1][0], Composited):
                    self.composed += 1
                roles = _roles(value[1])
                for name, small in value[2].items():
                    if name in roles:
                        roles[name].__dict__[REDUCED] = small
                return value[1]
        raise ParallelFramesError(f"frame {n} was already delivered")

    def finish(self) -> None:
        """Collect each worker's counters after the last frame."""
        for proc in self.procs:
            assert proc.stdout is not None
            kind, value = _receive(proc.stdout)  # type: ignore[arg-type]
            if kind == b"E":
                raise ParallelFramesError(f"worker failed: {value}"[:2000])
            if kind != b"S":
                raise ParallelFramesError("worker sent extra frames")
            self.stats.append(value)
            if proc.wait(timeout=60) != 0:
                raise ParallelFramesError("render worker exited with an error")
        self.closed = True

    def close(self) -> None:
        self.closed = True
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
            if proc.stdout is not None:
                proc.stdout.close()
            proc.wait()


@contextmanager
def execution(
    module: Any,
    payload: dict[str, Any],
    output: Path,
    workers: int,
    module_name: str | None = None,
    total: int | None = None,
) -> Iterator[Pool | None]:
    """Serve ``module.render_frame(cfg, n)`` from worker processes.

    Enter it after every hook that changes the config or the runtime's pure
    drawing, and before the ordered ones (frame policy, layer timeline).
    """
    cfg = payload.get("config")
    name = entry_point(module)
    namespace: dict[str, Any] = (
        (raw_namespace(module) or {}) if name == RAW_ENTRY else vars(module)
    )
    attribute = "render" if name == RAW_ENTRY else name
    original = namespace.get(attribute) if attribute else None
    frames = frame_count(cfg)
    if name is None or original is None or workers < 2 or frames is None:
        yield None
        return
    held = wait_for_slots(workers, 2, total)
    if len(held) < 2:  # other renders still hold the slots: draw in this process
        release_slots(held)
        yield None
        return
    workers = len(held)
    # The renderer requires a new output directory; keep ours beside it.
    work = output.with_name(output.name + "-parallel")
    work.mkdir(parents=True, exist_ok=True)
    spec = work / "input.pickle"
    with spec.open("wb") as stream:
        pickle.dump(
            {
                "template_id": payload["template_id"],
                "payload": payload,
                "entry": name,
                "module": module_name,
            },
            stream,
            protocol=pickle.HIGHEST_PROTOCOL,
        )
    try:
        pool = Pool(spec, workers, frames, work)
    except BaseException:
        release_slots(held)
        raise

    @wraps(original)
    def parallel(c: Any, n: int, *args: Any, **kwargs: Any) -> Any:
        # Only the encoder loop's own calls, in order, come from workers.
        if c is not cfg or args or kwargs or not 0 <= int(n) < frames:
            pool.inline += 1
            return original(c, n, *args, **kwargs)
        if int(n) < pool.next or pool.broken:
            pool.inline += 1
            return original(c, n)
        try:
            return pool.take(int(n))
        except ParallelFramesError as error:
            # Keep every frame already delivered; draw the rest here. A frame
            # the template itself refuses fails here exactly as in one process.
            pool.broken = str(error)[:300]
            pool.close()
            pool.inline += 1
            return original(c, n)

    @wraps(original)
    def parallel_raw(raw: Any, c: Any, n: int, *args: Any, **kwargs: Any) -> Any:
        # The same rules as above, for render(raw, c, n) bundles.
        if c is not cfg or args or kwargs or not 0 <= int(n) < frames:
            pool.inline += 1
            return original(raw, c, n, *args, **kwargs)
        if int(n) < pool.next or pool.broken:
            pool.inline += 1
            return original(raw, c, n)
        try:
            return pool.take(int(n))
        except ParallelFramesError as error:
            pool.broken = str(error)[:300]
            pool.close()
            pool.inline += 1
            return original(raw, c, n)

    assert attribute is not None
    namespace[attribute] = parallel_raw if name == RAW_ENTRY else parallel
    stacked = compositor(module) if name == "render_layers" else None
    restore: list[tuple[dict[str, Any], str, Any]] = []
    if stacked is not None:
        real, spaces = stacked

        @wraps(real)
        def passing(roles: Any, *args: Any, **kwargs: Any) -> Any:
            if isinstance(roles, Composited) and not args and not kwargs:
                return roles["frame"].convert("RGB")
            return real(roles, *args, **kwargs)

        for space in spaces:
            for key, value in list(space.items()):
                if value is real:
                    restore.append((space, key, value))
                    space[key] = passing
    encoder = namespace.get("subprocess") if name == RAW_ENTRY else None
    if encoder is not None and os.environ.get("POLARIS_BIHUO_FAST_PAINT") != "off":
        namespace["subprocess"] = _FasterEncoder(encoder)
    try:
        # Frames the renderer draws itself (a stopped worker) look the same.
        with reused_reductions(pool), fast_paint():
            yield pool
        if pool.next == 0 or pool.broken:
            pass  # unused, or stopped: the renderer drew the rest itself
        elif pool.next != frames:
            raise ParallelFramesError(
                f"renderer used {pool.next} of {frames} parallel frames"
            )
        else:
            pool.finish()
    finally:
        namespace[attribute] = original
        for space, key, value in restore:
            space[key] = value
        if encoder is not None:
            namespace["subprocess"] = encoder
        pool.close()
        release_slots(held)
        spec.unlink(missing_ok=True)


# ------------------------------------------------------------------ worker


def _hooks(module: Any, payload: dict[str, Any]) -> Any:
    """The pure render hooks, in the renderer's order (frame-independent)."""
    from contextlib import ExitStack

    from . import (
        conditional_layout,
        filter_cache,
        opening_card,
        paper_fast,
        raster_cache,
        video_materials,
    )

    stack = ExitStack()
    filters = stack.enter_context(filter_cache.execution())
    rasters = stack.enter_context(raster_cache.native_raster_cache(module))
    stack.enter_context(conditional_layout.execution(module, payload))
    stack.enter_context(video_materials.execution(module, payload))
    opening = stack.enter_context(opening_card.execution(module, payload))
    paper = stack.enter_context(paper_fast.execution(module, payload))
    return stack, rasters, opening, filters, paper


def worker(spec: Path, index: int, workers: int, out: BinaryIO) -> None:
    for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ.setdefault(key, "1")
    import cv2

    cv2.setNumThreads(1)
    from .registry import runtime

    with spec.open("rb") as stream:
        data = pickle.load(stream)
    payload = data["payload"]
    cfg = payload["config"]
    # Tests name a plain module; renders always load the installed runtime.
    module = (
        importlib.import_module(data["module"])
        if data.get("module")
        else runtime(data["template_id"])
    )
    sent: queue.Queue[tuple[bytes, Any] | None] = queue.Queue(maxsize=1)
    failed: list[BaseException] = []

    def sender() -> None:
        try:
            while (item := sent.get()) is not None:
                _send(out, *item)
        except BaseException as error:  # parent went away
            failed.append(error)

    thread = threading.Thread(target=sender, daemon=True)
    thread.start()
    stack, rasters, opening, filters, paper = _hooks(module, payload)
    try:
        with stack, fast_paint():
            render: Callable[..., Any]
            if data["entry"] == RAW_ENTRY:
                found = raw_namespace(module)
                if found is None:
                    raise ParallelFramesError("renderer loop changed")
                frames_in = RawFrames(cfg, found)
                stack.callback(frames_in.close)

                def render(c: Any, n: int) -> Any:
                    # Looked up per call: the pure hooks wrap it in place.
                    return found["render"](frames_in.at(n), c, n)

            else:
                render = getattr(module, data["entry"])
            stacked = (
                compositor(module)
                if data["entry"] == "render_layers"
                and os.environ.get("POLARIS_BIHUO_WORKER_COMPOSITE") != "off"
                else None
            )
            factors = reductions()
            for n in range(index, frame_count(cfg) or 0, workers):
                if failed:
                    raise failed[0]
                result = render(cfg, n)
                if (
                    stacked is not None
                    and isinstance(result, tuple)
                    and len(result) >= 2
                    and isinstance(result[0], dict)
                ):
                    frame = stacked[0](result[0]).convert("RGBA")
                    result = (Composited(frame=frame), *result[1:])
                    sent.put((b"F", (n, result, {})))
                    continue
                sent.put((b"F", (n, result, _shrink(result, factors))))
            stats = {
                "worker": index,
                "raster_hits": rasters.hits,
                "raster_misses": rasters.misses,
                "filter_hits": filters.hits,
                "filter_misses": filters.misses,
                "opening": opening.receipt() if opening is not None else None,
                "paper_fast": paper.receipt() if paper is not None else None,
            }
        sent.put((b"S", stats))
    except BaseException:
        if not failed:
            sent.put((b"E", traceback.format_exc()[-4000:]))
    if not failed:
        sent.put(None)
        thread.join()
    if failed:
        raise SystemExit(1)


def main() -> None:
    spec, index, workers = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    out = sys.stdout.buffer
    # Nothing else may write to the frame stream.
    sys.stdout = sys.stderr
    # Run under the package name: classes the worker pickles (Composited)
    # must load in the parent as app.bihuo_suite.parallel_frames, not __main__.
    name = __spec__.name if __spec__ is not None else __name__
    module = importlib.import_module(name) if __name__ == "__main__" else None
    (module.worker if module is not None else worker)(spec, index, workers, out)


if __name__ == "__main__":
    main()
