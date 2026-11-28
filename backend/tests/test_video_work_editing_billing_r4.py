"""R4/E2 计费口径: failed plannings are free and retried once by the platform;
the first 换一版 of a finished item is free, later ones are charged."""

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
    "code", ["EDITING_PLAN_CONTRACT_INVALID", "VIDEO_ASSISTANCE_FAILED"]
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
