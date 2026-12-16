"""Prepare a full-suite source while the plan is written (``suite-prewarm/1``).

12-13, five-minute target. A full-suite render first prepares the upload
(1080x1920, 25 fps; ``suite-source-fast``), holds a short video tail and
measures the presenter's face for the static reframe: about 35 s on a 93 s
upload, all of it after the plan is done. None of it depends on the plan, and
the planning tasks before it mostly wait for the language model. So the
planning worker starts the very same chain here, in a detached process, into
a cache folder bound to the original upload (sha256) and the spoken duration.

``adopt`` is called by the render in place of that chain. It waits for a
running preparation (at most ``WAIT_SECONDS``), checks the files against the
receipt and links them into the task folder under their usual names. Anything
missing, stale or broken returns ``None`` and the render prepares the source
itself, exactly as before.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

VERSION = "suite-prewarm/1"
FOLDER = "_suite_prewarm"
WAIT_SECONDS = 180.0
KEEP_SECONDS = 24 * 3600
FILES = (
    "suite-source.mp4",
    "suite-source-receipt.json",
    "suite-source-held.mp4",
    "suite-source-reframed.mp4",
    "suite-source-reframe.json",
)


def cache_root(settings: Any, source_sha: str, duration: float) -> Path:
    return (
        Path(settings.video_editing_tasks_dir)
        / FOLDER
        / f"{source_sha}-{round(duration * 1000)}"
    )


def _key(settings: Any, source_sha: str, duration: float) -> dict[str, Any]:
    from . import video_editing_suite_source_fast
    from .bihuo_suite import reframe

    return {
        "version": VERSION,
        "source_sha256": source_sha,
        "duration": duration,
        "frame_policy": settings.video_editing_frame_policy,
        "reframe": reframe.VERSION,
        "source_module": _sha_text(Path(video_editing_suite_source_fast.__file__)),
        "reframe_module": _sha_text(Path(reframe.__file__)),
    }


def _sha_text(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def start(source: Path, source_sha: str, duration: float, settings: Any) -> bool:
    """Start the preparation in the background; False when not needed."""
    root = cache_root(settings, source_sha, duration)
    if (root / "done.json").is_file():
        return False
    root.mkdir(parents=True, exist_ok=True)
    _sweep(root.parent)
    with (root / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False  # already running
        fcntl.flock(lock, fcntl.LOCK_UN)
    spec = root / "spec.json"
    spec.write_text(
        json.dumps(
            {"source": str(source), "source_sha256": source_sha, "duration": duration}
        )
    )
    with (root / "prewarm.log").open("ab") as log:
        subprocess.Popen(
            [sys.executable, "-B", "-m", "app.video_editing_suite_prewarm", str(spec)],
            cwd=str(Path(__file__).resolve().parent.parent),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    return True


def _sweep(folder: Path) -> None:
    now = time.time()
    for item in folder.iterdir():
        with contextlib.suppress(OSError):
            if item.is_dir() and now - item.stat().st_mtime > KEEP_SECONDS:
                shutil.rmtree(item, ignore_errors=True)


def _prepare(spec_path: Path) -> None:
    from .config import Settings
    from .motion_library import atomic_json, sha256
    from .video_editing_suite_source_fast import prepare as prepare_source
    from .video_editing_suite_source_hold import hold_tail

    spec = json.loads(spec_path.read_text())
    settings = Settings()
    source, duration = Path(spec["source"]), float(spec["duration"])
    root = spec_path.parent
    with (root / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return
        if (root / "done.json").is_file():
            return
        if sha256(source) != spec["source_sha256"]:
            raise SystemExit("source changed")

        def guard(*_: Any, **__: Any) -> None:
            return None

        os.nice(5)  # a render that is already running comes first
        started = time.monotonic()
        path = prepare_source(source, duration, root, settings, guard)
        path = hold_tail(path, duration, root, settings, guard)
        reframe_receipt = None
        if settings.video_editing_frame_policy != "off":
            from .bihuo_suite.reframe import prepare as reframe_source

            path, reframe_receipt = reframe_source(path, root, settings, guard)
        atomic_json(
            root / "done.json",
            {
                **_key(settings, spec["source_sha256"], duration),
                "final": path.name if path.parent == root else str(path),
                "final_sha256": sha256(path),
                "reframe_receipt": reframe_receipt,
                "files": {
                    name: sha256(root / name)
                    for name in FILES
                    if (root / name).is_file()
                },
                "seconds": round(time.monotonic() - started, 1),
            },
        )


def adopt(
    source: Path,
    source_sha: str,
    duration: float,
    task_root: Path,
    settings: Any,
    guard: Callable[..., None],
) -> tuple[Path, dict[str, Any] | None] | None:
    """The prepared source and reframe receipt, linked into ``task_root``."""
    import logging

    from .motion_library import sha256

    log = logging.getLogger(__name__)
    root = cache_root(settings, source_sha, duration)
    if os.environ.get("POLARIS_SUITE_PREWARM") == "off" or not root.is_dir():
        return None
    try:
        deadline = time.monotonic() + WAIT_SECONDS
        with (root / ".lock").open("w") as lock:
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        return None
                    guard("preparing_source")
                    time.sleep(1)
            done_path = root / "done.json"
            if not done_path.is_file():
                return None
            done = json.loads(done_path.read_text())
            if any(
                done.get(k) != v
                for k, v in _key(settings, source_sha, duration).items()
            ):
                return None
            if sha256(source) != source_sha:
                return None
            files = done.get("files", {})
            for name, digest in files.items():
                if sha256(root / name) != digest:
                    return None
            task_root.mkdir(parents=True, exist_ok=True)
            for name in files:
                target = task_root / name
                target.unlink(missing_ok=True)
                try:
                    os.link(root / name, target)
                except OSError:
                    shutil.copy2(root / name, target)
            final = Path(done["final"])
            path = final if final.is_absolute() else task_root / final
            if not path.is_file() or sha256(path) != done["final_sha256"]:
                return None
            return path, done.get("reframe_receipt")
    except Exception:  # noqa: BLE001 — the render prepares the source itself
        log.warning("suite_prewarm_adopt_failed root=%s", root.name, exc_info=True)
        return None


if __name__ == "__main__":
    _prepare(Path(sys.argv[1]))
