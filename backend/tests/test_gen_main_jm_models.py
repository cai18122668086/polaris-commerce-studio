"""12-13 主通道 jm 直连系列（Seedance 2.0 / 2.5 分辨率线路 + HappyWan）全部上架。"""

import math

import pytest

from app import ecom_video_provider as legacy
from app import gen_catalog
from tests.test_ecom_video_scenarios import _png
from tests.test_gen_main_models import MAIN_OPEN
from tests.test_gen_models_config import submit

# 价格接口 model_price（元/秒；flash-720p-call 是元/条），12-13 读取
COST_YUAN = {
    "sd2.0-gw-jm-mini-480p-lj-sc": 0.078,
    "sd2.0-gw-jm-mini-720p-lj-sc": 0.13,
    "sd2.0-gw-jm-fast-480p-lj-sc": 0.104,
    "sd2.0-gw-jm-fast-720p-lj-sc": 0.182,
    "sd2.0-gw-jm-480p-lj-sc": 0.182,
    "sd2.0-gw-jm-720p-lj-sc": 0.325,
    "sd2.5-gw-jm-flash-480p-lj-sc": 0.182,
    "sd2.5-gw-jm-flash-720p-lj-sc": 0.325,
    "sd2.5-gw-jm-480p-lj-sc": 0.286,
    "sd2.5-gw-jm-720p-lj-sc": 0.455,
    "sd2.5-gw-jm-1080p-lj-sc": 1.56,
    "sd2.5-gw-jm-4k-lj-sc": 2.275,
    "sd2.5-gw-jm-full-480p-lj-sc": 0.39,
    "sd2.5-gw-jm-full-720p-lj-sc": 0.65,
    "happywan-480-nv-sc": 0.234,
    "happywan-720-nv-sc": 0.429,
    "happywan-1080-nv-sc": 0.858,
    "happywan-480-sc": 0.299,
    "happywan-720-sc": 0.559,
    "happywan-1080-sc": 1.144,
}
PER_ITEM_YUAN = {"sd2.5-gw-jm-flash-720p-call-lj-sc": 5.2}
JM = gen_catalog.MAIN_JM_VIDEO
NO_CHANNEL = "sd2.0-gw-jm-mini-480p-lj-sc"


def test_every_jm_model_is_registered_and_enabled_by_default():
    assert set(JM) == set(COST_YUAN) | set(PER_ITEM_YUAN)
    assert (*MAIN_OPEN, "veo-3.1-lite", *JM) == gen_catalog.DEFAULT_ENABLED_VIDEO
    for model_id in JM:
        spec = gen_catalog.MODEL_IDS[model_id]
        assert spec.kind == "video" and spec.channel == "main"
        assert spec.upstream == model_id
        assert spec.caps.first_frame and spec.needs_hosted_frames
        assert spec.caps.max_ref_images == spec.caps.max_ref_videos == 0
        assert len(spec.resolutions) == 1
        assert spec.resolutions[0] in gen_catalog.RESOLUTIONS
        assert "9:16" in spec.aspects
        assert min(spec.seconds) == 4
        # 12-15 艺源 mini 480p 无可用渠道，先挂「即将上线」；其余都能直接选
        assert gen_catalog.is_available(spec) == (model_id != NO_CHANNEL)


def test_seconds_follow_the_channel_limits():
    for model_id in JM:
        longest = max(gen_catalog.MODEL_IDS[model_id].seconds)
        if model_id.startswith("sd2.0"):
            assert longest == 15
        elif model_id.startswith("sd2.5"):
            assert longest == 30
        else:
            assert longest == 45


def test_quotes_are_at_least_two_and_a_half_times_the_cost():
    """1 积分按 ¥0.06 算，任何时长的报价都不低于成本 2.5 倍。"""
    for model_id, cost in COST_YUAN.items():
        spec = gen_catalog.MODEL_IDS[model_id]
        assert spec.credits.per_item == 0
        assert spec.credits.per_second == math.ceil(cost * 2.5 / 0.06 - 1e-9)
        for seconds in spec.seconds:
            assert gen_catalog.quote(spec, {"seconds": seconds}) * 0.06 >= (
                cost * seconds * 2.5 - 1e-9
            )
    for model_id, cost in PER_ITEM_YUAN.items():
        spec = gen_catalog.MODEL_IDS[model_id]
        assert spec.credits.per_second == 0
        assert gen_catalog.quote(spec, {"seconds": 30}) * 0.06 >= cost * 2.5


def test_features_without_a_model_choice_still_pick_muse():
    picked = gen_catalog.pick_for()
    assert picked is not None and picked.id == "muse-video"
    assert gen_catalog.pick_for(first_frame=False).id == "muse-video"
    assert all(not gen_catalog.MODEL_IDS[i].auto_pick for i in (*JM, "veo-3.1-lite"))


@pytest.mark.parametrize("model_id", JM)
def test_text_only_body(monkeypatch, tmp_path, model_id):
    call = submit(monkeypatch, tmp_path, model_id, first_frame=None)
    spec = gen_catalog.MODEL_IDS[model_id]
    assert call["json"] == {
        "model": model_id,
        "prompt": "照着拍",
        "seconds": "5",
        "aspect_ratio": "9:16",
        "resolution": spec.resolutions[0],
    }


@pytest.mark.parametrize("model_id", JM)
def test_first_frame_goes_in_images_and_is_named_in_the_prompt(
    monkeypatch, tmp_path, model_id
):
    frame = tmp_path / "f.jpg"
    frame.write_bytes(_png())
    call = submit(
        monkeypatch,
        tmp_path,
        model_id,
        first_frame=frame,
        first_frame_url="https://cdn/f.png",
    )
    body = call["json"]
    assert body["images"] == ["https://cdn/f.png"]
    assert body["prompt"] == "以 @image1 作为视频首帧。照着拍"
    assert body["aspect_ratio"] == "9:16"
    assert "input_reference" not in body and "metadata" not in body


def test_other_aspects_go_top_level():
    spec = gen_catalog.MODEL_IDS["happywan-720-nv-sc"]
    for aspect in ("16:9", "1:1", "3:4", "4:3"):
        body = legacy.main_body(
            spec, prompt="x", seconds=4, aspect=aspect, resolution="720p", first=None
        )
        assert body["aspect_ratio"] == aspect and body["prompt"] == "x"


def test_older_models_get_no_image_mention():
    spec = gen_catalog.MODEL_IDS["seedance-2.0-mini"]
    body = legacy.main_body(
        spec,
        prompt="x",
        seconds=4,
        aspect="9:16",
        resolution="720p",
        first="https://cdn/f.png",
    )
    assert body["prompt"] == "x"
