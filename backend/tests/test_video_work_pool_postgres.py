"""11-28 事故回归：页面轮询 + 巡检在小连接池下不再把连接用尽（PostgreSQL）.

Production had QueuePool 3+2 and 5 s waits: the talking poll dispatched, and
the dispatch lock took a second connection while the request still held its
own, so a few polls each holding one connection and waiting for another ran
the pool dry (``database_pool_busy``). Now polls only read and a dispatch uses
one connection at a time. Runs only when POLARIS_TEST_ROUTE_DATABASE_URL moves
the route tests to PostgreSQL (CI job ``video-v3-postgres``).
"""

import threading
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from app import video_work_editing as editing
from app import video_work_talking as talking
from app.main import create_app
from tests.test_auth_external import (
    FakeExternalAuthBackend,
    external_settings,
    verified_identity,
)
from tests.test_video_projects import EMAIL, base
from tests.test_video_work_editing import prepare_world, submit
from tests.test_video_work_items import batch_body, item

pytest_plugins = ["tests.test_video_projects"]

POOL = {
    "database_pool_size": 3,
    "database_max_overflow": 2,
    "database_pool_timeout_seconds": 3,
}


@pytest.fixture
def small_pool(tmp_path):
    auth = FakeExternalAuthBackend(identity=verified_identity(email=EMAIL))
    settings = external_settings(tmp_path).model_copy(update=POOL)
    with TestClient(create_app(settings, auth)) as client:
        user = client.get("/api/v1/me").json()["id"]
        ws = client.get("/api/v1/workspaces").json()[0]["id"]
        yield client, auth, ws, user, settings


def test_ten_polls_and_the_sweepers_never_run_the_pool_dry(
    small_pool, tmp_path, monkeypatch
):
    client = small_pool[0]
    engine = client.app.state.engine
    if engine.dialect.name != "postgresql":
        pytest.skip("the pool incident is a PostgreSQL deployment shape")
    assert (engine.pool.size(), engine.pool._max_overflow) == (3, 2)
    client, ws, settings, factory, _semantic, batch = prepare_world(
        small_pool, tmp_path, monkeypatch
    )
    assert submit(client, ws, batch).status_code == 200
    talking_batch = client.post(
        base(ws) + "/work-batches", json=batch_body(item("第一条"), item("第二条"))
    ).json()

    # A slow step keeps the dispatch lock held while the polls come in.
    real_step = editing._step

    def slow_step(*args, **kwargs):
        time.sleep(0.2)
        return real_step(*args, **kwargs)

    monkeypatch.setattr(editing, "_step", slow_step)

    peak = {"now": 0, "max": 0}
    guard = threading.Lock()

    def out(*_):
        with guard:
            peak["now"] += 1
            peak["max"] = max(peak["max"], peak["now"])

    def back(*_):
        with guard:
            peak["now"] -= 1

    event.listen(engine, "checkout", out)
    event.listen(engine, "checkin", back)
    statuses: list[int] = []
    errors: list[BaseException] = []
    start = threading.Barrier(12, timeout=30)

    def poller(n: int) -> None:
        try:
            start.wait()
            for i in range(6):
                path = (
                    f"/work-batches/{batch['id']}/editing"
                    if (n + i) % 2
                    else f"/work-batches/{talking_batch['id']}/talking"
                )
                response = client.get(base(ws) + path)
                with guard:
                    statuses.append(response.status_code)
        except BaseException as error:  # pragma: no cover - reported below
            errors.append(error)

    def sweeper(kind: str) -> None:
        try:
            start.wait()
            for _ in range(4):
                if kind == "editing":
                    editing.sweep_once(factory, settings)
                else:
                    talking.sweep_once(factory, settings, None)  # type: ignore[arg-type]
        except BaseException as error:  # pragma: no cover - reported below
            errors.append(error)

    threads = [threading.Thread(target=poller, args=(n,)) for n in range(10)]
    threads += [
        threading.Thread(target=sweeper, args=(kind,))
        for kind in ("editing", "talking")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)
    event.remove(engine, "checkout", out)
    event.remove(engine, "checkin", back)

    assert not errors, errors
    assert len(statuses) == 60
    assert set(statuses) == {200}, [s for s in statuses if s != 200]
    assert peak["max"] <= 5


def test_a_poll_never_dispatches(small_pool, tmp_path, monkeypatch):
    client, ws, settings, factory, _semantic, batch = prepare_world(
        small_pool, tmp_path, monkeypatch
    )
    assert submit(client, ws, batch).status_code == 200
    calls = []
    monkeypatch.setattr(editing, "dispatch", lambda *a, **k: calls.append("editing"))
    monkeypatch.setattr(talking, "dispatch", lambda *a, **k: calls.append("talking"))
    talking_batch = client.post(
        base(ws) + "/work-batches",
        json={**batch_body(item("第一条")), "request_id": str(uuid4())},
    ).json()
    for path in (
        f"/work-batches/{batch['id']}/editing",
        f"/work-batches/{talking_batch['id']}/talking",
    ):
        assert client.get(base(ws) + path).status_code == 200
    assert calls == []
