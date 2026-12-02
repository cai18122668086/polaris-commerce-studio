"""Full-suite queue integration and semantic clock bridge; no provider calls."""

import json
import sys
from uuid import uuid4

import pytest

from app import video_editing_apple_pipeline as pipeline
from app import video_editing_planning_store as store
from app import video_editing_planning_worker as worker
from app.bihuo_suite import registry
from app.video_editing_apple_contracts import build_request, compile_render_input
from app.video_editing_contracts import EditingPlanningTaskCreate
from tests.test_video_editing_apple_contracts import plan, span, transcript
from tests.test_video_editing_apple_pipeline import SuiteProvider
from tests.test_video_editing_planning_tasks import enable_fixture
from tests.test_video_projects import base

pytest_plugins = [
    "tests.test_video_projects",
    "tests.test_video_editing_apple_pipeline",
]


def test_selected_style_reaches_the_single_full_script_request():
    meta = registry.definition("bihuo-36-v1")
    body, _ = build_request(
        transcript(),
        "fixture",
        [],
        template_profile={
            **meta,
            "engine": registry.ENGINE,
            "version": "1.0.0",
            "flow": meta["description"],
        },
    )
    payload = json.loads(body["messages"][1]["content"])
    assert payload["template"]["id"] == "bihuo-36-v1"
    assert payload["transcript"]["tokens"][-1]["id"] == "w17"
    assert meta["name"] in body["messages"][0]["content"]
    assert "你为苹果极简" not in body["messages"][0]["content"]


def test_shared_resolver_preserves_all_native_word_times(tmp_path):
    value = plan()
    value.update(body_variant="points", materials=[], points=[span(3, 5)])
    captured = {}

    options_seen = {}

    def compile_suite(resolved, **options):
        captured.update(resolved)
        options_seen.update(options)
        return {"duration": resolved["duration"], "source": options["source_path"]}

    result = compile_render_input(
        value,
        transcript(),
        {},
        str(tmp_path / "source.mp4"),
        {},
        creative_options={
            "name_card": {"enabled": True, "name": "", "description": "知识博主"},
            "foreground_cache": {"source_sha256": "host-bound", "frames": {}},
        },
        recipe_compiler=compile_suite,
    )
    assert result["duration"] == 18
    assert captured["tokens"] == [
        token.model_dump(mode="json") for token in transcript().tokens
    ]
    assert captured["points"][0]["start"] == 3
    assert captured["conclusion"]["second"]["end"] == 18
    assert options_seen["creative_options"]["name_card"]["enabled"] is True
    assert (
        options_seen["creative_options"]["foreground_cache"]["source_sha256"]
        == "host-bound"
    )


def test_text_only_template_excludes_materials_from_model_request():
    meta = registry.definition("bihuo-36-v1")
    body, _ = build_request(
        transcript(),
        "fixture",
        [{"id": "uploaded", "kind": "image"}],
        template_profile={
            **meta,
            "engine": registry.ENGINE,
            "version": "1",
            "flow": meta["description"],
        },
    )
    assert json.loads(body["messages"][1]["content"])["available_materials"] == []
    assert "materials必须为空" in body["messages"][0]["content"]


def test_video_stays_in_picture_style_full_script_request():
    from app.bihuo_suite.video_materials import capabilities

    meta = registry.definition("bihuo-09-v1")
    video = {
        "id": "material-video",
        "kind": "video",
        "duration_ms": 1500,
        "sha256": "a" * 64,
        "viewed_identity": "实际短片",
        "semantic_use": "对应口播的操作画面",
    }
    body, _ = build_request(
        transcript(),
        "fixture",
        [video],
        template_profile={
            **meta,
            "capabilities": capabilities(meta),
            "engine": registry.ENGINE,
            "version": "1",
            "flow": meta["description"],
        },
    )
    assert json.loads(body["messages"][1]["content"])["available_materials"] == [video]


@pytest.mark.parametrize("template_id", ["bihuo-09-v1", "bihuo-36-v1"])
def test_picture_style_accepts_video_in_owner_scoped_preparation(
    suite_fixture, monkeypatch, template_id
):
    from app import video_editing_material_routes as uploads

    client, _auth, ws, settings, _source, task = suite_fixture
    identity = {
        "engine": registry.ENGINE,
        "template_id": template_id,
        "version": "fixture",
        "sha256": "d" * 64,
    }
    monkeypatch.setattr(store, "suite_bundle", lambda *_: identity)
    monkeypatch.setattr(pipeline, "suite_bundle", lambda *_: identity)
    module = sys.modules["app.video_editing_apple_contracts"]
    prior = module.build_request
    monkeypatch.setattr(module, "build_request", lambda *a, **_k: prior(*a))
    monkeypatch.setattr(uploads, "metadata", lambda *_: (96, 64, 400))
    uploaded = client.post(
        base(ws) + f"/projects/{task['project_id']}/editing-materials",
        data={
            "request_id": str(uuid4()),
            "label": "操作短片",
            "description": "实际操作过程",
        },
        files={"file": ("clip.mp4", b"owner-supplied-video-fixture", "video/mp4")},
    )
    assert uploaded.status_code == 201, uploaded.text
    material = uploaded.json()
    response = client.post(
        base(ws) + f"/editing-tasks/{task['id']}/planning-tasks",
        json={
            "request_id": str(uuid4()),
            "template_id": template_id,
            "material_ids": [material["id"]],
            "music": "off",
        },
    )
    assert response.status_code == 200, response.text
    from app.video_editing_task_models import EditingPlanningTaskRecord

    with client.app.state.session_factory() as session:
        row = session.get(EditingPlanningTaskRecord, response.json()["id"])
        video = row.snapshot["tutorial_context"]["recordings"][0]
        assert video["id"] == "material-" + material["id"]
        assert video["duration_ms"] == 400
        assert all(card["kind"] != "video" for card in row.snapshot["asset_cards"])
    worker.process(response.json()["id"], settings, client.app.state.session_factory)
    view = client.get(
        base(ws) + f"/editing-planning-tasks/{response.json()['id']}"
    ).json()
    assert view["status"] == "prepared", view

    # A template with no native image slots still captures and carries the
    # complete shared recording plan into the ordinary website preview task.
    from app.bihuo_suite import planning as bihuo_planning
    from app.video_editing_task_models import EditingTaskRecord

    monkeypatch.setattr(bihuo_planning, "verify_plan", module.verify_plan)
    enable_fixture(settings)
    generated = client.post(
        base(ws) + f"/editing-tasks/{task['id']}/planning-tasks",
        json={
            "request_id": str(uuid4()),
            "mode": "generate",
            "prepared_task_id": view["id"],
        },
    ).json()

    class TutorialProvider:
        calls = 0

        def request(self, *_args, **kwargs):
            self.calls += 1
            payload = json.loads(kwargs["json"]["messages"][1]["content"])
            assert payload["tutorial_material_plan"]["required_recordings"] == [video]
            words = payload["words"]
            result = {
                "suite_fixture": True,
                "tutorial_steps": [
                    {
                        "asset_id": video["id"],
                        "first_token_id": words[0]["id"],
                        "last_token_id": words[-1]["id"],
                    }
                ],
            }
            return {
                "choices": [{"message": {"content": json.dumps(result)}}],
                "model": "fixture",
            }

    provider = TutorialProvider()
    worker.process(
        generated["id"], settings, client.app.state.session_factory, provider
    )
    completed = client.get(
        base(ws) + f"/editing-planning-tasks/{generated['id']}"
    ).json()
    assert completed["status"] == "completed", completed
    preview = client.post(
        base(ws) + f"/editing-planning-tasks/{generated['id']}/preview"
    )
    assert preview.status_code == 200, preview.text
    with client.app.state.session_factory() as session:
        row = session.get(EditingTaskRecord, preview.json()["id"])
        assert row.options["tutorial_material_ids"] == [material["id"]]
    assert provider.calls == 1


def test_installed_silver_and_optional_identity_use_real_runtime(tmp_path):
    assert registry.available("bihuo-36-v1")
    assert not registry.available("not-a-template")
    source = tmp_path / "source.mp4"
    source.write_bytes(b"compile-only-source")
    resolved = {
        "duration": 18,
        "title": "商品图",
        "opening_end": 3,
        "captions": [{"text": "先看商品图", "time": [3, 6]}],
        "chapters": [],
        "conclusion": None,
        "materials": [],
    }
    empty = registry.compile_request(
        "bihuo-36-v1", resolved, source_path=str(source), creative_options={}
    )
    named = registry.compile_request(
        "bihuo-36-v1",
        resolved,
        source_path=str(source),
        creative_options={"name_card": {"enabled": True, "name": "讲师"}},
    )
    assert empty["config"]["identity"]["enabled"] is False
    assert named["config"]["identity"]["name"] == "讲师"
    assert named["config"]["frame_count"] == 450


def test_new_style_prepare_generate_preview_keeps_its_identity(
    suite_fixture, monkeypatch
):
    client, _auth, ws, settings, source, task = suite_fixture
    identity = {
        "engine": registry.ENGINE,
        "template_id": "bihuo-36-v1",
        "version": "fixture",
        "sha256": "d" * 64,
    }
    monkeypatch.setattr(store, "suite_bundle", lambda *_: identity)
    monkeypatch.setattr(pipeline, "suite_bundle", lambda *_: identity)
    module = sys.modules["app.video_editing_apple_contracts"]
    from app.bihuo_suite import planning as bihuo_planning

    monkeypatch.setattr(bihuo_planning, "verify_plan", module.verify_plan)
    prior = module.build_request
    monkeypatch.setattr(module, "build_request", lambda *args, **_kw: prior(*args))
    endpoint = base(ws) + f"/editing-tasks/{task['id']}/planning-tasks"
    prepared = client.post(
        endpoint,
        json={
            "request_id": str(uuid4()),
            "template_id": "bihuo-36-v1",
            "music": "off",
            "creative_options": {"name_card": {"enabled": False}},
        },
    )
    assert prepared.status_code == 200, prepared.text
    pid = prepared.json()["id"]
    worker.process(pid, settings, client.app.state.session_factory)
    view = client.get(base(ws) + f"/editing-planning-tasks/{pid}").json()
    assert view["status"] == "prepared", view
    assert view["template_id"] == "bihuo-36-v1"
    enable_fixture(settings)
    created = client.post(
        endpoint,
        json={"request_id": str(uuid4()), "mode": "generate", "prepared_task_id": pid},
    )
    assert created.status_code == 200, created.text
    provider = SuiteProvider()
    plan_id = created.json()["id"]
    worker.process(plan_id, settings, client.app.state.session_factory, provider)
    preview = client.post(base(ws) + f"/editing-planning-tasks/{plan_id}/preview")
    assert preview.status_code == 200, preview.text
    assert preview.json()["template_id"] == "bihuo-36-v1"
    assert preview.json()["source_id"] == source
    assert (
        client.post(base(ws) + f"/editing-planning-tasks/{plan_id}/preview").json()[
            "id"
        ]
        == preview.json()["id"]
    )
    assert provider.calls == 1
    request = EditingPlanningTaskCreate(
        request_id=uuid4(), template_id="bihuo-36-v1", creative_options={}
    )
    assert request.creative_options is not None


def test_kaipai_prepare_keeps_recordings_in_its_native_material_plan(
    suite_fixture, monkeypatch
):
    from app.bihuo_suite.kaipai import fonts
    from app.video_editing_materials import PREFIX

    client, _auth, ws, _settings, _source, task = suite_fixture
    material_id = str(uuid4())
    asset_id = PREFIX + material_id
    monkeypatch.setattr(fonts, "ready", lambda _: True)
    identity = {"engine": registry.ENGINE, "version": "fixture", "sha256": "d" * 64}
    monkeypatch.setattr(store, "suite_bundle", lambda *_: identity)
    monkeypatch.setattr(
        store,
        "project_material_files",
        lambda *_: {
            asset_id: {
                "kind": "video",
                "sha256": "a" * 64,
                "semantic_use": "选商品时显示",
                "viewed_identity": "录屏",
                "duration_ms": 3000,
            }
        },
    )
    response = client.post(
        base(ws) + f"/editing-tasks/{task['id']}/planning-tasks",
        json={
            "request_id": str(uuid4()),
            "template_id": "kaipai-04",
            "material_ids": [material_id],
        },
    )
    assert response.status_code == 200, response.text
    with client.app.state.session_factory() as session:
        plan_task = session.get(store.EditingPlanningTaskRecord, response.json()["id"])
        assert "tutorial_context" not in plan_task.snapshot
        [card] = [c for c in plan_task.snapshot["asset_cards"] if c["id"] == asset_id]
        assert (card["id"], card["kind"], card["duration_ms"]) == (
            asset_id,
            "video",
            3000,
        )
