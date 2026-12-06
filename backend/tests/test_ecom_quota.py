"""通道额度用完（主通道 403 insufficient_user_quota「用户额度不足」）：快速失败。

电商三功能的首帧和视频、自由创作和画布的生图和出视频，遇到额度不足都不重发、
不自动重提，立即失败；用户看到「生成服务暂时不可用…请稍后再试」，不提通道和
余额；积分照常退回（已结算的配音照常说明）；服务端记一条带通道名的 ERROR 告警。
"""

import logging

import pytest

from app import ecom_talk_flow as flow
from app import ecom_video_provider as provider
from app import gen_catalog, gen_provider
from app.ecom_video_engine import EcomVideoEngine
from tests.test_ecom_talk_flow import START, get, live, produce, scripted
from tests.test_ecom_talk_script import talk  # noqa: F401
from tests.test_ecom_video_scenarios import FFMPEG
from tests.test_gen_project_billing import account
from tests.test_gen_round6 import (
    GOOD_IMAGE,
    Answer,
    Channel,
    no_sleep,  # noqa: F401
    real_settings,
    storyboard,
)
from tests.test_gen_routes import account as job_account
from tests.test_gen_routes import drive, gen, get_job, video_body  # noqa: F401

pytestmark = pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")

# 12-03 dev 上主通道余额为 0 时生图的原样回复
QUOTA_403 = Answer(
    403,
    text='{"error":{"code":"insufficient_user_quota","message":"用户额度不足, '
    '剩余额度: $0","type":"new_api_error"}}',
)
OPENAI_429 = Answer(
    429,
    text='{"error":{"code":"insufficient_quota","message":"You exceeded '
    'your current quota"}}',
)
WORDS_USERS_MUST_NOT_SEE = ("额度", "余额", "通道", "线路", "充值", "quota")
KEY = "sk-secret-never-logged"


def clean(message: str) -> bool:
    return not any(word in message for word in WORDS_USERS_MUST_NOT_SEE)


def alert(caplog) -> logging.LogRecord:
    found = [r for r in caplog.records if "out of quota" in r.getMessage()]
    assert len(found) == 1
    record = found[0]
    assert record.levelno == logging.ERROR
    assert KEY not in record.getMessage() and "https://" not in record.getMessage()
    return record


# ------------------------------------------------------------------ 识别


def test_quota_is_told_apart_from_other_rejections():
    assert provider.says_quota(403, QUOTA_403.text)
    assert provider.says_quota(429, OPENAI_429.text)
    assert provider.says_quota(402, "余额不足")
    assert not provider.says_quota(429, "rate limit reached, slow down")
    assert not provider.says_quota(400, '{"error":{"message":"invalid image"}}')
    assert not provider.says_quota(477, "上游图片任务失败或需要审核")
    assert not provider.says_quota(503, "insufficient capacity")  # 5xx 是繁忙


# ------------------------------------------------------------------ 首帧（三个功能）


def test_frame_image_out_of_quota_is_not_sent_again(
    monkeypatch,
    tmp_path,
    no_sleep,  # noqa: F811
    caplog,
):
    channel, run = storyboard(monkeypatch, tmp_path, QUOTA_403, GOOD_IMAGE)
    monkeypatch.setattr(provider, "gateway", lambda *a: ("https://gw", KEY))
    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(provider.ChannelQuota) as caught,
    ):
        run()
    assert len(channel.calls) == 1 and no_sleep == []  # 原来 403 会重发 2 次
    assert caught.value.code == provider.QUOTA_CODE
    assert caught.value.message == provider.QUOTA_MESSAGE and clean(
        caught.value.message
    )
    assert "channel=main" in alert(caplog).getMessage()
    # 429 形式的额度不足也不当成繁忙去重发
    channel, run = storyboard(monkeypatch, tmp_path, OPENAI_429, GOOD_IMAGE)
    with pytest.raises(provider.ChannelQuota):
        run()
    assert len(channel.calls) == 1


def test_draw_frame_does_not_retry_an_exhausted_channel(tmp_path, monkeypatch):
    calls = []

    def image(*_args, **_kwargs):
        calls.append(1)
        raise provider.quota_error("main", "image", "m", 403)

    monkeypatch.setattr(provider, "storyboard_image", image)
    monkeypatch.setattr(flow, "FRAME_RETRY_WAIT", 0)
    with pytest.raises(provider.ChannelQuota):
        flow.draw_frame(None, tmp_path, 0, "first", "p", [], "9:16", "m")
    assert len(calls) == 1


def test_first_frame_out_of_quota_fails_at_once_and_says_so_plainly(
    talk,  # noqa: F811
    monkeypatch,
):
    client, root, app, _ = talk
    pid = scripted(client, root)["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    calls = []

    def exhausted(*_args):
        calls.append(1)
        raise provider.quota_error("main", "image", "gpt-image-2", 403)

    monkeypatch.setattr(flow, "_mock_frame", exhausted)
    body = produce(client, root, pid).json()
    assert len(calls) == 1  # 第 1 镜一次就停，其余镜头不开始
    error = body["produce"]["error"]
    assert body["produce"]["stage"] == "failed"
    assert error.startswith("生成服务暂时不可用") and "请稍后再试" in error
    # 退费口径和原来一致：首帧图和视频退回，配音照常扣、重新生成不再扣
    assert "首帧图和视频的积分已退回" in error and "不再扣配音" in error
    assert clean(error)
    assert body["shots"][0]["image_error"] == provider.QUOTA_MESSAGE
    assert account(app, root) == (START - quote["parts"]["voice"], 0)
    assert live(app) == []


# ------------------------------------------------------------------ 视频（三个功能）


def test_clip_submit_out_of_quota_is_not_resubmitted(monkeypatch, tmp_path, caplog):
    channel = Channel(QUOTA_403, Answer(body={"id": "task_9"}))
    monkeypatch.setattr(provider, "video_gateway", lambda *a: ("https://gw", KEY))
    monkeypatch.setattr(provider.httpx, "post", channel)
    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(provider.ChannelQuota) as caught,
    ):
        provider.submit_clip(
            real_settings(tmp_path),
            model="muse-video",
            prompt="p",
            seconds=5,
            aspect="9:16",
            resolution="720p",
        )
    assert not isinstance(caught.value, provider.SubmitBusy)  # 引擎不会自动重提
    assert caught.value.code == "ECOM_VIDEO_CHANNEL_QUOTA" and len(channel.calls) == 1
    assert "what=video" in alert(caplog).getMessage()


def test_clips_out_of_quota_fail_at_once_and_refund_the_videos(
    talk,  # noqa: F811
    monkeypatch,
):
    client, root, app, _ = talk
    pid = scripted(client, root)["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    assert produce(client, root, pid).status_code == 200
    submits = []

    def exhausted(*_args, **_kwargs):
        submits.append(1)
        raise provider.quota_error("main", "video", "muse-video", 403)

    monkeypatch.setattr(provider, "submit_video", exhausted)
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    for shot in get(client, root, pid)["shots"]:
        engine.step(shot["id"])  # 一次就判失败，不排重提
    failed = get(client, root, pid)
    assert len(submits) == 4
    assert {s["video_status"] for s in failed["shots"]} == {"failed"}
    error = failed["produce"]["error"]
    assert failed["produce"]["stage"] == "failed"
    assert error == (
        "生成服务暂时不可用，第 1 个镜头没有生成成功，这一镜的积分已退回，请稍后再试。"
    )
    assert (failed["produce"].get("usage") or {}).get("video_resubmits", 0) == 0
    # 视频全部退回；配音和首帧图照常结算
    spent = quote["parts"]["voice"] + quote["parts"]["images"]
    assert account(app, root) == (START - spent, 0)
    assert live(app) == []


# ------------------------------------------------------------------ 自由创作 / 画布


def test_base_image_out_of_quota_is_not_sent_again(
    monkeypatch,
    tmp_path,
    no_sleep,  # noqa: F811
    caplog,
):
    spec = gen_catalog.MODEL_IDS["gpt-image-2"]
    monkeypatch.setattr(gen_provider, "_gateway", lambda *a: ("https://gw", KEY))
    for answer in (QUOTA_403, OPENAI_429):
        channel = Channel(answer, GOOD_IMAGE)
        monkeypatch.setattr(gen_provider.httpx, "post", channel)
        caplog.clear()
        with (
            caplog.at_level(logging.WARNING),
            pytest.raises(provider.ChannelQuota) as caught,
        ):
            gen_provider._one_image(real_settings(tmp_path), spec, "p", "9:16", [])
        assert len(channel.calls) == 1 and no_sleep == []
        assert caught.value.code == gen_provider.QUOTA_CODE
        assert f"channel={spec.channel}" in alert(caplog).getMessage()


def test_base_video_submit_out_of_quota_is_not_resubmitted(monkeypatch, tmp_path):
    channel = Channel(QUOTA_403, Answer(body={"id": "task_9"}))
    monkeypatch.setattr(gen_provider, "_gateway", lambda *a: ("https://gw", KEY))
    monkeypatch.setattr(gen_provider.httpx, "post", channel)
    with pytest.raises(provider.ChannelQuota) as caught:
        gen_provider.submit_video(
            real_settings(tmp_path),
            gen_catalog.MODEL_IDS["muse-video"],
            prompt="p",
            seconds=5,
            aspect="9:16",
            resolution="720p",
            first_frame=None,
        )
    assert caught.value.code == "GEN_CHANNEL_QUOTA" and len(channel.calls) == 1


def test_image_job_out_of_quota_stops_at_the_first_picture_and_refunds(
    gen,  # noqa: F811
    monkeypatch,
):
    client, engine, root, workspace = gen
    calls = []

    def exhausted(*_args):
        calls.append(1)
        raise gen_provider.quota_error(
            gen_catalog.MODEL_IDS["gpt-image-2"], "image", 403
        )

    monkeypatch.setattr(gen_provider, "_mock_image", exhausted)
    body = {
        "kind": "image",
        "model": "gpt-image-2",
        "params": {"prompt": "台灯", "count": 3},
    }
    job = client.post(root + "/jobs", json=body).json()
    drive(client, engine)
    failed = get_job(client, root, job["id"])
    assert len(calls) == 1  # 3 张里第 1 张就停，不再发后两张
    assert failed["status"] == "failed" and failed["error_code"] == "GEN_CHANNEL_QUOTA"
    assert failed["error"] == "生成服务暂时不可用，积分已退回，请稍后再试。"
    assert clean(failed["error"])
    assert job_account(client, workspace) == (1000, 0)


def test_video_job_out_of_quota_fails_at_once_and_refunds(gen, monkeypatch):  # noqa: F811
    client, engine, root, workspace = gen
    submits = []

    def exhausted(_settings, spec, **_kwargs):
        submits.append(1)
        raise gen_provider.quota_error(spec, "video", 403)

    monkeypatch.setattr(gen_provider, "submit_video", exhausted)
    job = client.post(root + "/jobs", json=video_body()).json()
    drive(client, engine, rounds=4)
    failed = get_job(client, root, job["id"])
    assert len(submits) == 1 and failed["auto_retries"] == 0
    assert failed["status"] == "failed" and failed["error_code"] == "GEN_CHANNEL_QUOTA"
    assert failed["error"] == gen_provider.QUOTA_MESSAGE and clean(failed["error"])
    assert job_account(client, workspace) == (1000, 0)


# ---------------------------------------------------- 线路没有渠道（12-06）

# 12-06 新通道实测的原样回复（分组名换掉了）
NO_CHANNEL_503 = Answer(
    503,
    text='{"error":{"code":"model_not_found","message":"No available channel for '
    'model muse-video under group demo (distributor)","type":"new_api_error"}}',
)


@pytest.mark.parametrize(
    "answer",
    [
        NO_CHANNEL_503,
        Answer(503, text="No available channel for model muse-video under group x"),
        Answer(503, text='{"error":{"message":"当前分组下无可用渠道"}}'),
    ],
    ids=["model_not_found", "no_available_channel", "chinese"],
)
def test_clip_submit_without_a_channel_is_unavailable_not_busy(
    monkeypatch, tmp_path, answer
):
    channel = Channel(answer, Answer(body={"id": "task_9"}))
    monkeypatch.setattr(provider, "video_gateway", lambda *a: ("https://gw", KEY))
    monkeypatch.setattr(provider.httpx, "post", channel)
    with pytest.raises(provider.EcomVideoError) as caught:
        provider.submit_clip(
            real_settings(tmp_path),
            model="muse-video",
            prompt="p",
            seconds=5,
            aspect="9:16",
            resolution="720p",
        )
    assert not isinstance(caught.value, provider.SubmitBusy)  # 引擎不会自动重提
    assert caught.value.code == "ECOM_VIDEO_MODEL_UNAVAILABLE"
    assert "这条线路暂时不可用" in caught.value.message
    assert len(channel.calls) == 1


def test_plain_503_is_still_busy(monkeypatch, tmp_path):
    channel = Channel(Answer(503, text="Service Unavailable"))
    monkeypatch.setattr(provider, "video_gateway", lambda *a: ("https://gw", KEY))
    monkeypatch.setattr(provider.httpx, "post", channel)
    with pytest.raises(provider.SubmitBusy) as caught:
        provider.submit_clip(
            real_settings(tmp_path),
            model="muse-video",
            prompt="p",
            seconds=5,
            aspect="9:16",
            resolution="720p",
        )
    assert caught.value.kind == "gateway"


def test_base_video_submit_without_a_channel_is_unavailable(monkeypatch, tmp_path):
    channel = Channel(NO_CHANNEL_503, Answer(body={"id": "task_9"}))
    monkeypatch.setattr(gen_provider, "_gateway", lambda *a: ("https://gw", KEY))
    monkeypatch.setattr(gen_provider.httpx, "post", channel)
    with pytest.raises(provider.EcomVideoError) as caught:
        gen_provider.submit_video(
            real_settings(tmp_path),
            gen_catalog.MODEL_IDS["muse-video"],
            prompt="p",
            seconds=5,
            aspect="9:16",
            resolution="720p",
            first_frame=None,
        )
    assert not isinstance(caught.value, provider.SubmitBusy)
    assert caught.value.code == "GEN_MODEL_UNAVAILABLE" and len(channel.calls) == 1
