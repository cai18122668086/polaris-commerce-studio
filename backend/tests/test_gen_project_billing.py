"""第二轮：项目/镜头流程走生成底座的积分与资产；项目流程只用 Muse。

Reuses E3's ``ecom`` fixture (inline background jobs, mock channel). Clips are
pushed by calling ``EcomVideoEngine.step`` by hand.
"""

import logging

import httpx
import pytest
from sqlalchemy import delete, select

from app import ecom_video_pipeline as pipeline
from app import ecom_video_provider as provider
from app import gen_project_billing as project_billing
from app.config import Settings
from app.ecom_video_engine import EcomVideoEngine
from app.ecom_video_models import EcomVideoShotRecord
from app.gen_models import GenAssetRecord
from app.models import CreditReservationRecord, WorkspaceCreditAccountRecord
from tests.test_ecom_video_scenarios import FFMPEG, _create, _png, ecom  # noqa: F401

MUSE = {"muse-video", "Muse-15秒", "Muse-30秒", "Muse-60秒"}


def workspace_of(root):
    return root.split("/workspaces/")[1]


def set_balance(app, root, credits):
    with app.state.session_factory() as session:
        account = session.get(WorkspaceCreditAccountRecord, workspace_of(root))
        account.balance_credits, account.reserved_credits = credits, 0
        session.commit()


def account(app, root):
    with app.state.session_factory() as session:
        row = session.get(WorkspaceCreditAccountRecord, workspace_of(root))
        return row.balance_credits, row.reserved_credits


def holds(app):
    with app.state.session_factory() as session:
        rows = session.scalars(
            select(CreditReservationRecord)
            .where(CreditReservationRecord.owner_type == "ecom_shot")
            .order_by(CreditReservationRecord.created_at)
        )
        return [(r.charge_action, r.status, r.settled_credits) for r in rows]


def assets(app):
    with app.state.session_factory() as session:
        return list(
            session.scalars(select(GenAssetRecord).order_by(GenAssetRecord.created_at))
        )


def run_clip(app, shot_id, monkeypatch, state="done"):
    """Submit, then poll once with the channel answering ``state``."""
    monkeypatch.setattr(
        provider, "video_result", lambda *a, **k: provider.VideoState(state)
    )
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    engine.step(shot_id)  # 提交
    engine.step(shot_id)  # 查询 → 下载 / 失败


def project_of(client, root, project_id):
    return client.get(root + f"/projects/{project_id}").json()


# ------------------------------------------------------------------ 积分


def test_free_creation_holds_the_clip_and_settles_when_it_is_ready(ecom, monkeypatch):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    [shot] = project["shots"]
    assert shot["video_status"] == "running"
    assert account(app, root) == (1000, 10)  # muse-video 5 秒 × 2
    assert holds(app) == [("gen_video", "active", 0)]

    run_clip(app, shot["id"], monkeypatch)
    after = project_of(client, root, project["id"])
    assert after["shots"][0]["video_status"] == "ready"
    assert account(app, root) == (990, 0)
    assert holds(app) == [("gen_video", "settled", 10)]
    # 产物登记为资产：镜头视频有，上传图补边的首帧没有
    [clip] = assets(app)
    assert clip.kind == "video" and clip.origin == "generated"
    assert clip.meta["source"] == {
        "kind": "project",
        "id": project["id"],
        "ref": shot["id"],
    }
    assert clip.meta["seconds"] and clip.meta["width"]
    # 重复对账不产生第二个资产，也不再扣费
    with app.state.session_factory() as session:
        project_billing.after_change(
            session, app.state.settings, project["id"], [shot["id"]]
        )
        session.commit()
    assert len(assets(app)) == 1 and account(app, root) == (990, 0)


def test_short_balance_is_402_and_nothing_is_created(ecom):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 5)
    response = _create(client, root, mode="single", info="杯子在晨光里转一圈")
    assert response.status_code == 402
    error = response.json()["error"]
    assert error["code"] == "GEN_CREDITS_INSUFFICIENT"
    assert error["details"] == {"required_credits": 10, "available_credits": 5}
    assert "镜头视频需要 10 积分" in error["message"]
    assert client.get(root + "/projects").json() == []
    assert account(app, root) == (5, 0) and holds(app) == []


def test_grid_images_charge_per_shot_and_become_assets(ecom):  # noqa: F811
    client, root, app, _plans, grids = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="auto", scenario="demo").json()
    assert client.post(root + f"/projects/{project['id']}/images").status_code == 200
    after = project_of(client, root, project["id"])
    assert {s["image_status"] for s in after["shots"]} == {"ready"}
    assert len(grids) == 1  # 一张宫格出三镜
    assert account(app, root) == (985, 0)  # 3 张 × 5
    assert holds(app) == [("gen_image", "settled", 5)] * 3
    images = [a for a in assets(app) if a.kind == "image"]
    assert len(images) == 3
    assert {a.meta["source"]["ref"] for a in images} == {
        s["id"] for s in after["shots"]
    }


def test_batch_clips_need_the_whole_amount_up_front(ecom):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="auto", scenario="demo").json()
    client.post(root + f"/projects/{project['id']}/images")
    set_balance(app, root, 25)  # 三镜 × 10 = 30
    response = client.post(root + f"/projects/{project['id']}/videos")
    assert response.status_code == 402
    error = response.json()["error"]
    assert error["code"] == "GEN_CREDITS_INSUFFICIENT"
    assert "3 段镜头视频需要 30 积分" in error["message"]
    shots = project_of(client, root, project["id"])["shots"]
    assert {s["video_status"] for s in shots} == {"idle"}  # 一镜都没开始
    assert account(app, root) == (25, 0)


def test_failed_clip_is_refunded_with_a_chinese_reason(ecom, monkeypatch):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    shot_id = project["shots"][0]["id"]
    run_clip(app, shot_id, monkeypatch, state="failed")
    shot = project_of(client, root, project["id"])["shots"][0]
    assert shot["video_status"] == "failed"
    assert (
        shot["video_error"]
        == "这个镜头没有生成成功，可以直接重试，或改一下画面描述再试。"
    )
    assert account(app, root) == (1000, 0)
    assert holds(app) == [("gen_video", "released", 0)]
    assert assets(app) == []


def test_deleting_a_project_releases_its_holds(ecom):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    assert account(app, root) == (1000, 10)
    assert client.delete(root + f"/projects/{project['id']}").status_code == 204
    assert account(app, root) == (1000, 0)
    assert holds(app) == [("gen_video", "released", 0)]


def test_sweep_releases_a_hold_whose_shot_is_gone(ecom):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    with app.state.session_factory() as session:
        session.execute(
            delete(EcomVideoShotRecord).where(
                EcomVideoShotRecord.project_id == project["id"]
            )
        )
        session.commit()
    assert account(app, root) == (1000, 10)
    assert project_billing.sweep(app.state.session_factory, app.state.settings) == 1
    assert account(app, root) == (1000, 0)


def test_final_cut_is_one_asset_per_project_even_when_recomposed(ecom, monkeypatch):  # noqa: F811
    client, root, app, *_ = ecom
    # 宿主机没有 ffprobe：合成用它判断音轨和时长，这里固定为「无音轨、5 秒」
    monkeypatch.setattr(pipeline, "_has_audio", lambda *a: False)
    monkeypatch.setattr(pipeline, "probe_duration", lambda *a: 5.0)
    set_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    run_clip(app, project["shots"][0]["id"], monkeypatch)
    assert client.post(root + f"/projects/{project['id']}/compose").status_code == 200
    first = project_of(client, root, project["id"])
    assert first["final_status"] == "ready"
    finals = [a for a in assets(app) if a.meta["source"]["ref"] is None]
    assert len(finals) == 1
    final = finals[0]
    assert final.name == first["title"] and final.kind == "video"
    assert final.meta["source"] == {"kind": "project", "id": project["id"], "ref": None}
    assert final.meta["source_file"] == first["final_file"]

    client.post(root + f"/projects/{project['id']}/compose")
    second = project_of(client, root, project["id"])
    assert second["final_file"] != first["final_file"]
    finals = [a for a in assets(app) if a.meta["source"]["ref"] is None]
    assert [a.id for a in finals] == [final.id]  # 同一个资产，换成新成片
    assert finals[0].meta["source_file"] == second["final_file"]
    # 删掉项目后资产文件还在（硬链接）
    client.delete(root + f"/projects/{project['id']}")
    url = f"/api/v1/gen/workspaces/{workspace_of(root)}/assets/{final.id}/file"
    assert client.get(url).status_code == 200


# ------------------------------------------------------------------ 只用 Muse


def test_project_catalog_offers_only_enabled_muse_models(ecom):  # noqa: F811
    client, root, *_ = ecom
    models = {m["id"] for m in client.get(root + "/catalog").json()["video_models"]}
    assert models == MUSE


def test_disabled_video_models_are_refused_everywhere(ecom):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    response = _create(
        client, root, mode="single", info="x", video_model="seedance-2.0-720p"
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "GEN_MODEL_DISABLED"
    assert "已停用" in response.json()["error"]["message"]

    # 不带模型：默认 muse-video
    files = [("images", ("p.png", _png(), "image/png"))]
    created = client.post(
        root + "/projects", data={"mode": "auto", "scenario": "demo"}, files=files
    ).json()
    plain = project_of(client, root, created["id"])
    assert plain["settings"]["video_model"] == "muse-video"
    assert {s["video_model"] for s in plain["shots"]} == {"muse-video"}

    path = root + f"/projects/{plain['id']}"
    response = client.patch(path, json={"video_model": "firefly-veo31-lite"})
    assert response.status_code == 400
    shot = plain["shots"][0]
    response = client.patch(
        path + f"/shots/{shot['id']}", json={"video_model": "seedance-2.0fast极速版"}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "GEN_MODEL_DISABLED"

    # 旧项目里存着的停用模型：生成时拒绝，提示换成 Muse，不扣积分
    client.post(path + "/images")
    with app.state.session_factory() as session:
        row = session.get(EcomVideoShotRecord, shot["id"])
        row.video_model = "firefly-omniflash"
        session.commit()
    before = account(app, root)
    response = client.post(path + f"/shots/{shot['id']}/video")
    assert response.status_code == 400
    assert "换成 Muse" in response.json()["error"]["message"]
    assert account(app, root) == before


def test_channel_failure_detail_is_logged(monkeypatch, caplog):
    class Answer:
        status_code = 200
        text = '{"status":"failed","fail_reason":"内容审核未通过"}'

        def json(self):
            return {"status": "failed", "fail_reason": "内容审核未通过"}

    monkeypatch.setattr(provider, "video_gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(httpx, "get", lambda *a, **k: Answer())
    with caplog.at_level(logging.WARNING):
        state = provider.video_status(
            Settings(_env_file=None),
            "task_1",
            "muse-video",
            ref="shot_9",
        )
    assert state == "failed"
    line = next(r.getMessage() for r in caplog.records if "task_1" in r.getMessage())
    assert "shot_9" in line and "内容审核未通过" in line and "Bearer" not in line
    detail = provider.failure_detail(
        {"status": "failed", "error": {"code": "upstream_text_reply", "message": "m"}}
    )
    assert detail == ("upstream_text_reply", "m")


TEXT_REPLY = provider.VideoState(
    "failed", "upstream_text_reply", "这个视频我没能生成出来。换个拍法我可以帮你做"
)


def push(app, shot_id, monkeypatch, *states, steps=8):
    """Drive one shot: each status query gets the next state (last repeats)."""
    queue = list(states)
    submits = []
    real = provider.submit_video

    def submit(*args, **kwargs):
        submits.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(
        provider,
        "video_result",
        lambda *a, **k: queue.pop(0) if len(queue) > 1 else queue[0],
    )
    monkeypatch.setattr(provider, "submit_video", submit)
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    for _ in range(steps):
        with app.state.session_factory() as session:
            row = session.get(EcomVideoShotRecord, shot_id)
            if row.video_status != "running":
                break
        engine.step(shot_id)
    return submits


def test_shot_refused_with_a_text_reply_is_resubmitted_once_charged(
    ecom,  # noqa: F811
    monkeypatch,
):
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    shot_id = project["shots"][0]["id"]
    submits = push(app, shot_id, monkeypatch, TEXT_REPLY, provider.VideoState("done"))
    shot = project_of(client, root, project["id"])["shots"][0]
    assert shot["video_status"] == "ready"
    assert len(submits) == 2
    assert holds(app) == [("gen_video", "settled", 10)]
    assert account(app, root) == (990, 0)


def test_shot_refused_three_times_fails_refunds_and_manual_retry_starts_over(
    ecom,  # noqa: F811
    monkeypatch,
):
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    shot_id = project["shots"][0]["id"]
    submits = push(app, shot_id, monkeypatch, TEXT_REPLY)
    shot = project_of(client, root, project["id"])["shots"][0]
    assert shot["video_status"] == "failed"
    assert shot["video_error"] == (
        "这个镜头连续几次没有生成成功，可以改一下画面描述（比如少一点人物动作）再试。"
    )
    assert len(submits) == 3  # 第一次 + 自动重提 2 次
    assert holds(app) == [("gen_video", "released", 0)]
    assert account(app, root) == (1000, 0)

    # 用户手动重试：重新预扣，自动重提次数从 0 算
    path = root + f"/projects/{project['id']}/shots/{shot_id}/video"
    assert client.post(path).status_code == 200
    submits = push(app, shot_id, monkeypatch, TEXT_REPLY, provider.VideoState("done"))
    assert len(submits) == 2
    assert holds(app) == [("gen_video", "released", 0), ("gen_video", "settled", 10)]
    assert account(app, root) == (990, 0)


def test_other_shot_failures_keep_the_plain_message(ecom, monkeypatch):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    shot_id = project["shots"][0]["id"]
    submits = push(
        app, shot_id, monkeypatch, provider.VideoState("failed", "other", "x")
    )
    shot = project_of(client, root, project["id"])["shots"][0]
    assert (
        shot["video_error"]
        == "这个镜头没有生成成功，可以直接重试，或改一下画面描述再试。"
    )
    assert len(submits) == 1


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")
def test_chained_shot_keeps_the_tail_frame_while_it_is_resubmitted(
    ecom,  # noqa: F811
    monkeypatch,
):
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="auto", scenario="demo").json()
    path = root + f"/projects/{project['id']}"
    shots = project_of(client, root, project["id"])["shots"]
    first, second = shots[0]["id"], shots[1]["id"]
    client.patch(path + f"/shots/{second}", json={"chain_previous": True})
    client.post(path + "/images")
    body = client.post(path + "/videos").json()
    assert body["shots"][1]["video_status"] == "waiting"

    # 第一镜出片 → 引擎写终态后调 release_chain，第二镜取尾帧开始
    push(app, first, monkeypatch, provider.VideoState("done"))
    shot = project_of(client, root, project["id"])["shots"][1]
    assert shot["video_status"] == "running"
    tail = shot["image_file"]
    assert tail.startswith("tail-")

    # 第二镜被文字回复拒绝一次：自动重提，期间仍是 running、仍用尾帧
    states = [TEXT_REPLY, provider.VideoState("done")]
    monkeypatch.setattr(provider, "video_result", lambda *a, **k: states.pop(0))
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    engine.step(second)  # 提交
    engine.step(second)  # 文字回复 → 清 task id
    with app.state.session_factory() as session:
        row = session.get(EcomVideoShotRecord, second)
        assert row.video_status == "running" and row.video_task_id is None
        assert row.image_file == tail
    engine.step(second)  # 重提，仍带尾帧
    engine.step(second)  # 出片
    shot = project_of(client, root, project["id"])["shots"][1]
    assert shot["video_status"] == "ready"
    assert shot["image_file"] != tail  # 终态后 release_chain 换回原分镜
    with app.state.session_factory() as session:
        rows = session.scalars(
            select(CreditReservationRecord).where(
                CreditReservationRecord.owner_type == "ecom_shot",
                CreditReservationRecord.owner_id == second,
            )
        ).all()
        assert [(r.status, r.pricing_snapshot.get("auto_retries")) for r in rows] == [
            ("settled", 1)
        ]
