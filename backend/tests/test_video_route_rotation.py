"""通道轮换：muse-video 主通道（yy）没受理时换无夜 Muse，计价和用户看到的时长不变。"""

import json
import re
import subprocess

import httpx
import pytest
from pydantic import SecretStr

from app import ecom_video_pipeline as pipeline
from app import ecom_video_provider as legacy
from app import gen_catalog, gen_provider
from app.ecom_video_engine import EcomVideoEngine
from app.ecom_video_models import EcomVideoShotRecord
from app.gen_models import GenJobRecord
from tests.test_ecom_video_scenarios import _create, ecom  # noqa: F401
from tests.test_gen_project_billing import holds, project_of
from tests.test_gen_project_billing import set_balance as set_project_balance
from tests.test_gen_routes import (  # noqa: F401
    FFMPEG,
    drive,
    external_settings,
    gen,
    mp4,
    video_body,
)

MAIN = "https://yy.test"
WUYE = "https://wuye.test"
MUSE = gen_catalog.MODEL_IDS["muse-video"]
FRAME_URL = "https://cdn.test/frame.jpg"


def channel_settings(tmp_path, *, order="main,wuye", wuye_key="wk"):
    return external_settings(tmp_path).model_copy(
        update={
            "ecom_video_enabled": True,
            "ecom_video_mock": False,
            "ecom_video_base_url": MAIN,
            "ecom_video_api_key": SecretStr("mk"),
            "ecom_video_wuye_base_url": WUYE,
            "ecom_video_wuye_api_key": SecretStr(wuye_key),
            "ecom_video_route_order": order,
            "video_editing_ffmpeg": FFMPEG,
        }
    )


class Answer:
    def __init__(self, status, body):
        self.status_code = status
        self.body = body
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        if isinstance(self.body, str):
            raise ValueError
        return self.body


NO_CHANNEL = Answer(
    503,
    {"error": {"code": "model_not_found", "message": "No available channel for x"}},
)
ACCEPTED = {"id": "task_w", "status": "queued"}


class Channels:
    """Fake ``httpx.post``: one canned answer (or exception) per base URL."""

    def __init__(self, main, wuye=None):
        self.answers = {MAIN: main, WUYE: wuye or Answer(200, ACCEPTED)}
        self.calls = []

    def __call__(self, url, **kwargs):
        base = MAIN if url.startswith(MAIN) else WUYE
        self.calls.append((base, kwargs))
        answer = self.answers[base]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def bases(self):
        return [base for base, _ in self.calls]


def frame(tmp_path):
    path = tmp_path / "frame.jpg"
    path.write_bytes(b"\xff\xd8\xff" + b"0" * 64)
    return path


def submit_ecom(tmp_path, monkeypatch, posted, *, url=FRAME_URL, **settings):
    monkeypatch.setattr(legacy.httpx, "post", posted)
    return legacy.submit_clip(
        channel_settings(tmp_path, **settings),
        model="muse-video",
        prompt="杯子在木桌上",
        seconds=5,
        aspect="9:16",
        resolution="720p",
        first_frame=(frame(tmp_path), url),
    )


# ------------------------------------------------------------------ 顺序


def test_routes_follow_the_configured_order(tmp_path):
    first = (frame(tmp_path), FRAME_URL)

    def plan(order="main,wuye", **kwargs):
        options = {"seconds": 5, "aspect": "9:16", "first": first}
        options.update(kwargs)
        extra = options.pop("extra_inputs", False)
        settings = channel_settings(tmp_path, order=order)
        if options.pop("no_key", False):
            settings = channel_settings(tmp_path, order=order, wuye_key="")
        routes = legacy.plan_routes(settings, MUSE, extra_inputs=extra, **options)
        return [route.id for route in routes]

    assert plan() == ["muse-video", "Muse-15秒"]
    assert plan("wuye,main") == ["Muse-15秒", "muse-video"]
    assert plan(" WUYE , main ,wuye") == ["Muse-15秒", "muse-video"]
    assert plan("main") == ["muse-video"]  # 只写 main = 关掉轮换
    assert plan("") == ["muse-video"]
    assert plan(seconds=10) == ["muse-video", "Muse-15秒"]
    # 不换线的情况：无夜没配密钥、画幅无夜没有、首帧没有公网地址、带了别的素材
    assert plan(no_key=True) == ["muse-video"]
    assert plan(aspect="1:1") == ["muse-video"]
    assert plan(first=(first[0], None)) == ["muse-video"]
    assert plan(extra_inputs=True) == ["muse-video"]
    assert plan(first=None) == ["muse-video", "Muse-15秒"]  # 纯文字也能换
    # 没登记备用线路的型号照旧只走自己的通道
    other = gen_catalog.MODEL_IDS["seedance-2.0-mini"]
    settings = channel_settings(tmp_path)
    routes = legacy.plan_routes(
        settings, other, seconds=5, aspect="9:16", first=first, extra_inputs=False
    )
    assert routes == [other]


def test_backups_are_registered_on_another_channel():
    for spec in gen_catalog.MODELS:
        for backup_id in spec.backups:
            backup = gen_catalog.MODEL_IDS[backup_id]
            assert backup.kind == spec.kind == "video"
            assert backup.channel != spec.channel
            assert backup.channel in legacy.BACKUP_CHANNELS
            # 备用型号不进启用清单：用户看到的型号不变
            assert backup_id not in gen_catalog.DEFAULT_ENABLED_VIDEO
    assert MUSE.backups[0] == "Muse-15秒"


# ------------------------------------------------------------------ 换线


def test_no_channel_on_main_switches_to_wuye_at_once(tmp_path, monkeypatch):
    posted = Channels(NO_CHANNEL)
    submitted = submit_ecom(tmp_path, monkeypatch, posted)
    assert posted.bases() == [MAIN, WUYE]
    assert submitted.task_id == "wuye:task_w"
    assert submitted.seconds == 5  # 镜头仍记所选时长：合成、配音、计价都按它
    body = posted.calls[1][1]["json"]
    assert body == {
        "model": "Muse-15秒",
        "prompt": "以参考图1作为视频首帧。杯子在木桌上",
        "duration": 15,
        "ratio": "9:16",
        "resolution": "720p",
        "referenceImages": [FRAME_URL],
    }
    assert posted.calls[1][1]["headers"] == {"Authorization": "Bearer wk"}


@pytest.mark.parametrize(
    "answer",
    [
        NO_CHANNEL,
        Answer(429, {"error": {"message": "rate limited"}}),
        Answer(500, "internal error"),
        Answer(502, "bad gateway"),
        Answer(504, "gateway timeout"),
        Answer(400, {"error": {"code": "model_temporarily_unavailable"}}),
        Answer(403, {"error": {"code": "insufficient_user_quota"}}),
        Answer(400, {"error": {"code": "upstream_session_expired"}}),
        httpx.ConnectError("refused"),
        httpx.ConnectTimeout("connect timeout"),
    ],
)
def test_every_kind_of_not_accepted_switches(tmp_path, monkeypatch, answer):
    posted = Channels(answer)
    assert submit_ecom(tmp_path, monkeypatch, posted).task_id == "wuye:task_w"
    assert posted.bases() == [MAIN, WUYE]


def test_accepted_or_clearly_refused_does_not_switch(tmp_path, monkeypatch):
    # 主通道受理：只发一次
    posted = Channels(Answer(200, {"id": "main_1"}))
    assert submit_ecom(tmp_path, monkeypatch, posted).task_id == "main_1"
    assert posted.bases() == [MAIN]
    # 读超时：请求可能已经到了通道（可能已建任务），不换线，照旧交给引擎重发
    posted = Channels(httpx.ReadTimeout("slow"))
    with pytest.raises(legacy.SubmitBusy) as caught:
        submit_ecom(tmp_path, monkeypatch, posted)
    assert caught.value.kind == "connect" and caught.value.sent
    assert posted.bases() == [MAIN]
    # 明确拒绝（参数、审核之类）：换线也一样，不换
    posted = Channels(Answer(400, {"error": {"message": "invalid prompt"}}))
    with pytest.raises(legacy.EcomVideoError) as refused:
        submit_ecom(tmp_path, monkeypatch, posted)
    assert refused.value.code == "ECOM_VIDEO_SUBMIT_REJECTED"
    assert posted.bases() == [MAIN]


def test_first_frame_without_url_stays_on_main(tmp_path, monkeypatch):
    posted = Channels(NO_CHANNEL)
    with pytest.raises(legacy.EcomVideoError) as caught:
        submit_ecom(tmp_path, monkeypatch, posted, url=None)
    assert caught.value.code == "ECOM_VIDEO_MODEL_UNAVAILABLE"
    assert posted.bases() == [MAIN]


def test_wuye_first_when_configured(tmp_path, monkeypatch):
    posted = Channels(Answer(200, {"id": "main_1"}))
    task = submit_ecom(tmp_path, monkeypatch, posted, order="wuye,main").task_id
    assert task == "wuye:task_w" and posted.bases() == [WUYE]
    posted = Channels(Answer(200, {"id": "main_1"}), NO_CHANNEL)
    task = submit_ecom(tmp_path, monkeypatch, posted, order="wuye,main").task_id
    assert task == "main_1" and posted.bases() == [WUYE, MAIN]


# ------------------------------------------------------------------ 两条都不行


def test_both_lines_unavailable_is_one_friendly_error(tmp_path, monkeypatch):
    posted = Channels(NO_CHANNEL, NO_CHANNEL)
    with pytest.raises(legacy.EcomVideoError) as caught:
        submit_ecom(tmp_path, monkeypatch, posted)
    assert not isinstance(caught.value, legacy.SubmitBusy)
    assert caught.value.code == "ECOM_VIDEO_MODEL_UNAVAILABLE"
    assert caught.value.message == "Muse 的生成线路暂时都不可用，请稍后再试。"
    assert "无夜" not in caught.value.message and "yy" not in caught.value.message
    assert posted.bases() == [MAIN, WUYE]


def test_a_busy_line_means_resubmit_later(tmp_path, monkeypatch):
    # 主通道没渠道、无夜忙：交给引擎等一会儿自动重提（重提时再从主通道试）
    posted = Channels(NO_CHANNEL, Answer(503, "busy"))
    with pytest.raises(legacy.SubmitBusy) as caught:
        submit_ecom(tmp_path, monkeypatch, posted)
    assert caught.value.code == "ECOM_VIDEO_SUBMIT_BUSY"
    assert caught.value.kind == "gateway"
    # 主通道连不上、无夜明确拒绝：主通道那条「连不上」照旧交给引擎重发
    posted = Channels(httpx.ConnectError("x"), Answer(400, "bad"))
    with pytest.raises(legacy.SubmitBusy) as caught:
        submit_ecom(tmp_path, monkeypatch, posted)
    assert caught.value.kind == "connect" and not caught.value.sent


def test_main_quota_and_wuye_down_keeps_the_quota_error(tmp_path, monkeypatch):
    quota = Answer(403, {"error": {"code": "insufficient_user_quota"}})
    posted = Channels(quota, NO_CHANNEL)
    with pytest.raises(legacy.ChannelQuota) as caught:
        submit_ecom(tmp_path, monkeypatch, posted)
    assert caught.value.code == legacy.QUOTA_CODE


def test_generation_base_rotates_too(tmp_path, monkeypatch):
    settings = channel_settings(tmp_path)
    posted = Channels(NO_CHANNEL)
    monkeypatch.setattr(gen_provider.httpx, "post", posted)
    task = gen_provider.submit_video(
        settings,
        MUSE,
        prompt="杯子",
        seconds=6,
        aspect="16:9",
        resolution="720p",
        first_frame=frame(tmp_path),
        first_frame_url=FRAME_URL,
    )
    assert task == "wuye:task_w" and posted.bases() == [MAIN, WUYE]
    body = posted.calls[1][1]["json"]
    assert body["duration"] == 15 and body["ratio"] == "16:9"
    assert body["referenceImages"] == [FRAME_URL]
    # 主通道上仍按 data URI 传首帧（地址只给备用线路用）
    assert posted.calls[0][1]["json"]["input_reference"].startswith("data:image/")

    posted = Channels(NO_CHANNEL, NO_CHANNEL)
    monkeypatch.setattr(gen_provider.httpx, "post", posted)
    with pytest.raises(legacy.EcomVideoError) as caught:
        gen_provider.submit_video(
            settings,
            MUSE,
            prompt="杯子",
            seconds=5,
            aspect="9:16",
            resolution="720p",
            first_frame=None,
        )
    assert caught.value.code == "GEN_MODEL_UNAVAILABLE"
    assert "都不可用" in caught.value.message


# ------------------------------------------------------------------ 查询、下载


def duration(path):
    probe = subprocess.run([FFMPEG, "-i", str(path)], capture_output=True, text=True)
    hours, minutes, seconds = re.search(
        r"Duration: (\d+):(\d+):([\d.]+)", probe.stderr
    ).groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def test_backup_tasks_are_polled_and_downloaded_on_their_channel(tmp_path, monkeypatch):
    settings = channel_settings(tmp_path)
    asked = []

    def fake_get(url, **kwargs):
        asked.append((url, kwargs["headers"]))
        return Answer(200, {"status": "completed"})

    long_clip = mp4(tmp_path, seconds=15)
    fetched = []

    def fake_stream(url, headers, partial):
        fetched.append((url, headers))
        partial.write_bytes(long_clip)

    monkeypatch.setattr(legacy.httpx, "get", fake_get)
    monkeypatch.setattr(legacy, "stream_to_file", fake_stream)
    assert legacy.video_result(settings, "wuye:task_w", "muse-video").state == "done"
    assert gen_provider.video_result(settings, MUSE, "wuye:task_w").state == "done"
    assert [url for url, _ in asked] == [WUYE + "/v1/videos/task_w"] * 2
    assert all(headers["Authorization"] == "Bearer wk" for _, headers in asked)
    # 主通道的老任务编号照旧
    legacy.video_result(settings, "video_123", "muse-video")
    assert asked[-1][0] == MAIN + "/v1/videos/video_123"

    target = tmp_path / "clip-a.mp4"
    legacy.download_video(
        settings, "wuye:task_w", target, seconds=5, model="muse-video"
    )
    assert fetched[-1][0] == WUYE + "/v1/videos/task_w/content"
    assert abs(duration(target) - 5) < 0.3  # 15 秒整段裁回所选的 5 秒

    other = tmp_path / "clip-b.mp4"
    gen_provider.download_video(settings, MUSE, "wuye:task_w", other, seconds=6)
    assert abs(duration(other) - 6) < 0.3


def test_task_ids_keep_the_channel():
    assert legacy.task_channel("wuye:task_w") == ("wuye", "task_w")
    assert legacy.task_channel("task_w") == (None, "task_w")
    assert legacy.task_channel("main:abc") == (None, "main:abc")
    assert legacy.task_channel("wuye:") == (None, "wuye:")


# ------------------------------------------------------------------ 计价不变


def test_switched_job_is_charged_like_muse_and_records_the_channel(
    gen,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    client, engine, root, workspace = gen
    quoted = client.post(root + "/quote", json=video_body()).json()["credits"]
    job = client.post(root + "/jobs", json=video_body()).json()
    assert job["credits_reserved"] == quoted == 25

    wired = channel_settings(tmp_path)
    engine.settings = client.app.state.settings.model_copy(
        update={
            name: getattr(wired, name)
            for name in (
                "ecom_video_mock",
                "ecom_video_base_url",
                "ecom_video_api_key",
                "ecom_video_wuye_base_url",
                "ecom_video_wuye_api_key",
                "ecom_video_route_order",
            )
        }
    )
    posted = Channels(NO_CHANNEL)
    long_clip = mp4(tmp_path, seconds=15)
    monkeypatch.setattr(legacy.httpx, "post", posted)
    monkeypatch.setattr(
        legacy.httpx, "get", lambda url, **k: Answer(200, {"status": "completed"})
    )
    monkeypatch.setattr(
        legacy, "stream_to_file", lambda url, h, partial: partial.write_bytes(long_clip)
    )
    drive(client, engine)
    done = client.get(root + f"/jobs/{job['id']}").json()
    assert done["status"] == "ready", done
    assert done["credits_charged"] == 25  # 和主通道出片一样按 Muse 5 秒扣
    assert posted.bases() == [MAIN, WUYE]
    with client.app.state.session_factory() as session:
        row = session.get(GenJobRecord, job["id"])
        assert row.provider_task_id == "wuye:task_w"  # 对账：任务记录里带通道


def test_project_shot_switches_but_keeps_its_length_and_price(
    ecom,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    client, root, app, *_ = ecom
    set_project_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    shot_id = project["shots"][0]["id"]
    with app.state.session_factory() as session:
        row = session.get(EcomVideoShotRecord, shot_id)
        row.image_url = FRAME_URL  # 托管线路出的首帧带公网地址
        seconds, model = int(row.seconds), row.video_model
        session.commit()
    [(action, status, _)] = holds(app)
    assert (action, status, model) == ("gen_video", "active", "muse-video")

    wired = channel_settings(tmp_path)
    settings = app.state.settings.model_copy(
        update={
            name: getattr(wired, name)
            for name in (
                "ecom_video_mock",
                "ecom_video_base_url",
                "ecom_video_api_key",
                "ecom_video_wuye_base_url",
                "ecom_video_wuye_api_key",
                "ecom_video_route_order",
            )
        }
    )
    posted = Channels(NO_CHANNEL)
    long_clip = mp4(tmp_path, seconds=15)
    monkeypatch.setattr(legacy.httpx, "post", posted)
    monkeypatch.setattr(
        legacy.httpx, "get", lambda url, **k: Answer(200, {"status": "completed"})
    )
    monkeypatch.setattr(
        legacy, "stream_to_file", lambda url, h, partial: partial.write_bytes(long_clip)
    )
    engine = EcomVideoEngine(app.state.session_factory, settings)
    engine.step(shot_id)  # 主通道没渠道 → 无夜受理
    with app.state.session_factory() as session:
        row = session.get(EcomVideoShotRecord, shot_id)
        assert row.video_task_id == "wuye:task_w"  # 对账：镜头记录里带通道
        assert int(row.seconds) == seconds
        row.video_lease_until = None
        session.commit()
    assert posted.bases() == [MAIN, WUYE]
    assert posted.calls[1][1]["json"]["referenceImages"] == [FRAME_URL]
    engine.step(shot_id)  # 出片、下载、裁回所选时长
    shot = project_of(client, root, project["id"])["shots"][0]
    assert shot["video_status"] == "ready", shot
    assert shot["seconds"] == seconds
    with app.state.session_factory() as session:
        name = session.get(EcomVideoShotRecord, shot_id).video_file
    made = pipeline.project_dir(settings, project["id"]) / name
    assert abs(duration(made) - seconds) < 0.3
    # 扣费和主通道出片一样：Muse 每秒 5 积分 × 所选秒数（不是无夜的 15 秒）
    charged = MUSE.credits.per_second * seconds
    assert holds(app) == [("gen_video", "settled", charged)]
