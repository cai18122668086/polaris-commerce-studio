"""E3: the MG receipt summary is part of the task API response."""

pytest_plugins = ["tests.test_video_projects"]


def test_task_with_mg_receipt_is_served(video, tmp_path):
    # E3 regression: the MG summary in the final's validation must be a declared
    # response field (strict model), else GET /editing-tasks/{id} answers 500.
    from uuid import uuid4

    from app.mg.windows import note
    from app.motion_library import sha256
    from app.video_editing_task_models import EditingArtifactRecord, EditingTaskRecord
    from tests.test_video_editing_transcript_revisions import completed_transcript
    from tests.test_video_projects import base

    client, _, ws, settings, _, task, _, _ = completed_transcript(video, tmp_path)
    receipt = {"status": "no_free_time", "timing": {"status": "no_free_time"}}
    summary = {
        "status": "no_free_time",
        "requested": 3,
        "applied": 0,
        "timing": "no_free_time",
        "free_ms": 0,
        "note": note(receipt),
    }
    path = settings.video_editing_tasks_dir / task["id"] / "final.mp4"
    path.write_bytes(b"final fixture")
    with client.app.state.session_factory() as session:
        session.get(EditingTaskRecord, task["id"]).status = "completed"
        session.add(
            EditingArtifactRecord(
                id=str(uuid4()),
                task_id=task["id"],
                role="final",
                path=str(path),
                mime="video/mp4",
                sha256=sha256(path),
                bytes=path.stat().st_size,
                duration_ms=1000,
                validation={"decoded": True, "supplement_mg": summary},
            )
        )
        session.commit()
    url = base(ws) + "/editing-tasks/" + task["id"]
    response = client.get(url)
    assert response.status_code == 200, response.text
    assert response.json()["supplement_mg"] == summary
    listed = client.get(base(ws) + "/editing-tasks")
    assert listed.status_code == 200, listed.text
