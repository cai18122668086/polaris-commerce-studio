"""自由创作：按总时长 / 时间线拆段、全部参考图都用上、分段出片后自动拼成片。"""

import dataclasses

import pytest
from sqlalchemy import select

from app import ecom_free_plan as free_plan
from app import ecom_video_pipeline as pipeline
from app import ecom_video_provider as provider
from app import gen_catalog
from app.ecom_video_engine import EcomVideoEngine
from app.ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from app.models import CreditReservationRecord
from tests.test_ecom_video_scenarios import FFMPEG, _png, ecom  # noqa: F401

# 用户反馈原样的结构：先写画风和人物，再按 0-5s … 24-28s 写六个节拍
TIMELINE = (
    "电影质感，胶片颗粒，清晨柔和自然光，小区楼下。男生穿深绿色卫衣，女生戴圆眼镜。\n"
    "0-5s：男生从单元门走出来，伸了个懒腰\n"
    "5-10s：女生骑车经过，停下来和他打招呼\n"
    "10-15s：两人并肩走在树影里\n"
    "15-20s：女生指着远处，男生顺着看过去\n"
    "20-24s：两人在早餐摊前排队\n"
    "24-28s：镜头拉远，两人走出画面"
)


def muse() -> gen_catalog.ModelSpec:
    spec = gen_catalog.for_upstream("video", "muse-video")
    assert spec is not None
    return spec


# ------------------------------------------------------------------ 拆段规则


def test_timeline_is_read_with_its_global_setting():
    lead, beats = free_plan.parse_timeline(TIMELINE)
    assert lead.startswith("电影质感") and "0-5s" not in lead
    assert [(b.start, b.end) for b in beats] == [
        (0, 5),
        (5, 10),
        (10, 15),
        (15, 20),
        (20, 24),
        (24, 28),
    ]
    assert beats[0].text == "男生从单元门走出来，伸了个懒腰"
    assert beats[-1].text == "镜头拉远，两人走出画面"


@pytest.mark.parametrize(
    "text",
    [
        "0~5秒 推近\n5~10秒 拉远",
        "【0s-5s】推近【5s-10s】拉远",
        "00:00-00:05 推近；00:05-00:10 拉远",
        "第0-5秒：推近。第5-10秒：拉远。",
    ],
)
def test_common_timeline_spellings(text):
    _lead, beats = free_plan.parse_timeline(text)
    assert [(b.start, b.end) for b in beats] == [(0, 5), (5, 10)]
    assert beats[0].text.startswith("推近") and beats[1].text.startswith("拉远")


@pytest.mark.parametrize(
    "text",
    [
        "一只猫在窗台上睡觉",
        "1-2 个人在跑步，镜头 5-10 度俯拍",  # 不带秒的数字区间不是时间线
        "0-5s：只有一个节拍",
        "5-10s：后面的\n0-5s：前面的",  # 倒序不猜
    ],
)
def test_text_without_a_usable_timeline_stays_one_description(text):
    lead, beats = free_plan.parse_timeline(text)
    assert beats == [] and lead == text.strip()


def test_28_second_timeline_on_muse_becomes_three_segments_of_28_seconds():
    plan = free_plan.plan(muse(), TIMELINE, total_seconds=0, clip_seconds=8)
    assert plan.source == "timeline" and plan.split
    # 每段取单段上限（10 秒），相邻节拍合进同一段，只在节拍边界切
    assert [s.seconds for s in plan.segments] == [10, 10, 8]
    assert [(s.start, s.end) for s in plan.segments] == [(0, 10), (10, 20), (20, 28)]
    assert plan.total == 28 and plan.wanted == 28
    assert plan.max_clip == max(muse().seconds)  # 读登记表，不写死
    prompt = free_plan.video_prompt(plan, plan.segments[0])
    assert prompt.startswith("整体设定：电影质感")
    assert "第 1/3 段" in prompt
    # 一段里的几拍各自保留原文和秒数（从本段开头算）
    assert "0–5 秒：男生从单元门走出来，伸了个懒腰" in prompt
    assert "5–10 秒：女生骑车经过，停下来和他打招呼" in prompt
    third = free_plan.video_prompt(plan, plan.segments[2])
    assert "原时间线 20–28 秒" in third and "4–8 秒：镜头拉远" in third
    frame = free_plan.frame_prompt(plan, plan.segments[0])
    # 首帧只画开头那一拍
    assert "男生从单元门走出来" in frame and "女生骑车" not in frame
    for word in ("商品", "卖点", "电商", "带货"):
        assert word not in prompt
        assert word not in frame


def test_a_beat_longer_than_one_clip_is_split_and_short_timelines_stay_one():
    plan = free_plan.plan(muse(), "0-18s：海浪慢慢涌上沙滩\n18-20s：天色变暗")
    # 18 秒的节拍切成 10 + 8，剩下的 8 秒和后面 2 秒的节拍合成一段
    assert [s.seconds for s in plan.segments] == [10, 10]
    assert [s.part for s in plan.segments] == [(1, 2), (2, 2)]
    assert "第 1/2 部分" in free_plan.video_prompt(plan, plan.segments[0])
    assert "8–10 秒：天色变暗" in free_plan.video_prompt(plan, plan.segments[1])
    short = free_plan.plan(muse(), "0-3s：推近\n3-8s：停住")
    assert not short.split and short.segments[0].seconds == 8
    # 只要一段时提示词原样交给模型
    assert free_plan.video_prompt(short, short.segments[0]) == "0-3s：推近\n3-8s：停住"


def test_total_seconds_without_a_timeline_splits_evenly():
    plan = free_plan.plan(muse(), "城市夜景延时", total_seconds=30)
    assert plan.source == "total"
    assert [s.seconds for s in plan.segments] == [10, 10, 10]

    def seconds(total: int) -> list[int]:
        return [s.seconds for s in free_plan.plan(muse(), "x", total).segments]

    assert seconds(28) == [10, 10, 8]
    # 最后一段不够最短一档时从前一段匀过来，而不是 10 + 10 + 1
    assert seconds(21) == [10, 8, 3]
    one = free_plan.plan(muse(), "城市夜景延时", total_seconds=0, clip_seconds=6)
    assert not one.split and one.segments[0].seconds == 6  # 老调用方不变
    with pytest.raises(ValueError):
        free_plan.plan(muse(), "x", total_seconds=free_plan.MAX_TOTAL_SECONDS + 1)


def test_inputs_follow_the_registry_caps():
    spec = muse()
    assert free_plan.inputs_for(spec, 0) == "text"
    assert free_plan.inputs_for(spec, 1) == "frame"
    assert free_plan.inputs_for(spec, 2) == "frame"
    refs = dataclasses.replace(
        spec,
        caps=dataclasses.replace(spec.caps, max_ref_images=3, refs_with_frames=False),
        wire={"reference_image": "metadata.content"},
        ref_reference="data",
    )
    assert free_plan.inputs_for(refs, 2) == "refs"
    assert free_plan.inputs_for(refs, 4) == "frame"  # 超过参考图上限
    # 只有一张图、选了「直接用这张图」：尊重用户，按首帧用
    assert free_plan.inputs_for(refs, 1, "upload") == "frame"
    assert free_plan.inputs_for(refs, 1, "generate") == "refs"


def test_reference_images_go_into_metadata_content():
    spec = gen_catalog.for_upstream("video", "seedance-2.0-mini")
    assert spec is not None
    spec = dataclasses.replace(
        spec,
        caps=dataclasses.replace(spec.caps, max_ref_images=9, refs_with_frames=False),
        wire={"reference_image": "metadata.content"},
    )
    body = provider.main_body(
        spec,
        prompt="p",
        seconds=5,
        aspect="9:16",
        resolution="720p",
        first=None,
        refs=["data:image/jpeg;base64,AA", "https://x/b.jpg"],
    )
    assert body["metadata"]["ratio"] == "9:16"
    assert [item["role"] for item in body["metadata"]["content"]] == [
        "reference_image",
        "reference_image",
    ]
    assert body["metadata"]["content"][1]["image_url"]["url"] == "https://x/b.jpg"
    assert "images" not in body
    with pytest.raises(provider.EcomVideoError):  # 首帧和参考图二选一
        provider.main_body(
            spec,
            prompt="p",
            seconds=5,
            aspect="9:16",
            resolution="720p",
            first="https://x/a.jpg",
            refs=["https://x/b.jpg"],
        )


def test_canvas_inputs_refuse_frames_mixed_with_references():
    spec = gen_catalog.for_upstream("video", "seedance-2.0-mini")
    assert spec is not None
    spec = dataclasses.replace(
        spec,
        caps=dataclasses.replace(spec.caps, max_ref_images=9, refs_with_frames=False),
    )
    gen_catalog.check_inputs(spec, [{"role": "reference_image"}] * 2)
    with pytest.raises(gen_catalog.CatalogError):
        gen_catalog.check_inputs(
            spec, [{"role": "first_frame"}, {"role": "reference_image"}]
        )


# ------------------------------------------------------------------ 接口


def _create_free(client, root, images=1, **form):
    files = [
        ("images", (f"p{i}.png", _png(color=(40 * i, 90, 120)), "image/png"))
        for i in range(images)
    ]
    data = {"mode": "single", "video_model": "muse-video", **form}
    return client.post(root + "/projects", data=data, files=files)


def _holds(app, owners):
    with app.state.session_factory() as session:
        rows = session.scalars(
            select(CreditReservationRecord).where(
                CreditReservationRecord.owner_id.in_(owners)
            )
        ).all()
        return sorted((r.charge_action, r.reserved_credits, r.status) for r in rows)


def test_plan_preview_says_how_many_segments_and_credits(ecom):  # noqa: F811
    client, root, *_ = ecom
    answer = client.post(
        root + "/free/plan",
        json={"info": TIMELINE, "video_model": "muse-video", "images": 2},
    )
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["source"] == "timeline" and len(body["segments"]) == 3
    assert body["total_seconds"] == 28 and body["max_clip"] == 10
    assert body["inputs"] == "frame" and body["frames"] == 3
    image = gen_catalog.for_upstream("image", "gpt-image-2")
    assert image is not None
    assert body["credits"] == 28 * 5 + 3 * gen_catalog.quote(image, {"count": 1})
    one = client.post(
        root + "/free/plan",
        json={"info": "猫", "video_model": "muse-video", "images": 1},
    ).json()
    assert len(one["segments"]) == 1 and one["frames"] == 0  # 一张图直接作首帧
    too_long = client.post(
        root + "/free/plan",
        json={"info": "猫", "video_model": "muse-video", "total_seconds": 60},
    ).json()
    assert too_long["error"] is None and len(too_long["segments"]) == 6


def test_timeline_project_holds_every_segment_and_uses_all_images(ecom):  # noqa: F811
    client, root, app, _plans, grids = ecom
    made = _create_free(client, root, images=2, info=TIMELINE)
    assert made.status_code == 200, made.text
    project = client.get(root + f"/projects/{made.json()['id']}").json()
    shots = project["shots"]
    assert [s["seconds"] for s in shots] == [10, 10, 8]
    assert [s["role"] for s in shots][:2] == ["第 1 段", "第 2 段"]
    assert project["settings"]["free"]["inputs"] == "frame"
    assert project["settings"]["free"]["total"] == 28
    # 两张图：每段都按全部参考图合成首帧（不再只取第一张补边）
    assert len(grids) == 3
    for prompt in grids:
        assert "商品" not in prompt and "保持原样" in prompt
    assert all(s["image_status"] == "ready" for s in shots)
    assert all(s["video_status"] == "running" for s in shots)  # 首帧出好自动出片
    # 每段各一笔视频预扣 + 一笔首帧（已结算），按段结算
    owners = [s["id"] for s in shots]
    held = _holds(app, owners)
    assert [h for h in held if h[0] == "gen_video"] == sorted(
        ("gen_video", s["seconds"] * 5, "active") for s in shots
    )
    assert len([h for h in held if h[0] == "gen_image"]) == 3


def test_storyboard_gets_every_reference(ecom, monkeypatch):  # noqa: F811
    client, root, _app, _plans, _grids = ecom
    seen = []

    def storyboard_image(
        _s, prompt, references, aspect, model, *, timeout=300, limit=4, fail_fast=False
    ):
        seen.append((len(references), limit))
        return _png(size=(864, 1536)), None

    monkeypatch.setattr(provider, "storyboard_image", storyboard_image)
    made = _create_free(client, root, images=3, info="三个人在海边散步")
    assert made.status_code == 200, made.text
    assert seen == [(3, 3)]


def test_one_image_upload_keeps_the_old_behaviour(ecom):  # noqa: F811
    client, root, _app, _plans, grids = ecom
    made = _create_free(client, root, images=1, info="杯子在晨光里慢慢转一圈")
    shot = made.json()["shots"][0]
    assert shot["image_file"].startswith("first-") and not grids
    assert shot["video_status"] == "running"
    assert shot["video_prompt"] == "杯子在晨光里慢慢转一圈"


@pytest.mark.skipif(FFMPEG is None, reason="needs ffmpeg")
def test_failed_segment_is_refunded_and_the_film_is_composed_when_all_are_ready(
    ecom,  # noqa: F811
    monkeypatch,
):
    client, root, app, *_ = ecom
    # 宿主机没有 ffprobe：合成用它判断音轨和时长，这里固定为「无音轨、5 秒」
    monkeypatch.setattr(pipeline, "_has_audio", lambda *a: False)
    monkeypatch.setattr(pipeline, "probe_duration", lambda *a: 5.0)
    monkeypatch.setattr(pipeline, "_video_info", lambda *a: ("24/1", 5.0))
    made = _create_free(
        client, root, images=0, info="0-10s：日出\n10-20s：海鸥飞过\n20-25s：退潮"
    )
    assert made.status_code == 200, made.text
    project = made.json()
    ids = [s["id"] for s in project["shots"]]
    assert len(ids) == 3 and project["settings"]["free"]["inputs"] == "text"
    engine = app.state.ecom_video_engine
    real = EcomVideoEngine(app.state.session_factory, app.state.settings)
    real.submit_job = engine.submit_job  # type: ignore[method-assign]

    def run(shot_id, state):
        monkeypatch.setattr(
            provider, "video_result", lambda *a, **k: provider.VideoState(state)
        )
        real.step(shot_id)
        real.step(shot_id)

    run(ids[0], "done")
    run(ids[1], "failed")
    run(ids[2], "done")
    held = dict(((h[0], h[1]), h[2]) for h in _holds(app, ids[1:2]))  # 失败的段退回
    assert held == {("gen_video", 50): "released"}
    after = client.get(root + f"/projects/{project['id']}").json()
    assert after["final_status"] == "idle"  # 还缺一段，不拼
    # 重做失败的段：出好后自动拼成片
    assert (
        client.post(
            root + f"/projects/{project['id']}/shots/{ids[1]}/video"
        ).status_code
        == 200
    )
    run(ids[1], "done")
    after = client.get(root + f"/projects/{project['id']}").json()
    assert after["final_status"] == "ready" and after["final_file"]
    with app.state.session_factory() as session:
        row = session.get(EcomVideoProjectRecord, project["id"])
        assert row is not None and row.final_file
        shots = session.scalars(
            select(EcomVideoShotRecord).where(
                EcomVideoShotRecord.project_id == project["id"]
            )
        ).all()
        assert {s.video_status for s in shots} == {"ready"}


def test_full_image_queue_is_waited_out_and_never_blamed_on_the_prompt(
    monkeypatch, tmp_path
):
    """出图通道 queue_full：等一会儿重发；一直满就说通道忙，不让用户改描述。"""
    import httpx

    picture = tmp_path / "a.png"
    picture.write_bytes(_png())
    full = httpx.Response(488, json={"error": {"code": "queue_full"}})
    done = httpx.Response(200, json={"data": [{"b64_json": "aGk="}]})
    answers = [full, full, done]
    waits: list[float] = []
    monkeypatch.setattr(provider, "gateway", lambda _s: ("http://x", "k"))
    monkeypatch.setattr(provider.time, "sleep", waits.append)
    monkeypatch.setattr(provider.httpx, "post", lambda *a, **k: answers.pop(0))
    raw, _ = provider.storyboard_image(None, "p", [picture], "9:16", "gpt-image-2")
    assert raw == b"hi" and waits == [15.0, 30.0]
    answers[:] = [full] * (provider.IMAGE_FULL_RETRIES + 1)
    with pytest.raises(provider.EcomVideoError) as caught:
        provider.storyboard_image(None, "p", [picture], "9:16", "gpt-image-2")
    # 和桌拍首帧同一个错误码（首帧那一层会隔一会儿再发）和同一句提示
    assert caught.value.code == "ECOM_VIDEO_IMAGE_UNAVAILABLE"
    assert caught.value.message == provider.IMAGE_BUSY_MESSAGE
    assert "描述" not in caught.value.message
