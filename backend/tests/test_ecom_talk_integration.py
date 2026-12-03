"""手持讲解 · 集成时对齐前后端改的三处（E3 后端差异清单第 9、10、15 条）。

重做视频更新 ``started_at``；历史列表的状态按一键生成的阶段；删项目立刻退配音预扣。
"""

from datetime import UTC, datetime, timedelta

import pytest

from app import ecom_talk_flow as flow
from app import ecom_video_provider as provider
from app import gen_voice
from app.ecom_video_models import EcomVideoShotRecord
from tests.test_ecom_talk_flow import (
    START,
    finished,
    get,
    live,
    produce,
    run_clips,
    scripted,
)
from tests.test_ecom_talk_script import talk  # noqa: F401
from tests.test_ecom_video_scenarios import FFMPEG
from tests.test_gen_project_billing import account

pytestmark = pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")


def card(client, root, project_id):
    rows = client.get(root + "/projects").json()
    return next(row["status"] for row in rows if row["id"] == project_id)


def test_redoing_a_clip_counts_the_wait_from_now_and_remakes_the_film(
    talk,  # noqa: F811
    monkeypatch,
):
    client, root, app, _ = talk
    done = finished(client, root, app, monkeypatch)
    assert card(client, root, done["id"]) == "ready"
    shot = done["shots"][1]
    redo = client.post(root + f"/projects/{done['id']}/shots/{shot['id']}/video")
    assert redo.status_code == 200, redo.text
    body = redo.json()
    assert body["produce"]["stage"] == "videos"
    assert body["produce"]["started_at"] > done["produce"]["started_at"]
    assert body["shots"][1]["image_file"] == shot["image_file"]  # 首帧不变
    assert body["final_file"] == done["final_file"]  # 重做期间保留上一版成片
    assert card(client, root, done["id"]) == "generating"
    run_clips(app, monkeypatch, done["id"])
    again = get(client, root, done["id"])
    assert again["produce"]["stage"] == "ready"
    assert again["final_file"] != done["final_file"]
    assert again["shots"][1]["video_file"] != shot["video_file"]
    assert live(app) == []


def test_card_says_failed_when_the_voice_did_not_fit(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    project = scripted(client, root)
    assert card(client, root, project["id"]) == "planned"

    def unfit(*_args, **_kwargs):
        raise provider.EcomVideoError("ECOM_TALK_VOICE_FIT", "配音放不进镜头。")

    monkeypatch.setattr(gen_voice, "speak_lines", unfit)
    assert produce(client, root, project["id"]).json()["produce"]["stage"] == "failed"
    assert card(client, root, project["id"]) == "failed"


def test_deleting_a_project_gives_the_voice_hold_back_at_once(
    talk,  # noqa: F811
    monkeypatch,
):
    client, root, app, _ = talk
    project = scripted(client, root)
    monkeypatch.setattr(flow, "submit", lambda job, *args: None)  # 配音一直没开始
    body = produce(client, root, project["id"]).json()
    assert body["produce"]["stage"] == "voice"
    assert card(client, root, project["id"]) == "generating"
    assert any(item[1] == flow.VOICE_ACTION for item in live(app))
    assert client.delete(root + f"/projects/{project['id']}").status_code == 204
    assert live(app) == [] and account(app, root) == (START, 0)


def test_a_slow_frame_still_being_drawn_is_not_called_interrupted(talk):  # noqa: F811
    """首帧在本进程里还在做（排队、被拒重发、核对重出）时，查项目不能把它判成中断。"""
    client, root, app, _ = talk
    project = scripted(client, root)
    shot_id = project["shots"][2]["id"]
    with app.state.session_factory() as session:
        shot = session.get(EcomVideoShotRecord, shot_id)
        shot.image_status = "running"
        shot.image_started_at = datetime.now(UTC) - timedelta(minutes=13)
        session.commit()
    key = f"frame:{shot_id}"
    flow._RUNNING.add(key)
    try:
        assert get(client, root, project["id"])["shots"][2]["image_status"] == "running"
    finally:
        flow._RUNNING.discard(key)
    # 没有人在做（比如进程重启过，租约也没被重新认领）：照旧判中断，让用户重试
    after = get(client, root, project["id"])["shots"][2]
    assert after["image_status"] == "failed"
    assert "被中断" in after["image_error"]
