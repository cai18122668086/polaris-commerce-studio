"""12-12: an uploaded video is recognised before editing so free stock and AI
pictures have sentences to look for; editing then reuses that recognition."""

from sqlalchemy import select

from app import video_work_editing as editing
from app.video_editing_task_models import EditingTaskRecord
from app.video_work_editing_models import VideoWorkEditingRunRecord
from tests.test_video_projects import base
from tests.test_video_work_editing import (
    poll,
    prepare_world,
    submit,
    transcripts_made,
)

pytest_plugins = ["tests.test_video_projects"]


def counted(monkeypatch):
    recognized = editing.persist_editing_task
    calls = []
    monkeypatch.setattr(
        editing,
        "persist_editing_task",
        lambda body, *a, **k: (calls.append(body), recognized(body, *a, **k))[1],
    )
    return calls


def test_an_upload_is_recognised_once_and_its_text_feeds_material_search(
    video, tmp_path, monkeypatch
):
    client, ws, settings, factory, _, batch = prepare_world(
        video, tmp_path, monkeypatch, count=1
    )
    calls = counted(monkeypatch)
    item = batch["items"][0]["id"]
    path = base(ws) + f"/work-items/{item}/editing-transcript"
    first = client.post(path)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "completed"
    assert first.json()["text"].strip()
    [body] = calls
    assert body.options.mode == "transcript"
    assert body.request_id == editing._pre_transcript_id(
        editing.VideoWorkItemRecord(id=item)
    )
    with factory() as session:
        task = session.scalar(
            select(EditingTaskRecord).where(EditingTaskRecord.status == "completed")
        )
        # The fixture's finished recognition plays the early one.
        task.request_id = str(body.request_id)
        session.commit()
    again = client.post(path)
    assert again.json() == first.json()
    assert len(calls) == 1  # polling never starts a second recognition
    # The text is only for searching: the work's own script stays empty.
    items = client.get(base(ws) + f"/work-batches/{batch['id']}").json()["items"]
    assert items[0]["script_text"] == ""

    assert submit(client, ws, batch).status_code == 200
    poll(client, ws, batch)
    assert transcripts_made(calls) == 1  # editing reused the early recognition
    with factory() as session:
        run = session.get(VideoWorkEditingRunRecord, item)
        assert run.transcript_task_id == task.id


def test_a_running_recognition_reports_running_and_other_sources_are_refused(
    video, tmp_path, monkeypatch
):
    client, ws, settings, factory, _, batch = prepare_world(
        video, tmp_path, monkeypatch, count=1
    )
    with factory() as session:
        task = session.scalar(
            select(EditingTaskRecord).where(EditingTaskRecord.status == "completed")
        )
        task.status = "running"
        session.commit()
    item = batch["items"][0]["id"]
    response = client.post(base(ws) + f"/work-items/{item}/editing-transcript")
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "running", "text": ""}
    with factory() as session:
        row = session.get(editing.VideoWorkItemRecord, item)
        row.source_video_ref = {"kind": "talking", "id": "x"}
        session.commit()
    refused = client.post(base(ws) + f"/work-items/{item}/editing-transcript")
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "VIDEO_WORK_TRANSCRIPT_UNSUPPORTED"


def test_an_upload_picked_from_the_library_is_recognised_too(
    video, tmp_path, monkeypatch
):
    # 12-13 production: both videos came from 素材库 (kind "library", an
    # uploaded editing source) and every picture source stayed grey.
    client, ws, settings, factory, _, batch = prepare_world(
        video, tmp_path, monkeypatch, count=1
    )
    item = batch["items"][0]["id"]
    with factory() as session:
        row = session.get(editing.VideoWorkItemRecord, item)
        row.source_video_ref = {**row.source_video_ref, "kind": "library"}
        session.commit()
    response = client.post(base(ws) + f"/work-items/{item}/editing-transcript")
    assert response.status_code == 200, response.text
    assert response.json()["status"] in {"running", "completed"}
