"""第三轮 F 线：爆款文案 run 的租约、中断巡检、「继续」只有一个执行体、写稿断点."""

import threading
import time
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app import video_auto_writing as auto
from app.models import utc_now
from app.video_assistance_models import VideoAssistanceRecord
from tests.test_video_auto_writing import FACTS, stored

pytest_plugins = ["tests.test_video_projects", "tests.test_video_auto_writing"]


def body(project):
    return {
        "request_id": str(uuid4()),
        "project_id": project,
        "expected_revision": 1,
        "platform": "douyin",
        "query": "护手霜",
        "facts_text": FACTS,
    }


def quick_steps(seen, hold=None):
    """Every step only saves its checkpoint; ``hold`` blocks the first one."""

    def search(run, inputs, state=None):
        seen.append(("search", run.token))
        if hold is not None:
            hold.wait(10)
        run.save(search_task_id="page-1")

    rest = [
        (
            name,
            lambda run, inputs, state, n=name: (
                seen.append((n, run.token)),
                run.save(**{auto.DONE_WHEN.get(n, n): 1}),
            ),
        )
        for name, _ in auto.STEPS[1:]
    ]
    return search, [("search", search), *rest]


def set_row(app, run_id, **values):
    with app.state.session_factory() as session:
        row = session.get(VideoAssistanceRecord, run_id)
        for key, value in values.items():
            setattr(row, key, value)
        session.commit()


def make_run(app, client, root, project, monkeypatch, status="running", **values):
    """A run row as start() makes it, without running it."""
    with pytest.MonkeyPatch.context() as quiet:
        quiet.setattr(auto, "orchestrate", lambda *a: None)
        response = client.post(f"{root}/auto-writing", json=body(project))
    assert response.status_code == 200, response.text
    run_id = response.json()["id"]
    set_row(app, run_id, status=status, **values)
    return run_id


# ------------------------------------------------------------------ lease ----


def test_a_run_holds_a_lease_while_it_runs_and_gives_it_back(app_client, monkeypatch):
    app, client, root, project = app_client
    seen = []
    search, steps = quick_steps(seen)
    monkeypatch.setattr(auto, "STEPS", steps)
    monkeypatch.setattr(auto, "step_search", search)
    run_id = client.post(f"{root}/auto-writing", json=body(project)).json()["id"]
    row = stored(app, run_id)
    assert row.status == "completed"
    assert row.lease_owner is None and row.lease_until is None
    # Every step ran under the one lease start() took.
    tokens = {token for _, token in seen}
    assert len(tokens) == 1 and next(iter(tokens)).startswith(auto.PROCESS)


def test_claim_is_exclusive_until_the_lease_runs_out(app_client, monkeypatch):
    app, client, root, project = app_client
    run_id = make_run(app, client, root, project, monkeypatch)
    factory = app.state.session_factory
    set_row(app, run_id, lease_owner=None, lease_until=None)
    assert auto.claim(factory, run_id, "a")
    assert auto.claim(factory, run_id, "a")  # renewing your own
    assert not auto.claim(factory, run_id, "b")
    set_row(app, run_id, lease_until=utc_now() - timedelta(seconds=1))
    assert auto.claim(factory, run_id, "b")
    assert not auto.claim(factory, run_id, "a")
    # A finished run is never claimed again.
    set_row(app, run_id, status="completed", lease_until=None, lease_owner=None)
    assert not auto.claim(factory, run_id, "c")


def test_an_executor_that_lost_its_lease_stops_without_writing(app_client, monkeypatch):
    app, client, root, project = app_client
    run_id = make_run(app, client, root, project, monkeypatch)
    factory = app.state.session_factory
    set_row(app, run_id, lease_owner=None, lease_until=None)
    assert auto.claim(factory, run_id, "old")
    old = auto.Run(app, SimpleNamespace(), run_id, "old")
    old.save(search_task_id="page-1")
    # The sweeper moved it on and a 「继续」 started a new executor.
    set_row(
        app, run_id, lease_owner="new", lease_until=utc_now() + timedelta(seconds=60)
    )
    with pytest.raises(auto.LeaseLost):
        old.save(ranked=["stale"])
    assert old.lost.is_set() and not old.heartbeat()
    with pytest.raises(auto.LeaseLost):
        old.save_draft({"key": "v1", "document_id": "d1"})
    auto.finish(old, "failed", "X", "旧执行体不该写")
    row = stored(app, run_id)
    assert row.status == "running" and row.lease_owner == "new"
    assert "ranked" not in row.result and "drafts" not in row.result
    assert row.result.get("message") != "旧执行体不该写"


def test_the_heartbeat_renews_the_lease(app_client, monkeypatch):
    app, client, root, project = app_client
    run_id = make_run(app, client, root, project, monkeypatch)
    set_row(app, run_id, lease_owner="me", lease_until=utc_now() + timedelta(seconds=5))
    run = auto.Run(app, SimpleNamespace(), run_id, "me")
    assert run.heartbeat()
    until = stored(app, run_id).lease_until
    until = until if until.tzinfo else until.replace(tzinfo=utc_now().tzinfo)
    assert until > utc_now() + timedelta(seconds=auto.LEASE_SECONDS - 10)


# ---------------------------------------------------------------- sweeper ----


def test_the_sweeper_turns_runs_whose_lease_ran_out_into_resumable(
    app_client, monkeypatch
):
    app, client, root, project = app_client
    now = utc_now()
    expired = make_run(
        app,
        client,
        root,
        project,
        monkeypatch,
        lease_owner="gone",
        lease_until=now - timedelta(seconds=1),
    )
    alive = make_run(
        app,
        client,
        root,
        project,
        monkeypatch,
        lease_owner="here",
        lease_until=now + timedelta(seconds=30),
    )
    # Rows from before leases: judged by their heartbeat (updated_at).
    old_silent = make_run(
        app,
        client,
        root,
        project,
        monkeypatch,
        lease_owner=None,
        lease_until=None,
        updated_at=now - timedelta(seconds=200),
    )
    old_beating = make_run(
        app,
        client,
        root,
        project,
        monkeypatch,
        lease_owner=None,
        lease_until=None,
        updated_at=now,
    )
    done = make_run(
        app,
        client,
        root,
        project,
        monkeypatch,
        status="completed",
        lease_owner=None,
        lease_until=now - timedelta(seconds=500),
    )
    moved = auto.sweep_interrupted(app.state.session_factory)
    assert sorted(moved) == sorted([expired, old_silent])
    for run_id in (expired, old_silent):
        row = stored(app, run_id)
        assert (row.status, row.error_code) == (
            "awaiting_resume",
            "VIDEO_AUTO_INTERRUPTED",
        )
        assert row.result["message"] == auto.INTERRUPTED_MESSAGE
        assert row.lease_owner is None
    assert stored(app, alive).status == "running"
    assert stored(app, old_beating).status == "running"
    assert stored(app, done).status == "completed"
    # The page's poll now shows 「继续」 (status is no longer running).
    polled = client.get(f"{root}/assistance-tasks", params={"project_id": project})
    status = {job["id"]: job["status"] for job in polled.json()}
    assert status[expired] == "awaiting_resume" and status[alive] == "running"
    assert auto.sweep_interrupted(app.state.session_factory) == []


def test_the_sweeper_thread_starts_only_in_the_video_api(tmp_path):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.test_auth_external import (
        FakeExternalAuthBackend,
        external_settings,
        verified_identity,
    )
    from tests.test_video_projects import EMAIL

    auth = FakeExternalAuthBackend(identity=verified_identity(email=EMAIL))
    base = external_settings(tmp_path)
    for update, expected in [
        ({"video_writing_workflow_enabled": True}, False),  # a core role
        (
            {
                "video_writing_workflow_enabled": True,
                "video_providers_enabled": True,
                "video_talking_sweep_enabled": False,
                "video_editing_sweep_enabled": False,
                "video_writing_sweep_enabled": False,
            },
            False,
        ),
        (
            {
                "video_writing_workflow_enabled": True,
                "video_providers_enabled": True,
                "video_talking_sweep_enabled": False,
                "video_editing_sweep_enabled": False,
            },
            True,
        ),
    ]:
        app = create_app(base.model_copy(update=update), auth)
        with TestClient(app):
            sweeper = getattr(app.state, "writing_sweeper", None)
            assert (sweeper is not None) is expected
            if sweeper is not None:
                assert sweeper.thread is not None and sweeper.thread.is_alive()


# ----------------------------------------------------------------- resume ----


def test_resume_after_an_interruption_takes_a_new_lease_and_finishes(
    app_client, monkeypatch
):
    app, client, root, project = app_client
    seen = []
    search, steps = quick_steps(seen)
    run_id = make_run(
        app,
        client,
        root,
        project,
        monkeypatch,
        status="awaiting_resume",
        lease_owner=None,
        lease_until=None,
    )
    set_row(app, run_id, result={**stored(app, run_id).result, "search_task_id": "p"})
    monkeypatch.setattr(auto, "STEPS", steps)
    monkeypatch.setattr(auto, "step_search", search)
    resumed = client.post(f"{root}/auto-writing/{run_id}/resume")
    assert resumed.status_code == 200, resumed.text
    row = stored(app, run_id)
    assert row.status == "completed" and row.lease_owner is None
    assert [name for name, _ in seen] == [
        "pick",
        "extract",
        "analyse",
        "facts",
        "write",
    ]


def test_resume_of_a_run_that_is_still_running_does_nothing(app_client, monkeypatch):
    app, client, root, project = app_client
    run_id = make_run(
        app,
        client,
        root,
        project,
        monkeypatch,
        lease_owner="busy",
        lease_until=utc_now() + timedelta(seconds=40),
    )
    started = []
    monkeypatch.setattr(auto, "orchestrate", lambda *a: started.append(a))
    again = client.post(f"{root}/auto-writing/{run_id}/resume")
    assert again.status_code == 200 and again.json()["status"] == "running"
    assert started == [] and stored(app, run_id).lease_owner == "busy"
    # Its executor died and the sweeper has not passed yet: resumed at once.
    set_row(app, run_id, lease_until=utc_now() - timedelta(seconds=1))
    taken = client.post(f"{root}/auto-writing/{run_id}/resume")
    assert taken.status_code == 200 and len(started) == 1
    row = stored(app, run_id)
    assert row.lease_owner not in {None, "busy"} and started[0][3] == row.lease_owner


def test_two_resumes_at_once_start_one_executor(app_client, monkeypatch):
    app, client, root, project = app_client
    seen = []
    hold = threading.Event()
    search, steps = quick_steps(seen, hold)
    run_id = make_run(
        app,
        client,
        root,
        project,
        monkeypatch,
        status="awaiting_resume",
        lease_owner=None,
        lease_until=None,
    )
    monkeypatch.setattr(auto, "STEPS", steps)
    monkeypatch.setattr(auto, "step_search", search)
    answers = []

    def press():
        answers.append(client.post(f"{root}/auto-writing/{run_id}/resume").status_code)

    threads = [threading.Thread(target=press) for _ in range(2)]
    for thread in threads:
        thread.start()
    time.sleep(1.0)
    hold.set()
    for thread in threads:
        thread.join(20)
    assert answers == [200, 200]
    row = stored(app, run_id)
    assert row.status == "completed"
    searches = [token for name, token in seen if name == "search"]
    assert len(searches) == 1, seen  # one executor
    assert row.result["retry"] == 1  # the second press did not bump it again


# --------------------------------------------------------- write checkpoint ----


class FakeWriteRun(SimpleNamespace):
    """Just enough of ``Run`` for step_write: tasks complete at once."""

    def __init__(self, crash_key=None):
        super().__init__(id=str(uuid4()), written=[], saved={}, crash_key=crash_key)

    def revision(self, project):
        return 1

    def call(self, route, request):
        key = next(
            v["key"]
            for v in self.plan
            if str(auto.rid(self.id, "draft", v["key"], 0, 0))
            == str(request.request_id)
        )
        if key == self.crash_key:
            raise RuntimeError("api restarted")
        self.written.append(key)
        return SimpleNamespace(id=str(request.request_id))

    def wait(self, ids, timeout=600):
        return [
            SimpleNamespace(id=i, status="completed", result={}, error_code=None)
            for i in ids
        ]

    def plain(self, route, request):
        return {"id": f"doc-{request.task_id}"}

    def save_draft(self, entry):
        self.saved[entry["key"]] = entry

    def save(self, **values):
        self.saved.update(values)


def test_written_versions_are_kept_one_by_one_and_not_written_again():
    project, ref, analysis, facts = (str(uuid4()) for _ in range(4))
    inputs = {"project_id": project, "platform": "douyin", "count": 3, "query": "x"}
    state = {
        "benchmarks": [{"reference_id": ref, "analysis_id": analysis}],
        "main_reference_id": ref,
        "facts_document_id": facts,
    }
    first = FakeWriteRun(crash_key="v2")
    first.plan, _ = auto.write_plan(inputs, state)
    with pytest.raises(RuntimeError):
        auto.step_write(first, inputs, state)
    kept = [first.saved[k] for k in ("v1", "v3") if k in first.saved]
    assert first.saved.get("v1", {}).get("document_id")
    assert "v2" not in first.saved
    # 「继续」: the run keeps the versions that have a document; only the rest
    # is written (same run, retry 0 request ids are fine for the fake).
    second = FakeWriteRun()
    second.id = first.id
    second.plan = first.plan
    auto.step_write(second, inputs, {**state, "drafts": kept})
    assert "v1" not in second.written and "v2" in second.written
    assert sorted(second.written + [d["key"] for d in kept]) == ["v1", "v2", "v3"]


def test_a_live_run_on_the_old_flow_is_never_swept(app_client, monkeypatch):
    """Switch off (the b2199c02 flow): the run still holds and renews its lease,
    so sweeps while it is half-way never touch it."""
    app, client, root, project = app_client
    assert not app.state.settings.video_writing_brief_v2
    monkeypatch.setattr(auto, "LEASE_SECONDS", 1)
    monkeypatch.setattr(auto, "HEARTBEAT_SECONDS", 0.2)
    seen = []
    hold = threading.Event()
    search, steps = quick_steps(seen, hold)
    monkeypatch.setattr(auto, "STEPS", steps)
    monkeypatch.setattr(auto, "step_search", search)
    answer = {}
    runner = threading.Thread(
        target=lambda: answer.update(
            r=client.post(f"{root}/auto-writing", json=body(project))
        )
    )
    runner.start()
    deadline = time.monotonic() + 10
    while not seen and time.monotonic() < deadline:
        time.sleep(0.05)
    assert seen, "the run did not start"
    moved = []
    for _ in range(12):  # 3 s: three times the lease, sweeping every 0.25 s
        moved += auto.sweep_interrupted(app.state.session_factory)
        time.sleep(0.25)
    with app.state.session_factory() as session:
        row = session.scalar(
            select(VideoAssistanceRecord).where(
                VideoAssistanceRecord.kind == "auto_writing"
            )
        )
        assert row.status == "running" and row.lease_owner
    assert moved == []
    hold.set()
    runner.join(20)
    assert answer["r"].status_code == 200
    assert stored(app, answer["r"].json()["id"]).status == "completed"
