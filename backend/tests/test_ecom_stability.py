"""稳定性：通道抖动时不用人工介入的保护（12-03 真实跑片里出现过的每一种失败）。

* 视频提交被网关拒、连不上；通道接了任务只回一段文字；任务完成却取不到视频；
  任务太久没有结果——各自的自动重提、次数上限、间隔，都挂在同一笔预扣上；
* 配音失败、合成失败各自动再做 1 次；
* 排在线程池里的步骤不被当成没人管而重复发起；
* 同一用户同时在做的项目数、通道同时在途的任务数（两个引擎合在一起算）。
"""

import json
import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import ecom_talk_flow as flow
from app import ecom_video_provider as provider
from app import gen_compose, gen_project_billing, gen_provider, gen_retry, gen_voice
from app.ecom_video_engine import EcomVideoEngine
from app.ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from app.gen_models import GenJobRecord
from app.models import CreditReservationRecord
from tests.test_ecom_talk_flow import (
    START,
    get,
    live,
    produce,
    run_clips,
    saved,
    scripted,
)
from tests.test_ecom_talk_script import talk  # noqa: F401
from tests.test_ecom_video_scenarios import FFMPEG, _create, ecom  # noqa: F401
from tests.test_gen_project_billing import (
    BUSY,
    TEXT_REPLY,
    account,
    busy_submits,
    holds,
    project_of,
    set_balance,
)
from tests.test_gen_routes import account as job_account
from tests.test_gen_routes import drive, gen, video_body  # noqa: F401

pytestmark = pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")

DONE = provider.VideoState("done")
PENDING = provider.VideoState("pending")


def one_shot(ecom):  # noqa: F811
    client, root, app, *_ = ecom
    set_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    return client, root, app, engine, project["id"], project["shots"][0]["id"]


def row_of(app, shot_id):
    with app.state.session_factory() as session:
        row = session.get(EcomVideoShotRecord, shot_id)
        session.expunge(row)
        return row


def wait_of(app, shot_id):
    """Seconds until the shot is due again (0 when it is due now)."""
    lease = row_of(app, shot_id).video_lease_until
    if lease is None:
        return 0.0
    return (lease.replace(tzinfo=UTC) - datetime.now(UTC)).total_seconds()


def answers(monkeypatch, *states):
    """Status queries answer ``states`` in turn (the last one repeats)."""
    queue = list(states)
    monkeypatch.setattr(
        provider,
        "video_result",
        lambda *a, **k: queue.pop(0) if len(queue) > 1 else queue[0],
    )


def retries_on_hold(app, owner_id):
    with app.state.session_factory() as session:
        hold = session.scalars(
            select(CreditReservationRecord)
            .where(CreditReservationRecord.owner_id == owner_id)
            .order_by(CreditReservationRecord.created_at.desc())
        ).first()
        return {
            key: value
            for key, value in (hold.pricing_snapshot or {}).items()
            if key.startswith("auto_retries")
        }


# ------------------------------------------------------------------ 规则本身


def test_every_kind_of_retry_is_bounded():
    # 各类上限加起来也到不了无限：总上限之内，每一类自己还有更小的上限
    assert gen_retry.TOTAL == 4
    assert gen_retry.LIMITS == {
        "gateway": 2,
        "connect": 1,
        "refusal": 2,
        "timeout": 1,
        "drift": 1,  # 视频抽帧核对没过（稳定性 full）：重出 1 次
    }
    assert set(gen_retry.CLASS_OF.values()) == set(gen_retry.LIMITS)
    for group, waits in gen_retry.WAITS.items():
        assert len(waits) == gen_retry.LIMITS[group]
        assert list(waits) == sorted(waits)  # 间隔递增


def test_wait_limit_follows_the_model_and_the_configured_ceiling(ecom):  # noqa: F811
    settings = ecom[2].state.settings
    # Muse 登记的「慢的时候」是 17 分钟：等 25.5 分钟，比 12-03 最慢的 16 分钟宽
    assert gen_retry.wait_limit(settings, 1020) == 1530
    assert gen_retry.wait_limit(settings, 300) == 1200  # 不低于 20 分钟
    assert gen_retry.wait_limit(settings, None) == settings.ecom_video_wait_seconds
    short = settings.model_copy(update={"ecom_video_wait_seconds": 600})
    assert gen_retry.wait_limit(short, 1020) == 600  # 配置的上限说了算


# ------------------------------------------------------------------ 项目镜头


def test_text_reply_is_resubmitted_twice_with_growing_waits(ecom, monkeypatch):  # noqa: F811
    client, root, app, engine, pid, shot_id = one_shot(ecom)
    calls = busy_submits(monkeypatch)
    answers(monkeypatch, TEXT_REPLY, TEXT_REPLY, DONE)
    engine.step(shot_id)  # 提交
    engine.step(shot_id)  # 文字回复 → 第 1 次重提，等 15 秒
    assert row_of(app, shot_id).video_task_id is None
    assert 5 < wait_of(app, shot_id) <= 15
    assert engine.tick() == 0  # 间隔内不会被取走
    engine.step(shot_id)  # 重提
    engine.step(shot_id)  # 又是文字回复 → 第 2 次重提，等 45 秒
    assert 35 < wait_of(app, shot_id) <= 45
    engine.step(shot_id)
    engine.step(shot_id)  # 出片
    assert project_of(client, root, pid)["shots"][0]["video_status"] == "ready"
    assert len(calls) == 3
    assert holds(app) == [("gen_video", "settled", 10)]  # 只扣一次
    assert account(app, root) == (990, 0)


def test_text_reply_three_times_fails_with_a_reason_and_refunds(ecom, monkeypatch):  # noqa: F811
    client, root, app, engine, pid, shot_id = one_shot(ecom)
    calls = busy_submits(monkeypatch)
    answers(monkeypatch, TEXT_REPLY)
    for _ in range(12):
        engine.step(shot_id)
    shot = project_of(client, root, pid)["shots"][0]
    assert shot["video_status"] == "failed"
    assert "连续几次没有生成成功" in shot["video_error"]
    assert len(calls) == 3  # 第一次 + 自动重提 2 次，之后不再提
    assert holds(app) == [("gen_video", "released", 0)]
    assert account(app, root) == (1000, 0)


def test_gateway_jitter_and_text_replies_no_longer_use_each_other_up(
    ecom,  # noqa: F811
    monkeypatch,
):
    # 12-03 口播带货第 1 镜：一次 504、两次文字回复，原来合计 2 次就判失败了
    client, root, app, engine, pid, shot_id = one_shot(ecom)
    calls = busy_submits(monkeypatch, BUSY)
    answers(monkeypatch, TEXT_REPLY, TEXT_REPLY, DONE)
    for _ in range(7):
        engine.step(shot_id)
    assert project_of(client, root, pid)["shots"][0]["video_status"] == "ready"
    assert len(calls) == 4
    # 重提了几次、各是什么原因，留在这笔预扣上（结算后也查得到）
    assert retries_on_hold(app, shot_id) == {
        "auto_retries": 3,
        "auto_retries_gateway": 1,
        "auto_retries_refusal": 2,
    }
    assert holds(app) == [("gen_video", "settled", 10)]
    assert account(app, root) == (990, 0)


def test_all_kinds_together_stop_at_the_total(ecom, monkeypatch):  # noqa: F811
    client, root, app, engine, pid, shot_id = one_shot(ecom)
    calls = busy_submits(monkeypatch, BUSY, BUSY)
    answers(monkeypatch, TEXT_REPLY)
    for _ in range(20):
        engine.step(shot_id)
    shot = project_of(client, root, pid)["shots"][0]
    assert shot["video_status"] == "failed"
    assert len(calls) == 5  # 第一次 + 网关 2 次 + 文字回复 2 次
    assert account(app, root) == (1000, 0)
    with app.state.session_factory() as session:
        hold = session.scalars(select(CreditReservationRecord)).one()
        assert hold.pricing_snapshot["auto_retries"] == 4
        assert hold.pricing_snapshot["auto_retries_gateway"] == 2
        assert hold.pricing_snapshot["auto_retries_refusal"] == 2


def test_gateway_busy_waits_twenty_then_sixty_seconds(ecom, monkeypatch):  # noqa: F811
    client, root, app, engine, pid, shot_id = one_shot(ecom)
    calls = busy_submits(monkeypatch, BUSY, BUSY)
    engine.step(shot_id)
    assert 10 < wait_of(app, shot_id) <= 20
    engine.step(shot_id)
    assert 50 < wait_of(app, shot_id) <= 60
    engine.step(shot_id)  # 提交成功
    engine.step(shot_id)
    assert project_of(client, root, pid)["shots"][0]["video_status"] == "ready"
    assert len(calls) == 3 and account(app, root) == (990, 0)


def test_no_result_for_too_long_is_resubmitted_once_then_fails(ecom, monkeypatch):  # noqa: F811
    client, root, app, engine, pid, shot_id = one_shot(ecom)
    calls = busy_submits(monkeypatch)
    answers(monkeypatch, PENDING)
    engine.step(shot_id)  # 提交
    first_task = row_of(app, shot_id).video_task_id

    def age(minutes):
        with app.state.session_factory() as session:
            row = session.get(EcomVideoShotRecord, shot_id)
            row.video_started_at = datetime.now(UTC) - timedelta(minutes=minutes)
            session.commit()

    age(20)  # Muse 最慢等过 16 分钟：20 分钟还不算超时
    engine.step(shot_id)
    assert row_of(app, shot_id).video_task_id == first_task
    age(26)  # 过了 25.5 分钟：放弃旧任务，原样重提 1 次
    engine.step(shot_id)
    row = row_of(app, shot_id)
    assert row.video_status == "running" and row.video_task_id is None
    assert wait_of(app, shot_id) == 0  # 立刻重提
    engine.step(shot_id)
    second_task = row_of(app, shot_id).video_task_id
    assert second_task and second_task != first_task and len(calls) == 2
    engine.step(shot_id)  # 新任务刚提交：等待从它算起
    assert row_of(app, shot_id).video_status == "running"
    age(26)  # 重提的也超时：这次才失败
    engine.step(shot_id)
    shot = project_of(client, root, pid)["shots"][0]
    assert shot["video_status"] == "failed"
    assert shot["video_error"] == (
        "视频排队太久，自动重新提交后还是没有出结果，可以过一会儿再重试这个镜头。"
    )
    assert len(calls) == 2
    assert holds(app) == [("gen_video", "released", 0)]
    assert account(app, root) == (1000, 0)


def test_a_shot_still_queued_here_is_never_timed_out(ecom, monkeypatch):  # noqa: F811
    # 还没交给通道（在库里排队）的镜头，等多久都不算超时
    client, root, app, engine, pid, shot_id = one_shot(ecom)
    monkeypatch.setattr(app.state.settings, "ecom_video_max_concurrent", 0)
    with app.state.session_factory() as session:
        row = session.get(EcomVideoShotRecord, shot_id)
        row.video_started_at = datetime.now(UTC) - timedelta(hours=3)
        session.commit()
    assert engine.tick() == 0
    row = row_of(app, shot_id)
    assert row.video_status == "running" and row.video_task_id is None
    monkeypatch.setattr(app.state.settings, "ecom_video_max_concurrent", 12)
    answers(monkeypatch, DONE)
    engine.step(shot_id)
    engine.step(shot_id)
    assert project_of(client, root, pid)["shots"][0]["video_status"] == "ready"


def test_a_finished_task_without_a_video_is_resubmitted(ecom, monkeypatch):  # noqa: F811
    client, root, app, engine, pid, shot_id = one_shot(ecom)
    calls = busy_submits(monkeypatch)
    answers(monkeypatch, DONE)
    real = provider.download_video
    downloads = []

    def download(*args, **kwargs):
        downloads.append(1)
        if len(downloads) == 1:
            raise provider.EcomVideoError("ECOM_VIDEO_DOWNLOAD_FAILED", "取不到")
        return real(*args, **kwargs)

    monkeypatch.setattr(provider, "download_video", download)
    engine.step(shot_id)
    engine.step(shot_id)  # 完成了但取不到视频 → 重提
    row = row_of(app, shot_id)
    assert row.video_status == "running" and row.video_task_id is None
    engine.step(shot_id)
    engine.step(shot_id)
    assert project_of(client, root, pid)["shots"][0]["video_status"] == "ready"
    assert len(calls) == 2 and account(app, root) == (990, 0)


def test_retries_survive_a_restart_and_are_not_counted_again(ecom, monkeypatch):  # noqa: F811
    # 重提的次数记在预扣上、等待记在镜头上：进程重启（换一个引擎实例）后接着做，
    # 不会从头再数一遍
    client, root, app, engine, pid, shot_id = one_shot(ecom)
    calls = busy_submits(monkeypatch)
    answers(monkeypatch, TEXT_REPLY)
    engine.step(shot_id)
    engine.step(shot_id)  # 文字回复 → 第 1 次重提，在等 15 秒
    assert 5 < wait_of(app, shot_id) <= 15
    reborn = EcomVideoEngine(app.state.session_factory, app.state.settings)
    assert reborn.tick() == 0  # 重启后也等完这段间隔
    for _ in range(6):
        reborn.step(shot_id)
    shot = project_of(client, root, pid)["shots"][0]
    assert shot["video_status"] == "failed" and len(calls) == 3
    assert account(app, root) == (1000, 0)


def test_tasks_of_both_engines_share_the_channel_limit(ecom, monkeypatch):  # noqa: F811
    client, root, app, engine, pid, shot_id = one_shot(ecom)
    monkeypatch.setattr(app.state.settings, "ecom_video_max_concurrent", 1)
    with app.state.session_factory() as session:
        shot = session.get(EcomVideoShotRecord, shot_id)
        session.add(
            GenJobRecord(
                id="job_at_channel",
                workspace_id=session.get(
                    EcomVideoProjectRecord, shot.project_id
                ).workspace_id,
                owner_user_id=session.get(
                    EcomVideoProjectRecord, shot.project_id
                ).owner_user_id,
                kind="video",
                model="muse-video",
                status="running",
                provider_task_id="task-elsewhere",
                params={},
                inputs=[],
            )
        )
        session.commit()
    assert engine.tick() == 0  # 自由创作的任务占着名额：镜头排队，不失败
    assert row_of(app, shot_id).video_status == "running"
    with app.state.session_factory() as session:
        session.get(GenJobRecord, "job_at_channel").status = "ready"
        session.commit()
    assert engine.tick() == 1  # 名额空出来就提交


# ------------------------------------------------------------------ 自由创作 / 画布


def test_job_text_reply_waits_and_is_charged_once(gen, monkeypatch):  # noqa: F811
    client, engine, root, workspace = gen
    queue = [
        gen_provider.VideoState("failed", gen_provider.TEXT_REPLY, "所在地区不支持"),
        gen_provider.VideoState("failed", gen_provider.TEXT_REPLY, "所在地区不支持"),
        gen_provider.VideoState("done"),
    ]
    monkeypatch.setattr(
        gen_provider,
        "video_result",
        lambda *a, **k: queue.pop(0) if len(queue) > 1 else queue[0],
    )
    job = client.post(root + "/jobs", json=video_body()).json()
    engine.tick(dispatch=False)
    engine.step(job["id"])  # 提交
    engine.step(job["id"])  # 文字回复 → 等 15 秒再提
    with client.app.state.session_factory() as session:
        row = session.get(GenJobRecord, job["id"])
        assert row.status == "running" and row.provider_task_id is None
        left = (row.lease_until.replace(tzinfo=UTC) - datetime.now(UTC)).total_seconds()
        assert 5 < left <= 15
    drive(client, engine, rounds=8)
    done = client.get(root + f"/jobs/{job['id']}").json()
    assert done["status"] == "ready" and done["auto_retries"] == 2
    assert job_account(client, workspace) == (990, 0)


# 12-04 真实验证：通道把「地区不可用」那类回复换成了 upstream_selection_required
SELECTION = provider.VideoState(
    "failed",
    provider.SELECTION_REQUIRED,
    "这个 10 秒视频我现在做不了。视频生成从 12 月 2 日起被服务方限制了"
    "（账号所在地区不可用）",
)


def test_selection_required_is_resubmitted_like_a_text_reply(ecom, monkeypatch):  # noqa: F811
    client, root, app, engine, pid, shot_id = one_shot(ecom)
    calls = busy_submits(monkeypatch)
    answers(monkeypatch, SELECTION, SELECTION, DONE)
    engine.step(shot_id)  # 提交
    engine.step(shot_id)  # 第 1 次 → 等 15 秒重提
    assert row_of(app, shot_id).video_task_id is None
    assert 5 < wait_of(app, shot_id) <= 15
    engine.step(shot_id)
    engine.step(shot_id)  # 第 2 次 → 等 45 秒重提
    assert 35 < wait_of(app, shot_id) <= 45
    engine.step(shot_id)
    engine.step(shot_id)  # 第 3 次出片
    assert project_of(client, root, pid)["shots"][0]["video_status"] == "ready"
    assert len(calls) == 3
    assert retries_on_hold(app, shot_id)["auto_retries_refusal"] == 2
    assert holds(app) == [("gen_video", "settled", 10)]
    assert account(app, root) == (990, 0)


def test_selection_required_every_time_fails_and_refunds_without_naming_it(
    ecom,  # noqa: F811
    monkeypatch,
):
    client, root, app, engine, pid, shot_id = one_shot(ecom)
    calls = busy_submits(monkeypatch)
    answers(monkeypatch, SELECTION)
    for _ in range(12):
        engine.step(shot_id)
    body = project_of(client, root, pid)
    shot = body["shots"][0]
    assert shot["video_status"] == "failed" and len(calls) == 3
    assert "连续几次没有生成成功" in shot["video_error"]
    shown = json.dumps(body, ensure_ascii=False)
    for word in ("地区", "服务方", "限制", "selection"):
        assert word not in shown
    assert holds(app) == [("gen_video", "released", 0)]
    assert account(app, root) == (1000, 0)


def test_selection_required_on_submit_waits_and_resubmits():
    assert provider.says_text_reply(
        '{"error":{"code":"upstream_selection_required","message":"做不了"}}'
    )
    assert not provider.says_text_reply('{"error":{"code":"bad_request"}}')


def test_job_selection_required_is_resubmitted_and_charged_once(gen, monkeypatch):  # noqa: F811
    client, engine, root, workspace = gen
    refused = gen_provider.VideoState("failed", provider.SELECTION_REQUIRED, "做不了")
    queue = [refused, refused, gen_provider.VideoState("done")]
    monkeypatch.setattr(
        gen_provider,
        "video_result",
        lambda *a, **k: queue.pop(0) if len(queue) > 1 else queue[0],
    )
    job = client.post(root + "/jobs", json=video_body()).json()
    engine.tick(dispatch=False)
    drive(client, engine, rounds=10)
    done = client.get(root + f"/jobs/{job['id']}").json()
    assert done["status"] == "ready" and done["auto_retries"] == 2
    assert job_account(client, workspace) == (990, 0)


# 12-06 23:08 起 yy 通道 muse-video 约 30% 的任务判「上游 Session 已失效」，重提可过
SESSION = provider.VideoState("failed", provider.SESSION_EXPIRED, "上游 Session 已失效")


def test_session_expired_is_in_the_shared_retry_codes():
    assert provider.SESSION_EXPIRED == "upstream_session_expired"
    assert provider.SESSION_EXPIRED in provider.RETRY_CODES
    assert gen_provider.RETRY_CODES is provider.RETRY_CODES
    body = {"status": "failed", "error": {"code": "upstream_session_expired"}}
    assert provider.failure_detail(body)[0] in provider.RETRY_CODES


def test_session_expired_is_resubmitted_within_the_same_limit(ecom, monkeypatch):  # noqa: F811
    client, root, app, engine, pid, shot_id = one_shot(ecom)
    calls = busy_submits(monkeypatch)
    answers(monkeypatch, SESSION, SELECTION, DONE)
    engine.step(shot_id)  # 提交
    engine.step(shot_id)  # Session 失效 → 等 15 秒重提
    assert row_of(app, shot_id).video_task_id is None
    assert 5 < wait_of(app, shot_id) <= 15
    engine.step(shot_id)
    engine.step(shot_id)  # 再来一次文字回复类拒绝：和 Session 失效算同一个次数
    assert 35 < wait_of(app, shot_id) <= 45
    engine.step(shot_id)
    engine.step(shot_id)  # 第 3 次出片
    assert project_of(client, root, pid)["shots"][0]["video_status"] == "ready"
    assert len(calls) == 3
    assert retries_on_hold(app, shot_id)["auto_retries_refusal"] == 2
    assert holds(app) == [("gen_video", "settled", 10)]
    assert account(app, root) == (990, 0)


def test_session_expired_every_time_fails_and_refunds_without_naming_it(
    ecom,  # noqa: F811
    monkeypatch,
):
    client, root, app, engine, pid, shot_id = one_shot(ecom)
    calls = busy_submits(monkeypatch)
    answers(monkeypatch, SESSION)
    for _ in range(12):
        engine.step(shot_id)
    body = project_of(client, root, pid)
    shot = body["shots"][0]
    assert shot["video_status"] == "failed" and len(calls) == 3
    assert "连续几次没有生成成功" in shot["video_error"]
    shown = json.dumps(body, ensure_ascii=False)
    for word in ("Session", "session", "失效", "上游"):
        assert word not in shown
    assert holds(app) == [("gen_video", "released", 0)]
    assert account(app, root) == (1000, 0)


def test_session_expired_on_submit_waits_and_resubmits():
    assert provider.says_text_reply(
        '{"error":{"code":"upstream_session_expired","message":"上游 Session 已失效"}}'
    )


def test_job_session_expired_is_resubmitted_and_charged_once(gen, monkeypatch):  # noqa: F811
    client, engine, root, workspace = gen
    expired = gen_provider.VideoState(
        "failed", gen_provider.SESSION_EXPIRED, "上游 Session 已失效"
    )
    queue = [expired, expired, gen_provider.VideoState("done")]
    monkeypatch.setattr(
        gen_provider,
        "video_result",
        lambda *a, **k: queue.pop(0) if len(queue) > 1 else queue[0],
    )
    job = client.post(root + "/jobs", json=video_body()).json()
    engine.tick(dispatch=False)
    drive(client, engine, rounds=10)
    done = client.get(root + f"/jobs/{job['id']}").json()
    assert done["status"] == "ready" and done["auto_retries"] == 2
    assert job_account(client, workspace) == (990, 0)


def test_job_session_expired_every_time_fails_and_refunds(gen, monkeypatch):  # noqa: F811
    client, engine, root, workspace = gen
    expired = gen_provider.VideoState(
        "failed", gen_provider.SESSION_EXPIRED, "上游 Session 已失效"
    )
    monkeypatch.setattr(gen_provider, "video_result", lambda *a, **k: expired)
    job = client.post(root + "/jobs", json=video_body()).json()
    engine.tick(dispatch=False)
    drive(client, engine, rounds=12)
    done = client.get(root + f"/jobs/{job['id']}").json()
    shown = json.dumps(done, ensure_ascii=False)
    assert done["status"] == "failed" and done["auto_retries"] == 2
    assert "连续几次没有生成成功" in shown
    assert "Session" not in shown and "失效" not in shown
    assert job_account(client, workspace) == (1000, 0)


def test_job_without_a_result_is_resubmitted_once_then_refunded(gen, monkeypatch):  # noqa: F811
    client, engine, root, workspace = gen
    monkeypatch.setattr(
        gen_provider, "video_result", lambda *a, **k: gen_provider.VideoState("pending")
    )
    job = client.post(root + "/jobs", json=video_body()).json()
    drive(client, engine, rounds=2)

    def age():
        with client.app.state.session_factory() as session:
            row = session.get(GenJobRecord, job["id"])
            task = row.provider_task_id
            row.started_at = datetime.now(UTC) - timedelta(hours=2)
            session.commit()
            return task

    first = age()
    drive(client, engine, rounds=1)  # 超时 → 放弃旧任务
    drive(client, engine, rounds=1)  # 重提
    current = client.get(root + f"/jobs/{job['id']}").json()
    assert current["status"] == "running" and current["auto_retries"] == 1
    second = age()
    assert second and second != first
    drive(client, engine, rounds=1)
    failed = client.get(root + f"/jobs/{job['id']}").json()
    assert failed["status"] == "failed"
    assert failed["error_code"] == "GEN_GENERATION_TIMEOUT"
    assert "积分已退回" in failed["error"]
    assert job_account(client, workspace) == (1000, 0)


def test_job_whose_video_cannot_be_fetched_is_resubmitted(gen, monkeypatch):  # noqa: F811
    client, engine, root, workspace = gen
    real = gen_provider.download_video
    attempts = []

    def flaky(*args, **kwargs):
        attempts.append(1)
        if len(attempts) <= 4:
            raise provider.EcomVideoError("GEN_DOWNLOAD_FAILED", "504")
        return real(*args, **kwargs)

    monkeypatch.setattr(gen_provider, "download_video", flaky)
    job = client.post(root + "/jobs", json=video_body()).json()
    drive(client, engine, rounds=10)
    done = client.get(root + f"/jobs/{job['id']}").json()
    assert done["status"] == "ready" and done["auto_retries"] == 1
    assert len(attempts) == 5
    assert job_account(client, workspace) == (990, 0)


def test_shots_at_the_channel_count_against_the_job_limit(gen):  # noqa: F811
    client, engine, root, workspace = gen
    with client.app.state.session_factory() as session:
        for index in range(3):  # 夹具里上限是 3
            session.add(
                EcomVideoShotRecord(
                    id=f"shot-at-channel-{index}",
                    project_id="p",
                    position=index,
                    seconds=5,
                    video_status="running",
                    video_task_id=f"task-{index}",
                )
            )
        session.commit()
    job = client.post(root + "/jobs", json=video_body()).json()
    assert engine.tick(dispatch=False) == []  # 排队，不失败
    assert client.get(root + f"/jobs/{job['id']}").json()["status"] == "queued"
    with client.app.state.session_factory() as session:
        session.get(EcomVideoShotRecord, "shot-at-channel-0").video_status = "ready"
        session.commit()
    assert engine.tick(dispatch=False) == [(job["id"], "video")]


# ------------------------------------------------------------------ 流程：配音、合成


def flaky_voice(monkeypatch, failures, code="ECOM_TALK_VOICE_FAILED"):
    real = gen_voice.speak_lines
    calls = []

    def speak(*args, **kwargs):
        calls.append(1)
        if len(calls) <= failures:
            raise provider.EcomVideoError(code, "配音没有生成成功，请稍后重试。")
        return real(*args, **kwargs)

    monkeypatch.setattr(gen_voice, "speak_lines", speak)
    return calls


def test_voice_that_fails_once_is_done_again_and_charged_once(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    pid = scripted(client, root)["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    calls = flaky_voice(monkeypatch, 1)
    body = produce(client, root, pid).json()
    assert len(calls) == 2
    assert body["produce"]["stage"] in {"frames", "videos"}
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready"
    assert done["produce"]["usage"]["voice_retries"] == 1
    voice_holds = [h for h in _all(app) if h[1] == "gen_audio"]
    assert [h[2] for h in voice_holds] == ["settled"]  # 配音只有一笔，只结一次
    assert account(app, root) == (START - quote["credits"] + saved(app, pid, quote), 0)


def test_voice_that_fails_twice_stops_and_refunds_everything(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    pid = scripted(client, root)["id"]
    calls = flaky_voice(monkeypatch, 5)
    body = produce(client, root, pid).json()
    assert len(calls) == 2  # 只再配 1 次
    assert body["produce"]["stage"] == "failed"
    assert body["produce"]["failed_stage"] == "voice"
    assert "配音没有生成成功" in body["produce"]["error"]
    assert "退回" in body["produce"]["error"]
    assert account(app, root)[1] == 0 and live(app) == []


def test_voice_that_does_not_fit_is_not_done_again(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    pid = scripted(client, root)["id"]
    calls = flaky_voice(monkeypatch, 5, code="ECOM_TALK_VOICE_FIT")
    assert produce(client, root, pid).json()["produce"]["stage"] == "failed"
    assert len(calls) == 1
    assert account(app, root) == (START, 0)


def _all(app):
    with app.state.session_factory() as session:
        rows = session.scalars(
            select(CreditReservationRecord).order_by(CreditReservationRecord.created_at)
        )
        return [(r.owner_type, r.charge_action, r.status) for r in rows]


def flaky_compose(monkeypatch, failures):
    real = gen_compose.compose_talk
    calls = []

    def compose(*args, **kwargs):
        calls.append(1)
        if len(calls) <= failures:
            raise RuntimeError("ffmpeg 被杀")
        return real(*args, **kwargs)

    monkeypatch.setattr(gen_compose, "compose_talk", compose)
    return calls


def test_compose_that_fails_once_is_done_again(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    pid = scripted(client, root)["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    calls = flaky_compose(monkeypatch, 1)
    produce(client, root, pid)
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert len(calls) == 2
    assert done["produce"]["stage"] == "ready" and done["final_status"] == "ready"
    assert done["produce"]["usage"]["compose_retries"] == 1
    assert account(app, root) == (START - quote["credits"] + saved(app, pid, quote), 0)


def test_compose_that_fails_twice_says_so_and_can_be_recomposed(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    pid = scripted(client, root)["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    calls = flaky_compose(monkeypatch, 2)
    produce(client, root, pid)
    run_clips(app, monkeypatch, pid)
    failed = get(client, root, pid)
    assert len(calls) == 2
    assert failed["produce"]["stage"] == "failed"
    assert failed["produce"]["failed_stage"] == "compose"
    assert failed["produce"]["error"] == "成片合成失败，请重试。"
    # 镜头都出好了、照常结算；成片重新合成不另收积分
    assert account(app, root) == (START - quote["credits"] + saved(app, pid, quote), 0)
    again = client.post(root + f"/projects/{pid}/produce")
    assert again.status_code == 200, again.text
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready" and len(calls) == 3
    assert account(app, root) == (START - quote["credits"] + saved(app, pid, quote), 0)


def test_video_resubmits_are_counted_in_the_project_usage(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    pid = scripted(client, root)["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    produce(client, root, pid)
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    with app.state.session_factory() as session:
        shots = [shot.id for shot in flow._ordered(session, pid)]
    answers(monkeypatch, TEXT_REPLY, DONE)  # 第 1 镜先被文字回复拒一次
    for shot_id in shots:
        for _ in range(4):
            engine.step(shot_id)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready"
    assert done["produce"]["usage"]["video_resubmits"] == 1
    assert account(app, root) == (START - quote["credits"] + saved(app, pid, quote), 0)


# ------------------------------------------------------------------ 流程：排队


class Parked:
    """Stands in for the thread pool: takes the jobs and runs none of them."""

    def __init__(self):
        self.jobs = []

    def submit(self, guard, job, *args):
        self.jobs.append((job, args))


def test_a_step_waiting_in_the_pool_is_not_started_twice(talk, monkeypatch):  # noqa: F811
    # 几条片子同时做时首帧会在线程池里排队；排过了租约也不能再发起一遍
    client, root, app, _ = talk
    factory, settings = app.state.session_factory, app.state.settings
    pid = scripted(client, root)["id"]
    parked = Parked()
    monkeypatch.setattr(flow, "_POOL", parked)
    monkeypatch.setattr(flow, "submit", flow._pool_submit)
    produce(client, root, pid)
    assert [job.__name__ for job, _ in parked.jobs] == ["run_voice", "run_frame"]
    monkeypatch.setattr(flow, "VOICE_LEASE", timedelta(0))
    monkeypatch.setattr(flow, "FRAME_LEASE", timedelta(0))
    flow.sweep(factory, settings)
    flow.advance(factory, settings, pid)
    assert len(parked.jobs) == 2  # 都还在池里排着：不重复发起
    for job, args in list(parked.jobs):
        job(*args)
    assert not flow._RUNNING & {f"voice:{pid}"}
    body = get(client, root, pid)
    assert body["shots"][0]["image_status"] == "ready"
    for job, args in parked.jobs[2:]:
        job(*args)


def test_projects_over_the_user_limit_wait_instead_of_failing(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    monkeypatch.setattr(app.state.settings, "ecom_talk_max_active_per_user", 1)
    first = scripted(client, root)["id"]
    second = scripted(client, root, name="MORI 焖烧杯")["id"]
    assert produce(client, root, first).status_code == 200
    queued = produce(client, root, second)
    assert queued.status_code == 200, queued.text  # 排队，不是失败
    body = get(client, root, second)
    assert body["produce"]["stage"] == "voice"  # 还没开始：配音、首帧都没动
    # 页面靠这个字段写「排队中，前面还有任务在做」；在做的那条不带
    assert body["produce"]["queued"] is True
    assert get(client, root, first)["produce"]["queued"] is False
    cards = {item["id"]: item for item in client.get(root + "/projects").json()}
    assert cards[second]["status"] == "generating" and cards[second]["queued"] is True
    assert cards[first]["queued"] is False
    assert all(line["start"] is None for line in body["script"]["lines"])
    assert not any(shot["image_file"] for shot in body["shots"])
    assert get(client, root, first)["produce"]["stage"] in {"frames", "videos"}
    # 兜底扫描也不会让它插队
    flow.sweep(app.state.session_factory, app.state.settings)
    assert get(client, root, second)["produce"]["stage"] == "voice"
    # 第一条做完，第二条自己接着开始
    run_clips(app, monkeypatch, first)
    assert get(client, root, first)["produce"]["stage"] == "ready"
    after = get(client, root, second)
    assert after["produce"]["stage"] in {"frames", "videos"}
    assert after["produce"]["queued"] is False  # 轮到了
    run_clips(app, monkeypatch, second)
    assert get(client, root, second)["produce"]["stage"] == "ready"
    cards = {item["id"]: item for item in client.get(root + "/projects").json()}
    assert not cards[first]["queued"] and not cards[second]["queued"]
    assert live(app) == [] and account(app, root)[1] == 0


def test_a_queued_project_with_frames_ready_is_not_marked_failed(talk, monkeypatch):  # noqa: F811
    """首帧已经好了的项目排到别人后面（片段失败后重新生成、或几条同一时刻点生成）：
    以前会被当成「生成中断了」直接判失败并退款，现在是排队，轮到了接着出片段。"""
    client, root, app, _ = talk
    second = scripted(client, root, name="MORI 焖烧杯")["id"]
    assert produce(client, root, second).status_code == 200
    run_clips(app, monkeypatch, second, fail=(0, 1, 2, 3, 4, 5))
    assert get(client, root, second)["produce"]["stage"] == "failed"
    monkeypatch.setattr(app.state.settings, "ecom_talk_max_active_per_user", 1)
    first = scripted(client, root)["id"]
    assert produce(client, root, first).status_code == 200
    assert produce(client, root, second).status_code == 200
    body = get(client, root, second)
    assert all(shot["image_status"] == "ready" for shot in body["shots"])
    assert body["produce"]["stage"] == "videos" and body["produce"]["queued"] is True
    flow.sweep(app.state.session_factory, app.state.settings)
    assert get(client, root, second)["produce"]["stage"] == "videos"
    run_clips(app, monkeypatch, first)
    assert get(client, root, first)["produce"]["stage"] == "ready"
    after = get(client, root, second)
    assert after["produce"]["stage"] == "videos" and after["produce"]["queued"] is False
    run_clips(app, monkeypatch, second)
    assert get(client, root, second)["produce"]["stage"] == "ready"
    assert live(app) == [] and account(app, root)[1] == 0


def _five_at_once(client, root, app, monkeypatch):
    """同一用户同时点 5 条（上限 3），而且请求落库的先后和点的先后不一样：
    第 4 条的请求先落库、先开始了配音和首帧（首帧都出好了，配音还在做），先点的
    第 3 条随后才落库，按点的时间排在它前面，第 4 条就排到了后面。第 5 条是普通的
    排队（什么都还没开始）。返回 5 条的 id。"""
    factory, settings = app.state.session_factory, app.state.settings
    monkeypatch.setattr(settings, "ecom_talk_max_active_per_user", 3)
    ids = [scripted(client, root, name=f"同时点 {n}")["id"] for n in range(5)]
    first, second, third, fourth, fifth = ids
    for pid in (first, second):
        assert produce(client, root, pid).status_code == 200
    voices = []

    def voice_later(job, *args):
        if job.__name__ == "run_voice":
            voices.append((job, args))
        else:
            job(*args)

    monkeypatch.setattr(flow, "submit", voice_later)
    assert produce(client, root, fourth).status_code == 200
    monkeypatch.setattr(flow, "submit", lambda job, *args: job(*args))
    body = get(client, root, fourth)
    assert [shot["image_status"] for shot in body["shots"]] == ["ready"] * 4
    assert body["produce"]["stage"] == "voice" and not body["produce"]["queued"]
    assert produce(client, root, third).status_code == 200
    with factory() as session:
        early = session.get(EcomVideoProjectRecord, third)
        later = session.get(EcomVideoProjectRecord, fourth)
        clicked = datetime.fromisoformat(flow.produce_of(later)["started_at"])
        moved = {
            **flow.produce_of(early),
            "started_at": (clicked - timedelta(seconds=1)).isoformat(),
        }
        early.settings = {**(early.settings or {}), "produce": moved}
        session.commit()
    flow.advance(factory, settings, third)  # 它排在前 3 个里：开始做
    assert get(client, root, third)["produce"]["queued"] is False
    assert produce(client, root, fifth).status_code == 200
    # 第 4 条的配音这时才做完：它已经排在后面，片段不开始，但不能判失败
    for job, args in voices:
        job(*args)
    return ids


def _queued_as_expected(client, root, fourth, fifth):
    body = get(client, root, fourth)
    assert body["produce"]["stage"] == "videos", body["produce"]
    assert body["produce"]["queued"] is True and body["produce"]["error"] is None
    assert [shot["image_status"] for shot in body["shots"]] == ["ready"] * 4
    assert [shot["video_status"] for shot in body["shots"]] == ["idle"] * 4
    waiting = get(client, root, fifth)["produce"]
    assert waiting["stage"] == "voice" and waiting["queued"] is True
    cards = {item["id"]: item for item in client.get(root + "/projects").json()}
    assert cards[fourth]["status"] == "generating" and cards[fourth]["queued"] is True


def _run_all_to_the_end(client, root, app, monkeypatch, ids):
    first, second, third, fourth, fifth = ids
    run_clips(app, monkeypatch, first)
    assert get(client, root, first)["produce"]["stage"] == "ready"
    # 第 1 条做完：第 4 条轮到了，接着出片段（首帧不重出）；第 5 条还在排
    after = get(client, root, fourth)
    assert after["produce"]["queued"] is False
    assert [shot["video_status"] for shot in after["shots"]] == ["running"] * 4
    assert get(client, root, fifth)["produce"]["queued"] is True
    run_clips(app, monkeypatch, second)
    assert get(client, root, fifth)["produce"]["queued"] is False
    for pid in (third, fourth, fifth):
        run_clips(app, monkeypatch, pid)
    for pid in ids:
        done = get(client, root, pid)["produce"]
        assert done["stage"] == "ready" and done["error"] is None, (pid, done)
    assert live(app) == [] and account(app, root)[1] == 0


def test_five_at_once_over_the_limit_wait_and_all_finish(talk, monkeypatch):  # noqa: F811
    """12-03 冒烟：同一用户 5 条同时点生成，排在后面的第 4、5 条被判「生成中断了」
    直接失败退款（5 条错 2 条）。排队的那条首帧已经好了、片段没开始、什么都没在跑，
    以前这就算中断；现在是排队，轮到了接着出片段，5 条都出片。"""
    client, root, app, _ = talk
    ids = _five_at_once(client, root, app, monkeypatch)
    _queued_as_expected(client, root, ids[3], ids[4])
    flow.sweep(app.state.session_factory, app.state.settings)  # 兜底扫描也不动它
    _queued_as_expected(client, root, ids[3], ids[4])
    _run_all_to_the_end(client, root, app, monkeypatch, ids)


def test_queued_projects_carry_on_after_a_restart(talk, monkeypatch):  # noqa: F811
    """排队期间进程重启：新进程没有任何在做的步骤、租约都算过期，排队的两条仍是
    排队（不判中断、预扣不退、不插队），前面的做完后照常接着做完。"""
    client, root, app, _ = talk
    factory, settings = app.state.session_factory, app.state.settings
    ids = _five_at_once(client, root, app, monkeypatch)
    holds_before = live(app)
    monkeypatch.setattr(flow, "_RUNNING", set())
    leases = {
        name: getattr(flow, name)
        for name in ("VOICE_LEASE", "FRAME_LEASE", "COMPOSE_LEASE")
    }
    for lease in leases:
        monkeypatch.setattr(flow, lease, timedelta(0))
    started = []
    monkeypatch.setattr(flow, "submit", lambda job, *args: started.append(args[-1]))
    flow.sweep(factory, settings)
    gen_project_billing.sweep(factory, settings)
    _queued_as_expected(client, root, ids[3], ids[4])
    assert ids[4] not in started  # 第 5 条的配音没有被当成没人管而发起
    assert live(app) == holds_before
    monkeypatch.setattr(flow, "submit", lambda job, *args: job(*args))
    flow.sweep(factory, settings)
    _queued_as_expected(client, root, ids[3], ids[4])
    for lease, value in leases.items():
        monkeypatch.setattr(flow, lease, value)
    _run_all_to_the_end(client, root, app, monkeypatch, ids)


def test_a_really_stopped_project_is_still_called_interrupted(talk, monkeypatch):  # noqa: F811
    """排队的豁免只给真的排在别人后面的项目。前面的做完了、它还是什么都开始不了
    （这里是片段提示词丢了），就算页面上次看到的还是「排队中」，兜底扫描也照样判
    「生成中断了」、退回预扣，不会一直挂着排队。"""
    client, root, app, _ = talk
    factory, settings = app.state.session_factory, app.state.settings
    ids = _five_at_once(client, root, app, monkeypatch)
    first, second, third, fourth, fifth = ids
    with factory() as session:
        for shot in flow._ordered(session, fourth):
            shot.video_prompt = ""
        session.commit()
    # 前面的做完时不顺带推它一下（比如那一刻进程重启了），只剩每分钟的兜底扫描
    monkeypatch.setattr(
        flow,
        "submit",
        lambda job, *args: None if job is flow.advance else job(*args),
    )
    for pid in (first, second, third):
        run_clips(app, monkeypatch, pid)
    assert get(client, root, fourth)["produce"]["queued"] is True  # 上次记下的
    flow.sweep(factory, settings)
    stopped = get(client, root, fourth)["produce"]
    assert stopped["stage"] == "failed" and stopped["queued"] is False
    assert stopped["error"] == "生成中断了，可以重新生成。"
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, fourth)
        assert flow.produce_of(project)["active"] is False
        owners = {shot.id for shot in flow._ordered(session, fourth)}
        assert not session.scalars(
            select(CreditReservationRecord).where(
                CreditReservationRecord.owner_id.in_(owners),
                CreditReservationRecord.status == "active",
            )
        ).all()
    # 第 5 条不受影响：轮到了照常做完
    monkeypatch.setattr(flow, "submit", lambda job, *args: job(*args))
    flow.sweep(factory, settings)
    run_clips(app, monkeypatch, fifth)
    assert get(client, root, fifth)["produce"]["stage"] == "ready"


def test_marking_a_project_queued_does_not_undo_a_finished_voice(talk, monkeypatch):  # noqa: F811
    """几条同时点时，「记下排队」和配音完成会撞在一起：advance 读到的还是「配音中」，
    配音这时写了「配好了」，advance 再把读到的那份连同排队标记写回去，配音又成了
    「配音中」，要等 6 分钟租约过期重配（12-03 夜复测里排队的一条因此晚了 6 分钟）。"""
    client, root, app, _ = talk
    factory, settings = app.state.session_factory, app.state.settings
    pid = scripted(client, root)["id"]
    monkeypatch.setattr(flow, "submit", lambda job, *args: None)
    assert produce(client, root, pid).status_code == 200  # 配音被领走，还没做
    entered, go = threading.Event(), threading.Event()

    def slow_held_back(*_args):
        entered.set()
        go.wait(10)
        return True  # 这一轮发现自己排到了后面：要把排队标记写回去

    monkeypatch.setattr(flow, "held_back", slow_held_back)
    marking = threading.Thread(target=flow.advance, args=(factory, settings, pid))
    marking.start()
    assert entered.wait(10)
    voicing = threading.Thread(target=flow._run_voice, args=(factory, settings, pid))
    voicing.start()
    voicing.join(3)  # 配音在 advance 读完之后做完
    go.set()
    marking.join(10)
    voicing.join(30)
    assert not marking.is_alive() and not voicing.is_alive()
    with factory() as session:
        stored = flow.produce_of(session.get(EcomVideoProjectRecord, pid))
    assert stored["voice"] == "done" and stored["queued"] is True


def test_compose_command_limits_ffmpeg_threads() -> None:
    """合成不限线程时一条片子吃 585MB：每个片段的解码、滤镜、编码都限成 2 个线程。"""
    from pathlib import Path

    from app import gen_compose
    from app.config import Settings

    args = gen_compose._args(
        Settings(),
        [gen_compose.Clip(Path("a.mp4"), 2.0), gen_compose.Clip(Path("b.mp4"), 2.0)],
        [{"trim_head": 0.0, "used": 2.0, "stretch": 1.0, "has_audio": True}] * 2,
        [(Path("line.mp3"), 0.0)],
        [],
        (720, 1280),
        4.0,
        0.1,
        Path("out.mp4"),
    )
    limit = str(gen_compose.FFMPEG_THREADS)
    assert gen_compose.FFMPEG_THREADS == 2
    assert args[args.index("-filter_complex_threads") + 1] == limit
    for clip in ("a.mp4", "b.mp4", "line.mp3"):
        at = args.index(clip)
        assert args[at - 3 : at] == ["-threads", limit, "-i"]
    encoder = args.index("libx264")
    assert args[encoder:].count("-threads") == 1
    assert args[args.index("-threads", encoder) + 1] == limit


def test_stalled_download_is_cut_and_retried(monkeypatch, tmp_path) -> None:
    """视频已生成、下载到一半通道那头只是一点点滴：到时限就断开重下，第二次正常下完。"""
    import httpx

    from app import ecom_video_provider as provider
    from app.config import Settings

    clock = {"now": 0.0}
    calls: list[httpx.Timeout] = []

    class Stream:
        status_code = 200

        def __init__(self, slow: bool) -> None:
            self.slow = slow

        def __enter__(self) -> "Stream":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def iter_bytes(self):
            if self.slow:
                for _ in range(100):  # 每 10 秒来 1KB：读超时不会触发
                    clock["now"] += 10.0
                    yield b"x" * 1024
            else:
                yield b"v" * 50_000

    def stream(method: str, url: str, **kwargs: object) -> Stream:
        calls.append(kwargs["timeout"])  # type: ignore[arg-type]
        return Stream(slow=len(calls) == 1)

    monkeypatch.setattr(provider.httpx, "stream", stream)
    monkeypatch.setattr(provider.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(provider.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        provider, "video_gateway", lambda settings, model: ("http://x", "k")
    )
    target = tmp_path / "clip.mp4"
    provider.download_video(Settings(), "task_real", target, model="muse-video")
    assert target.read_bytes() == b"v" * 50_000
    assert len(calls) == 2  # 第一次被掐断，第二次下完
    assert clock["now"] <= provider.DOWNLOAD_ATTEMPT_SECONDS + 10
    assert calls[0].read == 60.0  # 一点数据都收不到时 60 秒断开
