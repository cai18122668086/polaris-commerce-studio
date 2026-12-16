"""12-16 事故回归：媒体接口在开始传文件之前，就把数据库连接还回连接池.

FastAPI closes a ``yield`` dependency only after the response body is sent,
so a FileResponse used to hold the request's pooled connection for the whole
download. A works page loading ~20 generated clips over a slow link took every
connection, and the rest of the page got ``503 DATABASE_BUSY``.
"""

from uuid import uuid4

import pytest
from starlette.responses import FileResponse

from app.motion_library import sha256
from app.video_editing_task_models import EditingArtifactRecord, EditingTaskRecord
from tests.test_video_editing_tasks import setup_source
from tests.test_video_generation import request_body, video_gen  # noqa: F401
from tests.test_video_projects import base

pytest_plugins = ["tests.test_video_projects"]


@pytest.fixture
def open_sessions_at_body(monkeypatch):
    """Count request sessions still inside a transaction when a file starts."""

    def install(app):
        sessions = []
        factory = app.state.session_factory

        def tracking():
            session = factory()
            sessions.append(session)
            return session

        monkeypatch.setattr(app.state, "session_factory", tracking)
        seen = []
        original = FileResponse.__call__

        async def call(self, scope, receive, send):
            seen.append(sum(session.in_transaction() for session in sessions))
            await original(self, scope, receive, send)

        monkeypatch.setattr(FileResponse, "__call__", call)
        return seen

    return install


def test_generation_video_and_audio_stream_without_a_pooled_connection(
    video_gen, open_sessions_at_body  # noqa: F811
):
    client, _, _, root, pid, _ = video_gen
    created = client.post(root + "/generation-tasks", json=request_body(pid))
    assert created.status_code == 200, created.text
    (task,) = client.get(root + "/generation-tasks").json()
    seen = open_sessions_at_body(client.app)
    for url in (task["video_url"], task["audio_url"], task["video_url"]):
        response = client.get(url, headers={"Range": "bytes=0-99"})
        assert response.status_code in {200, 206}, response.text
        assert response.content
    assert seen == [0, 0, 0]


def test_editing_source_and_artifact_stream_without_a_pooled_connection(
    video, tmp_path, open_sessions_at_body
):
    client, _, ws, _, settings, _, source = setup_source(video, tmp_path)
    url = base(ws)
    task_id = client.post(
        url + "/editing-tasks", json={"request_id": str(uuid4()), "source_id": source}
    ).json()["id"]
    preview = settings.video_editing_tasks_dir / task_id / "preview.mp4"
    preview.parent.mkdir(parents=True, exist_ok=True)
    preview.write_bytes(b"preview-bytes" * 64)
    artifact_id = str(uuid4())
    with client.app.state.session_factory() as session:
        task = session.get(EditingTaskRecord, task_id)
        task.status, task.stage = "awaiting_review", "preview_ready"
        session.add(
            EditingArtifactRecord(
                id=artifact_id,
                task_id=task_id,
                role="preview",
                path=str(preview),
                mime="video/mp4",
                bytes=preview.stat().st_size,
                sha256=sha256(preview),
                duration_ms=2000,
            )
        )
        session.commit()
    seen = open_sessions_at_body(client.app)
    for path in (
        f"/editing-sources/{source}/video",
        f"/editing-tasks/{task_id}/artifacts/{artifact_id}",
    ):
        response = client.get(url + path, headers={"Range": "bytes=0-9"})
        assert response.status_code in {200, 206}, response.text
    assert seen == [0, 0]
    # The owner check still runs before the connection is handed back.
    other = client.get(url + f"/editing-tasks/{uuid4()}/artifacts/{artifact_id}")
    assert other.status_code == 404
