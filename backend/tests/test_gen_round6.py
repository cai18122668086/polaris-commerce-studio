"""第六轮：12-02 手持讲解小样暴露的四个底座问题。

1. 竖屏/横屏出图尺寸和视频画幅同比例，公网地址留得住；
2. 图片按文件头判断类型（存图、data URI、表单文件）；
3. 提交秒数不再悄悄取整：能拿到实际提交的秒数，另有「不短于所需」的取法；
4. 通道偶发拒绝（提交时的文字回复式拒绝、生图被拒）自动重发。
"""

import io

import pytest
from PIL import Image

from app import ecom_video_provider as legacy
from app import gen_assets, gen_catalog, gen_provider
from app.ecom_video_engine import EcomVideoEngine
from app.ecom_video_models import EcomVideoShotRecord
from app.gen_models import GenAssetRecord
from tests.test_auth_external import external_settings
from tests.test_ecom_video_scenarios import _create, ecom  # noqa: F401
from tests.test_gen_project_billing import account as project_account
from tests.test_gen_project_billing import busy_submits, holds, project_of
from tests.test_gen_project_billing import set_balance as set_project_balance
from tests.test_gen_routes import (  # noqa: F401
    account,
    drive,
    gen,
    ledger,
    submits_failing,
    upload,
    video_body,
)


def picture(width, height, fmt="PNG"):
    out = io.BytesIO()
    Image.new("RGB", (width, height), (200, 180, 160)).save(out, fmt)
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
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def real_settings(tmp_path):
    return external_settings(tmp_path).model_copy(
        update={"ecom_video_mock": False, "ecom_video_enabled": True}
    )


@pytest.fixture
def no_sleep(monkeypatch):
    naps = []
    monkeypatch.setattr(legacy.time, "sleep", naps.append)
    return naps


# ------------------------------------------------------------------ 1 出图尺寸


def ratio(size):
    width, height = (int(part) for part in size.split("x"))
    return width / height


def test_frame_sizes_have_exactly_the_video_aspect():
    for aspect, (width, height) in legacy.ASPECTS.items():
        assert ratio(legacy.IMAGE_SIZES[aspect]) == width / height, aspect
    for aspect in gen_catalog.VIDEO_ASPECTS:
        wanted = gen_catalog.ASPECTS[aspect]
        assert (
            ratio(gen_provider.IMAGE_SIZES[aspect])
            == wanted["width"] / wanted["height"]
        ), aspect
    assert legacy.IMAGE_SIZES["9:16"] == "864x1536"  # 12-02 实测能出的尺寸
    # 没实测过自定义尺寸的线路仍要原来的尺寸
    assert legacy.image_size("9:16", "nano-banana-2.1-adx3") == "1024x1536"
    spec = gen_catalog.MODEL_IDS["nano-banana-2.1"]
    assert gen_provider.image_size(spec, "16:9") == "1536x1024"
    assert gen_provider.image_size(gen_catalog.MODEL_IDS["gpt-image-2"], "3:4") == (
        "1024x1536"
    )


def test_storyboard_image_asks_for_the_video_aspect_and_keeps_the_url(
    monkeypatch, tmp_path, no_sleep
):
    product = tmp_path / "product.png"
    product.write_bytes(picture(300, 300))
    raw = picture(864, 1536)
    channel = Channel(Answer(body={"data": [{"url": "https://cdn/frame.png"}]}))
    monkeypatch.setattr(legacy, "gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(legacy.httpx, "post", channel)
    monkeypatch.setattr(legacy.httpx, "get", lambda *a, **k: Answer(content=raw))
    data, url = legacy.storyboard_image(
        real_settings(tmp_path), "手拿着杯子", [product], "9:16", "gpt-image-2"
    )
    assert channel.calls[0]["data"]["size"] == "864x1536"
    assert channel.calls[0]["data"]["model"] == "gpt-image-2-r2"
    assert (data, url) == (raw, "https://cdn/frame.png")
    # 出来的图就是 9:16：项目流程裁成 720x1280 只是等比缩小，地址指向同一画面
    assert gen_assets.same_aspect(_stored(tmp_path, data), "9:16")

    legacy.storyboard_image(
        real_settings(tmp_path), "横屏", [product], "16:9", "nano-banana-2.1-adx3"
    )
    assert channel.calls[1]["data"]["size"] == "1536x1024"


def _stored(tmp_path, data):
    path = tmp_path / f"stored{legacy.image_suffix(data)}"
    path.write_bytes(data)
    return path


def test_generated_frame_keeps_its_public_url_unless_it_was_cropped(
    monkeypatch, tmp_path
):
    spec = gen_catalog.MODEL_IDS["gpt-image-2"]
    exact, old = picture(864, 1536), picture(1024, 1536)
    queue = [(exact, "https://cdn/a.png"), (old, "https://cdn/b.png")]
    sizes = []

    def one(settings, spec, prompt, aspect, references):
        sizes.append(gen_provider.image_size(spec, aspect))
        return queue.pop(0)

    monkeypatch.setattr(gen_provider, "_one_image", one)
    results, error = gen_provider.generate_images(
        real_settings(tmp_path),
        spec,
        prompt="首帧",
        aspect="9:16",
        references=[],
        count=2,
    )
    assert error is None and sizes == ["864x1536", "864x1536"]
    # 尺寸对：原图原样留下，地址可直接给只收地址的视频型号
    assert results[0] == (exact, "https://cdn/a.png")
    # 线路没按要的尺寸出（2:3）：裁成 9:16，托管的那张不是裁后的，地址不再用
    cropped, url = results[1]
    assert url is None
    with Image.open(io.BytesIO(cropped)) as image:
        assert abs(image.width / image.height - 9 / 16) < 0.01


def test_base_image_request_carries_the_exact_size(monkeypatch, tmp_path, no_sleep):
    channel = Channel(Answer(body={"data": [{"url": "https://cdn/a.png"}]}))
    monkeypatch.setattr(gen_provider, "_gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(gen_provider.httpx, "post", channel)
    monkeypatch.setattr(gen_provider, "_fetch", lambda url: b"img")
    spec = gen_catalog.MODEL_IDS["gpt-image-2"]
    for aspect in ("9:16", "16:9"):
        gen_provider._one_image(real_settings(tmp_path), spec, "p", aspect, [])
    assert [call["json"]["size"] for call in channel.calls] == ["864x1536", "1536x864"]


# ------------------------------------------------------------------ 2 文件类型


@pytest.mark.parametrize(
    ("fmt", "mime", "suffix"),
    [("JPEG", "image/jpeg", ".jpg"), ("PNG", "image/png", ".png")]
    + [("WEBP", "image/webp", ".webp")],
)
def test_image_type_comes_from_the_content(tmp_path, fmt, mime, suffix):
    data = picture(64, 96, fmt)
    assert legacy.image_type(data) == mime
    assert legacy.image_suffix(data) == suffix
    wrong = tmp_path / "frame-0.png"  # 小样脚本就是这样存的
    wrong.write_bytes(data)
    assert legacy.media_type(wrong) == mime
    assert legacy.data_uri(wrong).startswith(f"data:{mime};base64,")
    assert legacy.media_data_uri(wrong).startswith(f"data:{mime};base64,")
    assert legacy.upload_name(wrong) == "frame-0" + suffix


def test_other_media_keep_their_suffix_type(tmp_path):
    clip = tmp_path / "c.mp4"
    clip.write_bytes(b"not really a clip")
    assert legacy.media_type(clip) == "video/mp4"
    assert legacy.upload_name(clip) == "c.mp4"
    assert legacy.image_type(b"") is None and legacy.image_suffix(b"??") == ".png"
    jpeg = tmp_path / "a.jpeg"
    jpeg.write_bytes(picture(8, 8, "JPEG"))
    assert legacy.upload_name(jpeg) == "a.jpeg"  # 本来就对的不改名


def test_first_frame_is_submitted_under_its_real_type(monkeypatch, tmp_path):
    frame = tmp_path / "frame.png"
    frame.write_bytes(picture(72, 128, "WEBP"))
    channel = Channel(Answer(body={"id": "task_1"}))
    monkeypatch.setattr(legacy, "video_gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(legacy.httpx, "post", channel)
    legacy.submit_video(
        real_settings(tmp_path),
        model="muse-video",
        prompt="p",
        seconds=5,
        aspect="9:16",
        resolution="720p",
        first_frame=(frame, None),
    )
    sent = channel.calls[0]["json"]["input_reference"]
    assert sent.startswith("data:image/webp;base64,")

    # 底座：主通道 data URI、无夜表单文件，都按内容声明类型
    monkeypatch.setattr(gen_provider, "_gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(gen_provider.httpx, "post", channel)
    for model in ("muse-video", "Muse-15秒"):
        gen_provider.submit_video(
            real_settings(tmp_path),
            gen_catalog.MODEL_IDS[model],
            prompt="p",
            seconds=gen_catalog.MODEL_IDS[model].default_seconds,
            aspect="9:16",
            resolution="720p",
            first_frame=frame,
            first_frame_url=None,
        )
    assert channel.calls[1]["json"]["input_reference"].startswith("data:image/webp;")
    [(field, (name, _, mime))] = channel.calls[2]["files"]
    assert (field, name, mime) == ("referenceImages", "frame.webp", "image/webp")


def test_uploaded_image_is_stored_under_its_real_suffix(gen):  # noqa: F811
    client, _, root, _ = gen
    asset = upload(client, root, name="首帧.png", data=picture(90, 160, "WEBP"))
    plain = upload(client, root, name="商品.png")
    with client.app.state.session_factory() as session:
        assert session.get(GenAssetRecord, asset["id"]).file.endswith(".webp")
        assert session.get(GenAssetRecord, plain["id"]).file.endswith(".png")
    assert (asset["meta"]["width"], asset["meta"]["height"]) == (90, 160)


# ------------------------------------------------------------------ 3 秒数


def test_seconds_helpers_say_what_is_submitted():
    muse = gen_catalog.MODEL_IDS["muse-video"]  # 3、4、5、6、8、10
    assert gen_catalog.nearest_seconds(muse, 7) == 6  # 会变短：调用方要知道
    assert gen_catalog.nearest_seconds(muse, 9) == 8
    assert gen_catalog.nearest_seconds(muse, 30) == 10
    # 按配音切镜用这个：不短于所需时长的最小档位
    assert gen_catalog.seconds_at_least(muse, 7) == 8
    assert gen_catalog.seconds_at_least(muse, 6.2) == 8
    assert gen_catalog.seconds_at_least(muse, 6) == 6
    assert gen_catalog.seconds_at_least(muse, 1.5) == 3
    assert gen_catalog.seconds_at_least(muse, 10.4) is None  # 太长：要拆镜头
    long = gen_catalog.MODEL_IDS["Muse-30秒"]
    assert gen_catalog.seconds_at_least(long, 12) == 30
    # 项目流程按上游 id 取
    assert legacy.submit_seconds("muse-video", 7) == 6
    assert legacy.seconds_at_least("muse-video", 7) == 8
    assert legacy.seconds_at_least("Muse-15秒", 20) is None
    for call in (legacy.submit_seconds, legacy.seconds_at_least):
        with pytest.raises(legacy.EcomVideoError) as unknown:
            call("no-such-model", 5)
        assert unknown.value.code == "ECOM_VIDEO_MODEL_UNKNOWN"


def test_submit_clip_returns_the_seconds_really_sent(monkeypatch, tmp_path, caplog):
    args = dict(model="muse-video", prompt="p", aspect="9:16", resolution="720p")
    mock = external_settings(tmp_path).model_copy(
        update={"ecom_video_mock": True, "ecom_video_enabled": True}
    )
    sent = legacy.submit_clip(mock, seconds=7, **args)
    assert sent.seconds == 6 and sent.task_id.startswith(legacy.MOCK_PREFIX)
    assert "seconds snapped" in caplog.text  # 取整留了记录
    assert legacy.submit_clip(mock, seconds=8, **args).seconds == 8

    channel = Channel(Answer(body={"id": "task_9"}))
    monkeypatch.setattr(legacy, "video_gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(legacy.httpx, "post", channel)
    real = legacy.submit_clip(real_settings(tmp_path), seconds=7, **args)
    assert (real.task_id, real.seconds) == ("task_9", 6)
    assert channel.calls[0]["json"]["seconds"] == "6"
    # 老接口照旧只回任务编号
    assert legacy.submit_video(real_settings(tmp_path), seconds=5, **args) == "task_9"


def test_base_job_never_rounds_seconds(gen):  # noqa: F811
    client, _, root, _ = gen
    body = video_body()
    body["params"]["seconds"] = 7
    refused = client.post(root + "/jobs", json=body)
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "GEN_PARAM_UNSUPPORTED"


def test_project_shot_records_the_seconds_really_submitted(ecom, monkeypatch):  # noqa: F811
    client, root, app, *_ = ecom
    set_project_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    shot_id = project["shots"][0]["id"]
    with app.state.session_factory() as session:
        session.get(EcomVideoShotRecord, shot_id).seconds = 9  # 型号没有 9 秒
        session.commit()
    asked = []
    real = legacy.submit_video

    def submit(*args, **kwargs):
        asked.append(kwargs["seconds"])
        return real(*args, **kwargs)

    monkeypatch.setattr(legacy, "submit_video", submit)
    EcomVideoEngine(app.state.session_factory, app.state.settings).step(shot_id)
    assert asked == [8]
    shot = project_of(client, root, project["id"])["shots"][0]
    assert shot["seconds"] == 8  # 调用方（合成、配音）读到的是实际提交的秒数
    assert shot["video_status"] == "running"


# ------------------------------------------------------------------ 4 偶发拒绝

TEXT_REPLY_BODY = (
    '{"error":{"code":"upstream_text_reply","message":"Sorry, this service is '
    'not available in your region."}}'
)


def test_text_reply_on_submit_is_a_resubmittable_refusal(monkeypatch, tmp_path):
    refused = Channel(Answer(400, text=TEXT_REPLY_BODY))
    monkeypatch.setattr(legacy, "video_gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(legacy.httpx, "post", refused)
    with pytest.raises(legacy.SubmitBusy) as caught:
        legacy.submit_video(
            real_settings(tmp_path),
            model="muse-video",
            prompt="p",
            seconds=5,
            aspect="9:16",
            resolution="720p",
        )
    assert caught.value.kind == legacy.REFUSED
    assert caught.value.code == "ECOM_VIDEO_SUBMIT_REFUSED"

    monkeypatch.setattr(gen_provider, "_gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(gen_provider.httpx, "post", refused)
    with pytest.raises(legacy.SubmitBusy) as caught:
        gen_provider.submit_video(
            real_settings(tmp_path),
            gen_catalog.MODEL_IDS["muse-video"],
            prompt="p",
            seconds=5,
            aspect="9:16",
            resolution="720p",
            first_frame=None,
        )
    assert caught.value.kind == legacy.REFUSED
    assert caught.value.code == "GEN_SUBMIT_REFUSED"
    # 任务失败时带这个码，本来就自动重提
    assert legacy.TEXT_REPLY in legacy.RETRY_CODES


GEN_REFUSED = legacy.SubmitBusy(
    "GEN_SUBMIT_REFUSED", gen_provider.REFUSED_MESSAGE, kind=legacy.REFUSED
)
SHOT_REFUSED = legacy.SubmitBusy(
    "ECOM_VIDEO_SUBMIT_REFUSED", legacy.REFUSED_MESSAGE, kind=legacy.REFUSED
)


def test_refused_job_is_resubmitted_on_the_same_hold(gen, monkeypatch):  # noqa: F811
    client, engine, root, workspace = gen
    calls = submits_failing(monkeypatch, GEN_REFUSED)
    job = client.post(root + "/jobs", json=video_body()).json()
    drive(client, engine, rounds=8)
    done = client.get(root + f"/jobs/{job['id']}").json()
    assert done["status"] == "ready", done
    assert len(calls) == 2
    assert account(client, workspace) == (990, 0)
    assert ledger(client, workspace) == [("reserve", 0, 10), ("settle", -10, -10)]


def test_job_refused_every_time_fails_and_refunds(gen, monkeypatch):  # noqa: F811
    client, engine, root, workspace = gen
    calls = submits_failing(monkeypatch, *[GEN_REFUSED] * 4)
    job = client.post(root + "/jobs", json=video_body()).json()
    drive(client, engine, rounds=8)
    failed = client.get(root + f"/jobs/{job['id']}").json()
    assert failed["status"] == "failed"
    assert failed["error_code"] == "GEN_SUBMIT_REFUSED"
    assert failed["error"] == gen_provider.REFUSED_MESSAGE
    assert len(calls) == 3  # 第一次 + 自动重提 2 次，和其他重提共用次数
    assert account(client, workspace) == (1000, 0)


def test_refused_shot_is_resubmitted_and_charged_once(ecom, monkeypatch):  # noqa: F811
    client, root, app, *_ = ecom
    set_project_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    shot_id = project["shots"][0]["id"]
    calls = busy_submits(monkeypatch, SHOT_REFUSED)
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    engine.step(shot_id)  # 被拒：不判失败，等一会儿再提
    with app.state.session_factory() as session:
        row = session.get(EcomVideoShotRecord, shot_id)
        assert row.video_status == "running" and row.video_task_id is None
        assert row.video_lease_until is not None
    engine.step(shot_id)  # 重提
    engine.step(shot_id)  # 出片
    shot = project_of(client, root, project["id"])["shots"][0]
    assert shot["video_status"] == "ready"
    assert len(calls) == 2
    assert holds(app) == [("gen_video", "settled", 10)]
    assert project_account(app, root) == (990, 0)


def storyboard(monkeypatch, tmp_path, *answers):
    product = tmp_path / "product.png"
    product.write_bytes(picture(300, 300))
    channel = Channel(*answers)
    monkeypatch.setattr(legacy, "gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(legacy.httpx, "post", channel)
    monkeypatch.setattr(legacy.httpx, "get", lambda *a, **k: Answer(content=b"img"))

    def run():
        return legacy.storyboard_image(
            real_settings(tmp_path), "手拿着杯子", [product], "9:16", "gpt-image-2"
        )

    return channel, run


GOOD_IMAGE = Answer(body={"data": [{"url": "https://cdn/frame.png"}]})
REJECTED = Answer(400, text='{"error":{"message":"invalid image"}}')


def test_rejected_first_frame_is_sent_again(monkeypatch, tmp_path, no_sleep):
    channel, run = storyboard(monkeypatch, tmp_path, REJECTED, GOOD_IMAGE)
    assert run() == (b"img", "https://cdn/frame.png")
    assert len(channel.calls) == 2
    assert no_sleep == [legacy.IMAGE_REJECT_WAIT]

    channel, run = storyboard(monkeypatch, tmp_path, REJECTED)
    with pytest.raises(legacy.EcomVideoError) as caught:
        run()
    assert caught.value.code == "ECOM_VIDEO_IMAGE_REJECTED"
    assert len(channel.calls) == 1 + legacy.IMAGE_REJECT_RETRIES

    # 明说是内容审核的：重发没用，直接失败
    review = Answer(400, text='{"error":{"code":"content_policy_violation"}}')
    channel, run = storyboard(monkeypatch, tmp_path, review)
    with pytest.raises(legacy.EcomVideoError):
        run()
    assert len(channel.calls) == 1


def test_busy_image_route_still_gives_up_after_two_tries(
    monkeypatch, tmp_path, no_sleep
):
    channel, run = storyboard(monkeypatch, tmp_path, Answer(503, text="busy"))
    with pytest.raises(legacy.EcomVideoError) as caught:
        run()
    assert caught.value.code == "ECOM_VIDEO_IMAGE_UNAVAILABLE"
    assert len(channel.calls) == 2


def test_base_image_rejection_is_sent_again(monkeypatch, tmp_path, no_sleep):
    spec = gen_catalog.MODEL_IDS["gpt-image-2"]
    monkeypatch.setattr(gen_provider, "_gateway", lambda *a: ("https://gw", "k"))
    monkeypatch.setattr(gen_provider, "_fetch", lambda url: b"img")

    def run(*answers):
        channel = Channel(*answers)
        monkeypatch.setattr(gen_provider.httpx, "post", channel)
        try:
            return channel, gen_provider._one_image(
                real_settings(tmp_path), spec, "p", "9:16", []
            )
        except legacy.EcomVideoError as exc:
            return channel, exc

    channel, result = run(REJECTED, REJECTED, GOOD_IMAGE)
    assert result == (b"img", "https://cdn/frame.png") and len(channel.calls) == 3
    channel, result = run(REJECTED)
    assert result.code == "GEN_IMAGE_REJECTED" and len(channel.calls) == 3
    # 提到审核的拒绝（477 之类）多数是偶发：原样再发 1 次，仍被拒才失败
    channel, result = run(Answer(400, text="内容未通过审核"))
    assert result.code == "GEN_IMAGE_REJECTED" and len(channel.calls) == 2
    channel, result = run(Answer(477, text="需要审核，请更换提示词后重试"), GOOD_IMAGE)
    assert result == (b"img", "https://cdn/frame.png") and len(channel.calls) == 2
    assert channel.calls[0]["json"] == channel.calls[1]["json"]  # 一个字不改
    channel, result = run(Answer(502, text="bad gateway"))
    assert result.code == "GEN_IMAGE_UNAVAILABLE" and len(channel.calls) == 3


# ------------------------------------------------------------------ 登记表


def test_wait_times_follow_the_pilot_measurements(gen):  # noqa: F811
    client, _, root, _ = gen
    models = {m["id"]: m for m in client.get(root + "/catalog").json()["models"]}
    muse = models["muse-video"]
    # 12-02 小样：单镜 1.5–17 分钟
    assert (muse["typical_seconds"], muse["slow_seconds"]) == (600, 1020)
    assert models["Muse-30秒"]["typical_seconds"] == 660  # 实测 5–11 分钟
    assert models["Muse-60秒"]["typical_seconds"] is None  # 没实测
    assert models["Muse-30秒"]["slow_seconds"] is None


def test_a_rejection_says_whether_it_named_content_review(
    monkeypatch, tmp_path, no_sleep
):
    # 477「需要审核」：这一层不重发，但告诉上层它是审核类（手持讲解等会原样再发 1 次）
    review = Answer(
        477,
        text='{"error":{"message":"上游图片任务失败或需要审核，请更换提示词后重试"}}',
    )
    channel, run = storyboard(monkeypatch, tmp_path, review)
    with pytest.raises(legacy.ImageRejected) as caught:
        run()
    assert caught.value.final is True and len(channel.calls) == 1
    channel, run = storyboard(monkeypatch, tmp_path, REJECTED)
    with pytest.raises(legacy.ImageRejected) as caught:
        run()
    assert caught.value.final is False
