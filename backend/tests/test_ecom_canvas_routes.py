"""无限画布（合同 4）：存储隔离、摘要冲突、软删、模板。"""

import json
import threading

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.auth import get_principal
from app.ecom_canvas_routes import TEMPLATE_DIR, digest_of
from app.main import create_app
from app.models import WorkspaceMemberRecord
from app.video_studio_access import require_video_studio_access
from tests.test_auth_external import (
    FakeExternalAuthBackend,
    external_settings,
    verified_identity,
)

PREVIEW = "1474953130@qq.com"
USER_A = verified_identity(primary_user_id="st_user_a", email=PREVIEW)
USER_B = verified_identity(primary_user_id="st_user_b", email="b@example.com")


@pytest.fixture
def canvas(tmp_path):
    auth = FakeExternalAuthBackend(identity=USER_A)
    settings = external_settings(tmp_path).model_copy(
        update={
            "video_media_dir": tmp_path / "video",
            "ecom_video_enabled": True,
            "ecom_canvas_enabled": True,
        }
    )
    app = create_app(settings, auth)
    with TestClient(app) as client:
        workspace = client.get("/api/v1/workspaces").json()[0]["id"]
        yield (
            client,
            auth,
            workspace,
            f"/api/v1/ecom-video/workspaces/{workspace}/canvas",
        )


def as_user(client, auth, identity):
    """切换登录用户；B 不在视频预览名单里，测试里放开名单门，只验证数据隔离。"""
    auth.identity = identity
    if identity is USER_B:
        client.app.dependency_overrides[require_video_studio_access] = get_principal
    else:
        client.app.dependency_overrides.pop(require_video_studio_access, None)


def add_member(client, workspace, user_id):
    with client.app.state.session_factory() as session:
        session.add(
            WorkspaceMemberRecord(
                workspace_id=workspace, user_id=user_id, role="member"
            )
        )
        session.commit()


def doc(project_id="p1", title="画布 1", nodes=1):
    return {
        "schemaVersion": 1,
        "id": project_id,
        "title": title,
        "createdAt": "2026-12-02T00:00:00.000Z",
        "updatedAt": "2026-12-02T00:00:00.000Z",
        "nodes": [
            {
                "id": f"n{i}",
                "type": "image",
                "title": "图片",
                "position": {"x": i * 400, "y": 0},
                "width": 340,
                "height": 240,
                "metadata": {"storageKey": f"image:{i}"},
            }
            for i in range(nodes)
        ],
        "connections": [],
    }


def test_put_get_list_delete(canvas):
    client, _, _, root = canvas
    put = client.put(f"{root}/storage/projects/p1", json={"value": doc()})
    assert put.status_code == 200, put.text
    body = put.json()
    assert body["key"] == "p1" and body["digest"] == digest_of(doc())
    assert body["deleted_at"] is None

    got = client.get(f"{root}/storage/projects/p1").json()
    assert got["value"]["title"] == "画布 1"

    rows = client.get(f"{root}/storage/projects").json()
    assert [row["key"] for row in rows] == ["p1"]
    assert rows[0]["value"]["nodes"][0]["id"] == "n0"  # 画布启动时要完整文档

    summary = client.get(f"{root}/storage/projects?summary=true").json()[0]["value"]
    assert summary == {
        "id": "p1",
        "title": "画布 1",
        "createdAt": "2026-12-02T00:00:00.000Z",
        "updatedAt": "2026-12-02T00:00:00.000Z",
        "node_count": 1,
        "node_kinds": {"image": 1},
        "cover_key": "image:0",
        "cover_asset_id": None,
    }
    # 上传原件的封面经 blobs 换成资产 id，列表页直接取缩略图
    client.put(f"{root}/storage/blobs/image:0", json={"value": {"asset_id": "ast_c0"}})
    summary = client.get(f"{root}/storage/projects?summary=true").json()[0]["value"]
    assert summary["cover_asset_id"] == "ast_c0"

    assert client.delete(f"{root}/storage/projects/p1").status_code == 204
    assert client.get(f"{root}/storage/projects").json() == []
    tomb = client.get(f"{root}/storage/projects?include_deleted=true").json()
    assert tomb[0]["key"] == "p1" and tomb[0]["value"] is None
    assert tomb[0]["deleted_at"] is not None
    # 重复删除无害；删除后可以重新写
    assert client.delete(f"{root}/storage/projects/p1").status_code == 204
    assert (
        client.put(f"{root}/storage/projects/p1", json={"value": doc()}).status_code
        == 200
    )
    assert client.get(f"{root}/storage/projects/p1").json()["deleted_at"] is None


def test_version_conflict(canvas):
    client, _, _, root = canvas
    first = client.put(f"{root}/storage/projects/p1", json={"value": doc()}).json()
    # 窗口 1 基于 first 改名并保存
    ok = client.put(
        f"{root}/storage/projects/p1",
        json={"value": doc(title="改名"), "expected_digest": first["digest"]},
    )
    assert ok.status_code == 200
    # 窗口 2 还拿着旧摘要：拒绝，内容保持窗口 1 的
    stale = client.put(
        f"{root}/storage/projects/p1",
        json={"value": doc(title="旧窗口"), "expected_digest": first["digest"]},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "CANVAS_VERSION_CONFLICT"
    assert client.get(f"{root}/storage/projects/p1").json()["value"]["title"] == "改名"
    # 摘要对应的记录不存在也是冲突（被别处删掉了）
    missing = client.put(
        f"{root}/storage/projects/p9",
        json={"value": doc("p9"), "expected_digest": first["digest"]},
    )
    assert missing.status_code == 409


def test_concurrent_writes_only_one_wins(canvas):
    client, _, _, root = canvas
    base = client.put(f"{root}/storage/projects/p1", json={"value": doc()}).json()
    results: list[int] = []
    barrier = threading.Barrier(6)

    def write(index):
        barrier.wait()
        response = client.put(
            f"{root}/storage/projects/p1",
            json={
                "value": doc(title=f"窗口{index}"),
                "expected_digest": base["digest"],
            },
        )
        results.append(response.status_code)

    threads = [threading.Thread(target=write, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == [200, 409, 409, 409, 409, 409]
    final = client.get(f"{root}/storage/projects/p1").json()
    assert final["digest"] == digest_of(final["value"])


def test_isolation_between_users_and_workspaces(canvas):
    client, auth, workspace, root = canvas
    client.put(f"{root}/storage/projects/p1", json={"value": doc()})
    client.put(f"{root}/storage/blobs/image:1", json={"value": {"asset_id": "ast_a"}})

    # B 登录：自己的工作区里看不到 A 的任何数据，也进不去 A 的工作区
    as_user(client, auth, USER_B)
    b_workspace = client.get("/api/v1/workspaces").json()[0]["id"]
    assert b_workspace != workspace
    b_root = f"/api/v1/ecom-video/workspaces/{b_workspace}/canvas"
    assert client.get(f"{b_root}/storage/projects").json() == []
    assert client.get(f"{b_root}/storage/projects/p1").status_code == 404
    assert client.get(f"{root}/storage/projects").status_code in {403, 404}
    assert client.put(
        f"{root}/storage/projects/p1", json={"value": doc()}
    ).status_code in {403, 404}

    # B 被拉进 A 的工作区：同一工作区内仍然各看各的
    me = client.get("/api/v1/me").json()
    b_user = me.get("id") or me.get("user", {}).get("id")
    add_member(client, workspace, b_user)
    assert client.get(f"{root}/storage/projects").json() == []
    assert client.get(f"{root}/storage/blobs/image:1").status_code == 404
    # B 写同名键不影响 A
    assert (
        client.put(
            f"{root}/storage/projects/p1", json={"value": doc(title="B 的")}
        ).status_code
        == 200
    )
    assert client.delete(f"{root}/storage/blobs/image:1").status_code == 204

    as_user(client, auth, USER_A)
    assert (
        client.get(f"{root}/storage/projects/p1").json()["value"]["title"] == "画布 1"
    )
    assert client.get(f"{root}/storage/blobs/image:1").json()["value"] == {
        "asset_id": "ast_a"
    }


def test_validation(canvas):
    client, _, _, root = canvas
    assert client.get(f"{root}/storage/secrets").status_code == 404
    assert client.put(
        f"{root}/storage/projects/a%2Fb", json={"value": {}}
    ).status_code in {400, 404}
    assert (
        client.put(f"{root}/storage/projects/-bad", json={"value": {}}).status_code
        == 400
    )
    assert (
        client.put(f"{root}/storage/projects/p1", json={"value": None}).status_code
        == 400
    )
    assert (
        client.put(
            f"{root}/storage/projects/p1", json={"value": {}, "extra": 1}
        ).status_code
        == 422
    )
    big = {"blob": "x" * (5 * 1024 * 1024 + 10)}
    assert (
        client.put(f"{root}/storage/projects/p1", json={"value": big}).status_code
        == 413
    )


def test_disabled_returns_503(tmp_path):
    auth = FakeExternalAuthBackend(identity=USER_A)
    app = create_app(external_settings(tmp_path), auth)
    with TestClient(app) as client:
        workspace = client.get("/api/v1/workspaces").json()[0]["id"]
        root = f"/api/v1/ecom-video/workspaces/{workspace}/canvas"
        assert client.get(f"{root}/storage/projects").status_code == 503
        assert client.get(f"{root}/templates").status_code == 503


def test_templates(canvas):
    client, _, _, root = canvas
    listed = client.get(f"{root}/templates").json()
    assert len(listed) >= 3
    ids = [item["id"] for item in listed]
    assert len(set(ids)) == len(ids)
    for item in listed:
        assert item["title"] and item["category"] and item["summary"] and item["steps"]
        document = client.get(f"{root}/templates/{item['id']}").json()
        assert document["schemaVersion"] == 1
        assert item["node_count"] == len(document["nodes"]) > 0
        node_ids = {node["id"] for node in document["nodes"]}
        assert len(node_ids) == len(document["nodes"])
        for node in document["nodes"]:
            assert node["type"] in {"image", "video", "text", "audio", "group"}
            assert node["width"] > 0 and node["height"] > 0
            assert {"x", "y"} <= set(node["position"])
        for connection in document["connections"]:
            assert (
                connection["fromNodeId"] in node_ids
                and connection["toNodeId"] in node_ids
            )
    assert client.get(f"{root}/templates/nope").status_code == 404


def test_template_covers(canvas):
    client, _, _, root = canvas
    for item in client.get(f"{root}/templates").json():
        cover = client.get(f"{root}/templates/{item['id']}/cover")
        assert cover.status_code == 200, cover.text
        assert cover.headers["content-type"].startswith(("image/svg+xml", "image/"))
        assert "default-src 'none'" in cover.headers["content-security-policy"]
        if cover.headers["content-type"].startswith("image/svg+xml"):
            body = cover.text
            assert body.startswith("<svg") and body.endswith("</svg>")
            assert "<script" not in body and 'href="http' not in body
            # 每个节点一个框
            document = client.get(f"{root}/templates/{item['id']}").json()
            assert body.count('rx="') >= len(document["nodes"])
    assert client.get(f"{root}/templates/nope/cover").status_code == 404


def test_cover_svg_escapes_titles():
    from app.ecom_canvas_covers import template_cover_svg

    svg = template_cover_svg(
        {
            "nodes": [
                {
                    "id": "a",
                    "type": "image",
                    "title": "<b>&",
                    "position": {"x": 0, "y": 0},
                    "width": 300,
                    "height": 300,
                }
            ],
            "connections": [{"fromNodeId": "a", "toNodeId": "missing"}],
        }
    )
    assert "<b>" not in svg and "&lt;b&gt;&amp;" in svg
    assert template_cover_svg({"nodes": []}).endswith("</svg>")


def test_template_files_are_plain_json():
    files = sorted(TEMPLATE_DIR.glob("*.json"))
    assert len(files) >= 3
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["document"]["id"] == data["id"]
        # 模板里不能带任何密钥或渠道配置
        text = path.read_text(encoding="utf-8").lower()
        assert "apikey" not in text and "api_key" not in text and "baseurl" not in text


def test_project_document_is_checked(canvas):
    client, _, _, root = canvas
    good = doc("p9")
    assert (
        client.put(f"{root}/storage/projects/p9", json={"value": good}).status_code
        == 200
    )

    def rejected(value, key="p9"):
        response = client.put(f"{root}/storage/projects/{key}", json={"value": value})
        assert response.status_code == 400, response.text
        assert response.json()["error"]["code"] == "CANVAS_DOCUMENT_INVALID"
        return response.json()["error"]["message"]

    assert "createdAt" in rejected({**good, "createdAt": 1796100000000})
    assert "id" in rejected(good, key="other")
    bad_node = json.loads(json.dumps(good))
    bad_node["nodes"][0]["metadata"] = {
        "images": [
            {
                "id": "i",
                "status": "success",
                "content": "",
                "storageKey": "ast_x",
                "mimeType": "image/png",
                "naturalWidth": 1,
                "naturalHeight": 1,
            }
        ]
    }
    assert "nodes[0].metadata.images[0].bytes" in rejected(bad_node)
    bad_ref = json.loads(json.dumps(good))
    bad_ref["nodes"][0]["metadata"] = {
        "references": [{"kind": "image", "storageKey": "a", "url": "b"}]
    }
    assert "references[0]" in rejected(bad_ref)
    bad_seconds = json.loads(json.dumps(good))
    bad_seconds["nodes"][0]["metadata"] = {"seconds": 5}
    assert "seconds" in rejected(bad_seconds)
    # 其他集合不按工程文档检查
    assert (
        client.put(
            f"{root}/storage/preferences/p9", json={"value": {"any": 1}}
        ).status_code
        == 200
    )


def test_templates_pass_document_check():
    from app.ecom_canvas_document import check_canvas_document
    from app.ecom_canvas_routes import TEMPLATE_DIR

    for path in sorted(TEMPLATE_DIR.glob("tpl-*.json")):
        document = json.loads(path.read_text())["document"]
        check_canvas_document(document, document["id"])


def test_canvas_is_coming_soon_unless_switched_on(tmp_path):
    auth = FakeExternalAuthBackend(identity=USER_A)
    settings = external_settings(tmp_path).model_copy(
        update={"video_media_dir": tmp_path / "video", "ecom_video_enabled": True}
    )
    with TestClient(create_app(settings, auth)) as client:
        workspace = client.get("/api/v1/workspaces").json()[0]["id"]
        root = f"/api/v1/ecom-video/workspaces/{workspace}"
        catalog = client.get(root + "/catalog").json()
        assert catalog["enabled"] is True
        assert catalog["canvas_enabled"] is False
        assert catalog["reference_enabled"] is False
        for call in (
            client.get(root + "/canvas/storage/projects"),
            client.get(root + "/canvas/templates"),
            client.put(root + "/canvas/storage/projects/p1", json={"value": {}}),
        ):
            assert call.status_code == 503, call.text
            assert "ECOM_CANVAS_DISABLED" in call.text
        # 爆款复刻同样默认不开：目录说没开，新建类接口都拒绝
        ref = client.get(root + "/reference/catalog")
        assert ref.status_code == 200 and ref.json()["enabled"] is False
        made = client.post(
            root + "/reference/projects/00000000-0000-0000-0000-000000000000/compose",
            json={},
        )
        assert made.status_code == 503 and "ECOM_REF_DISABLED" in made.text


def test_catalog_says_which_modules_are_open(canvas):
    client, _, workspace, _ = canvas
    catalog = client.get(f"/api/v1/ecom-video/workspaces/{workspace}/catalog").json()
    assert catalog["canvas_enabled"] is True and catalog["reference_enabled"] is False


def test_launch_defaults_are_off_until_production_config_turns_them_on():
    # 不配置时：总开关关、两个子开关关、模拟通道关、不带任何通道地址和密钥
    fields = Settings.model_fields
    for name in (
        "ecom_video_enabled",
        "ecom_reference_enabled",
        "ecom_canvas_enabled",
        "ecom_video_mock",
    ):
        assert fields[name].default is False, name
    for name in ("ecom_video_base_url", "ecom_video_llm_base_url"):
        assert fields[name].default == "", name
    for name in (
        "ecom_video_api_key_file",
        "ecom_video_llm_api_key_file",
        "ecom_video_wuye_api_key_file",
        "ecom_library_dir",
    ):
        assert fields[name].default is None, name
    assert fields["gen_enabled_video_models"].default == ""
