"""模型上线状态：Seedance 先「即将上线」——清单里照常有、不能提交、不扣积分；
数据目录里的 model_status.json 不发版就能切回可用。"""

import json
import logging
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app import ecom_canvas_routes, gen_catalog
from app import ecom_video_provider as legacy
from app.ecom_video_models import EcomVideoShotRecord
from app.main import create_app
from app.models import CreditReservationRecord
from tests.test_auth_external import FakeExternalAuthBackend, verified_identity
from tests.test_ecom_canvas_routes import canvas  # noqa: F401
from tests.test_ecom_video_scenarios import _create, _png, ecom  # noqa: F401
from tests.test_gen_models_config import default_models, make_gen  # noqa: F401
from tests.test_gen_routes import account, drive, external_settings, video_body

SEEDANCE = (
    "seedance-2.0-mini",
    "seedance-2.0-fast",
    "seedance-2.0",
    "seedance-2.5-flash",
    "seedance-2.5",
)


@pytest.fixture(autouse=True)
def no_status_file():
    """The override file is process-wide: every test starts and ends without one."""
    gen_catalog.configure_status("")
    yield
    gen_catalog.configure_status("")


def write_status(directory: Path, models: dict) -> None:
    (directory / gen_catalog.STATUS_FILE).write_text(
        json.dumps({"models": models}, ensure_ascii=False), encoding="utf-8"
    )
    gen_catalog.reload_status()


def state(model_id: str) -> str:
    return gen_catalog.availability(gen_catalog.MODEL_IDS[model_id])[0]


def holds(client) -> int:
    with client.app.state.session_factory() as session:
        return session.scalar(select(func.count()).select_from(CreditReservationRecord))


# ------------------------------------------------------------------ 代码默认值


def test_seedance_is_coming_soon_by_default_and_never_the_default():
    for model_id in SEEDANCE:
        spec = gen_catalog.MODEL_IDS[model_id]
        assert gen_catalog.availability(spec) == (
            "coming_soon",
            gen_catalog.COMING_SOON_NOTE,
        )
        entry = gen_catalog.public(spec)
        # 启用清单不变：照常列出，只是不能选
        assert entry["enabled"] is True
        assert entry["availability"] == "coming_soon"
        assert entry["availability_note"] == "即将上线，暂不可用"
    for model_id in ("muse-video", "minimax-h3"):
        entry = gen_catalog.public(gen_catalog.MODEL_IDS[model_id])
        assert (entry["availability"], entry["availability_note"]) == ("available", "")
    assert set(SEEDANCE) <= set(gen_catalog.DEFAULT_ENABLED_VIDEO)

    # 默认模型、手持讲解自动挑的模型都跳过即将上线的，排在前面也一样
    gen_catalog.configure("seedance-2.0-mini,minimax-h3,muse-video")
    assert gen_catalog.default_video().id == "minimax-h3"
    assert legacy.default_video_model() == "MiniMax-H3"  # 旧流程存上游名
    assert gen_catalog.pick_for(first_frame=True).id == "muse-video"
    gen_catalog.configure("seedance-2.0-mini,seedance-2.0")
    assert gen_catalog.default_video() is None
    assert gen_catalog.pick_for(first_frame=True) is None


def test_resolve_refuses_coming_soon_with_a_friendly_message():
    with pytest.raises(gen_catalog.CatalogError) as refused:
        gen_catalog.resolve("video", "seedance-2.5", mock=True)
    assert refused.value.code == "GEN_MODEL_COMING_SOON"
    assert refused.value.message == "该模型即将上线，暂不可用，请换一个模型。"
    assert gen_catalog.resolve("video", "muse-video", mock=True).id == "muse-video"


# ------------------------------------------------------------------ 覆盖文件


def test_override_file_switches_models_without_a_release(tmp_path, caplog):
    gen_catalog.configure_status(tmp_path)
    # 文件不存在：代码默认值
    assert state("seedance-2.0-mini") == "coming_soon"
    write_status(
        tmp_path,
        {
            "seedance-2.0-mini": "available",  # 简写
            "seedance-2.5": {"availability": "available"},
            "muse-video": {"availability": "coming_soon", "note": "线路维护中"},
            "no-such-model": "available",  # 登记表没有：忽略
            "minimax-h3": "maybe",  # 写法不对：忽略
        },
    )
    caplog.set_level(logging.WARNING, logger="app.gen_catalog")
    assert state("seedance-2.0-mini") == "available"
    assert state("seedance-2.5") == "available"
    assert state("seedance-2.0") == "coming_soon"  # 没写的用代码默认值
    muse = gen_catalog.MODEL_IDS["muse-video"]
    assert gen_catalog.availability(muse) == ("coming_soon", "线路维护中")
    assert state("minimax-h3") == "available"
    assert "no-such-model" in caplog.text and "minimax-h3" in caplog.text

    # 旧流程里存的上游名也认
    write_status(tmp_path, {"seedance-2.0fast极速版": "coming_soon"})
    assert state("seedance-2.0-fast-alt") == "coming_soon"
    assert state("seedance-2.0-mini") == "coming_soon"  # 上一版文件的覆盖不再生效

    # 读不出来：全部用代码默认值，不报错
    (tmp_path / gen_catalog.STATUS_FILE).write_text("{oops", encoding="utf-8")
    gen_catalog.reload_status()
    assert state("seedance-2.0-fast-alt") == "available"
    assert state("seedance-2.0-mini") == "coming_soon"
    (tmp_path / gen_catalog.STATUS_FILE).write_text('["x"]', encoding="utf-8")
    gen_catalog.reload_status()
    assert state("muse-video") == "available"

    # 删掉文件：回到代码默认值
    write_status(tmp_path, {"seedance-2.0": "available"})
    assert state("seedance-2.0") == "available"
    (tmp_path / gen_catalog.STATUS_FILE).unlink()
    gen_catalog.reload_status()
    assert state("seedance-2.0") == "coming_soon"


def test_override_file_is_not_read_on_every_request(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(gen_catalog.time, "monotonic", lambda: clock[0])
    reads = []
    real_read = Path.read_text

    def counting(self, *args, **kwargs):
        reads.append(self.name)
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting)
    gen_catalog.configure_status(tmp_path)
    write_status(tmp_path, {"seedance-2.0": "available"})
    for _ in range(50):
        assert state("seedance-2.0") == "available"
    assert reads.count(gen_catalog.STATUS_FILE) == 1

    # 改了文件：间隔没到时还用缓存，到了才看修改时间、重读一次
    path = tmp_path / gen_catalog.STATUS_FILE
    path.write_text(json.dumps({"models": {"seedance-2.0": "coming_soon"}}), "utf-8")
    assert state("seedance-2.0") == "available"
    clock[0] += gen_catalog.STATUS_RECHECK_SECONDS + 1
    assert state("seedance-2.0") == "coming_soon"
    assert reads.count(gen_catalog.STATUS_FILE) == 2
    # 修改时间没变：到了间隔也只看一下修改时间，不重读
    clock[0] += gen_catalog.STATUS_RECHECK_SECONDS + 1
    assert state("seedance-2.0") == "coming_soon"
    assert reads.count(gen_catalog.STATUS_FILE) == 2


def test_the_app_reads_the_file_from_the_library_directory(tmp_path):
    library = tmp_path / "ecom-ruler" / "runtime"
    library.mkdir(parents=True)
    write_status(library, {"seedance-2.0-mini": "available"})
    auth = FakeExternalAuthBackend(identity=verified_identity(email="a@example.com"))
    settings = external_settings(tmp_path).model_copy(
        update={"ecom_library_dir": library}
    )
    create_app(settings, auth)
    assert state("seedance-2.0-mini") == "available"
    # 没配数据目录：只有代码默认值
    create_app(external_settings(tmp_path), auth)
    assert state("seedance-2.0-mini") == "coming_soon"


# ------------------------------------------------------------------ 生成底座（画布）


def test_canvas_job_is_refused_before_any_hold(make_gen, tmp_path):  # noqa: F811
    client, engine, root, workspace = make_gen("")
    models = {m["id"]: m for m in client.get(root + "/catalog").json()["models"]}
    for model_id in SEEDANCE:
        assert models[model_id]["enabled"] is True
        assert models[model_id]["availability"] == "coming_soon"
    assert models["muse-video"]["availability"] == "available"

    body = video_body(model="seedance-2.0-mini")
    for path in ("/jobs", "/quote"):
        refused = client.post(root + path, json=body)
        assert refused.status_code == 400, refused.text
        error = refused.json()["error"]
        assert error["code"] == "GEN_MODEL_COMING_SOON"
        assert "该模型即将上线，暂不可用" in error["message"]
    assert account(client, workspace) == (1000, 0)
    assert holds(client) == 0

    # 覆盖文件切回可用：同一个请求照常建任务、预扣
    gen_catalog.configure_status(tmp_path)
    write_status(tmp_path, {"seedance-2.0-mini": "available"})
    made = client.post(root + "/jobs", json=body)
    assert made.status_code < 300, made.text
    assert holds(client) == 1
    drive(client, engine)


# ------------------------------------------------------------ 项目流程


def test_project_flow_refuses_coming_soon_without_holding(ecom, tmp_path):  # noqa: F811
    client, root, app, *_ = ecom
    offered = {m["id"]: m for m in client.get(root + "/catalog").json()["video_models"]}
    assert offered["seedance-2.0"]["availability"] == "coming_soon"
    assert offered["seedance-2.0"]["availability_note"] == "即将上线，暂不可用"
    assert offered["muse-video"]["availability"] == "available"
    assert next(iter(offered)) == "muse-video"  # 默认的排第一

    def refused(response):
        assert response.status_code == 400, response.text
        assert response.json()["error"]["code"] == "GEN_MODEL_COMING_SOON"
        return response.json()["error"]["message"]

    message = refused(
        _create(client, root, mode="single", info="x", video_model="seedance-2.0")
    )
    assert message == "该模型即将上线，暂不可用，请换一个模型。"
    refused(
        _create(client, root, mode="auto", scenario="demo", video_model="seedance-2.0")
    )
    refused(
        client.post(
            root + "/free/plan", json={"info": "海边", "video_model": "seedance-2.0"}
        )
    )
    assert holds(client) == 0

    # 之前（可用时）建的项目，存着 Seedance
    gen_catalog.configure_status(tmp_path)
    write_status(tmp_path, {"seedance-2.0": "available"})
    made = _create(client, root, mode="single", info="x", video_model="seedance-2.0")
    assert made.status_code == 200, made.text
    project = made.json()
    shot_id = project["shots"][0]["id"]
    with app.state.session_factory() as session:
        row = session.get(EcomVideoShotRecord, shot_id)
        row.video_status, row.video_error = "failed", "x"
        session.commit()
    before = holds(client)

    # 改回即将上线：重新生成被拒，不新增预扣；整片换模型不能换成它，换回默认的可以
    write_status(tmp_path, {})
    assert "请把这个镜头换成已开放的模型" in refused(
        client.post(root + f"/projects/{project['id']}/shots/{shot_id}/video")
    )
    assert holds(client) == before
    refused(
        client.patch(
            root + f"/projects/{project['id']}", json={"video_model": "seedance-2.5"}
        )
    )
    switched = client.patch(
        root + f"/projects/{project['id']}", json={"video_model": "muse-video"}
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["shots"][0]["video_model"] == "muse-video"


# ------------------------------------------------------------ 画布模板


def test_templates_swap_coming_soon_models_when_served(canvas, monkeypatch, tmp_path):  # noqa: F811
    client, _, _, root = canvas
    node = lambda node_id, kind, model=None: {  # noqa: E731
        "id": node_id,
        "type": kind,
        "metadata": {"status": "idle", **({"model": model} if model else {})},
    }
    template = {
        "id": "tpl-test",
        "document": {
            "nodes": [
                node("a", "video", "polaris::seedance-2.0-mini"),
                node("b", "video", "seedance-2.5"),
                node("c", "video", "polaris::muse-video"),
                node("d", "image", "polaris::gpt-image-2"),
                node("e", "video"),
                node("f", "video", "polaris::not-in-table"),
                {"id": "g", "type": "text"},
            ],
            "connections": [],
        },
    }
    monkeypatch.setattr(
        ecom_canvas_routes, "_templates", lambda: {"tpl-test": template}
    )

    def models():
        served = client.get(f"{root}/templates/tpl-test").json()
        return [(n.get("metadata") or {}).get("model") for n in served["nodes"]]

    assert models() == [
        "polaris::muse-video",
        "muse-video",
        "polaris::muse-video",
        "polaris::gpt-image-2",
        None,
        "polaris::not-in-table",
        None,
    ]
    # 模板文件本身不改：恢复可用后照原样下发
    assert template["document"]["nodes"][0]["metadata"]["model"].endswith("mini")
    gen_catalog.configure_status(tmp_path)
    write_status(tmp_path, {"seedance-2.0-mini": "available"})
    assert models()[:2] == ["polaris::seedance-2.0-mini", "muse-video"]


def test_real_templates_never_hand_out_a_coming_soon_model(canvas):  # noqa: F811
    client, _, _, root = canvas
    for item in client.get(f"{root}/templates").json():
        document = client.get(f"{root}/templates/{item['id']}").json()
        for node in document["nodes"]:
            value = (node.get("metadata") or {}).get("model") or ""
            spec = gen_catalog.MODEL_IDS.get(value.rpartition("::")[2])
            assert spec is None or gen_catalog.is_available(spec), (item["id"], value)


def test_default_for_each_kind_skips_coming_soon():
    assert gen_catalog.default_for("video").id == "muse-video"
    assert gen_catalog.default_for("image").kind == "image"
    gen_catalog.configure("seedance-2.0,seedance-2.5")
    assert gen_catalog.default_for("video") is None
