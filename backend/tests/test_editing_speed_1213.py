"""12-13 speed work: matte only what is read, parallel renderer bundles."""

from pathlib import Path

from app.bihuo_suite import parallel_frames
from app.bihuo_suite.registry import runtime
from app.video_editing_foreground_fast import KEY_STEP, FrameProbe, plan_chunks


def test_chunks_cover_needed_frames_and_infer_only_key_frames():
    needed = list(range(0, 103))
    chunks = plan_chunks(needed, 103, 4)
    assert [n for c in chunks for n in c["frames"]] == needed
    for chunk in chunks:
        assert all(k % KEY_STEP == 0 or k == 102 for k in chunk["keys"])
        for n in chunk["frames"]:
            a = n - n % KEY_STEP
            assert a in chunk["keys"]
            assert n == a or min(a + KEY_STEP, 102) in chunk["keys"]
    assert plan_chunks([], 10, 4) == []


def test_probe_records_exactly_the_frames_a_template_reads(tmp_path: Path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    probe = FrameProbe(source, tmp_path / "probe")
    frames = probe["frames"]
    ref = frames.get("12")
    assert Path(ref["path"]).is_file() and ref["sha256"]
    assert frames.get(40, None) and "7" in frames
    assert probe.asked == {7, 12, 40}
    assert probe.get("model_sha256") and probe["fps"] == 25


def test_renderer_bundles_get_parallel_frames():
    for template_id in [
        "bihuo-11-v1",
        "bihuo-16-v1",
        "bihuo-19-v1",
        "bihuo-26-v1",
        "bihuo-33-v1",
        "bihuo-40-v1",
    ]:
        module = runtime(template_id)
        assert parallel_frames.entry_point(module) == parallel_frames.RAW_ENTRY
        assert parallel_frames.raw_namespace(module) is not None
    assert parallel_frames.entry_point(runtime("bihuo-15-v1")) == "render_frame"
