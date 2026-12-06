"""首帧备用线路（POLARIS_ECOM_FRAME_FALLBACK）：主通道生图出不了时改走 artflow 改图。

全部打桩，不调用任何通道。
"""

import base64
import io

import pytest
from PIL import Image
from pydantic import SecretStr

from app import ecom_talk_flow as flow
from app import ecom_talk_usage as usage
from app import ecom_video_provider as provider
from app import gen_catalog, gen_provider
from app.ecom_video_provider import EcomVideoError
from tests.test_auth_external import external_settings


def picture(width, height):
    out = io.BytesIO()
    Image.new("RGB", (width, height), (200, 180, 160)).save(out, "PNG")
    return out.getvalue()


class Answer:
    def __init__(self, status=200, body=None, text="", content=b""):
        self.status_code = status
        self._body = body
        self.text = text or str(body)
        self.content = content

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body

    def raise_for_status(self):
        assert self.status_code < 400


class Channel:
    """Stands in for httpx.post: answers in turn (the last one repeats)."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def settings_of(tmp_path, *, on=True, key="art-key"):
    return external_settings(tmp_path).model_copy(
        update={
            "ecom_video_mock": False,
            "ecom_video_enabled": True,
            "ecom_frame_fallback": on,
            "image_base_url": "https://art.example",
            "image_api_key": SecretStr(key),
            "image_model": "gpt-image-2.5-flare",
        }
    )


@pytest.fixture
def no_sleep(monkeypatch):
    naps = []
    monkeypatch.setattr(provider.time, "sleep", naps.append)
    monkeypatch.setattr(flow.time, "sleep", naps.append)
    monkeypatch.setattr(flow, "FRAME_RETRY_WAIT", 0)
    return naps


@pytest.fixture
def product(tmp_path):
    path = tmp_path / "product-1.png"
    path.write_bytes(picture(300, 300))
    return path


QUOTA = Answer(403, text='{"error":{"code":"insufficient_user_quota","message":"x"}}')
B64 = {"data": [{"b64_json": base64.b64encode(picture(1024, 1536)).decode()}]}


def ratio_of(data):
    with Image.open(io.BytesIO(data)) as image:
        return image.width / image.height


# ------------------------------------------------------------------ provider


def test_quota_on_the_main_route_fails_at_once(
    monkeypatch, tmp_path, product, no_sleep
):
    channel = Channel(QUOTA)
    monkeypatch.setattr(provider, "gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(provider.httpx, "post", channel)
    with pytest.raises(EcomVideoError) as caught:
        provider.storyboard_image(
            settings_of(tmp_path), "p", [product], "9:16", "gpt-image-2"
        )
    # 额度不足重发也一样：不再原样重发两次
    assert caught.value.code == provider.QUOTA_CODE and len(channel.calls) == 1
    assert not isinstance(caught.value, provider.ImageRejected)


def test_which_failures_switch(tmp_path):
    on, off = settings_of(tmp_path), settings_of(tmp_path, on=False)
    quota = EcomVideoError(provider.QUOTA_CODE, "x")
    busy = EcomVideoError("ECOM_VIDEO_IMAGE_UNAVAILABLE", "x")
    assert provider.fallback_ready(on, quota) and provider.fallback_ready(on, busy)
    assert not provider.fallback_ready(off, quota)  # 默认关
    assert not provider.fallback_ready(settings_of(tmp_path, key=""), quota)
    # 审核拒绝、返回读不出来、没配置都不切
    review = provider.ImageRejected("ECOM_VIDEO_IMAGE_REJECTED", "x", final=True)
    assert not provider.fallback_ready(on, review)
    assert not provider.fallback_ready(
        on, EcomVideoError("ECOM_VIDEO_IMAGE_INVALID", "")
    )
    assert not provider.fallback_ready(
        on, EcomVideoError("ECOM_VIDEO_NOT_CONFIGURED", "")
    )
    assert external_settings(tmp_path).ecom_frame_fallback is False


def test_only_data_uri_models_take_a_fallback_frame():
    assert provider.takes_data_frame("muse-video")
    for model in ("seedance-2.0-mini", "seedance-2.5", "MiniMax-H3", "Muse-15秒", ""):
        assert not provider.takes_data_frame(model), model


def test_fallback_image_asks_artflow_and_crops_to_9_16(monkeypatch, tmp_path, product):
    channel = Channel(Answer(body=B64))
    monkeypatch.setattr(provider.httpx, "post", channel)
    data = provider.fallback_image(
        settings_of(tmp_path), "手拿着杯子", [product], "9:16"
    )
    (call,) = channel.calls
    assert call["url"] == "https://art.example/v1/images/edits"
    assert call["data"]["model"] == "gpt-image-2.5-flare"
    assert call["data"]["size"] == "1024x1536"
    assert call["headers"]["Authorization"] == "Bearer art-key"
    assert abs(ratio_of(data) - 9 / 16) < 0.01


def test_fallback_image_with_an_url_answer_still_returns_no_url(
    monkeypatch, tmp_path, product
):
    channel = Channel(Answer(body={"data": [{"url": "https://art.example/a.png"}]}))
    monkeypatch.setattr(provider.httpx, "post", channel)
    monkeypatch.setattr(
        provider.httpx, "get", lambda *a, **k: Answer(content=picture(1024, 1536))
    )
    data = provider.fallback_image(settings_of(tmp_path), "p", [product], "9:16")
    assert isinstance(data, bytes) and abs(ratio_of(data) - 9 / 16) < 0.01


def test_fallback_image_is_sent_once(monkeypatch, tmp_path, product):
    channel = Channel(Answer(502, text="bad gateway"))
    monkeypatch.setattr(provider.httpx, "post", channel)
    with pytest.raises(EcomVideoError) as caught:
        provider.fallback_image(settings_of(tmp_path), "p", [product], "9:16")
    assert caught.value.code == "ECOM_VIDEO_FALLBACK_UNAVAILABLE"
    assert len(channel.calls) == 1
    channel = Channel(Answer(400, text="content_policy_violation"))
    monkeypatch.setattr(provider.httpx, "post", channel)
    with pytest.raises(provider.ImageRejected):
        provider.fallback_image(settings_of(tmp_path), "p", [product], "9:16")


# ------------------------------------------------------------------ 三个功能的首帧


class Main:
    def __init__(self, *errors):
        self.errors = list(errors)
        self.calls = 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        error = self.errors.pop(0) if len(self.errors) > 1 else self.errors[0]
        if error is None:
            return b"main", "https://cdn/main.png"
        raise error


def draw(settings, tmp_path, video_model):
    return flow.draw_frame(
        settings,
        tmp_path,
        0,
        "first",
        "提示词",
        [],
        "9:16",
        "gpt-image-2",
        video_model=video_model,
    )


def test_quota_switches_to_the_fallback_for_muse(monkeypatch, tmp_path, no_sleep):
    main = Main(EcomVideoError(provider.QUOTA_CODE, "x"))
    fallback_calls = []
    monkeypatch.setattr(provider, "storyboard_image", main)
    monkeypatch.setattr(
        provider,
        "fallback_image",
        lambda *a, **k: fallback_calls.append(a) or b"backup",
    )
    assert draw(settings_of(tmp_path), tmp_path, "muse-video") == (b"backup", None)
    assert main.calls == 1 and len(fallback_calls) == 1  # 额度不足不再等着重发
    totals = usage.totals(tmp_path)
    assert totals["images"] == 1 and totals["image_fallbacks"] == 1


def test_busy_main_retries_once_then_falls_back(monkeypatch, tmp_path, no_sleep):
    main = Main(EcomVideoError("ECOM_VIDEO_IMAGE_UNAVAILABLE", "x"))
    monkeypatch.setattr(provider, "storyboard_image", main)
    monkeypatch.setattr(provider, "fallback_image", lambda *a, **k: b"backup")
    assert draw(settings_of(tmp_path), tmp_path, "muse-video") == (b"backup", None)
    assert main.calls == 2


@pytest.mark.parametrize("model", ["seedance-2.0-mini", "MiniMax-H3", "Muse-30秒"])
def test_models_that_need_a_hosted_frame_fail_as_before(
    monkeypatch, tmp_path, no_sleep, model
):
    monkeypatch.setattr(
        provider, "storyboard_image", Main(EcomVideoError(provider.QUOTA_CODE, "x"))
    )
    called = []
    monkeypatch.setattr(provider, "fallback_image", lambda *a, **k: called.append(1))
    with pytest.raises(EcomVideoError) as caught:
        draw(settings_of(tmp_path), tmp_path, model)
    assert caught.value.code == provider.QUOTA_CODE and not called


def test_switch_off_or_review_rejection_never_falls_back(
    monkeypatch, tmp_path, no_sleep
):
    called = []
    monkeypatch.setattr(provider, "fallback_image", lambda *a, **k: called.append(1))
    monkeypatch.setattr(
        provider, "storyboard_image", Main(EcomVideoError(provider.QUOTA_CODE, "x"))
    )
    with pytest.raises(EcomVideoError):
        draw(settings_of(tmp_path, on=False), tmp_path, "muse-video")
    review = provider.ImageRejected("ECOM_VIDEO_IMAGE_REJECTED", "审核", final=True)
    main = Main(review)
    monkeypatch.setattr(provider, "storyboard_image", main)
    with pytest.raises(provider.ImageRejected):
        draw(settings_of(tmp_path), tmp_path, "muse-video")
    assert main.calls == 2 and not called


def test_main_success_does_not_touch_the_fallback(monkeypatch, tmp_path, no_sleep):
    monkeypatch.setattr(provider, "storyboard_image", Main(None))
    monkeypatch.setattr(
        provider, "fallback_image", lambda *a, **k: pytest.fail("not expected")
    )
    assert draw(settings_of(tmp_path), tmp_path, "muse-video") == (
        b"main",
        "https://cdn/main.png",
    )
    assert usage.totals(tmp_path)["image_fallbacks"] == 0


def test_a_fallback_frame_never_reaches_an_url_only_model(tmp_path, monkeypatch):
    """Belt and braces: a frame without a public URL is refused before submitting."""
    monkeypatch.setattr(provider, "video_gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(
        provider.httpx, "post", lambda *a, **k: pytest.fail("must not submit")
    )
    frame = tmp_path / "shot.png"
    frame.write_bytes(picture(720, 1280))
    with pytest.raises(EcomVideoError) as caught:
        provider.submit_clip(
            settings_of(tmp_path),
            model="seedance-2.0-mini",
            prompt="p",
            seconds=4,
            aspect="9:16",
            resolution="720p",
            first_frame=(frame, None),
        )
    assert caught.value.code == "ECOM_VIDEO_REFERENCE_URL_REQUIRED"


# ------------------------------------------------------------------ 自由创作、画布


def test_generation_base_falls_back_on_busy_main(monkeypatch, tmp_path, product):
    monkeypatch.setattr(gen_provider.time, "sleep", lambda s: None)
    monkeypatch.setattr(gen_provider, "_gateway", lambda *a: ("https://gw", "k"))
    main = Channel(Answer(503, text="busy"))
    monkeypatch.setattr(gen_provider.httpx, "post", main)
    seen = {}

    def backup(settings, prompt, references, aspect, **kwargs):
        seen.update(kwargs, aspect=aspect)
        return picture(1024, 1536)

    monkeypatch.setattr(provider, "fallback_image", backup)
    spec = gen_catalog.MODEL_IDS["gpt-image-2"]
    data, url = gen_provider._one_image(
        settings_of(tmp_path), spec, "p", "9:16", [product]
    )
    assert url is None and data
    assert seen == {"size": "1024x1536", "crop": False, "aspect": "9:16"}
    # 裁成画幅的仍是 generate_images（原有路径）
    results, error = gen_provider.generate_images(
        settings_of(tmp_path),
        spec,
        prompt="p",
        aspect="9:16",
        references=[product],
        count=1,
    )
    assert error is None and results[0][1] is None
    assert abs(ratio_of(results[0][0]) - 9 / 16) < 0.01


def test_generation_base_quota_and_limits(monkeypatch, tmp_path, product):
    monkeypatch.setattr(gen_provider.time, "sleep", lambda s: None)
    monkeypatch.setattr(gen_provider, "_gateway", lambda *a: ("https://gw", "k"))
    main = Channel(QUOTA)
    monkeypatch.setattr(gen_provider.httpx, "post", main)
    monkeypatch.setattr(provider, "fallback_image", lambda *a, **k: b"backup")
    spec = gen_catalog.MODEL_IDS["gpt-image-2"]
    assert gen_provider._one_image(
        settings_of(tmp_path), spec, "p", "9:16", [product]
    ) == (b"backup", None)
    assert len(main.calls) == 1
    # 纯文字出图没有备用（备用线路是改图）；开关关着照原样失败
    with pytest.raises(EcomVideoError) as caught:
        gen_provider._one_image(settings_of(tmp_path), spec, "p", "9:16", [])
    assert caught.value.code == "GEN_CHANNEL_QUOTA"
    with pytest.raises(EcomVideoError):
        gen_provider._one_image(
            settings_of(tmp_path, on=False), spec, "p", "9:16", [product]
        )


# ---------------------------------------------------- 主通道连不上直接切备用（12-06）

UNREACHABLE = [
    provider.httpx.ConnectTimeout("connect timed out"),
    provider.httpx.ConnectError("[Errno 111] Connection refused"),
    provider.httpx.ConnectError("[Errno -2] Name or service not known"),
]


@pytest.mark.parametrize("error", UNREACHABLE, ids=["timeout", "refused", "dns"])
def test_unreachable_main_with_a_fallback_fails_at_once(
    monkeypatch, tmp_path, product, no_sleep, error
):
    channel = Channel(error)
    monkeypatch.setattr(provider, "gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(provider.httpx, "post", channel)
    with pytest.raises(provider.ImageUnreachable) as caught:
        provider.storyboard_image(
            settings_of(tmp_path), "p", [product], "9:16", "gpt-image-2", fail_fast=True
        )
    assert len(channel.calls) == 1 and not no_sleep  # 不原样重发、不等
    timeout = channel.calls[0]["timeout"]
    assert timeout.connect == provider.IMAGE_CONNECT_TIMEOUT <= 20
    assert timeout.read == 300  # 出图本身仍按原来的时间等
    # code 不变：备用线路照样认
    assert caught.value.code == "ECOM_VIDEO_IMAGE_UNAVAILABLE"
    assert provider.fallback_ready(settings_of(tmp_path), caught.value)


@pytest.mark.parametrize("error", UNREACHABLE, ids=["timeout", "refused", "dns"])
def test_unreachable_main_without_a_fallback_is_sent_again_as_before(
    monkeypatch, tmp_path, product, no_sleep, error
):
    channel = Channel(error)
    monkeypatch.setattr(provider, "gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(provider.httpx, "post", channel)
    with pytest.raises(EcomVideoError) as caught:
        provider.storyboard_image(
            settings_of(tmp_path), "p", [product], "9:16", "gpt-image-2"
        )
    assert not isinstance(caught.value, provider.ImageUnreachable)
    assert len(channel.calls) == 2 and channel.calls[0]["timeout"] == 300


def test_read_timeout_and_busy_are_not_unreachable(
    monkeypatch, tmp_path, product, no_sleep
):
    """连上了但出图慢（读超时）、通道说忙（queue_full）：照旧重发，不算连不上。"""
    monkeypatch.setattr(provider, "gateway", lambda *a: ("https://gw", "k"))
    channel = Channel(provider.httpx.ReadTimeout("read timed out"), Answer(200, B64))
    monkeypatch.setattr(provider.httpx, "post", channel)
    data, _ = provider.storyboard_image(
        settings_of(tmp_path), "p", [product], "9:16", "gpt-image-2", fail_fast=True
    )
    assert data and len(channel.calls) == 2
    full = Answer(488, text='{"error":{"code":"queue_full","message":"x"}}')
    channel = Channel(full, full, Answer(200, B64))
    monkeypatch.setattr(provider.httpx, "post", channel)
    data, _ = provider.storyboard_image(
        settings_of(tmp_path), "p", [product], "9:16", "gpt-image-2", fail_fast=True
    )
    assert data and len(channel.calls) == 3


def test_fallback_possible_needs_the_switch_the_route_and_a_data_uri_model(tmp_path):
    on = settings_of(tmp_path)
    assert provider.fallback_possible(on, "muse-video")
    assert not provider.fallback_possible(on, "seedance-2.0-mini")
    assert not provider.fallback_possible(settings_of(tmp_path, on=False), "muse-video")
    assert not provider.fallback_possible(settings_of(tmp_path, key=""), "muse-video")


class Recorder(Main):
    def __init__(self, *errors):
        super().__init__(*errors)
        self.fast = []

    def __call__(self, *args, **kwargs):
        self.fast.append(kwargs.get("fail_fast"))
        return super().__call__(*args, **kwargs)


def test_unreachable_main_switches_without_waiting(monkeypatch, tmp_path, no_sleep):
    main = Recorder(provider.ImageUnreachable("ECOM_VIDEO_IMAGE_UNAVAILABLE", "x"))
    monkeypatch.setattr(provider, "storyboard_image", main)
    monkeypatch.setattr(provider, "fallback_image", lambda *a, **k: b"backup")
    assert draw(settings_of(tmp_path), tmp_path, "muse-video") == (b"backup", None)
    assert main.calls == 1 and main.fast == [True] and not no_sleep
    totals = usage.totals(tmp_path)
    assert totals["images"] == 1 and totals["image_fallbacks"] == 1


def test_no_fallback_means_no_fail_fast(monkeypatch, tmp_path, no_sleep):
    """切不了备用（开关关、只收公网地址的型号）：照旧等满、照旧重发一次。"""
    for settings, model in (
        (settings_of(tmp_path, on=False), "muse-video"),
        (settings_of(tmp_path), "seedance-2.0-mini"),
    ):
        main = Recorder(EcomVideoError("ECOM_VIDEO_IMAGE_UNAVAILABLE", "x"))
        monkeypatch.setattr(provider, "storyboard_image", main)
        with pytest.raises(EcomVideoError):
            draw(settings, tmp_path, model)
        assert main.fast == [False, False]
