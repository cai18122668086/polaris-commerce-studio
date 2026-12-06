"""电商视频生成 · 设定功能：场景目录、自由创作、宫格分镜图、接上一镜。"""

import io
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app import ecom_video_pipeline as pipeline
from app import ecom_video_provider as provider
from app import ecom_video_scenarios as scenarios
from app import gen_catalog
from app.ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from app.main import create_app
from app.models import WorkspaceCreditAccountRecord
from tests.test_auth_external import (
    FakeExternalAuthBackend,
    external_settings,
    verified_identity,
)


def _ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # type: ignore[import-not-found]

        return str(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        return None


FFMPEG = _ffmpeg()


# ------------------------------------------------------------------ 场景数据


def test_catalog_has_the_nine_planned_scenarios_in_two_groups():
    items = scenarios.catalog()
    by_group: dict[str, list[str]] = {}
    for item in items:
        by_group.setdefault(item["group_title"], []).append(item["title"])
    assert by_group == {
        "电商带货": ["口播带货", "促销转化", "场景种草", "痛点解决", "功能演示"],
        "品牌广告": ["商品展示", "卖点广告", "创意广告", "创意概念"],
    }
    for item in items:
        assert item["summary"] and item["placeholder"]
        assert 2 <= len(item["roles"]) <= 10
        low, high = item["seconds"]
        assert 5 <= low <= high <= 120


def test_every_old_film_type_folds_into_the_agreed_scenario():
    expected = {
        "douyin_demo": "功能演示",
        "xhs_daily": "场景种草",
        "detail_page": "卖点广告",
        "premium_look": "商品展示",
    }
    assert set(expected) == set(pipeline.FILM_TYPES)
    for film_type, title in expected.items():
        found = scenarios.from_legacy(film_type)
        assert found is not None and found.title == title
    # 什么都没给：默认场景与旧默认片型一致
    default = scenarios.resolve(None, None)
    assert default.legacy == pipeline.DEFAULT_FILM_TYPE
    # 场景 id 优先于旧片型
    assert scenarios.resolve("concept", "douyin_demo").id == "concept"


def test_only_koubo_asks_for_voiceover_and_silent_people():
    for item in scenarios.all_scenarios():
        brief = scenarios.plan_brief(item)
        for beat in item.structure:
            assert beat.role in brief and beat.duty in brief
        assert item.tone in brief and item.people in brief
        assert (scenarios.VOICEOVER_RULE in brief) is (item.id == "koubo")
        suffix = scenarios.video_suffix(item)
        assert "不对口型" in suffix, item.id  # 所有场景人物都不开口
        assert ("无人声" in suffix) is (item.id == "koubo")
    assert scenarios.video_suffix(None) == scenarios.SILENT_PEOPLE
    showcase = scenarios.get("showcase")
    assert showcase is not None and "不出现人物" in showcase.people


def test_broken_scenario_file_is_rejected(tmp_path, monkeypatch):
    data = json.loads(scenarios._FILE.read_text("utf-8"))
    data["scenarios"][0]["structure"] = [{"role": "只有一步", "duty": "不够"}]
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    monkeypatch.setattr(scenarios, "_FILE", broken)
    scenarios._load.cache_clear()
    try:
        with pytest.raises(ValueError, match="structure"):
            scenarios.catalog()
    finally:
        monkeypatch.undo()
        scenarios._load.cache_clear()


def test_suggested_count_fills_the_suggested_length():
    koubo = scenarios.get("koubo")
    assert koubo is not None  # 20–30 秒
    assert scenarios.suggested_count(koubo, 5) == 5
    assert scenarios.suggested_count(koubo, 10) == 2  # round(2.5) 取偶
    assert scenarios.suggested_count(koubo, 60) == 1


# ------------------------------------------------------------------ 宫格与补边


@pytest.mark.parametrize(
    ("count", "groups"),
    [(0, []), (1, [1]), (4, [4]), (5, [3, 2]), (7, [4, 3]), (9, [3, 3, 3])],
)
def test_grid_groups_are_even_and_at_most_four(count, groups):
    assert pipeline.grid_groups(count) == groups


QUADRANTS = [(200, 40, 40), (40, 160, 40), (40, 40, 200), (180, 160, 30)]


def _grid_png(width: int, height: int, divider: int = 10) -> bytes:
    image = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    half_w, half_h = width // 2, height // 2
    gap = divider // 2
    boxes = [
        (0, 0, half_w - gap, half_h - gap),
        (half_w + gap, 0, width, half_h - gap),
        (0, half_h + gap, half_w - gap, height),
        (half_w + gap, half_h + gap, width, height),
    ]
    for box, color in zip(boxes, QUADRANTS, strict=True):
        draw.rectangle(box, fill=color)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


@pytest.mark.parametrize(
    ("aspect", "size"), [("9:16", (1024, 1536)), ("16:9", (1536, 1024))]
)
def test_split_grid_drops_the_divider_and_fills_the_clip_size(aspect, size):
    cells = pipeline.split_grid(_grid_png(*size), aspect, 3)
    assert len(cells) == 3
    for cell, color in zip(cells, QUADRANTS, strict=False):
        assert cell.size == provider.ASPECTS[aspect]
        assert cell.width >= 720
        # 四条边上都不能留下白色分隔线
        for x, y in [
            (0, cell.height // 2),
            (cell.width - 1, cell.height // 2),
            (cell.width // 2, 0),
            (cell.width // 2, cell.height - 1),
        ]:
            pixel = cell.getpixel((x, y))
            assert isinstance(pixel, tuple)
            assert all(abs(a - b) < 30 for a, b in zip(pixel, color, strict=True))


def test_grid_prompt_lists_cells_and_follows_the_first_grid():
    prompt = pipeline.grid_prompt(
        ["甲镜", "乙镜"], "9:16", "暖光", follow_reference=True
    )
    assert "第1格：甲镜" in prompt and "第2格：乙镜" in prompt
    assert "第4格" in prompt  # 不足四格也出完整宫格
    assert "最后一张参考图" in prompt and "整片风格：暖光" in prompt
    first = pipeline.grid_prompt(["甲"], "16:9", "", follow_reference=False)
    assert "最后一张参考图" not in first and "16:9" in first


def test_pad_frame_keeps_the_whole_square_photo():
    square = Image.new("RGB", (800, 800), (20, 120, 220))
    frame = pipeline.pad_frame(square, "9:16")
    assert frame.size == (720, 1280)
    middle = frame.getpixel((360, 640))
    assert isinstance(middle, tuple) and middle[2] > 200
    # 上下补的是同一张图的模糊延展，不是黑边
    top = frame.getpixel((360, 10))
    assert isinstance(top, tuple) and sum(top) > 150


# ------------------------------------------------------------------ 接口


class InlineEngine:
    """Runs background jobs right away; no ticking thread in tests."""

    def __init__(self) -> None:
        self.jobs: list[str] = []

    def submit_job(self, job: Any, *args: Any) -> None:
        self.jobs.append(job.__name__)
        job(*args)

    def stop(self) -> None:
        return None


def _png(color=(200, 180, 150), size=(600, 600)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def ecom(tmp_path, monkeypatch):
    auth = FakeExternalAuthBackend(
        identity=verified_identity(email="1474953130@qq.com")
    )
    settings = external_settings(tmp_path).model_copy(
        update={
            "ecom_video_enabled": True,
            "ecom_video_mock": True,
            "video_media_dir": tmp_path / "media",
            "video_editing_ffmpeg": FFMPEG or "ffmpeg",
        }
    )
    plans: list[str] = []

    def chat(_settings, _system, text, images=None, *, timeout=240):
        plans.append(text)
        shots = [
            {
                "role": f"镜头{i}",
                "seconds": 5,
                "image_prompt": f"画面{i}",
                "video_prompt": f"运动{i}",
                "caption": "",
                "voiceover": f"口播第{i}句" if "口播：" in text else "",
            }
            for i in range(1, 4)
        ]
        return json.dumps({"style": "暖光", "notes": [], "shots": shots})

    grids: list[str] = []

    def storyboard_image(
        _settings,
        prompt,
        references,
        aspect,
        model,
        *,
        timeout=300,
        limit=4,
        fail_fast=False,
    ):
        grids.append(prompt)
        size = (1024, 1536) if aspect == "9:16" else (1536, 1024)
        return (_grid_png(*size) if "宫格" in prompt else _png(size=size)), None

    monkeypatch.setattr(provider, "chat", chat)
    monkeypatch.setattr(provider, "storyboard_image", storyboard_image)
    app = create_app(settings, auth)
    with TestClient(app) as client:
        real = getattr(app.state, "ecom_video_engine", None)
        if real is not None:
            real.stop()
        app.state.ecom_video_engine = InlineEngine()
        ws = client.get("/api/v1/workspaces").json()[0]["id"]
        # 出图出片按生成底座预扣积分（E1 第二轮）：给测试工作区预存积分
        with app.state.session_factory() as session:
            session.get(WorkspaceCreditAccountRecord, ws).balance_credits = 100_000
            session.commit()
        root = f"/api/v1/ecom-video/workspaces/{ws}"
        yield client, root, app, plans, grids


def _create(client, root, **form):
    files = [("images", ("p.png", _png(), "image/png"))]
    data = {"video_model": "muse-video", **form}
    return client.post(root + "/projects", data=data, files=files)


def test_catalog_lists_scenarios_and_local_frame_models(ecom, monkeypatch):
    client, root, *_ = ecom
    monkeypatch.setattr(
        gen_catalog, "_enabled_video", ("muse-video", "Muse-15秒", "Muse-30秒")
    )
    body = client.get(root + "/catalog").json()
    assert len(body["scenarios"]) == 9
    assert body["max_product_images"] == 9
    local = {m["id"]: m["local_frames"] for m in body["video_models"]}
    assert local["muse-video"] is True and local["Muse-15秒"] is False
    assert body["video_models"][0]["id"] == provider.default_video_model()
    # 能力与单价来自登记表（合同 3），页面只认这些字段
    for item in body["video_models"]:
        spec = gen_catalog.for_upstream("video", item["id"])
        assert spec is not None
        assert item["caps"]["first_frame"] is spec.caps.first_frame
        assert item["caps"]["audio_out"] is spec.caps.audio_out
        assert item["credits"]["per_second"] == spec.credits.per_second
        assert item["note"]


def test_scenario_project_plans_with_the_scenario_rules_and_voiceover(ecom):
    client, root, _app, plans, _grids = ecom
    response = _create(client, root, mode="auto", scenario="koubo", info="保温杯")
    assert response.status_code == 200, response.text
    project = client.get(root + f"/projects/{response.json()['id']}").json()
    assert project["plan_status"] == "planned"
    assert project["scenario"] == "koubo" and project["scenario_title"] == "口播带货"
    assert "场景：口播带货" in plans[-1] and scenarios.VOICEOVER_RULE in plans[-1]
    assert [s["voiceover"] for s in project["shots"]] == [
        "口播第1句",
        "口播第2句",
        "口播第3句",
    ]
    shot = project["shots"][0]
    edited = client.patch(
        root + f"/projects/{project['id']}/shots/{shot['id']}",
        json={"voiceover": "改过的口播"},
    ).json()
    assert edited["shots"][0]["voiceover"] == "改过的口播"
    listing = client.get(root + "/projects").json()
    assert listing[0]["scenario_title"] == "口播带货"
    assert listing[0]["status"] == "planned"


def test_old_film_type_callers_still_work(ecom):
    client, root, _app, plans, _grids = ecom
    response = _create(client, root, mode="auto", film_type="premium_look")
    assert response.status_code == 200, response.text
    assert response.json()["scenario"] == "showcase"
    assert "场景：商品展示" in plans[-1]
    assert scenarios.VOICEOVER_RULE not in plans[-1]
    bad = _create(client, root, mode="auto", scenario="nope")
    assert bad.status_code == 422


def test_single_mode_queues_one_clip_from_the_uploaded_photo(ecom):
    client, root, _app, plans, grids = ecom
    missing = _create(client, root, mode="single")
    assert missing.status_code == 422
    response = _create(
        client, root, mode="single", info="杯子在晨光里慢慢转一圈", shot_seconds="8"
    )
    assert response.status_code == 200, response.text
    project = response.json()
    assert project["mode"] == "single" and project["plan_status"] == "planned"
    assert project["scenario_title"] == "自由创作"
    [shot] = project["shots"]
    assert shot["seconds"] == 8
    assert shot["video_prompt"] == "杯子在晨光里慢慢转一圈"
    assert shot["image_status"] == "ready" and shot["image_file"].startswith("first-")
    assert shot["video_status"] == "running" and shot["video_stage"] == "queued"
    assert not plans and not grids  # 不规划、不出图
    replan = client.post(root + f"/projects/{project['id']}/plan", json={"extra": ""})
    assert replan.status_code == 422


def test_single_mode_on_a_hosted_frame_model_draws_the_first_frame_then_clips(
    ecom, monkeypatch
):
    client, root, _app, _plans, grids = ecom
    monkeypatch.setattr(
        gen_catalog, "_enabled_video", ("muse-video", "Muse-15秒", "Muse-30秒")
    )
    response = _create(
        client, root, mode="single", info="耳机放在海边礁石上", video_model="Muse-15秒"
    )
    assert response.status_code == 200, response.text
    project = client.get(root + f"/projects/{response.json()['id']}").json()
    [shot] = project["shots"]
    assert len(grids) == 1 and "耳机放在海边礁石上" in grids[0]
    assert shot["image_status"] == "ready"
    assert shot["video_status"] == "running"  # 首帧出好自动排上视频
    assert project["settings"]["auto_video_shots"] == []  # 自动出片只用一次


def test_images_come_from_one_grid_and_single_redraw_still_works(ecom):
    client, root, app, _plans, grids = ecom
    project = _create(client, root, mode="auto", scenario="demo").json()
    started = client.post(root + f"/projects/{project['id']}/images")
    assert started.status_code == 200
    after = client.get(root + f"/projects/{project['id']}").json()
    assert [s["image_status"] for s in after["shots"]] == ["ready"] * 3
    assert len(grids) == 1 and "宫格" in grids[0]
    assert len(after["grids"]) == 1
    directory = pipeline.project_dir(app.state.settings, project["id"])
    for shot in after["shots"]:
        with Image.open(directory / shot["image_file"]) as image:
            assert image.size == (720, 1280)
    shot = after["shots"][1]
    redone = client.post(root + f"/projects/{project['id']}/shots/{shot['id']}/image")
    assert redone.status_code == 200
    assert len(grids) == 2 and "宫格" not in grids[1]


def test_chain_switch_rules(ecom):
    client, root, *_ = ecom
    project = _create(client, root, mode="auto", scenario="demo").json()
    shots = client.get(root + f"/projects/{project['id']}").json()["shots"]
    path = root + f"/projects/{project['id']}/shots/"
    first = client.patch(path + shots[0]["id"], json={"chain_previous": True})
    assert first.status_code == 422
    on = client.patch(path + shots[1]["id"], json={"chain_previous": True}).json()
    assert [s["chain_previous"] for s in on["shots"]] == [False, True, False]
    # 换成只收公网图的模型后不能再打开
    client.patch(path + shots[2]["id"], json={"video_model": "Muse-15秒"})
    hosted = client.patch(path + shots[2]["id"], json={"chain_previous": True})
    assert hosted.status_code == 422
    # 接上一镜的镜头不出分镜图
    client.post(root + f"/projects/{project['id']}/images")
    after = client.get(root + f"/projects/{project['id']}").json()
    assert after["shots"][1]["image_status"] == "idle"
    assert after["shots"][0]["image_status"] == "ready"
    # 上一镜还没出视频时，单独生成这一镜会被拒绝
    single = client.post(path + shots[1]["id"] + "/video")
    assert single.status_code == 422
    assert single.json()["error"]["code"] == "ECOM_VIDEO_CHAIN_PREVIOUS"
    # 生成全部：第一镜排队，第二镜等着
    body = client.post(root + f"/projects/{project['id']}/videos").json()
    assert body["shots"][0]["video_status"] == "running"
    assert body["shots"][1]["video_status"] == "waiting"
    assert body["shots"][1]["video_stage"] == "waiting"


def _session(app):
    return app.state.session_factory()


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")
def test_waiting_shot_starts_from_the_previous_clip_tail(ecom):
    client, root, app, *_ = ecom
    project = _create(client, root, mode="auto", scenario="demo").json()
    shots = client.get(root + f"/projects/{project['id']}").json()["shots"]
    client.patch(
        root + f"/projects/{project['id']}/shots/{shots[1]['id']}",
        json={"chain_previous": True},
    )
    directory = pipeline.project_dir(app.state.settings, project["id"])
    clip = directory / "clip-a.mp4"
    subprocess.run(
        [
            FFMPEG or "ffmpeg",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x30a050:s=360x640:d=1",
            "-pix_fmt",
            "yuv420p",
            str(clip),
        ],
        check=True,
    )
    with _session(app) as session:
        first = session.get(EcomVideoShotRecord, shots[0]["id"])
        second = session.get(EcomVideoShotRecord, shots[1]["id"])
        assert first is not None and second is not None
        first.video_status, first.video_file = "ready", clip.name
        # 开开关前已经出过分镜图：接上一镜不能把它弄丢
        second.image_file, second.image_status = "shot-own.jpg", "ready"
        second.video_status = "waiting"
        session.commit()
    pipeline.release_chain(app.state.session_factory, app.state.settings, project["id"])
    with _session(app) as session:
        second = session.get(EcomVideoShotRecord, shots[1]["id"])
        assert second is not None
        assert second.video_status == "running"
        assert second.image_file and second.image_file.startswith("tail-")
        tail = second.image_file
        with Image.open(directory / second.image_file) as frame:
            assert frame.size == (720, 1280)
            pixel = frame.getpixel((360, 640))
            assert isinstance(pixel, tuple) and pixel[1] > pixel[0]
        # 引擎出片结束（成功）后调 release_chain：原分镜图回来，尾帧记在 settings
        second.video_status, second.video_file = "ready", "clip-b.mp4"
        session.commit()
    pipeline.release_chain(app.state.session_factory, app.state.settings, project["id"])
    body = client.get(root + f"/projects/{project['id']}").json()
    assert body["shots"][1]["image_file"] == "shot-own.jpg"
    assert body["shots"][1]["image_status"] == "ready"
    with _session(app) as session:
        row = session.get(EcomVideoProjectRecord, project["id"])
        assert row is not None
        assert row.settings["frames"][shots[1]["id"]] == {
            "storyboard": "shot-own.jpg",
            "tail": tail,
        }
    # 关掉开关后按原分镜图出片，不再用尾帧
    off = client.patch(
        root + f"/projects/{project['id']}/shots/{shots[1]['id']}",
        json={"chain_previous": False},
    )
    assert off.status_code == 200
    assert off.json()["shots"][1]["image_file"] == "shot-own.jpg"


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")
def test_chained_shot_without_storyboard_goes_back_to_none(ecom):
    client, root, app, *_ = ecom
    project = _create(client, root, mode="auto", scenario="demo").json()
    shots = client.get(root + f"/projects/{project['id']}").json()["shots"]
    client.patch(
        root + f"/projects/{project['id']}/shots/{shots[1]['id']}",
        json={"chain_previous": True},
    )
    directory = pipeline.project_dir(app.state.settings, project["id"])
    clip = directory / "clip-a.mp4"
    subprocess.run(
        [
            FFMPEG or "ffmpeg",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x30a050:s=360x640:d=1",
            "-pix_fmt",
            "yuv420p",
            str(clip),
        ],
        check=True,
    )
    with _session(app) as session:
        first = session.get(EcomVideoShotRecord, shots[0]["id"])
        second = session.get(EcomVideoShotRecord, shots[1]["id"])
        assert first is not None and second is not None
        first.video_status, first.video_file = "ready", clip.name
        second.image_file, second.image_status = None, "idle"
        second.video_status = "waiting"
        session.commit()
    pipeline.release_chain(app.state.session_factory, app.state.settings, project["id"])
    with _session(app) as session:
        second = session.get(EcomVideoShotRecord, shots[1]["id"])
        assert second is not None and second.image_file
        # 出片失败也算结束：尾帧让出来，镜头回到「没有分镜图」
        second.video_status, second.video_error = "failed", "上游拒绝"
        session.commit()
    pipeline.release_chain(app.state.session_factory, app.state.settings, project["id"])
    shot = client.get(root + f"/projects/{project['id']}").json()["shots"][1]
    assert shot["image_file"] is None and shot["image_status"] == "idle"
    assert shot["video_status"] == "failed"


def test_waiting_shot_fails_when_the_previous_clip_failed(ecom):
    client, root, app, *_ = ecom
    project = _create(client, root, mode="auto", scenario="demo").json()
    shots = client.get(root + f"/projects/{project['id']}").json()["shots"]
    client.patch(
        root + f"/projects/{project['id']}/shots/{shots[1]['id']}",
        json={"chain_previous": True},
    )
    with _session(app) as session:
        first = session.get(EcomVideoShotRecord, shots[0]["id"])
        second = session.get(EcomVideoShotRecord, shots[1]["id"])
        assert first is not None and second is not None
        first.video_status = "failed"
        second.video_status = "waiting"
        session.commit()
    body = client.get(root + f"/projects/{project['id']}").json()  # 兜底放行
    assert body["shots"][1]["video_status"] == "failed"
    assert "上一镜" in body["shots"][1]["video_error"]


def test_clip_prompt_keeps_koubo_people_silent(ecom):
    client, root, app, *_ = ecom
    project = _create(client, root, mode="auto", scenario="koubo").json()
    with _session(app) as session:
        row = session.get(EcomVideoProjectRecord, project["id"])
        shot = (
            session.query(EcomVideoShotRecord)
            .filter_by(project_id=project["id"])
            .first()
        )
        assert row is not None and shot is not None
        assert "无人声" in pipeline.clip_prompt(row, shot)
        row.settings = {**(row.settings or {}), "scenario": "zhongcao"}
        prompt = pipeline.clip_prompt(row, shot)
        assert "人物不说话" in prompt and "不对口型" in prompt
        assert "无人声" not in prompt  # 非口播场景保留环境音
        # 自由创作是通用的视频能力：不替用户加「人物不说话」之类的内容倾向
        row.mode = "single"
        assert scenarios.SILENT_PEOPLE not in pipeline.clip_prompt(row, shot)
        assert pipeline.clip_prompt(row, shot).startswith(shot.video_prompt)


def test_tail_frame_reports_a_missing_clip(tmp_path):
    settings = external_settings(tmp_path).model_copy(
        update={"video_editing_ffmpeg": FFMPEG or "ffmpeg"}
    )
    with pytest.raises(provider.EcomVideoError):
        pipeline.tail_frame(settings, tmp_path / "none.mp4", tmp_path / "t.jpg", "9:16")
    assert not Path(tmp_path / "t.png").exists()


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")
def test_strip_audio_keeps_the_picture_and_drops_the_sound(tmp_path):
    settings = external_settings(tmp_path).model_copy(
        update={"video_editing_ffmpeg": FFMPEG or "ffmpeg"}
    )
    clip = tmp_path / "clip.mp4"
    subprocess.run(
        [
            FFMPEG or "ffmpeg",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x30a050:s=320x240:d=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-shortest",
            "-pix_fmt",
            "yuv420p",
            str(clip),
        ],
        check=True,
    )
    pipeline.strip_audio(settings, clip)
    probe = subprocess.run(
        [FFMPEG or "ffmpeg", "-hide_banner", "-i", str(clip)],
        capture_output=True,
        text=True,
    )
    assert "Video:" in probe.stderr and "Audio:" not in probe.stderr
    assert not list(tmp_path.glob("silent-*"))


def test_scenario_title_falls_back_to_the_description(ecom):
    client, root, *_ = ecom
    body = _create(
        client, root, mode="auto", scenario="pain", info="线材乱成一团", audio="false"
    ).json()
    assert body["title"] == "线材乱成一团"
    assert body["settings"]["audio"] is False


# ------------------------------------------------------------ 第三轮：接镜保商品


def _shots_of(client, root, project_id):
    return client.get(root + f"/projects/{project_id}").json()["shots"]


def test_chain_switch_refuses_close_ups_and_back_to_back_chains(ecom):
    client, root, app, *_ = ecom
    project = _create(client, root, mode="auto", scenario="demo").json()
    path = root + f"/projects/{project['id']}"
    client.post(path + "/shots")  # 规划替身出 3 镜，补到 4 镜
    shots = _shots_of(client, root, project["id"])
    assert len(shots) >= 4
    blocks = [shot["chain_block"] for shot in shots]
    assert blocks[0] == pipeline.CHAIN_FIRST

    # 第 2 镜开：第 3 镜不能再开（连续两镜），第 1 镜之后的说明也跟着变
    assert (
        client.patch(
            path + f"/shots/{shots[1]['id']}", json={"chain_previous": True}
        ).status_code
        == 200
    )
    shots = _shots_of(client, root, project["id"])
    assert shots[1]["chain_previous"] is True and shots[1]["chain_block"] is None
    assert shots[2]["chain_block"] == pipeline.CHAIN_AFTER_CHAIN
    refused = client.patch(
        path + f"/shots/{shots[2]['id']}", json={"chain_previous": True}
    )
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "ECOM_VIDEO_CHAIN_BLOCKED"

    # 第 4 镜改成商品特写：不能开
    client.patch(path + f"/shots/{shots[3]['id']}", json={"role": "瓶身标签特写"})
    shots = _shots_of(client, root, project["id"])
    assert shots[3]["chain_block"] == pipeline.CHAIN_CLOSEUP
    refused = client.patch(
        path + f"/shots/{shots[3]['id']}", json={"chain_previous": True}
    )
    assert refused.status_code == 422
    assert pipeline.CHAIN_CLOSEUP in refused.json()["error"]["message"]

    # 关掉第 2 镜后，第 3 镜可以开；开了以后第 2 镜反过来被挡住
    client.patch(path + f"/shots/{shots[1]['id']}", json={"chain_previous": False})
    assert (
        client.patch(
            path + f"/shots/{shots[2]['id']}", json={"chain_previous": True}
        ).status_code
        == 200
    )
    shots = _shots_of(client, root, project["id"])
    assert shots[1]["chain_block"] == pipeline.CHAIN_BEFORE_CHAIN
    assert shots[2]["chain_block"] is None  # 已开的随时能关


def test_stored_back_to_back_or_close_up_chains_do_not_count(ecom):
    """老数据里连续接、或开了接镜的特写镜头：按自己的分镜图出，不等尾帧。"""
    client, root, app, *_ = ecom
    project = _create(client, root, mode="auto", scenario="demo").json()
    client.post(root + f"/projects/{project['id']}/shots")
    shots = _shots_of(client, root, project["id"])
    ids = [shot["id"] for shot in shots]
    with _session(app) as session:
        row = session.get(EcomVideoProjectRecord, project["id"])
        assert row is not None
        records = (
            session.query(EcomVideoShotRecord)
            .filter_by(project_id=project["id"])
            .order_by(EcomVideoShotRecord.position)
            .all()
        )
        records[3].role = "细节佐证"
        row.settings = {**(row.settings or {}), "chain": ids[1:]}
        session.commit()
        assert pipeline.chained(row) == {ids[1]}
    shots = _shots_of(client, root, project["id"])
    assert [shot["chain_previous"] for shot in shots] == [False, True, False, False]


def test_chained_clip_prompt_guards_the_package(ecom):
    client, root, app, *_ = ecom
    project = _create(client, root, mode="auto", scenario="zhongcao").json()
    path = root + f"/projects/{project['id']}"
    shots = _shots_of(client, root, project["id"])
    target = next(
        shot
        for index, shot in enumerate(shots)
        if index > 0 and shot["chain_block"] is None
    )
    client.patch(path + f"/shots/{target['id']}", json={"chain_previous": True})
    with _session(app) as session:
        row = session.get(EcomVideoProjectRecord, project["id"])
        chained_shot = session.get(EcomVideoShotRecord, target["id"])
        plain = session.get(EcomVideoShotRecord, shots[0]["id"])
        assert row is not None and chained_shot is not None and plain is not None
        assert pipeline.CHAIN_GUARD in pipeline.clip_prompt(row, chained_shot)
        assert pipeline.CHAIN_GUARD not in pipeline.clip_prompt(row, plain)


def test_close_up_detection():
    def shot(role, prompt=""):
        return EcomVideoShotRecord(
            id="x", project_id="p", role=role, image_prompt=prompt
        )

    assert pipeline.closeup(shot("细节佐证"))
    assert pipeline.closeup(shot("卖点三·标签特写"))
    assert pipeline.closeup(shot("包装展示"))
    assert pipeline.closeup(shot("卖点演示", "微距拍耳罩纹理"))
    assert not pipeline.closeup(shot("开场钩子", "中近景，人物拿起耳机"))
    assert not pipeline.closeup(shot("下单号召"))
