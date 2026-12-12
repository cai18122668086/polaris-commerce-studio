"""R4/E2 计费口径: failed plannings are free and retried once by the platform;
the first 换一版 of a finished item is free, later ones are charged."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app import services
from app import video_credit_billing as video_credits
from app import video_work_editing as editing
from app.models import CreditReservationRecord, WorkspaceCreditAccountRecord
from app.video_editing_task_models import EditingPlanningTaskRecord
from app.video_work_editing_models import VideoWorkEditingRunRecord
from tests.test_video_projects import base
from tests.test_video_work_editing import (
    add_finals,
    drive_to_render,
    finish_renders,
    finished_batch,
    generates,
    phases,
    poll,
    prepare_world,
    redo,
    run_planning,
    submit,
)

pytest_plugins = ["tests.test_video_projects"]
PRICES = {"editing_planning": 40, "editing_render": 25}


@pytest.fixture(params=["priced", "unpriced"])
def pricing(request, monkeypatch):
    """Prices on (enforced, 40 + 25) or the gray-test ``{}``."""
    table = PRICES if request.param == "priced" else {}
    monkeypatch.setattr(video_credits, "price_for", lambda _s, a: table.get(a))
    services.set_quota_enabled(True)
    services.set_credit_enforcement_enabled(request.param == "priced")
    try:
        yield request.param
    finally:
        services.set_credit_enforcement_enabled(False)


def fund(factory, ws, credits=1000):
    with factory() as session:
        session.get(WorkspaceCreditAccountRecord, ws).balance_credits = credits
        session.commit()


def ledger(factory, ws):
    """((balance, reserved), [(action, status, billing of its planning)])."""
    video_credits.sweep(factory)
    with factory() as session:
        account = session.get(WorkspaceCreditAccountRecord, ws)
        rows = session.scalars(
            select(CreditReservationRecord)
            .where(CreditReservationRecord.owner_type == "video_planning")
            .order_by(CreditReservationRecord.created_at)
        ).all()
        return (account.balance_credits, account.reserved_credits), [
            (row.charge_action, row.status) for row in rows
        ]


def current_generate(factory, item_id=None):
    with factory() as session:
        query = select(VideoWorkEditingRunRecord)
        if item_id:
            query = query.where(VideoWorkEditingRunRecord.item_id == item_id)
        run = session.scalars(query).first()
        return session.get(EditingPlanningTaskRecord, run.generate_task_id)


def fail_generate(factory, code, item_id=None):
    """The planning finally failed (after E1's repair, feedback and fallback)."""
    row = current_generate(factory, item_id)
    with factory() as session:
        row = session.get(EditingPlanningTaskRecord, row.id)
        row.status, row.error_code = "failed", code
        session.commit()
        return row.id


def funded_finished(video, tmp_path, monkeypatch):
    """One finished item, paid from a funded account."""
    world = prepare_world(video, tmp_path, monkeypatch, count=1)
    client, ws, settings, factory, semantic, batch = world
    fund(factory, ws)
    submit(client, ws, batch)
    drive_to_render(client, ws, batch, factory, settings, semantic)
    finish_renders(factory)
    assert phases(poll(client, ws, batch)) == ["done"]
    add_finals(factory)
    return world


def to_generate(client, ws, batch, factory, settings, semantic):
    """From queued/transcribing to a queued paid planning."""
    poll(client, ws, batch)
    run_planning(factory, settings, semantic, "prepare")
    return poll(client, ws, batch)


@pytest.mark.parametrize(
    "code",
    [
        "EDITING_PLAN_CONTRACT_INVALID",
        "VIDEO_ASSISTANCE_FAILED",
        "EDITING_PLAN_ALREADY_SUBMITTED",
    ],
)
def test_failed_planning_is_free_and_retried_once_by_the_platform(
    video, tmp_path, monkeypatch, pricing, code
):
    client, ws, settings, factory, semantic, batch = prepare_world(
        video, tmp_path, monkeypatch, count=1
    )
    fund(factory, ws)
    submit(client, ws, batch)
    to_generate(client, ws, batch, factory, settings, semantic)
    first = fail_generate(factory, code)
    view = poll(client, ws, batch)
    row, item = view["editing"][0], view["batch"]["items"][0]
    # Not failed: the platform started its own retry (a new attempt).
    assert row["phase"] == "transcribing" and row["attempt"] == 2
    assert row["platform_retried"] and row["error"] is None
    assert (item["stage"], item["status"]) == ("editing", "running")
    if pricing == "priced":
        # The failed planning and its preview hold are returned.
        assert ledger(factory, ws) == (
            (1000, 0),
            [("editing_planning", "released"), ("editing_render", "released")],
        )
    to_generate(client, ws, batch, factory, settings, semantic)
    retry = current_generate(factory)
    assert retry.id != first and retry.checkpoint.get("billing") == "platform_retry"
    assert generates(factory) == 2
    if pricing == "priced":
        # No planning hold for the platform's retry; the render is held as usual.
        assert ledger(factory, ws)[1][2:] == [("editing_render", "active")]
    run_planning(factory, settings, semantic, "generate")
    poll(client, ws, batch)
    finish_renders(factory)
    assert phases(poll(client, ws, batch)) == ["done"]
    balance, holds = ledger(factory, ws)
    if pricing == "priced":
        assert balance == (1000 - PRICES["editing_render"], 0)
        assert holds[2:] == [("editing_render", "settled")]
    else:
        assert balance == (1000, 0) and holds == []


def test_the_retry_failing_too_marks_the_item_failed_and_charges_nothing(
    video, tmp_path, monkeypatch, pricing
):
    client, ws, settings, factory, semantic, batch = prepare_world(
        video, tmp_path, monkeypatch, count=1
    )
    fund(factory, ws)
    submit(client, ws, batch)
    to_generate(client, ws, batch, factory, settings, semantic)
    fail_generate(factory, "EDITING_PLANNING_INTERNAL_ERROR")
    poll(client, ws, batch)
    to_generate(client, ws, batch, factory, settings, semantic)
    fail_generate(factory, "EDITING_PLAN_TIME_LIMIT_EXCEEDED")
    view = poll(client, ws, batch)
    row, item = view["editing"][0], view["batch"]["items"][0]
    assert row["phase"] == "failed" and row["can_retry"] and row["attempt"] == 2
    assert "自动重试过一次" in row["error"] and "按次计费" not in row["error"]
    assert (item["status"], item["error"]) == ("failed", row["error"])
    # Exactly one automatic retry: nothing else was created.
    assert generates(factory) == 2
    assert phases(poll(client, ws, batch)) == ["failed"]
    balance, holds = ledger(factory, ws)
    assert balance == (1000, 0)
    assert all(status == "released" for _, status in holds)
    # The user's own retry is a normal edit again (held when priced).
    retried = client.post(base(ws) + f"/work-items/{row['item_id']}/editing-retry")
    assert retried.json()["editing"][0]["attempt"] == 3
    to_generate(client, ws, batch, factory, settings, semantic)
    assert current_generate(factory).checkpoint.get("billing") is None
    if pricing == "priced":
        assert ledger(factory, ws)[0] == (1000, 65)


@pytest.mark.parametrize(
    "code", ["EDITING_PLANNING_DISABLED", "BUDGET_LIMIT_EXCEEDED", None]
)
def test_user_or_configuration_stops_are_not_retried(
    video, tmp_path, monkeypatch, code
):
    client, ws, settings, factory, semantic, batch = prepare_world(
        video, tmp_path, monkeypatch, count=1
    )
    submit(client, ws, batch)
    to_generate(client, ws, batch, factory, settings, semantic)
    if code is None:  # cancelled by the user
        row = current_generate(factory)
        with factory() as session:
            session.get(EditingPlanningTaskRecord, row.id).status = "cancelled"
            session.commit()
    else:
        fail_generate(factory, code)
    row = poll(client, ws, batch)["editing"][0]
    assert row["phase"] == "failed" and not row["platform_retried"]
    assert generates(factory) == 1


def test_first_redo_is_free_and_the_second_is_charged(
    video, tmp_path, monkeypatch, pricing
):
    world = funded_finished(video, tmp_path, monkeypatch)
    client, ws, settings, factory, semantic, batch = world
    before = ledger(factory, ws)
    row = poll(client, ws, batch)["editing"][0]
    assert row["redo_free"] and row["redo_count"] == 0
    checks = []
    real = editing.check_batch_credits
    monkeypatch.setattr(
        editing,
        "check_batch_credits",
        lambda s, st, w, count: (checks.append(count), real(s, st, w, count))[1],
    )
    path = f"/work-items/{row['item_id']}/editing-redo"
    # 换一版 with the same template: no template in the body.
    first = client.post(base(ws) + path, json={"request_id": str(uuid4())})
    assert first.status_code == 200, first.text
    row = first.json()["editing"][0]
    assert row["template_id"] == "label-compare-v1" and row["attempt"] == 2
    assert row["redo_count"] == 1 and not row["redo_free"] and checks == []
    paid = generates(factory)
    drive_to_render(client, ws, batch, factory, settings, semantic)
    # Same template, yet a fresh planning (never the finished plan joined).
    assert generates(factory) == paid + 1
    assert current_generate(factory).checkpoint.get("billing") == "free_redo"
    finish_renders(factory)
    assert phases(poll(client, ws, batch)) == ["done"]
    add_finals(factory)
    assert ledger(factory, ws) == before  # nothing held, nothing charged
    row = poll(client, ws, batch)["editing"][0]
    assert not row["redo_free"] and row["redo_count"] == 1
    second = redo(client, ws, path)  # another template this time
    assert second.status_code == 200, second.text
    assert checks == [1]
    drive_to_render(client, ws, batch, factory, settings, semantic)
    assert current_generate(factory).checkpoint.get("billing") is None
    finish_renders(factory)
    assert phases(poll(client, ws, batch)) == ["done"]
    balance, holds = ledger(factory, ws)
    if pricing == "priced":
        spent = PRICES["editing_planning"] + PRICES["editing_render"]
        assert balance == (before[0][0] - spent, 0)
        assert holds[len(before[1]) :] == [
            ("editing_planning", "settled"),
            ("editing_render", "settled"),
        ]
    else:
        assert balance == before[0] and holds == []


def test_a_free_redo_stays_free_through_its_failure_and_the_users_retry(
    video, tmp_path, monkeypatch, pricing
):
    client, ws, settings, factory, semantic, batch = funded_finished(
        video, tmp_path, monkeypatch
    )
    before = ledger(factory, ws)
    item_id = poll(client, ws, batch)["editing"][0]["item_id"]
    redo(client, ws, f"/work-items/{item_id}/editing-redo")
    to_generate(client, ws, batch, factory, settings, semantic)
    fail_generate(factory, "VIDEO_ASSISTANCE_UNAVAILABLE")
    poll(client, ws, batch)
    # The platform's retry of an outage waits a little first.
    later = editing.utc_now() + timedelta(minutes=3)
    monkeypatch.setattr(editing, "utc_now", lambda: later)
    to_generate(client, ws, batch, factory, settings, semantic)
    # The platform's retry of a free 换一版 waives the render as well.
    assert current_generate(factory).checkpoint.get("billing") == "free_redo"
    fail_generate(factory, "VIDEO_ASSISTANCE_UNAVAILABLE")
    row = poll(client, ws, batch)["editing"][0]
    assert row["phase"] == "failed" and row["redo_free"]
    client.post(base(ws) + f"/work-items/{item_id}/editing-retry")
    to_generate(client, ws, batch, factory, settings, semantic)
    assert current_generate(factory).checkpoint.get("billing") == "free_redo"
    run_planning(factory, settings, semantic, "generate")
    poll(client, ws, batch)
    finish_renders(factory)
    assert phases(poll(client, ws, batch)) == ["done"]
    assert ledger(factory, ws)[0] == before[0]
    assert not poll(client, ws, batch)["editing"][0]["redo_free"]


def test_batch_redo_charges_only_the_items_past_their_free_redo(
    video, tmp_path, monkeypatch
):
    client, ws, settings, factory, semantic, batch = finished_batch(
        video, tmp_path, monkeypatch, count=2
    )
    first_item = poll(client, ws, batch)["editing"][0]["item_id"]
    with factory() as session:
        run = session.get(VideoWorkEditingRunRecord, first_item)
        run.options = {**run.options, "redo_count": 1}
        session.commit()
    rows = poll(client, ws, batch)["editing"]
    assert [row["redo_free"] for row in rows] == [False, True]
    checks = []
    monkeypatch.setattr(
        editing, "check_batch_credits", lambda s, st, w, count: checks.append(count)
    )
    view = redo(client, ws, f"/work-batches/{batch['id']}/editing-redo").json()
    assert [row["attempt"] for row in view["editing"]] == [2, 2]
    assert checks == [1]  # one item is free, one is charged


def test_plan_recovery_is_shown_in_plain_words():
    assert editing.plan_recovery_view(None) == (False, [])
    assert editing.plan_recovery_view(
        {
            "fallback_layout": True,
            "repairs": [
                {"rule": "emphasis_contiguous", "message": "去掉了 2 处重点词"},
                {"rule": "x", "message": "去掉了 2 处重点词"},
                {"rule": "y", "message": " "},
                "bad",
            ],
        }
    ) == (True, ["去掉了 2 处重点词"])
    assert editing.plan_recovery_view(
        {"plan_recovery": {"simplified": True, "user_notes": ["用了简化版式"]}}
    ) == (True, ["用了简化版式"])


def test_the_batch_view_carries_the_repairs_of_the_shown_plan(
    video, tmp_path, monkeypatch
):
    client, ws, settings, factory, semantic, batch = finished_batch(
        video, tmp_path, monkeypatch
    )
    planned = current_generate(factory)
    with factory() as session:
        row = session.get(EditingPlanningTaskRecord, planned.id)
        row.result = {
            **row.result,
            "repairs": [
                {
                    "rule": "r",
                    "location": "l",
                    "action": "drop",
                    "message": "要点卡顺序不对，去掉了 1 张",
                }
            ],
            "fallback_layout": False,
        }
        session.commit()
    row = poll(client, ws, batch)["editing"][0]
    assert row["repair_notes"] == ["要点卡顺序不对，去掉了 1 张"]
    assert row["simplified"] is False


# ------------------------------------------------- 模板的产品图前置条件 (R4/E2)


def test_image_precondition_is_read_from_the_template_rules():
    from app.video_editing_template_catalog import _required_images
    from app.video_editing_template_styles import STYLES

    product = STYLES["product-explainer-v1"]["signature_group_ids"]
    assert _required_images("product-explainer-v1", product) == 3
    talk = STYLES["knowledge-talk-v1"]["signature_group_ids"]
    assert _required_images("knowledge-talk-v1", talk) is None


def test_missing_product_images_read_as_plain_words():
    snapshot = {
        "planning_runtime": {
            "template_style": {"name": "产品讲解", "signature_group_ids": ["A", "B"]},
            "project_image_requirements": [
                {
                    "group_id": "A",
                    "required_distinct_images": 3,
                    "selected_distinct_images": 0,
                },
                {
                    "group_id": "B",
                    "required_distinct_images": 3,
                    "selected_distinct_images": 0,
                },
                {
                    "group_id": "C",
                    "required_distinct_images": 9,
                    "selected_distinct_images": 0,
                },
            ],
        }
    }
    missing = editing.missing_images(snapshot)
    assert missing == {"name": "产品讲解", "required": 3, "selected": 0}
    text = editing.images_copy(missing)
    assert text.startswith("产品讲解需要至少 3 张产品图")
    assert "换个模板" in text and "失败" not in text
    assert editing.missing_images({}) is None


# ------------------------------------------------------------- 逐段开关动效


def add_native_plan(factory):
    """The finished cut's frozen native plan (the test world fakes the gateway
    candidate, so the plan row the render points at is written here)."""
    from app.video_editing_task_models import (
        EditingArtifactRecord,
        EditingNativePlanRecord,
        EditingTaskRecord,
    )

    with factory() as session:
        run = session.scalars(select(VideoWorkEditingRunRecord)).one()
        render = session.get(EditingTaskRecord, run.render_task_id)
        base_task = session.get(EditingTaskRecord, run.transcript_task_id)
        transcript = session.scalars(
            select(EditingArtifactRecord).where(
                EditingArtifactRecord.task_id == base_task.id,
                EditingArtifactRecord.role == "transcript",
            )
        ).one()
        beats = [("b1", "LYO01"), ("b2", "Z-M00"), ("b3", "YYO08")]
        session.add(
            EditingNativePlanRecord(
                id=render.options["native_plan_id"],
                workspace_id=render.workspace_id,
                owner_user_id=render.owner_user_id,
                project_id=render.project_id,
                source_id=render.source_id,
                base_task_id=base_task.id,
                base_transcript_artifact_id=transcript.id,
                base_transcript_sha256=transcript.sha256,
                library_release="r",
                request_id=str(uuid4()),
                request_hash="h" * 64,
                origin="tengli_gateway",
                semantic={
                    "beats": [{"id": bid, "group_id": gid} for bid, gid in beats]
                },
                semantic_sha256="s" * 64,
                recipes={
                    "entries": {"b1": {}, "b3": {}},
                    "design": {"caption_font_id": "font-d1961be1161ea1be"},
                },
                recipes_sha256="r" * 64,
                choice_snapshot={"notes": [], "sha256": "c" * 64},
                details={
                    "beats": [
                        {"text": "第一句"},
                        {"text": "第二句"},
                        {"text": "第三句"},
                    ],
                    "source_subtitles": "none",
                },
            )
        )
        session.commit()
        return run.item_id, render.id


def effects(client, ws, item_id):
    response = client.get(base(ws) + f"/work-items/{item_id}/editing-effects")
    assert response.status_code == 200, response.text
    return response.json()


def video_editing_holds(factory):
    video_credits.sweep(factory)
    with factory() as session:
        return [
            (row.charge_action, row.status)
            for row in session.scalars(
                select(CreditReservationRecord)
                .where(CreditReservationRecord.owner_type == "video_editing")
                .order_by(CreditReservationRecord.created_at)
            )
        ]


def test_switching_segment_motion_off_renders_again_without_planning(
    video, tmp_path, monkeypatch, pricing
):
    world = funded_finished(video, tmp_path, monkeypatch)
    client, ws, settings, factory, semantic, batch = world
    # The world fakes recognition through this call; the re-render is real.
    from app import video_editing_task_routes as task_routes

    monkeypatch.setattr(
        editing, "persist_editing_task", task_routes.persist_editing_task
    )
    item_id, old_render = add_native_plan(factory)
    view = effects(client, ws, item_id)
    assert view["available"] and view["render_task_id"] == old_render
    assert [(s["beat_id"], s["on"], s["can_toggle"]) for s in view["segments"]] == [
        ("b1", True, True),
        ("b2", False, False),
        ("b3", True, True),
    ]
    assert view["segments"][0]["text"] == "第一句"
    plannings = generates(factory)
    before = ledger(factory, ws)[0]
    request_id = str(uuid4())
    path = base(ws) + f"/work-items/{item_id}/editing-effects"
    bad = client.post(path, json={"request_id": str(uuid4()), "off_beat_ids": ["b2"]})
    assert bad.status_code == 422
    sent = client.post(path, json={"request_id": request_id, "off_beat_ids": ["b1"]})
    assert sent.status_code == 200, sent.text
    row, item = sent.json()["editing"][0], sent.json()["batch"]["items"][0]
    assert row["phase"] == "rendering" and row["render_task_id"] != old_render
    # The finished work keeps its video until the new one is ready.
    assert item["editing_task_id"] == old_render
    assert [old["attempt"] for old in row["history"]] == [1]
    again = client.post(path, json={"request_id": request_id, "off_beat_ids": ["b1"]})
    assert again.json()["editing"][0]["render_task_id"] == row["render_task_id"]
    with factory() as session:
        from app.video_editing_task_models import EditingTaskRecord

        task = session.get(EditingTaskRecord, row["render_task_id"])
        assert task.options["native_edits"]["source_only_beat_ids"] == ["b1"]
        assert task.options["native_plan_id"]
    assert generates(factory) == plannings  # no new planning, no planning fee
    if pricing == "priced":
        assert video_editing_holds(factory) == [("editing_render", "active")]
    finish_renders(factory)
    view = poll(client, ws, batch)
    row, item = view["editing"][0], view["batch"]["items"][0]
    assert row["phase"] == "done" and item["editing_task_id"] == row["render_task_id"]
    assert [s["on"] for s in effects(client, ws, item_id)["segments"]] == [
        False,
        False,
        True,
    ]
    assert generates(factory) == plannings
    if pricing == "priced":
        assert video_editing_holds(factory) == [("editing_render", "settled")]
        assert ledger(factory, ws)[0] == (before[0] - PRICES["editing_render"], 0)
    else:
        assert video_editing_holds(factory) == []
    # Same setting again: nothing to render.
    same = client.post(path, json={"request_id": str(uuid4()), "off_beat_ids": ["b1"]})
    assert same.json()["editing"][0]["render_task_id"] == row["render_task_id"]


def test_whole_suite_templates_hide_the_segment_switches(video, tmp_path, monkeypatch):
    client, ws, settings, factory, semantic, batch = finished_batch(
        video, tmp_path, monkeypatch
    )
    with factory() as session:
        from app.video_editing_task_models import EditingTaskRecord

        run = session.scalars(select(VideoWorkEditingRunRecord)).one()
        task = session.get(EditingTaskRecord, run.render_task_id)
        task.options = {"mode": "suite_plan", "suite_plan_id": str(uuid4())}
        session.commit()
        item_id = run.item_id
    view = effects(client, ws, item_id)
    assert not view["available"] and "整套版式" in view["reason"]
    assert view["segments"] == []
    refused = client.post(
        base(ws) + f"/work-items/{item_id}/editing-effects",
        json={"request_id": str(uuid4()), "off_beat_ids": []},
    )
    assert refused.status_code == 409
    # Not finished (e.g. being re-edited): nothing to switch.
    with factory() as session:
        session.get(VideoWorkEditingRunRecord, item_id).phase = "rendering"
        session.commit()
    view = effects(client, ws, item_id)
    assert not view["available"] and "剪完后" in view["reason"]


def test_failures_saved_before_r4_read_with_todays_wording():
    from types import SimpleNamespace

    old = SimpleNamespace(
        error="这次的画面编排没有通过检查，重试会重新编排一次（按次计费）。",
        error_code="EDITING_PLAN_CONTRACT_INVALID",
    )
    assert (
        editing._current_copy(old)
        == editing.FAILURE_COPY["EDITING_PLAN_CONTRACT_INVALID"]
    )
    assert "按次计费" not in editing._current_copy(old)
    kept = SimpleNamespace(error="口播识别没有完成，可以重试。", error_code=None)
    assert editing._current_copy(kept) == kept.error


def test_a_render_refused_after_an_engine_upgrade_replans_without_a_second_fee(
    video, tmp_path, monkeypatch, pricing
):
    """12-07 正式站 bihuo-02: a release changed the template engine after the
    item was planned, so the render was refused (EDITING_APPLE_BUNDLE_CHANGED)
    and 「免费重试」 re-ran the same stale plan into the same refusal forever.
    The retry now plans afresh on today's engine; the planning paid once is
    not charged again."""
    from app.video_editing_task_models import EditingTaskRecord

    client, ws, settings, factory, semantic, batch = prepare_world(
        video, tmp_path, monkeypatch, count=1
    )
    fund(factory, ws)
    submit(client, ws, batch)
    drive_to_render(client, ws, batch, factory, settings, semantic)
    first = current_generate(factory).id
    with factory() as session:
        run = session.scalars(select(VideoWorkEditingRunRecord)).first()
        item_id = run.item_id
        task = session.get(EditingTaskRecord, run.render_task_id)
        task.status, task.error_code = "failed", "EDITING_APPLE_BUNDLE_CHANGED"
        session.commit()
    row = poll(client, ws, batch)["editing"][0]
    assert row["phase"] == "failed" and row["can_retry"]
    assert "按新版重新编排" in row["error"]
    retried = client.post(base(ws) + f"/work-items/{item_id}/editing-retry")
    assert retried.status_code == 200, retried.text
    row = retried.json()["editing"][0]
    # A new attempt from the check on (recognition reused), not the stale
    # render again.
    assert row["phase"] in {"transcribing", "preparing"} and row["attempt"] == 2
    assert row["error"] is None
    to_generate(client, ws, batch, factory, settings, semantic)
    again = current_generate(factory)
    assert again.id != first and again.checkpoint.get("billing") == "platform_retry"
    run_planning(factory, settings, semantic, "generate")
    poll(client, ws, batch)
    finish_renders(factory)
    assert phases(poll(client, ws, batch)) == ["done"]
    balance, holds = ledger(factory, ws)
    if pricing == "priced":
        # One planning (the first) and one render: no second planning fee.
        assert balance == (
            1000 - PRICES["editing_planning"] - PRICES["editing_render"],
            0,
        )
        assert [a for a, s in holds if s == "settled"].count("editing_planning") == 1
    else:
        assert balance == (1000, 0)


def test_a_planning_service_outage_is_retried_after_a_pause(
    video, tmp_path, monkeypatch
):
    """12-07: both tries hit the same minute-long outage. The platform's retry
    of an outage waits two minutes; other failures still retry at once."""
    client, ws, settings, factory, semantic, batch = prepare_world(
        video, tmp_path, monkeypatch, count=1
    )
    submit(client, ws, batch)
    to_generate(client, ws, batch, factory, settings, semantic)
    first = fail_generate(factory, "VIDEO_ASSISTANCE_UNAVAILABLE")
    row = poll(client, ws, batch)["editing"][0]
    assert row["phase"] == "transcribing" and row["attempt"] == 2
    assert row["platform_retried"] and row["error"] is None
    for _ in range(3):
        poll(client, ws, batch)
    with factory() as session:
        run = session.scalar(select(VideoWorkEditingRunRecord))
        assert run.phase == "transcribing" and run.prepare_task_id is None
    later = editing.utc_now() + timedelta(minutes=3)
    monkeypatch.setattr(editing, "utc_now", lambda: later)
    to_generate(client, ws, batch, factory, settings, semantic)
    retry = current_generate(factory)
    assert retry.id != first and retry.checkpoint.get("billing") == "platform_retry"
