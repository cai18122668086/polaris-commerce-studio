"""第二轮：项目/镜头流程走生成底座的积分与资产；项目流程只用 Muse。

Reuses E3's ``ecom`` fixture (inline background jobs, mock channel). Clips are
pushed by calling ``EcomVideoEngine.step`` by hand.
"""

import logging
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import delete, select

from app import ecom_video_pipeline as pipeline
from app import ecom_video_provider as provider
from app import gen_catalog
from app import gen_project_billing as project_billing
from app.config import Settings
from app.ecom_video_engine import EcomVideoEngine
from app.ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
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
    assert account(app, root) == (1000, 25)  # muse-video 5 秒 × 5
    assert holds(app) == [("gen_video", "active", 0)]

    run_clip(app, shot["id"], monkeypatch)
    after = project_of(client, root, project["id"])
    assert after["shots"][0]["video_status"] == "ready"
    assert account(app, root) == (975, 0)
    assert holds(app) == [("gen_video", "settled", 25)]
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
    assert len(assets(app)) == 1 and account(app, root) == (975, 0)


def test_short_balance_is_402_and_nothing_is_created(ecom):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 5)
    response = _create(client, root, mode="single", info="杯子在晨光里转一圈")
    assert response.status_code == 402
    error = response.json()["error"]
    assert error["code"] == "GEN_CREDITS_INSUFFICIENT"
    assert error["details"] == {"required_credits": 25, "available_credits": 5}
    assert "镜头视频需要 25 积分" in error["message"]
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
    assert "3 段镜头视频需要 75 积分" in error["message"]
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
    assert account(app, root) == (1000, 25)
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
    assert account(app, root) == (1000, 25)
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
    main = {
        gen_catalog.MODEL_IDS[i].upstream
        for i in gen_catalog.DEFAULT_ENABLED_VIDEO
        if gen_catalog.MODEL_IDS[i].channel == "main"
    }
    assert models == main and "muse-video" in models
    assert not (MUSE - {"muse-video"}) & models  # 无夜通道的默认不启用


def test_disabled_video_models_are_refused_everywhere(ecom):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    response = _create(
        client, root, mode="single", info="x", video_model="seedance-2.0-720p"
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "GEN_MODEL_DISABLED"
    assert "暂未开放" in response.json()["error"]["message"]

    # 不带模型：默认 muse-video
    files = [("images", ("p.png", _png(), "image/png"))]
    created = client.post(
        root + "/projects", data={"mode": "auto", "scenario": "demo"}, files=files
    ).json()
    plain = project_of(client, root, created["id"])
    assert plain["settings"]["video_model"] == "muse-video"
    assert {s["video_model"] for s in plain["shots"]} == {"muse-video"}

    path = root + f"/projects/{plain['id']}"
    # 12-13 起 Veo 已开放，用仍未开放的 Omni Flash
    response = client.patch(path, json={"video_model": "firefly-omniflash"})
    assert response.status_code == 400
    shot = plain["shots"][0]
    response = client.patch(
        path + f"/shots/{shot['id']}", json={"video_model": "seedance-2.0fast极速版"}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "GEN_MODEL_DISABLED"

    # 旧项目里存着的停用模型：生成时拒绝，提示换成已开放的模型，不扣积分
    client.post(path + "/images")
    with app.state.session_factory() as session:
        row = session.get(EcomVideoShotRecord, shot["id"])
        row.video_model = "firefly-omniflash"
        session.commit()
    before = account(app, root)
    response = client.post(path + f"/shots/{shot['id']}/video")
    assert response.status_code == 400
    assert "换成已开放的模型" in response.json()["error"]["message"]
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
    assert holds(app) == [("gen_video", "settled", 25)]
    assert account(app, root) == (975, 0)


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
    assert holds(app) == [("gen_video", "released", 0), ("gen_video", "settled", 25)]
    assert account(app, root) == (975, 0)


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


# ------------------------------------------------------------------ 第三轮：提交没送达


def test_provider_sorts_submit_failures(monkeypatch):
    class Answer:
        def __init__(self, code, text="<html>504 Gateway Time-out nginx</html>"):
            self.status_code, self.text = code, text

    settings = Settings(_env_file=None).model_copy(update={"ecom_video_mock": False})
    monkeypatch.setattr(provider, "video_gateway", lambda *a: ("https://gw", "k"))
    args = dict(
        model="muse-video",
        prompt="p",
        seconds=5,
        aspect="9:16",
        resolution="720p",
    )
    for code in (502, 503, 504):
        monkeypatch.setattr(httpx, "post", lambda *a, _c=code, **k: Answer(_c))
        with pytest.raises(provider.SubmitBusy) as busy:
            provider.submit_video(settings, **args)
        assert busy.value.kind == "gateway"
        assert busy.value.message == provider.BUSY_MESSAGE

    def no_line(*a, **k):
        raise httpx.ConnectTimeout("timed out")

    monkeypatch.setattr(httpx, "post", no_line)
    with pytest.raises(provider.SubmitBusy) as busy:
        provider.submit_video(settings, **args)
    assert busy.value.kind == "connect"

    monkeypatch.setattr(httpx, "post", lambda *a, **k: Answer(400, "bad request"))
    with pytest.raises(provider.EcomVideoError) as plain:
        provider.submit_video(settings, **args)
    assert not isinstance(plain.value, provider.SubmitBusy)


def busy_submits(monkeypatch, *errors):
    """The first submissions raise ``errors`` in turn, then they go through."""
    queue = list(errors)
    calls = []
    real = provider.submit_video

    def submit(*args, **kwargs):
        calls.append(1)
        if queue:
            raise queue.pop(0)
        return real(*args, **kwargs)

    monkeypatch.setattr(provider, "submit_video", submit)
    monkeypatch.setattr(
        provider, "video_result", lambda *a, **k: provider.VideoState("done")
    )
    return calls


BUSY = provider.SubmitBusy(
    "ECOM_VIDEO_SUBMIT_BUSY", provider.BUSY_MESSAGE, kind="gateway"
)


def test_busy_gateway_on_submit_waits_and_resubmits_once_charged(
    ecom,  # noqa: F811
    monkeypatch,
):
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    shot_id = project["shots"][0]["id"]
    calls = busy_submits(monkeypatch, BUSY)
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    engine.step(shot_id)  # 504
    with app.state.session_factory() as session:
        row = session.get(EcomVideoShotRecord, shot_id)
        assert row.video_status == "running" and row.video_task_id is None
        lease = row.video_lease_until.replace(tzinfo=UTC)
        assert 10 < (lease - datetime.now(UTC)).total_seconds() <= 20
    assert engine.tick() == 0  # 退避期内不会被取走
    engine.step(shot_id)  # 重提
    engine.step(shot_id)  # 出片
    shot = project_of(client, root, project["id"])["shots"][0]
    assert shot["video_status"] == "ready"
    assert len(calls) == 2
    assert holds(app) == [("gen_video", "settled", 25)]
    assert account(app, root) == (975, 0)


def test_busy_gateway_used_up_fails_with_a_busy_reason(ecom, monkeypatch):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    shot_id = project["shots"][0]["id"]
    calls = busy_submits(monkeypatch, BUSY, BUSY, BUSY, BUSY)
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    for _ in range(4):
        engine.step(shot_id)
    shot = project_of(client, root, project["id"])["shots"][0]
    assert shot["video_status"] == "failed"
    assert shot["video_error"] == "视频线路繁忙，这个镜头没有提交成功，请稍后重试。"
    assert len(calls) == 3
    assert holds(app) == [("gen_video", "released", 0)]
    assert account(app, root) == (1000, 0)


def test_text_reply_and_busy_each_have_their_own_retries(ecom, monkeypatch):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    shot_id = project["shots"][0]["id"]
    calls = busy_submits(monkeypatch, BUSY)
    monkeypatch.setattr(provider, "video_result", lambda *a, **k: TEXT_REPLY)
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    engine.step(shot_id)  # 504 → 网关类重提 1
    engine.step(shot_id)  # 提交成功
    engine.step(shot_id)  # 文字回复 → 拒绝类重提 1
    engine.step(shot_id)  # 提交
    engine.step(shot_id)  # 文字回复 → 拒绝类重提 2
    engine.step(shot_id)  # 提交
    engine.step(shot_id)  # 文字回复：拒绝类的 2 次用完
    shot = project_of(client, root, project["id"])["shots"][0]
    assert shot["video_status"] == "failed" and len(calls) == 4
    assert account(app, root) == (1000, 0)


def test_no_connection_on_submit_is_resubmitted_only_once(ecom, monkeypatch):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    shot_id = project["shots"][0]["id"]
    line = provider.SubmitBusy(
        "ECOM_VIDEO_SUBMIT_UNAVAILABLE", "连不上", kind="connect"
    )
    calls = busy_submits(monkeypatch, line, line)
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    engine.step(shot_id)
    engine.step(shot_id)
    shot = project_of(client, root, project["id"])["shots"][0]
    assert shot["video_status"] == "failed" and shot["video_error"] == "连不上"
    assert len(calls) == 2
    assert account(app, root) == (1000, 0)


# ------------------------------------------------------------------ 第三轮：接镜联动


def chained_project(client, root, app, monkeypatch):
    """Three shots; only shot 2 follows on from shot 1 (E3: no back-to-back chains).

    Clips started for all; shot 3 (independent) is finished right away.
    """
    project = _create(client, root, mode="auto", scenario="demo").json()
    path = root + f"/projects/{project['id']}"
    shots = project_of(client, root, project["id"])["shots"]
    one, two, three = (s["id"] for s in shots)
    client.patch(path + f"/shots/{two}", json={"chain_previous": True})
    client.post(path + "/images")
    body = client.post(path + "/videos").json()
    assert [s["video_status"] for s in body["shots"]] == [
        "running",
        "waiting",
        "running",
    ]
    push(app, three, monkeypatch, provider.VideoState("done"))
    return project["id"], path, (one, two, three)


def statuses(client, root, project_id):
    shots = project_of(client, root, project_id)["shots"]
    return [(s["video_status"], s["video_error"]) for s in shots]


def holds_of(app, shot_id):
    with app.state.session_factory() as session:
        rows = session.scalars(
            select(CreditReservationRecord)
            .where(
                CreditReservationRecord.owner_type == "ecom_shot",
                CreditReservationRecord.owner_id == shot_id,
                CreditReservationRecord.charge_action == "gen_video",
            )
            .order_by(CreditReservationRecord.created_at)
        ).all()
        return [r.status for r in rows]


BROKEN = "上一镜没有生成成功，接不上；先重试上一镜。"
FAILED = provider.VideoState("failed", "other", "x")


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")
def test_retrying_the_first_shot_brings_the_chained_shot_back(ecom, monkeypatch):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project_id, path, (one, two, three) = chained_project(
        client, root, app, monkeypatch
    )
    push(app, one, monkeypatch, FAILED)
    assert statuses(client, root, project_id)[1] == ("failed", BROKEN)
    assert holds_of(app, two) == ["released"]

    # 重试第 1 镜：第 2 镜自动回到等待并重新预扣；独立的第 3 镜不动
    response = client.post(path + f"/shots/{one}/video")
    assert response.status_code == 200
    assert [s["video_status"] for s in response.json()["shots"]] == [
        "running",
        "waiting",
        "ready",
    ]
    assert holds_of(app, two) == ["released", "active"]
    assert holds_of(app, three) == ["settled"]

    push(app, one, monkeypatch, provider.VideoState("done"))
    assert statuses(client, root, project_id)[1][0] == "running"  # 取了尾帧
    push(app, two, monkeypatch, provider.VideoState("done"))
    shots = project_of(client, root, project_id)["shots"]
    assert [s["video_status"] for s in shots] == ["ready"] * 3
    for shot_id in (one, two, three):
        assert holds_of(app, shot_id).count("settled") == 1
    clips = sum(5 * s["seconds"] for s in shots)
    images = 2 * 5  # 第 1、3 镜的分镜图；接镜的第 2 镜不出图
    assert account(app, root) == (1000 - clips - images, 0)


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")
def test_short_credits_retry_only_the_first_shot_then_generate_all(
    ecom,  # noqa: F811
    monkeypatch,
):
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project_id, path, (one, two, _three) = chained_project(
        client, root, app, monkeypatch
    )
    push(app, one, monkeypatch, FAILED)
    first = project_of(client, root, project_id)["shots"][0]
    set_balance(app, root, 5 * first["seconds"])  # 只够第 1 镜

    response = client.post(path + f"/shots/{one}/video")
    assert response.status_code == 200  # 第 1 镜照样重试
    after = statuses(client, root, project_id)
    assert after[0] == ("running", None)
    short = "积分不够，这一镜没有自动接上；充值后点「生成全部视频」。"
    assert after[1] == ("failed", short)
    assert holds_of(app, two) == ["released"]

    push(app, one, monkeypatch, provider.VideoState("done"))
    set_balance(app, root, 1000)
    # 「生成全部视频」把第 2 镜重新带起来（上一镜已出片，直接取尾帧开始）
    body = client.post(path + "/videos").json()
    assert body["shots"][1]["video_status"] == "running"
    assert holds_of(app, two) == ["released", "active"]


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")
def test_first_shot_alone_unaffordable_is_still_402(ecom, monkeypatch):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project_id, path, (one, _two, _three) = chained_project(
        client, root, app, monkeypatch
    )
    push(app, one, monkeypatch, FAILED)
    set_balance(app, root, 1)
    response = client.post(path + f"/shots/{one}/video")
    assert response.status_code == 402
    assert response.json()["error"]["code"] == "GEN_CREDITS_INSUFFICIENT"
    assert statuses(client, root, project_id)[1] == ("failed", BROKEN)


def test_shots_blocked_by_the_chain_rules_are_not_brought_back(ecom):  # noqa: F811
    """An old project saved 2 and 3 both chained; E3's rules keep only 2."""
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="auto", scenario="demo").json()
    path = root + f"/projects/{project['id']}"
    client.post(path + "/images")
    one, two, three = (
        s["id"] for s in project_of(client, root, project["id"])["shots"]
    )
    with app.state.session_factory() as session:
        row = session.get(EcomVideoProjectRecord, project["id"])
        row.settings = {**(row.settings or {}), "chain": [two, three]}
        for shot_id, error in ((one, "x"), (two, BROKEN), (three, BROKEN)):
            shot = session.get(EcomVideoShotRecord, shot_id)
            shot.video_status, shot.video_error = "failed", error
        session.commit()
    response = client.post(path + f"/shots/{one}/video")
    assert response.status_code == 200
    after = statuses(client, root, project["id"])
    assert after[1] == ("waiting", None)
    assert after[2] == ("failed", BROKEN)  # 被规则屏蔽的接镜不带回
    assert holds_of(app, two) == ["active"] and holds_of(app, three) == []


# ------------------------------------------------------------------ 等待时长


def since_of(client, root, project_id):
    value = project_of(client, root, project_id)["shots"][0]["video_waiting_since"]
    return datetime.fromisoformat(value) if value else None


def test_waiting_since_survives_auto_retries_and_restarts_on_manual_retry(
    ecom,  # noqa: F811
    monkeypatch,
):
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    shot_id = project["shots"][0]["id"]
    clicked = datetime.now(UTC) - timedelta(minutes=7)
    with app.state.session_factory() as session:
        hold = session.scalars(select(CreditReservationRecord)).one()
        hold.created_at = clicked  # 假装 7 分钟前点的生成
        session.commit()
    assert since_of(client, root, project["id"]) == clicked

    # 网关繁忙、文字回复各自动重提一次：等待起点不变
    busy_submits(monkeypatch, BUSY)
    monkeypatch.setattr(provider, "video_result", lambda *a, **k: TEXT_REPLY)
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    for _ in range(3):
        engine.step(shot_id)
    with app.state.session_factory() as session:
        row = session.get(EcomVideoShotRecord, shot_id)
        assert row.video_status == "running"
        assert row.video_started_at.replace(tzinfo=UTC) > clicked
    assert since_of(client, root, project["id"]) == clicked

    for _ in range(4):
        engine.step(shot_id)  # 文字回复的 2 次用完 → 失败
    assert project_of(client, root, project["id"])["shots"][0]["video_status"] == (
        "failed"
    )
    assert since_of(client, root, project["id"]) is None

    # 手动重试：重新计时
    path = root + f"/projects/{project['id']}/shots/{shot_id}/video"
    assert client.post(path).status_code == 200
    again = since_of(client, root, project["id"])
    assert again is not None and (datetime.now(UTC) - again).total_seconds() < 60
