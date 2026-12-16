import json
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app import ecom_ref_analyze as analyze
from app import ecom_video_engine as scheduler
from app import ecom_video_pipeline as pipeline
from app import ecom_video_provider as provider
from app import gen_catalog, gen_provider
from app import video_replica_wuye as wuye
from app.ecom_video_models import EcomVideoShotRecord
from app.video_replica_models import REPLICA_VIDEO_MODEL, VideoReplicaRecord
from tests.test_ecom_ref import _count, _make_video, _png, ref  # noqa: F401
from tests.test_gen_project_billing import account, assets, holds, set_balance


@pytest.fixture
def replica(ref, monkeypatch):  # noqa: F811
    original = provider.chat

    def chat(settings, system, text, images=None, **kwargs):
        if system.startswith("你是极光的视频改编助手"):
            ref["calls"].append(("replica", text, len(images or [])))
            return json.dumps(
                {
                    "summary": "保留步骤和机位，换成窗边的背景。",
                    "shots": [
                        {"edit": "把背景换成窗边", "motion": "沿原来的运动方向推近"}
                        for _ in range(_count(text))
                    ],
                }
            )
        system = {
            analyze.REPLICA_SHOT_SYSTEM: analyze.SHOT_SYSTEM,
            analyze.REPLICA_SUMMARY_SYSTEM: analyze.SUMMARY_SYSTEM,
        }.get(system, system)
        return original(settings, system, text, images, **kwargs)

    monkeypatch.setattr(provider, "chat", chat)
    monkeypatch.setenv("POLARIS_ECOM_REF_GENERATE", "false")
    ref["legacy"] = ref["root"]
    ref["root"] = ref["root"].removesuffix("/reference") + "/replica"
    ref["ledger"] = ref["root"].removesuffix("/replica")
    ref["source"] = _make_video(
        ref["tmp"] / "tutorial.mp4", [("black", 2.5), ("white", 2.5)], True
    ).read_bytes()
    return ref


def upload(env, *, request_id=None, consent=True):
    return env["client"].post(
        env["root"] + "/projects",
        data={"request_id": request_id or str(uuid4()), "consent": str(consent)},
        files={"video_file": ("教程.mp4", env["source"], "video/mp4")},
    )


def update_material(client, path, project, slot, media):
    response = client.put(
        f"{path}/materials/{slot}",
        data={"revision": project["revision"]},
        files={"image": ("reference.png", media, "image/png")},
    )
    assert response.status_code == 200, response.text
    return response.json()


def plan(client, path, project, *, requirement="保留教程步骤，把背景换成窗边"):
    response = client.post(
        f"{path}/plans",
        json={
            "revision": project["revision"],
            "title": project["title"],
            "requirement": requirement,
            "audio": "source",
        },
    )
    assert response.status_code == 200, response.text
    review = client.get(path).json()
    assert review["status"] == "review", review
    return review


def test_replica_keeps_version_materials_and_invalidates_changed_drafts(replica):
    client, root = replica["client"], replica["root"]
    assert upload(replica, consent=False).status_code == 422
    request_id = str(uuid4())
    draft = upload(replica, request_id=request_id).json()
    assert upload(replica, request_id=request_id).json()["id"] == draft["id"]
    path = f"{root}/projects/{draft['id']}"
    assert (
        client.get(f"{path}/source", headers={"Range": "bytes=0-31"}).status_code == 206
    )
    invalid = client.put(
        f"{path}/materials/scene",
        data={"revision": draft["revision"]},
        files={"image": ("invalid.png", b"invalid image", "image/png")},
    )
    assert invalid.status_code == 422
    assert client.get(path).json()["revision"] == draft["revision"]

    scenery = _png()
    draft = update_material(client, path, draft, "scene", scenery)
    first = plan(client, path, draft)
    v1 = first["version"]["id"]
    assert first["credits"] > 0 and first["shots"]
    assert holds(replica["app"]) == []
    updated = client.delete(
        f"{path}/materials/scene", params={"revision": first["revision"]}
    ).json()
    assert updated["credits"] is None
    denied = client.post(
        f"{path}/versions/{v1}/produce",
        json={"credits": first["credits"], "revision": updated["revision"]},
    )
    assert denied.status_code == 409
    assert denied.json()["error"]["code"] == "REPLICA_PLAN_OUTDATED"

    described = sum(call[0] == analyze.SHOT_SYSTEM[:12] for call in replica["calls"])
    second = plan(client, path, updated, requirement="保留步骤，改成黄昏")
    assert second["version"]["number"] == 2
    assert (
        sum(call[0] == analyze.SHOT_SYSTEM[:12] for call in replica["calls"])
        == described
    )
    old = client.get(path, params={"version": v1}).json()
    assert old["materials"] == ["scene"] and old["credits"] is None
    assert client.get(f"{path}/materials/scene").status_code == 404
    assert (
        client.get(f"{path}/materials/scene", params={"version": v1}).content == scenery
    )
    assert client.get(f"{replica['legacy']}/analyses").json() == []
    assert client.get(f"{replica['ledger']}/projects/{v1}").status_code == 404
    assert len(client.get(f"{root}/projects").json()) == 1

    different_video = _make_video(
        replica["tmp"] / "replacement.mp4", [("navy", 2)], False
    ).read_bytes()
    replacement = client.post(
        f"{path}/source",
        data={"revision": second["revision"], "consent": "true"},
        files={"video_file": ("replacement.mp4", different_video, "video/mp4")},
    )
    assert replacement.status_code == 200, replacement.text
    assert replacement.json()["source_id"] != second["source_id"]
    assert replacement.json()["credits"] is None
    assert client.get(f"{path}/source").content == different_video
    assert (
        client.get(f"{path}/source", params={"version": v1}).content
        == replica["source"]
    )


def test_replica_production_claims_once_and_delivers_the_complete_film(
    replica, monkeypatch
):
    client, root, app = replica["client"], replica["root"], replica["app"]
    draft = upload(replica).json()
    path = f"{root}/projects/{draft['id']}"
    review = plan(client, path, draft)
    version = review["version"]["id"]
    label = f"{path}/versions/{version}/produce"
    shot_id = review["shots"][0]["id"]
    edited = client.patch(
        f"{path}/versions/{version}/shots/{shot_id}",
        json={
            "revision": review["revision"],
            "image_prompt": "沿用原构图，光线变柔",
            "video_prompt": "镜头向右跟拍",
        },
    ).json()
    assert edited["shots"][0]["video_prompt"] == "镜头向右跟拍"
    assert (
        client.post(
            label, json={"revision": review["revision"], "credits": review["credits"]}
        ).status_code
        == 409
    )

    cost = edited["credits"]
    assert cost > 1
    payload = {"revision": edited["revision"], "credits": cost}
    ledger = replica["ledger"]
    set_balance(app, ledger, cost - 1)
    assert client.post(label, json=payload).status_code == 402
    assert holds(app) == []
    set_balance(app, ledger, 1000)
    assert client.post(label, json={**payload, "credits": cost + 1}).status_code == 409
    assert client.post(label, json=payload).status_code == 200
    assert client.post(label, json=payload).status_code == 200
    assert len(replica["edits"]) == len(review["shots"])
    assert sum(action == "gen_video" for action, _, _ in holds(app)) == len(
        review["shots"]
    )

    monkeypatch.setattr(scheduler, "POLL_EVERY", timedelta())
    settings = replica["settings"].model_copy(update={"ecom_video_mock_seconds": 0})
    engine = scheduler.EcomVideoEngine(app.state.session_factory, settings)
    monkeypatch.setattr(engine.net, "submit", lambda job, *args: job(*args))
    monkeypatch.setattr(engine, "submit_job", app.state.ecom_video_engine.submit_job)
    try:
        for _ in range(8):
            if engine.tick() == 0:
                break
    finally:
        engine.stop()

    completed = client.get(path).json()
    assert completed["status"] == "ready", completed
    assert completed["version"]["film_resolution"] == "720p"
    assert all(shot["video_status"] == "ready" for shot in completed["shots"])
    assert account(app, ledger) == (1000 - cost, 0)
    assert all(status == "settled" for _, status, _ in holds(app))
    assert app.state.ecom_video_engine.jobs.count("run_ref_compose") == 1
    assert len(assets(app)) >= len(review["shots"]) + 1
    film_path = f"{path}/versions/{version}/film"
    result = client.get(film_path, headers={"Range": "bytes=0-15"})
    assert result.status_code == 206 and result.content[4:8] == b"ftyp"
    download = client.get(film_path, params={"download": True})
    assert "attachment" in download.headers["Content-Disposition"]
    saved = replica["tmp"] / "complete.mp4"
    saved.write_bytes(download.content)
    info = analyze.probe(settings, saved)
    assert info["has_audio"]
    assert info["duration"] == pytest.approx(completed["source_duration"], abs=0.15)


def test_interrupted_replica_submission_keeps_the_original_attempt(
    replica, monkeypatch
):
    client, root, app = replica["client"], replica["root"], replica["app"]
    set_balance(app, replica["ledger"], 1000)
    draft = upload(replica).json()
    path = f"{root}/projects/{draft['id']}"
    review = plan(client, path, draft)
    version = review["version"]["id"]
    payload = {"revision": review["revision"], "credits": review["credits"]}
    route = f"{path}/versions/{version}/produce"
    assert client.post(route, json=payload).status_code == 200
    shot_id = review["shots"][0]["id"]
    with app.state.session_factory() as session:
        shot = session.get(EcomVideoShotRecord, shot_id)
        assert shot is not None
        shot.video_task_id = scheduler.REPLICA_SUBMITTING
        session.commit()

    def submit(*args, **kwargs):
        pytest.fail("An indeterminate submission must not reach the provider twice")

    monkeypatch.setattr(provider, "submit_video", submit)
    monkeypatch.setattr(gen_provider, "submit_video", submit)
    engine = scheduler.EcomVideoEngine(app.state.session_factory, replica["settings"])
    try:
        engine.step(shot_id)
        engine.step(shot_id)
    finally:
        engine.stop()

    queried = client.get(path).json()
    assert queried["shots"][0]["video_status"] == "reconciliation"
    assert any(
        action == "gen_video" and status == "active" for action, status, _ in holds(app)
    )


def test_replica_913_submits_the_frozen_video_and_materials_to_wuye(
    replica, monkeypatch
):
    client, root, app = replica["client"], replica["root"], replica["app"]
    set_balance(app, replica["ledger"], 1000)
    draft = upload(replica).json()
    path = f"{root}/projects/{draft['id']}"
    draft = update_material(client, path, draft, "person", _png("blue"))
    review = plan(client, path, draft)
    version = review["version"]["id"]
    assert len(review["shots"]) == 1
    shot_id = review["shots"][0]["id"]
    assert not gen_catalog.is_enabled(wuye.SPEC)
    route = f"{path}/versions/{version}/produce"
    request = {"revision": review["revision"], "credits": review["credits"]}
    assert client.post(route, json=request).status_code == 200

    settings = replica["settings"].model_copy(
        update={
            "video_replica_wuye_api_key": SecretStr("replica-test-token"),
            "ecom_video_wuye_api_key": SecretStr("ecom-test-token"),
        }
    )
    returned = _make_video(
        replica["tmp"] / "supplier-output.mp4", [("blue", 15.0)], True
    ).read_bytes()
    operations = []
    test_auth = {"Authorization": "Bearer replica-test-token"}
    published = {}

    def publish(_settings, path):
        url = f"https://media.example.test/{path.name}"
        published[url] = path
        return url

    def post(url, *, headers, json, timeout):
        assert url == "https://www.wuyeai.cn/v1/videos"
        assert headers == test_auth
        assert json["model"] == REPLICA_VIDEO_MODEL
        assert json["duration"] == 15 and json["resolution"] == "768p"
        assert "@图1" in json["prompt"] and "@图2 是人物参考" in json["prompt"]
        assert "@视频1" in json["prompt"]
        assert len(json["referenceImages"]) == 2
        assert len(json["referenceVideos"]) == 1
        assert (
            set(json["referenceImages"] + json["referenceVideos"]) == published.keys()
        )
        ref_clip = published[json["referenceVideos"][0]]
        info = analyze.probe(settings, ref_clip)
        assert not info["has_audio"]
        assert info["duration"] == pytest.approx(review["source_duration"], abs=0.15)
        operations.append("submit")
        return httpx.Response(201, json={"id": "task_913", "status": "queued"})

    def get(url, *, headers, timeout):
        assert url == "https://www.wuyeai.cn/v1/videos/task_913"
        assert headers == test_auth
        operations.append("poll")
        return httpx.Response(200, json={"id": "task_913", "status": "completed"})

    def download(url, headers, partial: Path):
        assert url == "https://www.wuyeai.cn/v1/videos/task_913/content"
        assert headers == test_auth
        operations.append("download")
        partial.write_bytes(returned)

    def old_video_route(*args, **kwargs):
        pytest.fail("Replica clips must not take the default e-commerce video route")

    monkeypatch.setattr(provider, "submit_video", old_video_route)
    monkeypatch.setattr(wuye.delivery, "publish", publish)
    monkeypatch.setattr(gen_provider.httpx, "post", post)
    monkeypatch.setattr(gen_provider.httpx, "get", get)
    monkeypatch.setattr(provider, "stream_to_file", download)
    engine = scheduler.EcomVideoEngine(app.state.session_factory, settings)
    monkeypatch.setattr(engine, "submit_job", app.state.ecom_video_engine.submit_job)
    try:
        engine.step(shot_id)
        engine.step(shot_id)
    finally:
        engine.stop()

    assert operations == ["submit", "poll", "download"]
    finished = client.get(path).json()
    assert finished["status"] == "ready", finished
    assert finished["source_duration"] == review["source_duration"]
    assert settings.ecom_video_mock
    assert settings.ecom_video_wuye_api_key.get_secret_value() == "ecom-test-token"


def test_replica_clip_with_the_original_product_is_redone_without_reference(
    replica, monkeypatch
):
    """12-13 dev: Minimax followed the original clip from frame 0 and brought the
    original product back. A clip that fails the check is submitted once more
    without the reference video; the redo is not checked again."""
    client, root, app = replica["client"], replica["root"], replica["app"]
    set_balance(app, replica["ledger"], 1000)
    draft = upload(replica).json()
    path = f"{root}/projects/{draft['id']}"
    draft = update_material(client, path, draft, "person", _png("blue"))
    review = plan(client, path, draft)
    version = review["version"]["id"]
    shot_id = review["shots"][0]["id"]
    route = f"{path}/versions/{version}/produce"
    request = {"revision": review["revision"], "credits": review["credits"]}
    assert client.post(route, json=request).status_code == 200

    settings = replica["settings"].model_copy(
        update={"video_replica_wuye_api_key": SecretStr("replica-test-token")}
    )
    returned = _make_video(
        replica["tmp"] / "supplier-output.mp4", [("blue", 15.0)], True
    ).read_bytes()
    bodies = []
    checked = []

    def publish(_settings, path):
        return f"https://media.example.test/{path.name}"

    def post(url, *, headers, json, timeout):
        bodies.append(json)
        return httpx.Response(
            201, json={"id": f"task_{len(bodies)}", "status": "queued"}
        )

    def get(url, *, headers, timeout):
        task = url.rsplit("/", 1)[-1]
        return httpx.Response(200, json={"id": task, "status": "completed"})

    def download(url, headers, partial: Path):
        partial.write_bytes(returned)

    def check(settings, project, shot, clip):
        checked.append(clip.name)
        return "视频里出现了别的商品或包装（第一张左侧银色软管）"

    monkeypatch.setattr(wuye.delivery, "publish", publish)
    monkeypatch.setattr(gen_provider.httpx, "post", post)
    monkeypatch.setattr(gen_provider.httpx, "get", get)
    monkeypatch.setattr(provider, "stream_to_file", download)
    monkeypatch.setattr(scheduler, "replica_clip_problem", check)
    engine = scheduler.EcomVideoEngine(app.state.session_factory, settings)
    monkeypatch.setattr(engine, "submit_job", app.state.ecom_video_engine.submit_job)
    try:
        for _ in range(4):
            engine.step(shot_id)
    finally:
        engine.stop()

    assert len(bodies) == 2 and len(checked) == 1
    first, redo = bodies
    assert len(first["referenceVideos"]) == 1 and "@视频1" in first["prompt"]
    assert "referenceVideos" not in redo and "@视频1" not in redo["prompt"]
    assert "只出现@图1里的这件商品" in redo["prompt"]
    assert redo["referenceImages"] == first["referenceImages"]
    finished = client.get(path).json()
    assert finished["shots"][0]["video_status"] == "ready", finished
    directory = pipeline.project_dir(settings, review["version"]["id"])
    clips = sorted(directory.glob("clip-*.mp4"))
    assert len(clips) == 1 and clips[0].name != checked[0]  # the first clip is gone
    assert not list(directory.glob("drift-*.keep"))
    # only one charge: the redo is ours
    assert sum(1 for action, _, _ in holds(app) if action == "gen_video") == 1


def test_replica_requires_replanning_old_model_before_charging(replica):
    client, root, app = replica["client"], replica["root"], replica["app"]
    draft = upload(replica).json()
    path = f"{root}/projects/{draft['id']}"
    review = plan(client, path, draft)
    with app.state.session_factory() as session:
        shot = session.get(EcomVideoShotRecord, review["shots"][0]["id"])
        assert shot is not None
        shot.video_model = "muse-video"
        session.commit()

    assert client.get(path).json()["credits"] is None
    route = f"{path}/versions/{review['version']['id']}/produce"
    receipt = client.post(
        route, json={"revision": review["revision"], "credits": review["credits"]}
    )
    assert receipt.status_code == 409
    assert "REPLICA_MODEL_CHANGED" in receipt.text
    assert holds(app) == []


def test_replica_batch_pairs_assets_with_shared_source_analyses(replica):
    client, root = replica["client"], replica["root"]
    request_data = {
        "request_id": str(uuid4()),
        "title": "窗边教程",
        "requirement": "换人，保留动作与运镜",
        "consent": "true",
    }
    files = [
        ("videos", (f"视频{i}.mp4", replica["source"], "video/mp4")) for i in range(2)
    ] + [
        ("people", (f"人物{i}.png", _png(color=(i, 50, 90)), "image/png"))
        for i in range(2)
    ]
    response = client.post(f"{root}/batches", data=request_data, files=files)
    assert response.status_code == 200, response.text
    items = response.json()
    assert len(items) == 4
    repeated = client.post(f"{root}/batches", data=request_data, files=files).json()
    assert {item["id"] for item in repeated} == {item["id"] for item in items}
    with replica["app"].state.session_factory() as session:
        rows = list(session.scalars(select(VideoReplicaRecord)))
        assert len({row.analysis_id for row in rows}) == 2
        assert len({row.materials["person"] for row in rows}) == 2
