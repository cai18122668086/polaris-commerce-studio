"""通用生成底座（合同 1、2、3）：算价、能力校验、状态流转、租约、积分、资产。

The engine is created unstarted, so each test drives it by hand with
``drive()``: no background thread, no sleeping on poll intervals.
"""

import io
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import imageio_ffmpeg
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select, update

from app import gen_catalog, gen_engine, gen_provider, services
from app.ecom_video_provider import EcomVideoError
from app.gen_assets import fit_first_frame
from app.gen_engine import GenEngine, _aware
from app.gen_models import GenJobRecord
from app.main import create_app
from app.models import (
    CreditLedgerEntryRecord,
    CreditReservationRecord,
    WorkspaceCreditAccountRecord,
)
from tests.test_auth_external import (
    FakeExternalAuthBackend,
    external_settings,
    verified_identity,
)

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


@pytest.fixture
def gen(tmp_path):
    auth = FakeExternalAuthBackend(
        identity=verified_identity(email="1474953130@qq.com")
    )
    settings = external_settings(tmp_path).model_copy(
        update={
            "video_media_dir": tmp_path / "video",
            "ecom_video_enabled": True,
            "ecom_video_mock": True,
            "ecom_video_mock_seconds": 0,
            "ecom_video_max_concurrent": 3,
            "video_editing_ffmpeg": FFMPEG,
            "video_editing_ffprobe": str(tmp_path / "no-ffprobe"),
        }
    )
    app = create_app(settings, auth)
    engine = GenEngine(app.state.session_factory, settings)
    app.state.gen_engine = engine  # 不启动后台线程，测试里手动推进
    services.set_quota_enabled(True)
    services.set_credit_enforcement_enabled(True)
    try:
        with TestClient(app) as client:
            workspace = client.get("/api/v1/workspaces").json()[0]["id"]
            root = f"/api/v1/gen/workspaces/{workspace}"
            set_balance(client, workspace, 1000)
            yield client, engine, root, workspace
    finally:
        engine.stop()
        services.set_credit_enforcement_enabled(
            settings.workspace_credit_enforcement_enabled
        )


def set_balance(client, workspace, credits):
    with client.app.state.session_factory() as session:
        account = session.get(WorkspaceCreditAccountRecord, workspace)
        account.balance_credits = credits
        session.commit()


def account(client, workspace):
    with client.app.state.session_factory() as session:
        row = session.get(WorkspaceCreditAccountRecord, workspace)
        return row.balance_credits, row.reserved_credits


def ledger(client, workspace):
    with client.app.state.session_factory() as session:
        rows = session.scalars(
            select(CreditLedgerEntryRecord)
            .join(
                CreditReservationRecord,
                CreditReservationRecord.id == CreditLedgerEntryRecord.reservation_id,
            )
            .where(
                CreditLedgerEntryRecord.workspace_id == workspace,
                CreditReservationRecord.owner_type == "gen_job",
            )
            .order_by(CreditLedgerEntryRecord.id)
        )
        return [
            (r.entry_type, r.delta_balance_credits, r.delta_reserved_credits)
            for r in rows
        ]


def drive(client, engine, rounds=6):
    """Run the scheduler as if every poll were due."""
    for _ in range(rounds):
        with client.app.state.session_factory() as session:
            session.execute(
                update(GenJobRecord)
                .where(GenJobRecord.status == "running")
                .values(lease_until=None)
            )
            session.commit()
        leased = engine.tick(dispatch=False)
        for job_id, _ in leased:
            engine.step(job_id)


def png(width=400, height=600, color=(255, 255, 255)):
    image = Image.new("RGB", (width, height), color)
    image.paste(
        (200, 30, 30), (width // 4, height // 4, width * 3 // 4, height * 3 // 4)
    )
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def upload(client, root, name="商品.png", data=None, mime="image/png"):
    response = client.post(
        root + "/assets",
        files={"file": (name, data if data is not None else png(), mime)},
    )
    assert response.status_code == 200, response.text
    return response.json()


def mp4(tmp_path, seconds=2, audio=True):
    target = tmp_path / "clip.mp4"
    args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y"]
    args += ["-f", "lavfi", "-i", f"testsrc=size=320x568:rate=24:duration={seconds}"]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if audio:
        args += ["-c:a", "aac", "-shortest"]
    subprocess.run([*args, str(target)], check=True, capture_output=True)
    return target.read_bytes()


def video_body(**overrides):
    body = {
        "kind": "video",
        "model": "muse-video",
        "params": {"prompt": "杯子在木桌上，镜头缓慢推近", "seconds": 5},
        "inputs": [],
        "source": {"kind": "canvas", "id": "prj_1", "ref": "node_1"},
    }
    body.update(overrides)
    return body


# ------------------------------------------------------------------ catalog / quote


def test_catalog_enables_muse_by_default_and_hides_channels(gen):
    client, _, root, _ = gen
    response = client.get(root + "/catalog")
    assert response.status_code == 200, response.text
    data = response.json()
    models = {m["id"]: m for m in data["models"]}
    videos = {k for k, m in models.items() if m["kind"] == "video" and m["enabled"]}
    assert videos == set(gen_catalog.DEFAULT_ENABLED_VIDEO)
    assert "muse-video" in videos
    assert not {"Muse-15秒", "Muse-30秒", "Muse-60秒"} & videos  # 无夜通道的默认不启用
    assert not models["seedance-2.0-fast-alt"]["enabled"]
    muse = models["muse-video"]
    assert muse["caps"] == {
        "text_only": True,
        "first_frame": True,
        "last_frame": False,
        "max_ref_images": 0,
        "max_ref_videos": 0,
        "max_ref_audios": 0,
        "audio_out": True,
        "refs_with_frames": True,
    }
    assert muse["seconds"] == [3, 4, 5, 6, 8, 10]  # 以旧通道清单为准
    assert models["Muse-30秒"]["seconds"] == [30]
    assert {a["id"] for a in data["aspects"]} >= {"9:16", "16:9", "1:1"}
    for secret in ("upstream", "channel", "wuye", "-r2", "data URI", "multipart"):
        assert secret not in response.text


def test_quote_uses_the_same_price_as_the_hold(gen, monkeypatch):
    client, _, root, workspace = gen
    monkeypatch.setattr(
        gen_catalog, "_enabled_video", ("muse-video", "Muse-15秒", "Muse-30秒")
    )
    cases = [
        (video_body(), 10),  # muse-video 5 秒 × 2
        (video_body(model="Muse-15秒", params={"prompt": "x"}), 15),
        (
            {
                "kind": "image",
                "model": "gpt-image-2",
                "params": {"prompt": "x", "count": 3},
            },
            15,
        ),
        ({"kind": "text", "model": "text-default", "params": {"prompt": "写一句"}}, 1),
    ]
    for body, credits in cases:
        quoted = client.post(root + "/quote", json=body)
        assert quoted.status_code == 200, quoted.text
        assert quoted.json() == {"credits": credits}
    created = client.post(root + "/jobs", json=cases[0][0]).json()
    assert created["credits_reserved"] == 10
    assert account(client, workspace) == (1000, 10)


@pytest.mark.parametrize(
    ("change", "code", "words"),
    [
        ({"inputs": "video"}, "GEN_INPUT_UNSUPPORTED", "参考视频"),
        ({"inputs": "last"}, "GEN_INPUT_UNSUPPORTED", "尾帧"),
        ({"inputs": "two_frames"}, "GEN_INPUT_UNSUPPORTED", "首帧"),
        ({"params": {"prompt": "x", "seconds": 12}}, "GEN_PARAM_UNSUPPORTED", "12 秒"),
        (
            {"params": {"prompt": "x", "aspect": "21:9"}},
            "GEN_PARAM_UNSUPPORTED",
            "画幅",
        ),
        ({"params": {"prompt": "x", "system": "s"}}, "GEN_PARAM_UNSUPPORTED", "system"),
        ({"params": {"prompt": "x", "count": 2}}, "GEN_PARAM_UNSUPPORTED", "最多"),
        ({"model": "seedance-2.0-fast-alt"}, "GEN_MODEL_DISABLED", "暂未开放"),
        ({"model": "gpt-image-2"}, "GEN_MODEL_UNKNOWN", "模型"),
        ({"params": {"prompt": "  "}}, "GEN_PROMPT_REQUIRED", "描述"),
    ],
)
def test_capability_check_rejects_with_chinese_reason(gen, change, code, words):
    client, _, root, workspace = gen
    image = upload(client, root)["id"]
    clip = upload(client, root, "ref.mp4", mp4_bytes(), "video/mp4")["id"]
    inputs = {
        "video": [{"role": "reference_video", "asset_id": clip}],
        "last": [{"role": "last_frame", "asset_id": image}],
        "two_frames": [
            {"role": "first_frame", "asset_id": image},
            {"role": "first_frame", "asset_id": image},
        ],
    }
    body = video_body()
    for key, value in change.items():
        body[key] = inputs[value] if key == "inputs" else value
    for path in ("/quote", "/jobs"):
        response = client.post(root + path, json=body)
        assert response.status_code == 400, response.text
        error = response.json()["error"]
        assert error["code"] == code and words in error["message"]
    assert account(client, workspace) == (1000, 0)


_MP4: list[bytes] = []


def mp4_bytes():
    if not _MP4:
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            _MP4.append(mp4(Path(folder)))
    return _MP4[0]


def test_unknown_param_field_and_wrong_asset_kind_are_refused(gen):
    client, _, root, _ = gen
    body = video_body(params={"prompt": "x", "fps": 30})
    assert client.post(root + "/jobs", json=body).status_code == 422
    clip = upload(client, root, "ref.mp4", mp4_bytes(), "video/mp4")["id"]
    body = video_body(inputs=[{"role": "first_frame", "asset_id": clip}])
    response = client.post(root + "/jobs", json=body)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "GEN_INPUT_INVALID"
    body = video_body(inputs=[{"role": "first_frame", "asset_id": "ast_missing"}])
    response = client.post(root + "/jobs", json=body)
    assert response.json()["error"]["code"] == "GEN_INPUT_INVALID"


def test_insufficient_credits_creates_nothing(gen):
    client, _, root, workspace = gen
    set_balance(client, workspace, 3)
    response = client.post(root + "/jobs", json=video_body())
    assert response.status_code == 402
    assert response.json()["error"]["code"] == "GEN_CREDITS_INSUFFICIENT"
    assert client.get(root + "/jobs").json() == []
    assert account(client, workspace) == (3, 0)


# ------------------------------------------------------------------ lifecycle


def test_video_job_flows_to_ready_asset_and_settles(gen):
    client, engine, root, workspace = gen
    frame = upload(client, root, data=png(400, 600))  # 2:3，不是 9:16
    body = video_body(inputs=[{"role": "first_frame", "asset_id": frame["id"]}])
    job = client.post(root + "/jobs", json=body).json()
    assert (job["status"], job["stage"]) == ("queued", "queued")
    assert job["source"] == {"kind": "canvas", "id": "prj_1", "ref": "node_1"}
    assert job["params"] == {
        "prompt": "杯子在木桌上，镜头缓慢推近",
        "aspect": "9:16",
        "seconds": 5,
        "resolution": "720p",
        "count": 1,
        "audio": True,
    }
    assert "provider_task_id" not in job and "lease_until" not in job

    assert engine.tick(dispatch=False) == [(job["id"], "video")]
    assert client.get(root + f"/jobs/{job['id']}").json()["stage"] == "submitting"
    engine.step(job["id"])
    submitted = client.get(root + f"/jobs/{job['id']}").json()
    assert (submitted["status"], submitted["stage"]) == ("running", "generating")

    drive(client, engine)
    done = client.get(root + f"/jobs/{job['id']}").json()
    assert done["status"] == "ready", done
    assert done["stage"] is None and done["finished_at"]
    assert done["credits_charged"] == 10
    [asset] = done["output_assets"]
    assert done["outputs"] == [asset["id"]]
    assert asset["kind"] == "video" and asset["origin"] == "generated"
    assert asset["job_id"] == job["id"]
    # 首帧先补成 9:16（模拟片的推近滤镜会把 1280 取整成 1278）
    assert asset["meta"]["width"] == 720
    assert abs(asset["meta"]["height"] - 1280) <= 4
    assert 4.5 <= asset["meta"]["seconds"] <= 5.5
    assert asset["meta"]["has_audio"] is False  # 模拟片没有音轨
    assert client.get(asset["url"]).status_code == 200
    assert client.get(asset["thumb_url"]).headers["content-type"] == "image/jpeg"
    assert account(client, workspace) == (990, 0)
    assert ledger(client, workspace) == [("reserve", 0, 10), ("settle", -10, -10)]
    # 产物也出现在资产库里
    listed = client.get(root + "/assets?origin=generated").json()
    assert [a["id"] for a in listed] == [asset["id"]]


def test_lease_stops_a_second_process_from_taking_the_same_job(gen):
    client, engine, root, _ = gen
    other = GenEngine(client.app.state.session_factory, client.app.state.settings)
    calls = []
    real = gen_provider.submit_video

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    job = client.post(root + "/jobs", json=video_body()).json()
    assert engine.tick(dispatch=False) == [(job["id"], "video")]
    assert other.tick(dispatch=False) == []  # 第一个进程持有租约
    gen_provider.submit_video = counting
    try:
        engine.step(job["id"])
        assert other.tick(dispatch=False) == []  # 下次查询还没到时间
        # 拿着旧快照的重复步骤也不会把任务改回去
        engine._write(job["id"], None, provider_task_id="mock-dup")
    finally:
        gen_provider.submit_video = real
    assert len(calls) == 1
    with client.app.state.session_factory() as session:
        task = session.get(GenJobRecord, job["id"]).provider_task_id
    assert task and task != "mock-dup"


def test_concurrency_limit_keeps_the_rest_queued(gen):
    client, engine, root, _ = gen
    ids = [
        client.post(root + "/jobs", json=video_body()).json()["id"] for _ in range(5)
    ]
    first = engine.tick(dispatch=False)
    assert [job_id for job_id, _ in first] == ids[:3]  # 上限 3，先来先做
    for job_id in ids[:3]:
        engine.step(job_id)
    assert engine.tick(dispatch=False) == []
    statuses = [client.get(root + f"/jobs/{i}").json()["status"] for i in ids]
    assert statuses == ["running"] * 3 + ["queued"] * 2
    drive(client, engine, rounds=10)
    jobs = client.get(root + "/jobs?ids=" + ",".join(ids)).json()
    assert {j["status"] for j in jobs} == {"ready"}


def test_provider_failure_refunds(gen, monkeypatch):
    client, engine, root, workspace = gen
    monkeypatch.setattr(
        gen_provider, "video_result", lambda *a, **k: gen_provider.VideoState("failed")
    )
    job = client.post(root + "/jobs", json=video_body()).json()
    drive(client, engine)
    failed = client.get(root + f"/jobs/{job['id']}").json()
    assert failed["status"] == "failed"
    assert failed["error_code"] == "GEN_GENERATION_FAILED"
    assert "积分已退回" in failed["error"]
    assert failed["credits_charged"] == 0 and failed["output_assets"] == []
    assert account(client, workspace) == (1000, 0)
    assert ledger(client, workspace) == [("reserve", 0, 10), ("release", 0, -10)]


def test_submit_rejection_refunds(gen, monkeypatch):
    client, engine, root, workspace = gen

    def reject(*args, **kwargs):
        raise EcomVideoError("GEN_SUBMIT_REJECTED", "视频服务没有接受这次请求。")

    monkeypatch.setattr(gen_provider, "submit_video", reject)
    job = client.post(root + "/jobs", json=video_body()).json()
    drive(client, engine)
    failed = client.get(root + f"/jobs/{job['id']}").json()
    assert (failed["status"], failed["error_code"]) == ("failed", "GEN_SUBMIT_REJECTED")
    assert account(client, workspace) == (1000, 0)


def test_download_504_is_retried_on_a_later_round(gen, monkeypatch):
    client, engine, root, workspace = gen
    real = gen_provider.download_video
    attempts = []

    def flaky(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise EcomVideoError("GEN_DOWNLOAD_FAILED", "504")
        return real(*args, **kwargs)

    monkeypatch.setattr(gen_provider, "download_video", flaky)
    job = client.post(root + "/jobs", json=video_body()).json()
    drive(client, engine, rounds=3)
    assert client.get(root + f"/jobs/{job['id']}").json()["status"] == "ready"
    assert len(attempts) == 2
    assert account(client, workspace) == (990, 0)


def test_timeout_fails_and_refunds(gen, monkeypatch):
    client, engine, root, workspace = gen
    monkeypatch.setattr(
        gen_provider, "video_result", lambda *a, **k: gen_provider.VideoState("pending")
    )
    job = client.post(root + "/jobs", json=video_body()).json()
    drive(client, engine, rounds=2)
    assert client.get(root + f"/jobs/{job['id']}").json()["status"] == "running"
    with client.app.state.session_factory() as session:
        row = session.get(GenJobRecord, job["id"])
        row.started_at = row.started_at.replace(year=2020)
        session.commit()
    drive(client, engine, rounds=2)  # 先放弃旧任务、原样重提 1 次
    assert client.get(root + f"/jobs/{job['id']}").json()["status"] == "running"
    with client.app.state.session_factory() as session:
        row = session.get(GenJobRecord, job["id"])
        row.started_at = row.started_at.replace(year=2020)
        session.commit()
    drive(client, engine, rounds=1)  # 重提的也没有结果：失败并退回
    failed = client.get(root + f"/jobs/{job['id']}").json()
    assert failed["error_code"] == "GEN_GENERATION_TIMEOUT"
    assert account(client, workspace) == (1000, 0)


def test_cancel_queued_and_running_refund_and_finished_cannot(gen):
    client, engine, root, workspace = gen
    queued = client.post(root + "/jobs", json=video_body()).json()
    canceled = client.post(root + f"/jobs/{queued['id']}/cancel").json()
    assert canceled["status"] == "canceled" and "积分已退回" in canceled["error"]
    assert account(client, workspace) == (1000, 0)
    assert engine.tick(dispatch=False) == []

    running = client.post(root + "/jobs", json=video_body()).json()
    engine.tick(dispatch=False)
    engine.step(running["id"])  # 已提交到通道
    assert client.post(root + f"/jobs/{running['id']}/cancel").json()["status"] == (
        "canceled"
    )
    drive(client, engine)  # 通道那边出片了也不再落资产、不再扣费
    after = client.get(root + f"/jobs/{running['id']}").json()
    assert after["status"] == "canceled" and after["outputs"] == []
    assert client.get(root + "/assets").json() == []
    assert account(client, workspace) == (1000, 0)
    # 重复取消是幂等的
    again = client.post(root + f"/jobs/{running['id']}/cancel")
    assert again.status_code == 200 and again.json()["status"] == "canceled"

    done = client.post(root + "/jobs", json=video_body()).json()
    drive(client, engine)
    response = client.post(root + f"/jobs/{done['id']}/cancel")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "GEN_JOB_FINISHED"


def test_deleted_input_fails_the_job_and_refunds(gen):
    client, engine, root, workspace = gen
    frame = upload(client, root)
    body = video_body(inputs=[{"role": "first_frame", "asset_id": frame["id"]}])
    job = client.post(root + "/jobs", json=body).json()
    assert client.delete(root + f"/assets/{frame['id']}").status_code == 204
    drive(client, engine)
    failed = client.get(root + f"/jobs/{job['id']}").json()
    assert failed["error_code"] == "GEN_INPUT_MISSING"
    assert account(client, workspace) == (1000, 0)


def test_restarted_process_resumes_a_submitted_job(gen):
    client, engine, root, _ = gen
    job = client.post(root + "/jobs", json=video_body()).json()
    engine.tick(dispatch=False)
    engine.step(job["id"])
    # 进程重启：新引擎实例，租约过期后接着查询、下载
    fresh = GenEngine(client.app.state.session_factory, client.app.state.settings)
    drive(client, fresh)
    assert client.get(root + f"/jobs/{job['id']}").json()["status"] == "ready"


def test_text_job_is_ready_when_created(gen):
    client, _, root, workspace = gen
    body = {
        "kind": "text",
        "model": "text-default",
        "params": {"prompt": "给这款杯子写一句卖点", "system": "你是文案"},
        "inputs": [{"role": "text", "text": "陶瓷杯，保温 6 小时"}],
        "source": {"kind": "tool", "id": "polish"},
    }
    job = client.post(root + "/jobs", json=body).json()
    assert job["status"] == "ready", job
    [asset] = job["output_assets"]
    assert asset["kind"] == "text" and asset["text"].startswith("（模拟）陶瓷杯")
    assert asset["thumb_url"] is None
    text = client.get(asset["url"])
    assert text.status_code == 200 and text.text == asset["text"]
    download = client.get(asset["url"] + "?download=true")
    assert download.headers["content-disposition"].startswith("attachment")
    assert job["credits_charged"] == 1
    assert account(client, workspace) == (999, 0)


def test_text_job_failure_returns_failed_and_refunds(gen, monkeypatch):
    client, _, root, workspace = gen

    def broken(*args, **kwargs):
        raise EcomVideoError("GEN_LLM_UNAVAILABLE", "AI 服务暂时不可用。")

    monkeypatch.setattr(gen_provider, "chat_text", broken)
    body = {"kind": "text", "model": "text-default", "params": {"prompt": "x"}}
    job = client.post(root + "/jobs", json=body).json()
    assert (job["status"], job["error_code"]) == ("failed", "GEN_LLM_UNAVAILABLE")
    assert account(client, workspace) == (1000, 0)


def test_image_jobs_make_assets_and_charge_per_success(gen, monkeypatch):
    client, engine, root, workspace = gen
    ref = upload(client, root)
    body = {
        "kind": "image",
        "model": "gpt-image-2",
        "params": {"prompt": "@图1 放在大理石台面上", "aspect": "1:1", "count": 2},
        "inputs": [{"role": "reference_image", "asset_id": ref["id"]}],
    }
    job = client.post(root + "/jobs", json=body).json()
    drive(client, engine)
    done = client.get(root + f"/jobs/{job['id']}").json()
    assert done["status"] == "ready" and len(done["output_assets"]) == 2
    meta = done["output_assets"][0]["meta"]
    assert (meta["width"], meta["height"]) == (960, 960)
    assert account(client, workspace) == (990, 0)

    seen = {}
    real = gen_provider.generate_images

    def one_of_three(settings, spec, **kwargs):
        seen.update(kwargs)
        results, _ = real(settings, spec, **{**kwargs, "count": 1})
        return results, EcomVideoError("GEN_IMAGE_REJECTED", "没有生成成功")

    monkeypatch.setattr(gen_provider, "generate_images", one_of_three)
    body["params"]["count"] = 3
    job = client.post(root + "/jobs", json=body).json()
    assert account(client, workspace) == (990, 15)
    drive(client, engine)
    partly = client.get(root + f"/jobs/{job['id']}").json()
    assert partly["status"] == "ready" and len(partly["outputs"]) == 1
    assert partly["credits_charged"] == 5
    assert account(client, workspace) == (985, 0)
    assert seen["prompt"] == "参考图1 放在大理石台面上"
    assert len(seen["references"]) == 1


def test_audio_is_mock_only(gen):
    client, engine, root, _ = gen
    body = {
        "kind": "audio",
        "model": "voice-basic",
        "params": {"seconds": 2, "prompt": "你好"},
    }
    job = client.post(root + "/jobs", json=body).json()
    drive(client, engine)
    done = client.get(root + f"/jobs/{job['id']}").json()
    assert done["status"] == "ready"
    meta = done["output_assets"][0]["meta"]
    assert meta["has_audio"] and 1.9 <= meta["seconds"] <= 2.1
    client.app.state.settings.ecom_video_mock = False
    try:
        catalog = client.get(root + "/catalog").json()["models"]
        assert not next(m for m in catalog if m["id"] == "voice-basic")["enabled"]
        response = client.post(root + "/jobs", json=body)
        assert response.json()["error"]["code"] == "GEN_MODEL_DISABLED"
    finally:
        client.app.state.settings.ecom_video_mock = True


def test_stale_text_job_is_failed_and_refunded(gen):
    client, engine, root, workspace = gen
    real = gen_engine.GenEngine.run_text
    gen_engine.GenEngine.run_text = lambda self, job_id: None  # 进程在调用中途退出
    try:
        body = {"kind": "text", "model": "text-default", "params": {"prompt": "x"}}
        job = client.post(root + "/jobs", json=body).json()
    finally:
        gen_engine.GenEngine.run_text = real
    assert job["status"] == "running"
    drive(client, engine, rounds=1)
    failed = client.get(root + f"/jobs/{job['id']}").json()
    assert failed["error_code"] == "GEN_INTERRUPTED"
    assert account(client, workspace) == (1000, 0)


# ------------------------------------------------------------------ batch query


def test_batch_query_by_ids_and_source(gen):
    client, _, root, _ = gen
    a = client.post(root + "/jobs", json=video_body()).json()["id"]
    b = client.post(
        root + "/jobs",
        json=video_body(source={"kind": "project", "id": "p2", "ref": "shot_1"}),
    ).json()["id"]
    by_ids = client.get(root + f"/jobs?ids={a},{b},job_unknown").json()
    assert {j["id"] for j in by_ids} == {a, b}
    by_source = client.get(root + "/jobs?source_kind=project&source_id=p2").json()
    assert [j["id"] for j in by_source] == [b]
    assert client.get(root + "/jobs?status=ready").json() == []
    too_many = ",".join(f"job_{i}" for i in range(101))
    response = client.get(root + f"/jobs?ids={too_many}")
    assert response.status_code == 400
    assert client.get(root + "/jobs/job_unknown").status_code == 404


# ------------------------------------------------------------------ assets


def test_asset_upload_range_thumb_list_and_delete(gen, tmp_path):
    client, _, root, workspace = gen
    clip = upload(client, root, "样片.mp4", mp4(tmp_path, seconds=2), "video/mp4")
    meta = clip["meta"]
    assert clip["kind"] == "video" and clip["origin"] == "upload"
    assert clip["name"] == "样片"
    assert (meta["width"], meta["height"], meta["has_audio"]) == (320, 568, True)
    assert 1.9 <= meta["seconds"] <= 2.2
    assert clip["url"] == f"{root}/assets/{clip['id']}/file"

    whole = client.get(clip["url"])
    assert whole.status_code == 200 and len(whole.content) == meta["bytes"]
    assert whole.headers["content-type"] == "video/mp4"
    assert whole.headers["accept-ranges"] == "bytes"
    part = client.get(clip["url"], headers={"Range": "bytes=100-199"})
    assert part.status_code == 206
    assert part.content == whole.content[100:200]
    assert part.headers["content-range"] == f"bytes 100-199/{meta['bytes']}"
    download = client.get(clip["url"] + "?download=true")
    assert download.headers["content-disposition"].startswith("attachment")
    thumb = client.get(clip["thumb_url"])
    assert thumb.status_code == 200 and thumb.content[:2] == b"\xff\xd8"

    image = upload(client, root)
    assert image["meta"]["width"] == 400 and image["meta"]["height"] == 600
    page = client.get(root + "/assets?limit=1").json()
    assert [a["id"] for a in page] == [image["id"]]
    rest = client.get(root + f"/assets?limit=5&before={image['id']}").json()
    assert [a["id"] for a in rest] == [clip["id"]]
    assert [a["id"] for a in client.get(root + "/assets?kind=video").json()] == [
        clip["id"]
    ]

    folder = Path(client.app.state.settings.video_media_dir) / "gen-assets" / workspace
    assert any(folder.iterdir())
    assert client.delete(root + f"/assets/{clip['id']}").status_code == 204
    assert client.get(root + f"/assets/{clip['id']}").status_code == 404
    assert not list(folder.glob(clip["id"] + "*"))


def test_asset_upload_refuses_bad_files(gen):
    client, _, root, _ = gen
    response = client.post(
        root + "/assets", files={"file": ("a.txt", b"hi", "text/plain")}
    )
    assert response.json()["error"]["code"] == "GEN_ASSET_TYPE"
    response = client.post(
        root + "/assets", files={"file": ("a.png", b"not an image", "image/png")}
    )
    assert response.json()["error"]["code"] == "GEN_ASSET_INVALID"
    response = client.post(
        root + "/assets", files={"file": ("a.png", b"", "image/png")}
    )
    assert response.json()["error"]["code"] == "GEN_ASSET_EMPTY"
    assert client.get(root + "/assets").json() == []


def test_disabled_service_and_other_users_are_refused(gen, tmp_path):
    client, _, root, _ = gen
    # 12-07 起全员开放，没有邮箱的身份仍拦
    other = FakeExternalAuthBackend(identity=verified_identity(email=""))
    settings = client.app.state.settings
    with TestClient(create_app(settings.model_copy(), other)) as stranger:
        assert stranger.get(root + "/catalog").status_code == 404
    client.app.state.settings.ecom_video_enabled = False
    try:
        assert client.get(root + "/catalog").status_code == 503
    finally:
        client.app.state.settings.ecom_video_enabled = True


# ------------------------------------------------------------------ first frame


def test_first_frame_is_cropped_when_close_and_padded_when_far(tmp_path):
    source = tmp_path / "tall.png"
    source.write_bytes(png(400, 600))  # 2:3：差太多，补白边
    out = fit_first_frame(source, "9:16", tmp_path / "a.jpg")
    with Image.open(out) as image:
        assert image.size == (720, 1280)
        assert min(image.getpixel((360, 10))) > 240  # 上方补的是白边
        assert image.getpixel((360, 640))[0] > 150  # 商品还在中间
    near = tmp_path / "near.png"
    near.write_bytes(png(560, 1000, color=(10, 120, 10)))  # 0.56：直接裁
    out = fit_first_frame(near, "9:16", tmp_path / "b.jpg")
    with Image.open(out) as image:
        assert image.size == (720, 1280)
        assert image.getpixel((360, 5))[1] > 90  # 没有补边


TEXT_REPLY = gen_provider.VideoState(
    "failed", "upstream_text_reply", "这个视频我没能生成出来。换个拍法我可以帮你做"
)


def answers(monkeypatch, *states):
    """The channel answers each status query with the next state (last repeats)."""
    queue = list(states)
    submits = []
    real = gen_provider.submit_video

    def submit(*args, **kwargs):
        submits.append(1)
        return real(*args, **kwargs)

    def result(*args, **kwargs):
        return queue.pop(0) if len(queue) > 1 else queue[0]

    monkeypatch.setattr(gen_provider, "video_result", result)
    monkeypatch.setattr(gen_provider, "submit_video", submit)
    return submits


def test_text_reply_refusal_is_resubmitted_and_charged_once(gen, monkeypatch):
    client, engine, root, workspace = gen
    submits = answers(monkeypatch, TEXT_REPLY, gen_provider.VideoState("done"))
    job = client.post(root + "/jobs", json=video_body()).json()
    drive(client, engine, rounds=6)
    done = client.get(root + f"/jobs/{job['id']}").json()
    assert done["status"] == "ready", done
    assert len(submits) == 2
    assert account(client, workspace) == (990, 0)
    assert ledger(client, workspace) == [("reserve", 0, 10), ("settle", -10, -10)]


def test_text_reply_three_times_fails_and_refunds(gen, monkeypatch):
    client, engine, root, workspace = gen
    submits = answers(monkeypatch, TEXT_REPLY)
    job = client.post(root + "/jobs", json=video_body()).json()
    drive(client, engine, rounds=10)
    failed = client.get(root + f"/jobs/{job['id']}").json()
    assert failed["status"] == "failed"
    assert "连续几次没有生成成功" in failed["error"]
    assert len(submits) == 3  # 第一次 + 自动重提 2 次
    assert account(client, workspace) == (1000, 0)


def test_other_channel_failures_are_not_resubmitted(gen, monkeypatch):
    client, engine, root, _ = gen
    submits = answers(
        monkeypatch, gen_provider.VideoState("failed", "content_violation", "违规")
    )
    job = client.post(root + "/jobs", json=video_body()).json()
    drive(client, engine)
    failed = client.get(root + f"/jobs/{job['id']}").json()
    assert failed["error_code"] == "GEN_GENERATION_FAILED" and len(submits) == 1


BUSY = gen_provider.SubmitBusy(
    "GEN_SUBMIT_BUSY", gen_provider.BUSY_MESSAGE, kind="gateway"
)
NO_LINE = gen_provider.SubmitBusy("GEN_SUBMIT_UNAVAILABLE", "连不上", kind="connect")


def submits_failing(monkeypatch, *errors):
    """The first submissions raise ``errors`` in turn, then they go through."""
    queue = list(errors)
    calls = []
    real = gen_provider.submit_video

    def submit(*args, **kwargs):
        calls.append(1)
        if queue:
            raise queue.pop(0)
        return real(*args, **kwargs)

    monkeypatch.setattr(gen_provider, "submit_video", submit)
    return calls


def test_busy_gateway_on_submit_is_resubmitted_later(gen, monkeypatch):
    client, engine, root, workspace = gen
    calls = submits_failing(monkeypatch, BUSY)
    job = client.post(root + "/jobs", json=video_body()).json()
    engine.tick(dispatch=False)
    engine.step(job["id"])  # 504：不判失败，等约 20 秒再提
    with client.app.state.session_factory() as session:
        row = session.get(GenJobRecord, job["id"])
        assert row.status == "running" and row.provider_task_id is None
        wait = (_aware(row.lease_until) - datetime.now(UTC)).total_seconds()
        assert 10 < wait <= 20
    drive(client, engine, rounds=8)
    done = client.get(root + f"/jobs/{job['id']}").json()
    assert done["status"] == "ready", done
    assert len(calls) == 2
    assert account(client, workspace) == (990, 0)
    assert ledger(client, workspace) == [("reserve", 0, 10), ("settle", -10, -10)]


def test_busy_gateway_three_times_fails_and_refunds(gen, monkeypatch):
    client, engine, root, workspace = gen
    calls = submits_failing(monkeypatch, BUSY, BUSY, BUSY, BUSY)
    job = client.post(root + "/jobs", json=video_body()).json()
    drive(client, engine, rounds=8)
    failed = client.get(root + f"/jobs/{job['id']}").json()
    assert failed["status"] == "failed"
    assert failed["error_code"] == "GEN_SUBMIT_BUSY"
    assert failed["error"] == gen_provider.BUSY_MESSAGE
    assert len(calls) == 3  # 第一次 + 自动重提 2 次
    assert account(client, workspace) == (1000, 0)


def test_no_connection_on_submit_is_resubmitted_only_once(gen, monkeypatch):
    client, engine, root, workspace = gen
    calls = submits_failing(monkeypatch, NO_LINE, NO_LINE)
    job = client.post(root + "/jobs", json=video_body()).json()
    drive(client, engine, rounds=8)
    failed = client.get(root + f"/jobs/{job['id']}").json()
    assert failed["status"] == "failed"
    assert failed["error_code"] == "GEN_SUBMIT_UNAVAILABLE"
    assert len(calls) == 2
    assert account(client, workspace) == (1000, 0)


# ------------------------------------------------- 模拟通道强制失败（给 E2 联调）


def mock_video(marker):
    return video_body(params={"prompt": f"杯子在木桌上 {marker}", "seconds": 5})


def get_job(client, root, job_id):
    return client.get(root + f"/jobs/{job_id}").json()


def test_mock_fail_marker_fails_the_clip_and_refunds(gen):
    client, engine, root, workspace = gen
    job = client.post(root + "/jobs", json=mock_video("[mock:fail]")).json()
    drive(client, engine)
    failed = get_job(client, root, job["id"])
    assert failed["status"] == "failed"
    assert failed["error"] == "这条视频没有生成成功，积分已退回，可以改一下描述再试。"
    assert failed["auto_retries"] == 0
    assert account(client, workspace) == (1000, 0)


def test_mock_text_reply_marker_retries_twice_then_fails(gen):
    client, engine, root, workspace = gen
    job = client.post(root + "/jobs", json=mock_video("[mock:text_reply]")).json()
    drive(client, engine, rounds=2)  # 提交 → 查询：文字回复 → 自动重提
    mid = get_job(client, root, job["id"])
    assert mid["status"] == "running" and mid["stage"] == "submitting"
    assert mid["auto_retries"] == 1
    assert account(client, workspace) == (1000, 10)  # 仍是那一笔预扣
    drive(client, engine, rounds=8)
    failed = get_job(client, root, job["id"])
    assert failed["status"] == "failed" and failed["auto_retries"] == 2
    assert "连续几次没有生成成功" in failed["error"]
    assert account(client, workspace) == (1000, 0)
    assert ledger(client, workspace) == [("reserve", 0, 10), ("release", 0, -10)]


def test_mock_busy_marker_takes_the_gateway_retry_path(gen):
    client, engine, root, workspace = gen
    job = client.post(root + "/jobs", json=mock_video("[mock:busy]")).json()
    engine.tick(dispatch=False)
    engine.step(job["id"])
    mid = get_job(client, root, job["id"])
    assert mid["status"] == "running" and mid["stage"] == "submitting"
    assert mid["auto_retries"] == 1
    drive(client, engine, rounds=6)
    failed = get_job(client, root, job["id"])
    assert failed["status"] == "failed" and failed["error_code"] == "GEN_SUBMIT_BUSY"
    assert failed["error"] == gen_provider.BUSY_MESSAGE
    assert failed["auto_retries"] == 2
    assert account(client, workspace) == (1000, 0)


def test_mock_fail_marker_fails_images_and_refunds(gen):
    client, engine, root, workspace = gen
    body = {
        "kind": "image",
        "model": "gpt-image-2",
        "params": {"prompt": "台灯 [mock:fail]", "count": 2},
    }
    job = client.post(root + "/jobs", json=body).json()
    drive(client, engine)
    failed = get_job(client, root, job["id"])
    assert failed["status"] == "failed"
    assert failed["error"] == "图片没有生成成功，可以改一下描述再试。"
    assert account(client, workspace) == (1000, 0)


def test_markers_mean_nothing_on_the_real_channel(gen, monkeypatch):
    client, *_ = gen
    settings = client.app.state.settings.model_copy(update={"ecom_video_mock": False})

    class Answer:
        status_code = 200
        text = '{"id": "task_real"}'

        def json(self):
            return {"id": "task_real"}

    monkeypatch.setattr(gen_provider, "_gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(gen_provider.httpx, "post", lambda *a, **k: Answer())
    task = gen_provider.submit_video(
        settings,
        gen_catalog.MODEL_IDS["muse-video"],
        prompt="杯子 [mock:busy] [mock:fail]",
        seconds=5,
        aspect="9:16",
        resolution="720p",
        first_frame=None,
    )
    assert task == "task_real"
