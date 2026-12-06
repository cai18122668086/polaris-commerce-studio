"""出图通道「忙」：容量不足（466 image_capacity_unavailable）和排队满一样处理。

12-04 正式站 5473075a 实测 20 分钟内 466 约 29 次，被当成「被拒」只重发 2 次就
让用户改画面描述（口播 fa14a61b 第 5 镜）。这里全部模拟通道，sleep 打桩不真等。
"""

from __future__ import annotations

import logging

import pytest

from app import ecom_talk_flow as flow
from app import ecom_video_provider as legacy
from app import gen_catalog, gen_provider
from tests.test_gen_round6 import (
    GOOD_IMAGE,
    REJECTED,
    Answer,
    Channel,
    real_settings,
    storyboard,
)

CAPACITY = Answer(
    466,
    text='{"error":{"message":"模型服务暂时不可用，请稍后重试",'
    '"type":"server_error","code":"image_capacity_unavailable"}}',
)
REVIEW = Answer(
    477,
    text='{"error":{"message":"上游图片任务失败或需要审核，请更换提示词后重试",'
    '"type":"invalid_request_error","code":"image_task_failed_or_requires_review"}}',
)
FULL_WAITS = [
    legacy.IMAGE_FULL_WAIT * n for n in range(1, legacy.IMAGE_FULL_RETRIES + 1)
]


@pytest.fixture
def naps(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(legacy.time, "sleep", slept.append)
    monkeypatch.setattr(gen_provider.time, "sleep", slept.append)
    return slept


def test_busy_is_read_from_the_error_code_not_the_status():
    assert legacy.channel_full(CAPACITY.text)
    assert legacy.channel_full('{"error":{"code":"queue_full"}}')
    assert legacy.channel_full('{"code":"image_capacity_unavailable"}')
    assert legacy.channel_full('{"error":{"code":"upstream_capacity_exceeded"}}')
    assert legacy.channel_full("queue_full")  # 不是 JSON 的旧回复仍认字面
    # 状态码一样是 466，code 不是容量类的就不算忙
    assert not legacy.channel_full('{"error":{"code":"invalid_size"}}')
    assert not legacy.channel_full(REVIEW.text)
    assert not legacy.channel_full(REJECTED.text)
    assert not legacy.channel_full("busy")
    # 提到审核的回复，code 写成什么都不算忙（不重发 4 次去碰审核）
    assert not legacy.channel_full(
        '{"error":{"message":"需要审核","code":"image_capacity_unavailable"}}'
    )


def test_capacity_is_waited_out_and_logged_as_busy(monkeypatch, tmp_path, naps, caplog):
    caplog.set_level(logging.WARNING, logger=legacy.__name__)
    channel, run = storyboard(monkeypatch, tmp_path, CAPACITY, GOOD_IMAGE)
    assert run() == (b"img", "https://cdn/frame.png")
    assert len(channel.calls) == 2
    assert naps == [legacy.IMAGE_FULL_WAIT]
    assert channel.calls[0]["data"] == channel.calls[1]["data"]  # 原样重发
    messages = [r.getMessage() for r in caplog.records]
    assert any(
        "image busy" in m and "image_capacity_unavailable" in m for m in messages
    )
    assert not any("image rejected" in m for m in messages)


def test_capacity_that_never_clears_says_busy(monkeypatch, tmp_path, naps):
    channel, run = storyboard(monkeypatch, tmp_path, CAPACITY)
    with pytest.raises(legacy.EcomVideoError) as caught:
        run()
    assert not isinstance(caught.value, legacy.ImageRejected)
    assert caught.value.code == "ECOM_VIDEO_IMAGE_UNAVAILABLE"
    assert caught.value.message == legacy.IMAGE_BUSY_MESSAGE
    assert "描述" not in caught.value.message
    assert len(channel.calls) == 1 + legacy.IMAGE_FULL_RETRIES
    assert naps == FULL_WAITS  # 15/30/45/60 秒
    # 桌拍/口播首帧那一层把它当成服务不可用，隔一会儿原样再发一次
    assert caught.value.code in flow.FRAME_RETRY_CODES


def test_capacity_with_a_5xx_status_is_still_busy(monkeypatch, tmp_path, naps):
    busy5xx = Answer(503, text=CAPACITY.text)
    channel, run = storyboard(monkeypatch, tmp_path, busy5xx)
    with pytest.raises(legacy.EcomVideoError) as caught:
        run()
    assert caught.value.message == legacy.IMAGE_BUSY_MESSAGE
    assert len(channel.calls) == 1 + legacy.IMAGE_FULL_RETRIES


def test_busy_does_not_use_up_the_rejection_retries(monkeypatch, tmp_path, naps):
    # 先忙两次，再被拒两次：被拒的 2 次重发还在，第 5 次成功
    channel, run = storyboard(
        monkeypatch, tmp_path, CAPACITY, CAPACITY, REJECTED, REJECTED, GOOD_IMAGE
    )
    assert run() == (b"img", "https://cdn/frame.png")
    assert len(channel.calls) == 5
    # 被拒次数用完后仍是「被拒」，不会因为夹着忙就多发
    channel, run = storyboard(
        monkeypatch, tmp_path, REJECTED, CAPACITY, REJECTED, CAPACITY, REJECTED
    )
    with pytest.raises(legacy.ImageRejected) as caught:
        run()
    assert caught.value.final is False
    assert len(channel.calls) == 5


def test_review_477_is_still_a_final_rejection(monkeypatch, tmp_path, naps, caplog):
    caplog.set_level(logging.WARNING, logger=legacy.__name__)
    channel, run = storyboard(monkeypatch, tmp_path, REVIEW, GOOD_IMAGE)
    with pytest.raises(legacy.ImageRejected) as caught:
        run()
    assert caught.value.final is True
    assert len(channel.calls) == 1 and naps == []
    messages = [r.getMessage() for r in caplog.records]
    assert any("image rejected" in m for m in messages)
    assert not any("image busy" in m for m in messages)


# ------------------------------------------------------------------ 画布 / 自由生图


def gen_run(monkeypatch, tmp_path, *answers):
    spec = gen_catalog.MODEL_IDS["gpt-image-2"]
    monkeypatch.setattr(gen_provider, "_gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(gen_provider, "_fetch", lambda url: b"img")
    channel = Channel(*answers)
    monkeypatch.setattr(gen_provider.httpx, "post", channel)
    try:
        result = gen_provider._one_image(real_settings(tmp_path), spec, "p", "9:16", [])
    except legacy.EcomVideoError as exc:
        return channel, exc
    return channel, result


def test_canvas_image_treats_capacity_as_busy(monkeypatch, tmp_path, naps, caplog):
    caplog.set_level(logging.WARNING, logger=gen_provider.__name__)
    channel, result = gen_run(monkeypatch, tmp_path, CAPACITY, GOOD_IMAGE)
    assert result == (b"img", "https://cdn/frame.png") and len(channel.calls) == 2
    assert channel.calls[0]["json"] == channel.calls[1]["json"]
    messages = [r.getMessage() for r in caplog.records]
    assert any("gen image busy" in m for m in messages)
    assert not any("image rejected" in m for m in messages)

    naps.clear()
    channel, result = gen_run(monkeypatch, tmp_path, CAPACITY)
    assert result.code == "GEN_IMAGE_BUSY"
    assert result.message == legacy.IMAGE_BUSY_MESSAGE  # 三处同一句
    assert len(channel.calls) == 1 + legacy.IMAGE_FULL_RETRIES
    assert naps == FULL_WAITS

    channel, result = gen_run(
        monkeypatch, tmp_path, CAPACITY, CAPACITY, REJECTED, REJECTED, GOOD_IMAGE
    )
    assert result == (b"img", "https://cdn/frame.png") and len(channel.calls) == 5


def test_canvas_review_477_keeps_its_one_resend(monkeypatch, tmp_path, naps):
    channel, result = gen_run(monkeypatch, tmp_path, REVIEW)
    assert result.code == "GEN_IMAGE_REJECTED"
    assert len(channel.calls) == 1 + gen_provider.REVIEW_RETRIES
    assert channel.calls[0]["json"] == channel.calls[1]["json"]  # 一个字不改
