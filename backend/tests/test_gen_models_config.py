"""第四轮：登记表是唯一来源，启用哪些视频模型由配置决定，功能只按 caps 判断。"""

import dataclasses
import logging
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import ecom_video_provider as legacy
from app import gen_catalog, gen_provider, services
from app.ecom_video_models import EcomVideoShotRecord
from app.gen_catalog import MODELS, ROLE_ASSET_KIND
from app.gen_engine import GenEngine
from app.main import create_app
from tests.test_auth_external import FakeExternalAuthBackend, verified_identity
from tests.test_ecom_video_scenarios import _create, _png, ecom  # noqa: F401
from tests.test_gen_routes import (
    FFMPEG,
    account,
    drive,
    external_settings,
    mp4,
    set_balance,
    upload,
    video_body,
)

MUSE = {"muse-video", "Muse-15秒", "Muse-30秒", "Muse-60秒"}


@pytest.fixture(autouse=True)
def default_models():
    """Every test starts and ends with the default list (it is process-wide)."""
    gen_catalog.configure("")
    yield
    gen_catalog.configure("")


@pytest.fixture
def make_gen(tmp_path):
    """A gen client whose app was started with ``gen_enabled_video_models``."""
    opened = []

    def make(enabled: str):
        auth = FakeExternalAuthBackend(
            identity=verified_identity(email="1474953130@qq.com")
        )
        settings = external_settings(tmp_path).model_copy(
            update={
                "video_media_dir": tmp_path / "video",
                "ecom_video_enabled": True,
                "ecom_video_mock": True,
                "ecom_video_mock_seconds": 0,
                "video_editing_ffmpeg": FFMPEG,
                "video_editing_ffprobe": str(tmp_path / "no-ffprobe"),
                "gen_enabled_video_models": enabled,
            }
        )
        app = create_app(settings, auth)
        engine = GenEngine(app.state.session_factory, settings)
        app.state.gen_engine = engine
        services.set_quota_enabled(True)
        services.set_credit_enforcement_enabled(True)
        client = TestClient(app)
        client.__enter__()
        opened.append((client, engine, settings))
        workspace = client.get("/api/v1/workspaces").json()[0]["id"]
        root = f"/api/v1/gen/workspaces/{workspace}"
        set_balance(client, workspace, 1000)
        return client, engine, root, workspace

    yield make
    for client, engine, settings in opened:
        engine.stop()
        client.__exit__(None, None, None)
        services.set_credit_enforcement_enabled(
            settings.workspace_credit_enforcement_enabled
        )


def enabled_videos(client, root):
    models = client.get(root + "/catalog").json()["models"]
    return [m["id"] for m in models if m["kind"] == "video" and m["enabled"]]


# ------------------------------------------------------------------ 配置


def test_without_configuration_only_muse_is_enabled(make_gen):
    client, _, root, _ = make_gen("")
    assert set(enabled_videos(client, root)) == set(gen_catalog.DEFAULT_ENABLED_VIDEO)
    assert "muse-video" in gen_catalog.DEFAULT_ENABLED_VIDEO
    assert not (MUSE - {"muse-video"}) & set(gen_catalog.DEFAULT_ENABLED_VIDEO)
    refused = client.post(
        root + "/jobs", json=video_body(model="seedance-2.0-fast-alt")
    )
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "GEN_MODEL_DISABLED"


def test_configured_models_show_up_and_unknown_ids_are_skipped(make_gen, caplog):
    with caplog.at_level(logging.WARNING):
        client, engine, root, workspace = make_gen(
            "seedance-2.0-fast-alt, muse-video, no-such-model, seedance-2.0-720p"
        )
    assert "no-such-model" in caplog.text  # 告警，不崩
    assert enabled_videos(client, root) == [
        "muse-video",
        "seedance-2.0-fast-alt",
        "seedance-2.0-alt",  # 旧流程的上游 id 也认
    ]
    assert gen_catalog.default_video().id == "seedance-2.0-fast-alt"  # 第一个是默认
    refused = client.post(root + "/jobs", json=video_body(model="Muse-15秒"))
    assert refused.json()["error"]["code"] == "GEN_MODEL_DISABLED"

    job = client.post(
        root + "/jobs",
        json=video_body(
            model="seedance-2.0-fast-alt", params={"prompt": "x", "seconds": 4}
        ),
    ).json()
    assert job["status"] == "queued"
    drive(client, engine)
    done = client.get(root + f"/jobs/{job['id']}").json()
    assert done["status"] == "ready", done
    assert account(client, workspace) == (1000 - 12, 0)  # 4 秒 × 3


def test_configure_keeps_order_and_falls_back_to_default():
    assert gen_catalog.configure("Muse-30秒,muse-video,Muse-30秒") == (
        "Muse-30秒",
        "muse-video",
    )
    assert gen_catalog.configure("  ,  ") == gen_catalog.DEFAULT_ENABLED_VIDEO
    assert gen_catalog.configure("bogus") == ()
    assert gen_catalog.default_video() is None


# ------------------------------------------------------------------ 能力校验


def test_reference_video_follows_max_ref_videos(make_gen, tmp_path, monkeypatch):
    # minimax-h3-913 登记可带 1 段参考视频；登记表里它只收公网地址，这里让它也收
    # 上传文件，只测 caps 上限这一条
    spec = gen_catalog.MODEL_IDS["minimax-h3-913"]
    monkeypatch.setitem(
        gen_catalog.MODEL_IDS,
        spec.id,
        dataclasses.replace(
            spec,
            reference="url_or_file",
            caps=dataclasses.replace(spec.caps, text_only=True),
        ),
    )
    client, engine, root, _ = make_gen("muse-video,minimax-h3-913")
    clip = upload(client, root, "参考.mp4", mp4(tmp_path), "video/mp4")
    inputs = [{"role": "reference_video", "asset_id": clip["id"]}]

    muse = client.post(root + "/jobs", json=video_body(inputs=inputs))
    assert muse.status_code == 400  # muse-video：max_ref_videos = 0
    assert "参考视频" in muse.json()["error"]["message"]

    body = video_body(
        model="minimax-h3-913", params={"prompt": "照着参考视频拍", "seconds": 15}
    )
    job = client.post(root + "/jobs", json={**body, "inputs": inputs})
    assert job.status_code == 200, job.text  # max_ref_videos = 1
    drive(client, engine)
    assert client.get(root + f"/jobs/{job.json()['id']}").json()["status"] == "ready"

    two = [*inputs, {"role": "reference_video", "asset_id": clip["id"]}]
    over = client.post(root + "/jobs", json={**body, "inputs": two})
    assert over.status_code == 400  # 超过上限


def test_url_only_model_refuses_an_uploaded_frame_and_refunds(make_gen):
    client, engine, root, workspace = make_gen("veo-3.1-lite")
    frame = upload(client, root)  # 上传的图没有公网地址
    body = video_body(
        model="veo-3.1-lite",
        params={"prompt": "x", "seconds": 4},
        inputs=[{"role": "first_frame", "asset_id": frame["id"]}],
    )
    job = client.post(root + "/jobs", json=body).json()
    drive(client, engine)
    failed = client.get(root + f"/jobs/{job['id']}").json()
    assert failed["status"] == "failed"
    assert failed["error_code"] == "GEN_REFERENCE_URL_REQUIRED"
    assert account(client, workspace) == (1000, 0)


# ------------------------------------------------------------------ 通道适配


class Posted:
    def __init__(self):
        self.calls = []

    def __call__(self, url, **kwargs):
        self.calls.append(kwargs)

        class Answer:
            status_code = 200
            text = '{"id": "task_1"}'

            def json(self):
                return {"id": "task_1"}

        return Answer()


def submit(monkeypatch, tmp_path, spec_id, **kwargs):
    posted = Posted()
    monkeypatch.setattr(gen_provider, "_gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(gen_provider.httpx, "post", posted)
    settings = external_settings(tmp_path).model_copy(
        update={"ecom_video_mock": False, "ecom_video_enabled": True}
    )
    gen_provider.submit_video(
        settings,
        gen_catalog.MODEL_IDS[spec_id],
        prompt="照着拍",
        seconds=5,
        aspect="9:16",
        resolution="720p",
        **kwargs,
    )
    return posted.calls[0]


def test_wuye_sends_reference_videos_through_the_registered_field(
    monkeypatch, tmp_path
):
    frame, clip = tmp_path / "f.jpg", tmp_path / "c.mp4"
    frame.write_bytes(b"jpg")
    clip.write_bytes(b"mp4")
    hosted = submit(
        monkeypatch,
        tmp_path,
        "minimax-h3-933",
        first_frame=frame,
        first_frame_url="https://cdn/f.jpg",
        extras={"reference_video": [(clip, "https://cdn/c.mp4")]},
    )
    assert hosted["json"]["referenceImages"] == ["https://cdn/f.jpg"]
    assert hosted["json"]["referenceVideos"] == ["https://cdn/c.mp4"]
    assert hosted["json"]["prompt"].startswith("以参考图1作为视频首帧。")

    uploaded = submit(
        monkeypatch,
        tmp_path,
        "minimax-h3-933",
        first_frame=frame,
        extras={"reference_video": [(clip, None)]},
    )
    names = [name for name, _ in uploaded["files"]]
    assert names == ["referenceImages", "referenceVideos"]
    assert uploaded["files"][1][1][2] == "video/mp4"


def test_a_slot_without_a_registered_field_is_not_silently_dropped(
    monkeypatch, tmp_path
):
    clip = tmp_path / "c.mp4"
    clip.write_bytes(b"mp4")
    with pytest.raises(legacy.EcomVideoError) as refused:
        submit(
            monkeypatch,
            tmp_path,
            "muse-video",
            first_frame=None,
            extras={"reference_video": [(clip, None)]},
        )
    assert refused.value.code == "GEN_INPUT_UNSUPPORTED"


# ------------------------------------------------------------------ 登记表自检


def test_every_capability_has_a_way_to_reach_the_channel():
    """A model added to the table must say how each slot its caps allow is sent."""
    for spec in (m for m in MODELS if m.kind == "video"):
        caps = spec.caps
        allowed = {
            "last_frame": caps.last_frame,
            "reference_image": caps.max_ref_images > 0,
            "reference_video": caps.max_ref_videos > 0,
            "reference_audio": caps.max_ref_audios > 0,
        }
        for role, on in allowed.items():
            if not on:
                continue
            images_ok = spec.channel == "wuye" and ROLE_ASSET_KIND[role] == "image"
            assert images_ok or spec.wire.get(role), (spec.id, role)
        assert spec.reference in {"data", "url", "url_or_file"}, spec.id
        assert spec.upstream, spec.id
    upstreams = [m.upstream for m in MODELS if m.kind == "video"]
    assert len(upstreams) == len(set(upstreams))


def test_public_catalog_hides_channel_details(make_gen):
    client, _, root, _ = make_gen("")
    text = client.get(root + "/catalog").text
    for secret in ("upstream", "wire", "checks", "url_or_file", "主通道", "无夜"):
        assert secret not in text


# ------------------------------------------------------------------ 项目流程


def test_project_flow_follows_the_enabled_list(ecom):  # noqa: F811
    client, root, app, *_ = ecom
    gen_catalog.configure("muse-video,seedance-2.0-fast-alt")
    offered = [m["id"] for m in client.get(root + "/catalog").json()["video_models"]]
    assert offered == ["muse-video", "seedance-2.0fast极速版"]
    made = _create(
        client, root, mode="single", info="x", video_model="seedance-2.0fast极速版"
    )
    assert made.status_code == 200, made.text
    project = made.json()
    shot_id = project["shots"][0]["id"]
    with app.state.session_factory() as session:
        row = session.get(EcomVideoShotRecord, shot_id)
        row.video_status, row.video_error = "failed", "x"
        session.commit()
    retry = root + f"/projects/{project['id']}/shots/{shot_id}/video"

    # 旧项目存着的模型：只要还在启用清单里就能继续用
    gen_catalog.configure("seedance-2.0-fast-alt")
    assert client.post(retry).status_code == 200
    with app.state.session_factory() as session:
        row = session.get(EcomVideoShotRecord, shot_id)
        row.video_status, row.video_error = "failed", "x"
        session.commit()

    # 关掉之后：生成和改选都 400
    gen_catalog.configure("")
    refused = client.post(retry)
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "GEN_MODEL_DISABLED"
    patched = client.patch(
        root + f"/projects/{project['id']}", json={"video_model": "seedance-2.0-720p"}
    )
    assert patched.status_code == 400


def test_project_default_model_is_the_first_enabled_one(ecom):  # noqa: F811
    client, root, *_ = ecom
    gen_catalog.configure("Muse-15秒,muse-video")
    files = [("images", ("p.png", _png(), "image/png"))]
    made = client.post(  # 不带 video_model
        root + "/projects", data={"mode": "auto", "scenario": "demo"}, files=files
    ).json()
    assert made["settings"]["video_model"] == "Muse-15秒"
    assert legacy.default_video_model() == "Muse-15秒"


def test_no_model_names_in_business_code():
    """Outside the registry and the channel adapters nothing branches on names."""
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    allowed = {"gen_catalog.py", "gen_provider.py", "ecom_video_provider.py"}
    names = ("muse-video", "Muse-15", "seedance", "veo-3", "firefly", "omni-flash")
    offenders = []
    for path in sorted(root.glob("ecom_*.py")) + sorted(root.glob("gen_*.py")):
        if path.name in allowed:
            continue
        for number, line in enumerate(path.read_text("utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if any(name in code for name in names):
                offenders.append(f"{path.name}:{number}: {line.strip()}")
    assert offenders == []


def test_project_flow_adapter_takes_inputs_by_role(monkeypatch, tmp_path):
    """Same roles as the base; the project flow only fills first_frame today."""
    posted = Posted()
    monkeypatch.setattr(legacy, "video_gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(legacy.httpx, "post", posted)
    settings = external_settings(tmp_path).model_copy(
        update={"ecom_video_mock": False, "ecom_video_enabled": True}
    )
    frame, tail, clip = (tmp_path / n for n in ("f.jpg", "t.jpg", "c.mp4"))
    for path in (frame, tail, clip):
        path.write_bytes(b"x")
    legacy.submit_video(
        settings,
        model="Minimax-H3-768p-933",
        prompt="照着拍",
        seconds=5,
        aspect="9:16",
        resolution="720p",
        first_frame=(frame, "https://cdn/f.jpg"),
        reference_videos=[(clip, "https://cdn/c.mp4")],
    )
    body = posted.calls[0]["json"]
    assert body["referenceImages"] == ["https://cdn/f.jpg"]
    assert body["referenceVideos"] == ["https://cdn/c.mp4"]
    assert body["prompt"].startswith("以参考图1作为视频首帧。")

    with pytest.raises(legacy.EcomVideoError) as refused:  # muse-video 没登记尾帧字段
        legacy.submit_video(
            settings,
            model="muse-video",
            prompt="x",
            seconds=5,
            aspect="9:16",
            resolution="720p",
            first_frame=(frame, None),
            last_frame=(tail, None),
        )
    assert refused.value.code == "ECOM_VIDEO_INPUT_UNSUPPORTED"


def test_typical_time_is_published_and_notes_carry_no_lengths(make_gen):
    client, _, root, _ = make_gen("")
    models = {m["id"]: m for m in client.get(root + "/catalog").json()["models"]}
    assert models["muse-video"]["typical_seconds"] == 600  # 第六轮按小样实测改
    assert models["Muse-15秒"]["typical_seconds"] == 180
    assert models["Muse-60秒"]["typical_seconds"] is None  # 没实测
    for spec in (m for m in MODELS if m.kind == "video"):
        assert not re.search(r"\d+\s*秒", spec.note), spec.id  # 时长只看 seconds


# ------------------------------------------------------------ 第五轮：MiniMax H3


MINIMAX_UPSTREAMS = {
    # 无夜公开文档模型表（12-02）
    "minimax-h3-720p": "Minimax-H3-720p",
    "minimax-h3-608p": "Minimax-H3-608p-极速版",
    "minimax-h3-933": "Minimax-H3-768p-933",
    "minimax-h3-803": "Minimax-H3-768p-803",
    "minimax-h3-913": "Minimax-H3-768p-913",
    "minimax-h3-2k": "minimax-h3-2K-28秒",
}


def test_minimax_models_are_registered_but_off_by_default(make_gen):
    for model_id, upstream in MINIMAX_UPSTREAMS.items():
        spec = gen_catalog.MODEL_IDS[model_id]
        assert spec.channel == "wuye" and spec.upstream == upstream
        # 定价 v2：无夜按次扣费，网站按秒收（803、2K 另有起步价）
        assert spec.credits.per_second > 0 or spec.banned
        assert spec.checks, model_id  # 都还没实测
        assert spec.resolutions and spec.aspects == ("9:16", "16:9")
    assert not set(MINIMAX_UPSTREAMS) & set(gen_catalog.DEFAULT_ENABLED_VIDEO)
    assert gen_catalog.MODEL_IDS["minimax-h3-608p"].caps.max_ref_videos == 0
    assert gen_catalog.MODEL_IDS["minimax-h3-2k"].caps.text_only is False

    # 933 已禁用：配置里写了也不出现在目录里
    client, _, root, _ = make_gen("minimax-h3-933,minimax-h3-803")
    models = {m["id"]: m for m in client.get(root + "/catalog").json()["models"]}
    assert "minimax-h3-933" not in models
    assert models["minimax-h3-803"]["enabled"]


def test_wuye_names_every_image_once_there_are_several():
    frame, ref, tail = ((Path(f"{n}.jpg"), f"https://cdn/{n}.jpg") for n in "frt")
    images, lead = legacy.wuye_images(frame, [ref], tail)
    assert [link for _, link in images] == [frame[1], ref[1], tail[1]]
    assert lead == "以@图1作为视频首帧。参考@图2。以@图3作为视频尾帧。"
    # 只有首帧：沿用实测过的写法
    assert legacy.wuye_images(frame, [], None)[1] == "以参考图1作为视频首帧。"
    assert legacy.wuye_images(None, [], None) == ([], "")


def test_fixed_resolution_models_get_their_own_value(monkeypatch, tmp_path):
    frame = tmp_path / "f.jpg"
    frame.write_bytes(b"jpg")
    sent = submit(
        monkeypatch,
        tmp_path,
        "minimax-h3-720p",
        first_frame=frame,
        first_frame_url="https://cdn/f.jpg",
        extras={"last_frame": [(frame, "https://cdn/t.jpg")]},
    )
    assert sent["json"]["resolution"] == "768p"  # 调用方给的是 720p
    assert sent["json"]["referenceImages"] == ["https://cdn/f.jpg", "https://cdn/t.jpg"]
    assert sent["json"]["prompt"].startswith("以@图1作为视频首帧。以@图2作为视频尾帧。")


def test_wuye_model_unavailable_is_resubmitted(monkeypatch, tmp_path):
    class Busy:
        status_code = 400
        text = '{"error":{"code":"model_temporarily_unavailable","message":"x"}}'

    monkeypatch.setattr(gen_provider, "_gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(gen_provider.httpx, "post", lambda *a, **k: Busy())
    settings = external_settings(tmp_path).model_copy(
        update={"ecom_video_mock": False, "ecom_video_enabled": True}
    )
    with pytest.raises(legacy.SubmitBusy) as caught:
        gen_provider.submit_video(
            settings,
            gen_catalog.MODEL_IDS["minimax-h3-608p"],
            prompt="x",
            seconds=5,
            aspect="9:16",
            resolution="720p",
            first_frame=None,
            first_frame_url=None,
        )
    assert caught.value.kind == "gateway"
    # 任务失败时：错误码或消息里带这个码，都算可自动重提
    assert legacy.WUYE_UNAVAILABLE in gen_provider.RETRY_CODES
    failed = {"status": "failed", "error": "model_temporarily_unavailable（系统异常）"}
    assert legacy.failure_detail(failed)[0] == legacy.WUYE_UNAVAILABLE


# 无夜每次实扣（分，1:1）。1 积分按 6 分（¥0.06）折算，任何可选时长的报价都不低于
# 成本两倍（最紧：803 选 1 秒，起步 30 + 10 = 40 积分 = ¥2.4，对 ¥1.2；12-07 定）。
WUYE_COST_FEN = {
    "minimax-h3-720p": 30,
    "minimax-h3-608p": 60,
    "minimax-h3-803": 120,
    "minimax-h3-913": 120,
    "minimax-h3-2k": 240,
    "Muse-15秒": 140,
    "Muse-30秒": 280,
    "Muse-60秒": 580,
}


def test_wuye_quotes_never_below_twice_the_cost():
    for model_id, cost in WUYE_COST_FEN.items():
        spec = gen_catalog.MODEL_IDS[model_id]
        cheapest = min(gen_catalog.quote(spec, {"seconds": s}) for s in spec.seconds)
        assert cheapest * 6 >= cost * 2, (model_id, cheapest)
