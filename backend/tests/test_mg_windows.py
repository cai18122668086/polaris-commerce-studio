"""E3 · MG time avoidance (mg-windows/1): card windows, free time, reduction."""

import json
from fractions import Fraction
from pathlib import Path

from app.mg import overlay, windows
from app.mg.catalog import MG_TEMPLATES, template_supported


def _timeline(path: Path, fills: list[float], *, card: tuple[int, int] | None = None):
    """Rows with a presenter covering ``fill`` of a 1080x1920 frame."""
    rows = []
    for n, fill in enumerate(fills):
        height = round(1920 * fill)
        roles = {
            "background": {
                "bbox": [0, 0, 1080, 1920],
                "peak": 1.0,
                "size": [1080, 1920],
            },
            "presenter": {
                "bbox": [0, 1920 - height, 1080, 1920] if height else None,
                "peak": 1.0 if height else 0.0,
                "size": [1080, 1920],
            },
        }
        if card and card[0] <= n < card[1]:
            roles["info_card"] = {
                "bbox": [100, 300, 900, 700],
                "peak": 1.0,
                "size": [1080, 1920],
            }
        rows.append({"n": n, "roles": roles})
    path.mkdir(parents=True, exist_ok=True)
    (path / "layers-timeline.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", "utf-8"
    )


def _plan(**sections):
    base = {
        "opening_end": 2.0,
        "materials": [],
        "points": [],
        "features": [],
        "conclusion": None,
        "chapters": [],
        "comparisons": [],
    }
    base.update(sections)
    return {"resolved_plan": base}


def test_suite_mg_policies_cover_supported_templates():
    from app.bihuo_suite.kaipai.fonts import contract

    assert len(windows.BIHUO_TEMPLATES) == 25
    catalog = json.loads(
        (Path(windows.__file__).parents[1] / "bihuo_suite/catalog.json").read_text(
            "utf-8"
        )
    )
    enabled = {row["id"] for row in catalog["templates"] if row.get("enabled", True)}
    # 开拍人像和金句口播自带整片画面，不接图文动效。
    portraits = set(contract()["styles"]) | {"jinju-01"}
    assert set(windows.BIHUO_TEMPLATES) | portraits == enabled
    assert set(windows.TEMPLATE_POLICIES) == (enabled - portraits) | {
        windows.APPLE_TEMPLATE
    }
    assert all(not template_supported(template_id) for template_id in portraits)
    assert windows.APPLE_TEMPLATE in MG_TEMPLATES
    assert template_supported("bihuo-04-v1") and template_supported("apple-minimal-v1")
    assert not template_supported("rotation-cards-v1")


def test_card_windows_come_from_the_plan_not_fixed_durations():
    config = _plan(
        opening_end=2.5,
        materials=[{"start": 3.0, "end": 5.0}],
        points=[{"start": 6.0, "end": 6.8}, {"start": 8.0, "end": 9.1}],
        conclusion={
            "first": {"start": 20.0, "end": 21.0},
            "second": {"start": 21.5, "end": 23.0},
        },
        chapters=[{"time": 12.0}],
        comparisons=[
            {
                "left": {"start": 14.0, "end": 15.0},
                "right": {"start": 15.2, "end": 16.0},
            }
        ],
    )
    config["materials"] = [{"start": 94, "end": 167}]  # template units: ignored
    cards = windows.plan_card_windows("bihuo-36-v1", config)
    assert (0, 2500, "opening") in cards
    assert (3000, 5000, "materials") in cards
    assert [c for c in cards if c[2] == "materials"] == [(3000, 5000, "materials")]
    assert (
        6000,
        9100,
        "points",
    ) in cards  # the list card stays from first to last item
    assert (20000, 23000, "conclusion") in cards
    assert (12000, 12000 + windows.MIN_SLOT_MS, "chapters") in cards
    assert (14000, 16000, "comparisons") in cards
    # Same template, a different plan → different windows.
    other = windows.plan_card_windows("bihuo-36-v1", _plan(opening_end=1.0))
    assert other == [(0, 1000, "opening")]


def test_apple_card_windows_use_its_compiled_information_and_media():
    cfg = {
        "opening_end": 2.0,
        "information": [{"component": "T02", "start": 3.0, "end": 9.0}],
        "media": [{"start": 10.0, "render_from": 10.0, "end": 12.24}],
    }
    assert windows.plan_card_windows("apple-minimal-v1", cfg) == [
        (0, 2000, "opening"),
        (3000, 9000, "information:T02"),
        (10000, 12240, "materials"),
    ]


def test_free_slots_need_full_presenter_and_no_card_with_buffers():
    fill = [True] * 300  # 30 s at 10 rows/s
    cards = [(0, 2000, "opening"), (10000, 12000, "points")]
    slots = windows.free_slots(30000, cards, fill, "measured")
    assert slots == [
        (2000 + windows.TAIL_MS, 10000 - windows.LEAD_MS),
        (12000 + windows.TAIL_MS, 30000),
    ]
    # Presenter shrinks to a window between 20 s and 25 s → no MG there.
    fill = [not 200 <= i < 250 for i in range(300)]
    slots = windows.free_slots(30000, cards, fill, "measured")
    assert (12600, 20000) in slots and (25000, 30000) in slots
    assert windows.free_slots(30000, cards, fill, "window") == []
    assert windows.free_slots(30000, cards, None, "measured") == []


def test_short_gaps_are_not_slots_and_budget_reduces_cues():
    fill = [True] * 100
    cards = [(0, 2000, "opening"), (3500, 9000, "features")]
    slots = windows.free_slots(10000, cards, fill, "measured")
    assert slots == []  # 2.6 s–3.1 s is shorter than MIN_SLOT_MS
    assert windows.budget([]) == 0
    assert windows.budget([(0, 2000)]) == 1
    assert windows.budget([(0, 13000)]) == 3
    assert windows.budget([(0, 6000), (10000, 16000)]) == 3


def test_fit_clips_into_free_time_and_keeps_the_speech():
    slots = [(4000, 9000)]
    assert windows.fit((3000, 6000), (3200, 5800), slots) == (4000, 6000)
    assert windows.fit((3000, 4300), (3100, 4200), slots) is None  # too little left
    assert windows.fit((8500, 12000), (9500, 11800), slots) is None  # speech outside
    assert windows.fit((5000, 7000), (5100, 6900), slots) == (5000, 7000)


def test_measured_fill_from_layer_timeline(tmp_path):
    _timeline(tmp_path, [1.0] * 5 + [0.3] * 5)
    assert windows.measured_fill(tmp_path, "bihuo-36-v1") == [True] * 5 + [False] * 5
    (tmp_path / "layers-timeline.jsonl").write_text(
        json.dumps({"roles": {"background": {"bbox": [0, 0, 1080, 1920], "peak": 1}}})
        + "\n"
    )
    assert windows.measured_fill(tmp_path, "bihuo-36-v1") is None  # no presenter role


def test_measured_fill_and_timeline_for_apple(tmp_path):
    frames = [
        {
            "frame": 0,
            "presenterAlphaBox": [0, 0, 1080, 1920],
            "roleBounds": {
                "presenter": [0, 0, 1080, 1920],
                "caption": [300, 1500, 780, 1600],
            },
        },
        {
            "frame": 1,
            "presenterAlphaBox": [27, 518, 513, 883],
            "roleBounds": {"presenter": [27, 518, 513, 883]},
        },
    ]
    (tmp_path / "frame-measurements.json").write_text(json.dumps(frames))
    assert windows.measured_fill(tmp_path, "apple-minimal-v1") == [True, False]
    rows = overlay.load_timeline(tmp_path)
    assert rows[0]["roles"]["caption"] == {"bbox": [300, 1500, 780, 1600], "peak": 1.0}


def test_timing_reports_windowed_and_no_free_time(tmp_path):
    windowed = windows.timing("bihuo-04-v1", _plan(), tmp_path, 10000)
    assert windowed["status"] == "presenter_windowed" and windowed["budget"] == 0
    _timeline(tmp_path, [1.0] * 100)
    busy = _plan(opening_end=2.0, points=[{"start": 2.5, "end": 9.5}])
    assert (
        windows.timing("bihuo-36-v1", busy, tmp_path, 10000)["status"] == "no_free_time"
    )
    free = windows.timing("bihuo-36-v1", _plan(opening_end=2.0), tmp_path, 10000)
    assert free["status"] == "ok" and free["slots"] == [[2600, 10000]]
    assert free["budget"] == 2


def _info(seconds=20):
    return {
        "fps": 25.0,
        "rate": Fraction(25),
        "width": 1080,
        "height": 1920,
        "duration_ms": seconds * 1000,
        "frames": seconds * 25,
    }


def _cue(component, start, end, **params):
    return {
        "component": component,
        "params": params or {"title": "保湿"},
        "start_ms": start,
        "end_ms": end,
    }


def test_schedule_never_overlaps_card_time_and_respects_budget(monkeypatch):
    monkeypatch.setattr(overlay, "faces", lambda *a, **k: [])
    cues = [
        _cue("feature_card", 3000, 5000),  # inside a card window → dropped
        _cue("feature_card", 7000, 9000),
        _cue("feature_card", 12000, 14000),
        _cue("feature_card", 16000, 18000),
    ]
    slots = [(6000, 10000), (11000, 19000)]
    planned, warnings = overlay.schedule(
        cues, _info(), [], Path("x"), "ffmpeg", slots=slots, limit=2
    )
    assert [c["start_ms"] for c in planned] == [7000, 12000]
    assert "feature_card:card_time" in warnings and "feature_card:budget" in warnings
    for cue in planned:
        start, end = cue["first_frame"] / 25 * 1000, (cue["last_frame"] + 1) / 25 * 1000
        assert any(lo <= start and end <= hi + 40 for lo, hi in slots)


def test_apply_records_no_free_time_without_error(tmp_path, monkeypatch):
    monkeypatch.setattr(overlay, "probe", lambda *a, **k: _info(10))
    monkeypatch.setattr(overlay, "_sha", lambda p: "0" * 64)
    import app.mg.render as render

    monkeypatch.setattr(render, "verify_resources", lambda: {})
    final = tmp_path / "final.mp4"
    final.write_bytes(b"x")
    payload = {
        "template_id": "bihuo-04-v1",
        "config": _plan(),
        "supplement_mg": {"cues": [_cue("feature_card", 3000, 5000)]},
    }
    receipt = overlay.apply_supplement_mg(payload, tmp_path, final)
    assert receipt["status"] == "no_free_time"
    assert receipt["timing"]["status"] == "presenter_windowed"
    assert "小窗" in windows.note(receipt)
    assert final.read_bytes() == b"x"


def test_merchant_notes():
    assert windows.note(None) is None
    assert (
        windows.note({"status": "applied", "requested": 2, "applied": [{}, {}]})
        == "已加 2 处 MG 动效。"
    )
    assert "自动省略" in windows.note(
        {"status": "applied", "requested": 4, "applied": [{}]}
    )
    assert "时段太短" in windows.note(
        {"status": "no_free_time", "timing": {"status": "no_free_time"}}
    )
    assert "成片不受影响" in windows.note({"status": "failed"})


def test_recorded_card_plan_covers_runtimes_without_resolved_plan(tmp_path):
    resolved = {
        "opening_end": 3.0,
        "materials": [{"start": 4.0, "end": 6.0, "path": "/x.jpg", "asset_id": "a"}],
        "points": [{"start": 7.0, "end": 8.0, "text": "一"}],
        "features": [],
        "conclusion": None,
        "chapters": [],
        "comparisons": [],
        "captions": [{"text": "不记录"}],
    }
    recorded = windows.card_plan(resolved)
    assert "captions" not in recorded and recorded["materials"] == [
        {"start": 4.0, "end": 6.0}
    ]
    # A production-schema config (no resolved_plan) still gets its card time.
    config = {"schema": "bihuo.whitecard-production/1", "duration": 20.0}
    assert windows.plan_card_windows("bihuo-40-v1", config) == []
    cards = windows.plan_card_windows("bihuo-40-v1", config, recorded)
    assert cards == [
        (0, 3000, "opening"),
        (4000, 6000, "materials"),
        (7000, 8000, "points"),
    ]


def test_face_fallback_when_runtime_records_no_presenter(tmp_path):
    (tmp_path / "layers-timeline.jsonl").write_text('{"n": 0, "roles": {}}\n')
    recorded = windows.card_plan({"opening_end": 2.0})
    widths = [0.4] * 20  # 10 s of full-frame presenter at 0.5 s steps
    calls = []

    def fallback():
        calls.append(1)
        return windows.face_fill(widths)

    result = windows.timing(
        "bihuo-40-v1", {}, tmp_path, 10000, recorded=recorded, fallback=fallback
    )
    assert calls == [1] and result["measurement"] == "faces"
    assert result["slots"] == [[2600, 10000]]
    assert windows.face_fill([0.12, 0.3, 0.0]) == [False, True, False]
    windowed = windows.timing("bihuo-02-v1", {}, tmp_path, 10000, fallback=fallback)
    assert windowed["status"] == "presenter_windowed" and calls == [1]


def test_unmeasured_layout_keeps_cards_out_of_the_caption_band(monkeypatch):
    monkeypatch.setattr(overlay, "faces", lambda *a, **k: [])
    planned, _ = overlay.schedule(
        [_cue("feature_card", 3000, 5000)],
        _info(),
        [{"n": 0, "roles": {}}],
        Path("x"),
        "ffmpeg",
        slots=[(0, 20000)],
        limit=3,
    )
    assert (
        planned
        and planned[0]["y"] + 300 * planned[0]["scale"] <= overlay.UNMEASURED_LOWER[1]
    )


def test_apple_wrapper_records_mg_receipt_and_new_final_sha(tmp_path, monkeypatch):
    from app.mg import apple_render

    def fake_apple(cfg, output):
        output.mkdir()
        (output / "final.mp4").write_bytes(b"v")
        (output / "render-receipt.json").write_text(json.dumps({"final_sha256": "old"}))

    seen = {}

    def fake_apply(payload, output, final):
        seen["payload"] = payload
        return {"status": "applied", "final_sha256": "new", "applied": [{}]}

    monkeypatch.setattr(apple_render, "apple_render", fake_apple)
    monkeypatch.setattr(apple_render, "apply_supplement_mg", fake_apply)
    cfg = {"opening_end": 2.0, "supplement_mg": {"cues": []}}
    apple_render.render(cfg, tmp_path / "out")
    receipt = json.loads((tmp_path / "out/render-receipt.json").read_text())
    assert (
        receipt["final_sha256"] == "new"
        and receipt["supplement_mg"]["status"] == "applied"
    )
    assert seen["payload"]["template_id"] == "apple-minimal-v1"
    assert seen["payload"]["config"] is cfg


def test_mg_prepare_request_accepts_suites_and_apple_not_motion_originals():
    from uuid import uuid4

    import pytest
    from pydantic import ValidationError

    from app.video_editing_contracts import EditingPlanningTaskCreate

    for template in ("bihuo-04-v1", "apple-minimal-v1"):
        EditingPlanningTaskCreate.model_validate(
            {
                "request_id": str(uuid4()),
                "mode": "prepare",
                "template_id": template,
                "supplement": {"mg": {"style": "paper"}},
            }
        )
    with pytest.raises(ValidationError):
        EditingPlanningTaskCreate.model_validate(
            {
                "request_id": str(uuid4()),
                "mode": "prepare",
                "template_id": "rotation-cards-v1",
                "supplement": {"mg": {"style": "paper"}},
            }
        )


def test_close_up_presenter_leaves_room_on_the_chest():
    # Measured on dev bihuo-36 render f060c3fb (head box at 46 s) + its caption.
    from app.bihuo_suite.subject import expand

    face = expand((170, 283, 737, 1078), *overlay.FACE_PAD)
    caption = (153, 1590, 866, 1679)
    spot = overlay.place("feature_card", [face, caption], (1080, 1920), {"title": "x"})
    assert spot is not None
    x, y, scale = spot
    assert (
        y >= face[3] + overlay.MARGIN and y + 300 * scale <= caption[1] - overlay.MARGIN
    )


def test_note_explains_no_room_separately():
    receipt = {
        "status": "nothing_to_apply",
        "warnings": ["feature_card:no_space"],
        "timing": {"status": "ok"},
    }
    assert "不挡人脸和字幕" in windows.note(receipt)
