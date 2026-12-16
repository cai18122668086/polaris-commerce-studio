"""12-12: suite frames drawn in worker processes are exactly the frames drawn
in one process, in order; a stopped worker leaves the rest to the renderer."""

import json

import pytest

from app import video_editing_bihuo_cached_render as runner
from app.bihuo_suite import parallel_frames
from tests import parallel_frames_fixture as fixture

FRAMES = 23
GiB = 1024**3


@pytest.fixture(autouse=True)
def slots(tmp_path, monkeypatch):
    monkeypatch.setenv("POLARIS_BIHUO_SLOT_DIR", str(tmp_path / "slots"))


def payload(**config):
    return {"template_id": "fixture", "config": {"frame_count": FRAMES, **config}}


def as_bytes(result):
    rgb, roles, meta = result
    return rgb.tobytes(), {k: v.tobytes() for k, v in roles.items()}, meta


def test_workers_return_exactly_the_one_process_frames_in_order(tmp_path):
    data = payload(blue=9)
    cfg = data["config"]
    with parallel_frames.execution(
        fixture, data, tmp_path / "r", 3, module_name=fixture.__name__, total=8
    ) as pool:
        got = [as_bytes(fixture.render_frame(cfg, n)) for n in range(FRAMES)]
        # An earlier frame asked again is drawn in this process.
        again = as_bytes(fixture.render_frame(cfg, 4))
    original = fixture.render_frame
    assert [as_bytes(original(cfg, n)) for n in range(FRAMES)] == got
    assert again == got[4] and pool.inline == 1
    assert [row["worker"] for row in pool.stats] == [0, 1, 2]
    assert not (tmp_path / "r-parallel" / "input.pickle").exists()
    assert not (tmp_path / "r").exists()  # the renderer's own directory stays new


def test_a_frame_the_template_refuses_fails_as_in_one_process(tmp_path):
    data = payload(fail_at=7)
    with (
        pytest.raises(ValueError, match="fixture frame"),
        parallel_frames.execution(
            fixture, data, tmp_path / "r", 2, module_name=fixture.__name__, total=8
        ),
    ):
        for n in range(FRAMES):
            fixture.render_frame(data["config"], n)
    assert fixture.render_frame.__name__ == "render_frame"  # restored


def test_unused_workers_are_closed_without_error(tmp_path):
    data = payload()
    with parallel_frames.execution(
        fixture, data, tmp_path / "r", 2, module_name=fixture.__name__, total=8
    ) as pool:
        fixture.render_frame(dict(data["config"]), 0)  # another config object
    assert pool.inline == 1 and pool.next == 0


def test_a_killed_worker_leaves_the_remaining_frames_to_the_renderer(tmp_path):
    data = payload(die_at=9, blue=5)
    cfg = data["config"]
    with parallel_frames.execution(
        fixture, data, tmp_path / "r", 3, module_name=fixture.__name__, total=8
    ) as pool:
        got = [as_bytes(fixture.render_frame(cfg, n)) for n in range(FRAMES)]
    clean = {k: v for k, v in cfg.items() if k != "die_at"}
    assert got == [as_bytes(fixture.render_frame(clean, n)) for n in range(FRAMES)]
    # Frames in flight when the worker died are drawn again here.
    assert pool.broken and 0 < pool.next <= 9
    assert pool.inline == FRAMES - pool.next
    assert len(parallel_frames.acquire_slots(8, 8)) == 8  # every slot is free


def test_renders_share_the_container_slots(tmp_path):
    first = parallel_frames.acquire_slots(4, 5)
    second = parallel_frames.acquire_slots(4, 5)
    assert (len(first), len(second)) == (4, 1)
    parallel_frames.release_slots(second)
    data = payload()
    # One free slot is not worth a pool: this render draws in one process.
    with parallel_frames.execution(
        fixture, data, tmp_path / "r", 2, module_name=fixture.__name__, total=5
    ) as pool:
        assert pool is None
    parallel_frames.release_slots(first)
    assert len(parallel_frames.acquire_slots(8, 5)) == 5


@pytest.mark.parametrize(
    ("quota", "memory", "frames", "expected"),
    [
        (2.0, 64 * GiB, 2000, 0),
        (3.0, 64 * GiB, 2000, 2),
        (4.0, 64 * GiB, 2000, 3),
        (6.0, 64 * GiB, 2000, 5),
        (16, 64 * GiB, 2000, 5),
        (6.0, 64 * GiB, 100, 0),
        (6.0, 7 * GiB, 2000, 5),  # 12-13: one render takes every slot
        (6.0, 4 * GiB, 2000, 0),  # one slot only
    ],
)
def test_worker_count_follows_cpu_and_memory(
    monkeypatch, quota, memory, frames, expected
):
    monkeypatch.delenv("POLARIS_BIHUO_PARALLEL", raising=False)
    assert parallel_frames.planned_workers(frames, quota, memory) == expected
    monkeypatch.setenv("POLARIS_BIHUO_PARALLEL", "off")
    assert parallel_frames.planned_workers(frames, quota, memory) == 0
    assert parallel_frames.total_slots(6.0, 7 * GiB) == 5


def test_frame_count_keys():
    assert parallel_frames.frame_count({"frame_count": 5}) == 5
    assert parallel_frames.frame_count({"frames": 6}) == 6
    assert parallel_frames.frame_count({"total_frames": 7}) == 7
    assert parallel_frames.frame_count({"frames": True}) is None
    assert parallel_frames.frame_count(None) is None


def test_the_render_falls_back_to_one_process_on_accelerator_trouble(
    tmp_path, monkeypatch
):
    import hashlib
    import sys
    from contextlib import contextmanager
    from types import ModuleType

    module = ModuleType("fallback_native_suite")
    module.render_frame = lambda cfg, n: None
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(runner, "runtime", lambda _: module)
    monkeypatch.setattr(parallel_frames, "planned_workers", lambda frames: 2)
    attempts = []

    @contextmanager
    def broken(module_, payload_, output, workers):
        attempts.append(workers)
        output.mkdir(parents=True)
        (output / "partial").write_text("x")
        raise parallel_frames.ParallelFramesError("worker stopped early")
        yield  # pragma: no cover

    monkeypatch.setattr(parallel_frames, "execution", broken)

    def native_render(data, output):
        output.mkdir()
        final = output / "final.mp4"
        final.write_bytes(b"one process")
        (output / "render-receipt.json").write_text(
            json.dumps({"final_sha256": hashlib.sha256(b"one process").hexdigest()})
        )
        return final

    monkeypatch.setattr(runner, "native_render", native_render)
    final = runner.render(payload(), tmp_path / "out")
    receipt = json.loads((final.parent / "render-receipt.json").read_text())
    assert attempts == [2]
    assert receipt["parallel_render"]["fallback"] == "worker stopped early"
    assert receipt["parallel_render"]["workers"] == 0
    assert not (final.parent / "partial").exists()


def test_worker_reductions_are_reused_only_for_unchanged_roles(tmp_path):
    from PIL import ImageDraw

    data = payload(blue=7)
    cfg = data["config"]
    with parallel_frames.execution(
        fixture, data, tmp_path / "r", 2, module_name=fixture.__name__, total=8
    ) as pool:
        results = [fixture.render_frame(cfg, n) for n in range(FRAMES)]
        card = results[5][1]["card"]
        assert card.reduce(8).tobytes() == card.copy().reduce(8).tobytes()
        assert pool.reduced == 1
        ImageDraw.Draw(card).point((0, 0), fill=(255, 255, 255, 255))
        assert card.reduce(8).tobytes() == card.copy().reduce(8).tobytes()
        assert pool.reduced == 1  # drawn on: computed again
    assert "_polaris" not in repr(vars(type(card)).get("reduce"))
