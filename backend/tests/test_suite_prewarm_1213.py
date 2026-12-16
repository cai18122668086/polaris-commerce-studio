import json
from pathlib import Path
from types import SimpleNamespace

from app import video_editing_suite_prewarm as prewarm
from app.motion_library import sha256


def _settings(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        video_editing_tasks_dir=tmp_path / "tasks",
        video_editing_frame_policy="bihuo-frame/1",
    )


def _cache(tmp_path: Path, settings, source: Path, duration: float) -> Path:
    root = prewarm.cache_root(settings, sha256(source), duration)
    root.mkdir(parents=True)
    (root / "suite-source.mp4").write_bytes(b"prepared")
    (root / "suite-source-reframe.json").write_text("{}")
    files = {
        n: sha256(root / n) for n in ("suite-source.mp4", "suite-source-reframe.json")
    }
    done = {
        **prewarm._key(settings, sha256(source), duration),
        "final": "suite-source.mp4",
        "final_sha256": files["suite-source.mp4"],
        "reframe_receipt": {"applied": False, "shift_px": 0},
        "files": files,
    }
    (root / "done.json").write_text(json.dumps(done))
    return root


def test_adopt_links_the_prepared_source_into_the_task(tmp_path):
    settings = _settings(tmp_path)
    source = tmp_path / "upload.mp4"
    source.write_bytes(b"upload")
    _cache(tmp_path, settings, source, 93.5)
    task = tmp_path / "task"
    got = prewarm.adopt(source, sha256(source), 93.5, task, settings, lambda *a: None)
    assert got is not None
    path, receipt = got
    assert path == task / "suite-source.mp4" and path.read_bytes() == b"prepared"
    assert receipt == {"applied": False, "shift_px": 0}
    assert (task / "suite-source-reframe.json").is_file()
    # Nothing prepared for another duration (another transcript).
    assert prewarm.adopt(source, sha256(source), 90.0, task, settings, print) is None
    # A prewarm start is not needed any more.
    assert prewarm.start(source, sha256(source), 93.5, settings) is False


def test_adopt_refuses_a_changed_or_stale_cache(tmp_path):
    settings = _settings(tmp_path)
    source = tmp_path / "upload.mp4"
    source.write_bytes(b"upload")
    root = _cache(tmp_path, settings, source, 10.0)
    (root / "suite-source.mp4").write_bytes(b"tampered")
    task = tmp_path / "task"
    assert prewarm.adopt(source, sha256(source), 10.0, task, settings, print) is None
    root = _cache(tmp_path / "b", settings, source, 11.0)
    settings.video_editing_frame_policy = "off"
    assert prewarm.adopt(source, sha256(source), 11.0, task, settings, print) is None
