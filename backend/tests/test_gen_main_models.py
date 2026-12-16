"""12-03 主通道视频模型全开：各型号的请求体、启用清单、禁用型号、只按文字出片。"""

import logging

import pytest

from app import ecom_video_provider as legacy
from app import gen_catalog
from app.ecom_video_models import EcomVideoShotRecord
from tests.test_ecom_video_scenarios import _png, ecom  # noqa: F401
from tests.test_gen_models_config import (  # noqa: F401
    Posted,
    default_models,
    enabled_videos,
    make_gen,
    submit,
)
from tests.test_gen_routes import external_settings, video_body

SEEDANCE = (
    "seedance-2.0-mini",
    "seedance-2.0-fast",
    "seedance-2.0",
    "seedance-2.5-flash",
    "seedance-2.5",
)
MAIN_OPEN = ("muse-video", "minimax-h3", *SEEDANCE)


# ------------------------------------------------------------------ 登记表


def test_default_list_is_every_verified_main_channel_model():
    assert (
        "muse-video",
        "minimax-h3",
        *SEEDANCE,
        "veo-3.1-lite",  # 12-13 复测出片
        *gen_catalog.MAIN_JM_VIDEO,  # 12-13 jm 直连系列
    ) == gen_catalog.DEFAULT_ENABLED_VIDEO
    # 无夜通道的型号（Muse 15 / 30 / 60 秒）这次没有验收，默认不启用
    assert all(
        gen_catalog.MODEL_IDS[i].channel == "main"
        for i in gen_catalog.DEFAULT_ENABLED_VIDEO
    )
    assert gen_catalog.default_video().id == "muse-video"
    for model_id in MAIN_OPEN:
        spec = gen_catalog.MODEL_IDS[model_id]
        assert spec.channel == "main"
        assert "9:16" in spec.aspects  # 电商视频的主画幅
        assert spec.caps.audio_out
        assert spec.credits.per_second > 0
    # 无夜的型号一个都不默认启用（Muse 长段也不）
    for spec in gen_catalog.MODELS:
        if spec.kind == "video" and spec.channel == "wuye":
            assert spec.id not in gen_catalog.DEFAULT_ENABLED_VIDEO


def test_caps_are_what_was_measured():
    for model_id in (*SEEDANCE, "minimax-h3"):
        caps = gen_catalog.MODEL_IDS[model_id].caps
        assert caps.text_only and not caps.last_frame
        assert caps.max_ref_images == caps.max_ref_videos == caps.max_ref_audios == 0
    # MiniMax-H3 不收任何图片；Seedance 的首帧只收公网图片地址
    assert not gen_catalog.MODEL_IDS["minimax-h3"].caps.first_frame
    for model_id in SEEDANCE:
        spec = gen_catalog.MODEL_IDS[model_id]
        assert spec.caps.first_frame and spec.needs_hosted_frames
    muse = gen_catalog.MODEL_IDS["muse-video"]
    assert muse.caps.first_frame and not muse.needs_hosted_frames


def test_credits_follow_pricing_v2():
    """定价 v2：Muse ¥0.3/秒、H3 ¥0.6/秒、Seedance 成本加一两毛（1 积分≈¥0.06）。"""
    per_second = {
        "muse-video": 5,
        "minimax-h3": 10,
        "seedance-2.0-mini": 3,
        "seedance-2.0-fast": 4,
        "seedance-2.0": 5,
        "seedance-2.5-flash": 5,
        "seedance-2.5": 6,
    }
    for model_id, credits in per_second.items():
        spec = gen_catalog.MODEL_IDS[model_id]
        assert spec.credits.per_second == credits
        assert gen_catalog.quote(spec, {"seconds": 4}) == credits * 4


def test_three_features_keep_muse_as_their_model():
    """手持讲解等不让用户选模型的功能：全开以后选到的仍是 muse-video。"""
    picked = gen_catalog.pick_for()
    assert picked is not None and picked.id == "muse-video"
    assert legacy.default_video_model() == "muse-video"


def test_wuye_corrections():
    assert gen_catalog.MODEL_IDS["minimax-h3-720p"].caps.first_frame is False
    assert any("803" in line for line in gen_catalog.MODEL_IDS["minimax-h3-913"].checks)
    # 首帧不可用的型号：不能纯文字出片时改要一张参考图，而不是要首帧
    spec = gen_catalog.MODEL_IDS["minimax-h3-720p"]
    with pytest.raises(gen_catalog.CatalogError) as error:
        gen_catalog.check_inputs(spec, [])
    assert "参考图" in error.value.message
    gen_catalog.check_inputs(spec, [{"role": "reference_image"}])
    with pytest.raises(gen_catalog.CatalogError):
        gen_catalog.check_inputs(spec, [{"role": "first_frame"}])


# ------------------------------------------------------------------ 禁用型号


def test_banned_model_never_shows_up(make_gen, caplog):  # noqa: F811
    assert gen_catalog.MODEL_IDS["minimax-h3-933"].banned
    with caplog.at_level(logging.WARNING):
        client, _, root, _ = make_gen("minimax-h3-933, muse-video")
    assert "已禁用" in caplog.text
    assert enabled_videos(client, root) == ["muse-video"]
    listed = [m["id"] for m in client.get(root + "/catalog").json()["models"]]
    assert "minimax-h3-933" not in listed
    refused = client.post(root + "/jobs", json=video_body(model="minimax-h3-933"))
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "GEN_MODEL_DISABLED"
    # 旧流程的上游 id 也一样进不来
    assert gen_catalog.configure("Minimax-H3-768p-933") == ()
    assert legacy.enabled_video_models() == []


def test_banned_model_is_not_offered_by_the_project_flow(ecom):  # noqa: F811
    client, root, *_ = ecom
    gen_catalog.configure("muse-video,minimax-h3-933")
    offered = [m["id"] for m in client.get(root + "/catalog").json()["video_models"]]
    assert offered == ["muse-video"]


# ------------------------------------------------------------------ 请求体


@pytest.mark.parametrize("model_id", SEEDANCE)
def test_seedance_body_puts_the_aspect_in_metadata(monkeypatch, tmp_path, model_id):
    call = submit(monkeypatch, tmp_path, model_id, first_frame=None)
    assert call["json"] == {
        "model": model_id,
        "prompt": "照着拍",
        "seconds": "5",
        "metadata": {"ratio": "9:16"},
        "resolution": "720p",
    }


def test_minimax_h3_body_has_no_aspect_field(monkeypatch, tmp_path):
    call = submit(monkeypatch, tmp_path, "minimax-h3", first_frame=None)
    assert call["json"] == {
        "model": "MiniMax-H3",
        "prompt": "竖屏 9:16 画面。照着拍",
        "seconds": "5",
    }
    spec = gen_catalog.MODEL_IDS["minimax-h3"]
    wide = legacy.main_body(
        spec, prompt="x", seconds=4, aspect="16:9", resolution="768p", first=None
    )
    assert wide["prompt"] == "横屏 16:9 画面。x"


def test_muse_body_is_unchanged(monkeypatch, tmp_path):
    frame = tmp_path / "f.jpg"
    frame.write_bytes(_png())
    call = submit(monkeypatch, tmp_path, "muse-video", first_frame=frame)
    body = call["json"]
    assert body["aspect_ratio"] == "9:16" and "metadata" not in body
    assert "resolution" not in body
    assert body["input_reference"].startswith("data:image/png;base64,")


@pytest.mark.parametrize("model_id", SEEDANCE)
def test_seedance_first_frame_goes_as_a_public_url_in_images(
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
    assert "input_reference" not in body and "image" not in body
    assert body["metadata"] == {"ratio": "9:16"}


def test_a_frame_for_a_text_only_model_is_refused_not_dropped(monkeypatch, tmp_path):
    frame = tmp_path / "f.jpg"
    frame.write_bytes(_png())
    with pytest.raises(legacy.EcomVideoError) as error:
        submit(monkeypatch, tmp_path, "minimax-h3", first_frame=frame)
    assert "不支持首帧图" in error.value.message


def test_seedance_with_an_uploaded_frame_fails_before_submit(make_gen, monkeypatch):  # noqa: F811
    """上传的图没有公网地址：提交前就失败并退回，不会带着一张没用的图去出片。"""
    from tests.test_gen_routes import account, drive, upload

    client, engine, root, workspace = make_gen("")
    # 测的是通道行为：Seedance 先当成已上线（默认是即将上线）
    monkeypatch.setattr(gen_catalog, "DEFAULT_COMING_SOON", frozenset())
    frame = upload(client, root)
    made = client.post(
        root + "/jobs",
        json=video_body(
            model="seedance-2.0-mini",
            params={"prompt": "x", "seconds": 4},
            inputs=[{"role": "first_frame", "asset_id": frame["id"]}],
        ),
    )
    assert made.status_code == 200, made.text
    drive(client, engine)
    job_id = made.json()["id"]
    failed = client.get(root + f"/jobs/{job_id}").json()
    assert failed["status"] == "failed"
    assert failed["error_code"] == "GEN_REFERENCE_URL_REQUIRED"
    assert account(client, workspace) == (1000, 0)


@pytest.mark.parametrize("model_id", (*SEEDANCE, "minimax-h3"))
def test_project_flow_sends_the_same_body(monkeypatch, tmp_path, model_id):
    posted = Posted()
    monkeypatch.setattr(legacy, "video_gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(legacy.httpx, "post", posted)
    settings = external_settings(tmp_path).model_copy(
        update={"ecom_video_mock": False, "ecom_video_enabled": True}
    )
    spec = gen_catalog.MODEL_IDS[model_id]
    made = legacy.submit_clip(
        settings,
        model=spec.upstream,
        prompt="照着拍",
        seconds=7,  # 没有这一档：取最近的 6
        aspect="16:9",
        resolution="720p",
    )
    assert made.seconds == 6
    body = posted.calls[0]["json"]
    assert body == legacy.main_body(
        spec, prompt="照着拍", seconds=6, aspect="16:9", resolution="720p", first=None
    )
    assert "aspect_ratio" not in body and "input_reference" not in body


# ------------------------------------------------------------------ 底座任务


def test_text_only_job_runs_and_a_frame_is_a_400(make_gen, monkeypatch):  # noqa: F811
    from tests.test_gen_routes import account, drive, upload

    client, engine, root, workspace = make_gen("")
    # 测的是通道行为：Seedance 先当成已上线（默认是即将上线）
    monkeypatch.setattr(gen_catalog, "DEFAULT_COMING_SOON", frozenset())
    assert set(MAIN_OPEN) <= set(enabled_videos(client, root))
    made = client.post(
        root + "/jobs",
        json=video_body(
            model="seedance-2.5", params={"prompt": "一只杯子", "seconds": 4}
        ),
    )
    assert made.status_code == 200, made.text
    assert made.json()["credits_reserved"] == 24  # 6 积分/秒 × 4 秒
    drive(client, engine)
    job_id = made.json()["id"]
    done = client.get(root + f"/jobs/{job_id}").json()
    assert done["status"] == "ready"
    assert account(client, workspace) == (1000 - 24, 0)

    frame = upload(client, root)
    refused = client.post(
        root + "/jobs",
        json=video_body(
            model="minimax-h3",
            params={"prompt": "x", "seconds": 4},
            inputs=[{"role": "first_frame", "asset_id": frame["id"]}],
        ),
    )
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "GEN_INPUT_UNSUPPORTED"
    assert "不支持首帧图" in refused.json()["error"]["message"]
    bad_length = client.post(
        root + "/jobs",
        json=video_body(model="minimax-h3", params={"prompt": "x", "seconds": 7}),
    )
    assert bad_length.status_code == 400


# ------------------------------------------------------------------ 自由创作


def test_free_creation_with_a_text_only_model_needs_no_image(ecom):  # noqa: F811
    client, root, app, *_ = ecom
    catalog = client.get(root + "/catalog").json()
    offered = {m["id"]: m for m in catalog["video_models"]}
    assert set(offered) >= {"muse-video", "MiniMax-H3", *SEEDANCE}
    assert catalog["video_models"][0]["id"] == "muse-video"
    assert offered["MiniMax-H3"]["caps"]["first_frame"] is False
    assert offered["MiniMax-H3"]["aspects"] == ["9:16"]  # 实测只出竖屏
    assert offered["muse-video"]["aspects"] == ["9:16", "16:9"]  # 1:1 不在本流程

    made = client.post(
        root + "/projects",
        data={
            "mode": "single",
            "info": "杯子立在窗台上，镜头慢慢推近",
            "video_model": "MiniMax-H3",
            "shot_seconds": "4",
            "aspect": "9:16",
        },
    )
    assert made.status_code == 200, made.text
    project = made.json()
    shot = project["shots"][0]
    assert project["product_images"] == []
    assert shot["video_model"] == "MiniMax-H3" and shot["seconds"] == 4
    assert shot["image_file"] is None and shot["video_status"] == "running"
    with app.state.session_factory() as session:
        row = session.get(EcomVideoShotRecord, shot["id"])
        row.video_status, row.video_error = "failed", "x"
        session.commit()
    # 失败后重试：没有首帧也能再出
    retry = root + f"/projects/{project['id']}/shots/{shot['id']}/video"
    assert client.post(retry).status_code == 200

    wide = client.post(
        root + "/projects",
        data={
            "mode": "single",
            "info": "x",
            "video_model": "MiniMax-H3",
            "aspect": "16:9",
        },
    )
    assert wide.status_code == 422
    assert wide.json()["error"]["code"] == "ECOM_VIDEO_ASPECT_UNSUPPORTED"

    with_image = client.post(
        root + "/projects",
        data={"mode": "single", "info": "x", "video_model": "MiniMax-H3"},
        files=[("images", ("p.png", _png(), "image/png"))],
    )
    assert with_image.status_code == 422
    assert with_image.json()["error"]["code"] == "ECOM_VIDEO_FRAME_UNSUPPORTED"

    # 自由创作是通用的视频能力：能纯文字出片的型号（Muse 也能）不传图也行；
    # 分镜流程（电商功能）不管什么型号都要商品图
    text_muse = client.post(
        root + "/projects",
        data={"mode": "single", "info": "x", "video_model": "muse-video"},
    )
    assert text_muse.status_code == 200, text_muse.text
    assert text_muse.json()["shots"][0]["image_file"] is None
    missing = client.post(
        root + "/projects",
        data={"mode": "auto", "info": "x", "video_model": "MiniMax-H3"},
    )
    assert missing.status_code == 422
    assert missing.json()["error"]["code"] == "ECOM_VIDEO_IMAGES_REQUIRED"


def test_text_only_clip_prompt_does_not_mention_a_first_frame(ecom):  # noqa: F811
    from app import ecom_video_pipeline as pipeline
    from app.ecom_video_models import EcomVideoProjectRecord

    client, root, app, *_ = ecom
    made = client.post(
        root + "/projects",
        data={"mode": "single", "info": "一只杯子", "video_model": "MiniMax-H3"},
    )
    assert made.status_code == 200, made.text
    with app.state.session_factory() as session:
        project = session.get(EcomVideoProjectRecord, made.json()["id"])
        shot = session.get(EcomVideoShotRecord, made.json()["shots"][0]["id"])
        prompt = pipeline.clip_prompt(project, shot)
    assert prompt.startswith("一只杯子") and "首帧" not in prompt
