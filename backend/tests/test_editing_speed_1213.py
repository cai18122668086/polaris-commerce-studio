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
        "bihuo-34-v1",
        "bihuo-40-v1",
    ]:
        module = runtime(template_id)
        assert parallel_frames.entry_point(module) == parallel_frames.RAW_ENTRY
        assert parallel_frames.raw_namespace(module) is not None
    assert parallel_frames.entry_point(runtime("bihuo-15-v1")) == "render_frame"


def _plan():
    captions, clock = [], 0.0
    for i in range(30):
        captions.append({"text": f"第{i}句", "start": clock, "end": clock + 2.9})
        clock += 3.0  # 0.1 s pauses
    return {"start": 0.0, "end": clock, "captions": captions}


def test_kaipai_segments_cover_every_frame_and_cue_outside_materials():
    from app.bihuo_suite.kaipai_segments import cuts, segment_plan

    plan = _plan()
    plan["materials"] = [{"kind": "image", "start_frame": 600, "end_frame": 900}]
    found = cuts(plan, 4, 25, 4)
    total = round(plan["end"] * 25)
    assert len(found) == 3 and found == sorted(found)
    assert not any(600 < frame < 900 for frame in found)
    edges = [0, *found, total]
    parts = [
        segment_plan(plan, 4, 25, a, b, total)
        for a, b in zip(edges, edges[1:], strict=False)
    ]
    assert sum(round((p["end"] - p["start"]) * 25) for p in parts) == total
    assert all(p["mute"] and p["_title_start"] == 0.0 for p in parts)
    assert sum(len(p["materials"]) for p in parts) == 1
    for part in parts:  # every cue on screen in the segment, own times kept
        shown = {c["text"] for c in part["captions"]}
        for cue in plan["captions"]:
            if cue["start"] < part["end"] and cue["end"] > part["start"]:
                assert cue["text"] in shown
    assert {c["text"] for p in parts for c in p["captions"]} == {
        c["text"] for c in plan["captions"]
    }


def test_back_to_back_cues_still_cut():
    from app.bihuo_suite.kaipai_segments import cuts

    plan = {
        "start": 0.0,
        "end": 60.0,
        "captions": [
            {"text": "x", "start": i * 1.97, "end": (i + 1) * 1.97} for i in range(30)
        ],
    }
    assert len(cuts(plan, 4, 30, 3)) == 2
