from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from app import video_replica_import as links
from app.errors import ApiError
from tests.test_video_replica import _make_video, plan, ref, replica  # noqa: F401

DOUYIN = "https://www.douyin.com/video/7633646113853104116"
XHS = "https://www.xiaohongshu.com/explore/671a524f0000000016000001"


@pytest.mark.parametrize(
    ("name", "url", "action", "params", "media_field"),
    [
        (
            "douyin",
            DOUYIN,
            "media_links",
            {"urls": [DOUYIN], "fresh": True},
            "video_url",
        ),
        ("xiaohongshu", XHS, "video", {"url": XHS}, "video_url"),
        (
            "weibo",
            "https://m.weibo.cn/detail/5000000000000000",
            "video",
            {},
            "video_url",
        ),
        (
            "toutiao",
            "https://www.toutiao.com/video/7633646113853104116/",
            "video",
            {},
            "video_url",
        ),
        (
            "tiktok",
            "https://www.tiktok.com/@sample/video/7633646113853104116",
            "video_download",
            {},
            "video_url",
        ),
        (
            "instagram",
            "https://www.instagram.com/reel/Abcd012/",
            "post",
            {},
            "video_url",
        ),
        (
            "snapchat",
            "https://www.snapchat.com/spotlight/W7_EDlku0k05",
            "video",
            {},
            "media_url",
        ),
    ],
)
def test_public_share_uses_platform_lookup(
    monkeypatch, name, url, action, params, media_field
):
    platform, extracted = links.parse_share_text(f"分享给你 {url}，打开观看")
    assert platform == name
    canonical = links._canonical_post(platform, extracted)

    def post(endpoint, *, headers, json, **kwargs):
        expected = params or (
            {"urls": [canonical]} if name == "instagram" else {"url": canonical}
        )
        assert endpoint == links.API_URL
        assert headers == {"Authorization": "Bearer test-credential"}
        assert json == {"platform": name, "action": action, "params": expected}
        assert not kwargs["follow_redirects"]
        assert not kwargs["trust_env"]
        return httpx.Response(
            200,
            request=httpx.Request("POST", endpoint),
            json={"results": [{media_field: "https://example.test/source.mp4"}]},
        )

    monkeypatch.setattr(links.httpx, "post", post)
    assert links._lookup_video(name, canonical, "test-credential").endswith(
        "source.mp4"
    )


def test_malformed_and_multiple_links_do_not_reach_provider():
    for text, code in [
        ("https://www.douyin.com.example.test/fake", "REPLICA_LINK_INVALID"),
        (f"{DOUYIN} {XHS}", "REPLICA_LINK_MULTIPLE"),
        ("https://www.douyin.com/search/test", "REPLICA_LINK_UNRESOLVED"),
    ]:
        with pytest.raises(ApiError) as raised:
            links._canonical_post(*links.parse_share_text(text))
        assert raised.value.code == code


def test_cdn_is_checked_before_network_download(tmp_path, monkeypatch):
    monkeypatch.setattr(
        links.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [
            (2, 1, 6, "", ("127.0.0.1", 443)),
        ],
    )
    for media in (
        "https://douyinvod.com.example.test/video.mp4",
        "https://cdn.douyinvod.com/video.mp4",
    ):
        with pytest.raises(ValueError):
            links._download("douyin", media, tmp_path / "video.mp4")


def test_link_intake_reuses_workspace_preview_and_versions(
    replica,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    client, root = replica["client"], replica["root"]
    key_file = tmp_path / "everyinfra"
    key_file.write_text("test-credential", encoding="utf-8")
    settings = replica["settings"].model_copy(
        update={"video_replica_everyinfra_api_key_file": key_file}
    )
    monkeypatch.setattr(replica["app"].state, "settings", settings)
    endpoint = f"{root}/reference-import"
    body = {"share_text": f"复制这条分享文案 {DOUYIN}", "request_id": str(uuid4())}
    calls = []
    second_source = _make_video(
        tmp_path / "replacement.mp4", [("teal", 2)], True
    ).read_bytes()

    def lookup(name, post, key):
        assert key == "test-credential"
        calls.append((name, post))
        return "https://example.test/signed-asset"

    def download(name, media, dest: Path):
        assert media == "https://example.test/signed-asset"
        dest.write_bytes(replica["source"] if name == "douyin" else second_source)

    monkeypatch.setattr(links, "_lookup_video", lookup)
    monkeypatch.setattr(links, "_download", download)
    assert (
        client.post(endpoint, json=body).json()["error"]["code"]
        == "REPLICA_CONSENT_REQUIRED"
    )
    body["consent"] = True
    response = client.post(endpoint, json=body)
    assert response.status_code == 200, response.text
    draft = response.json()
    assert draft["status"] == "draft"
    assert draft["source_duration"] == pytest.approx(5, abs=0.1)
    assert (
        "signed-asset" not in response.text and "test-credential" not in response.text
    )
    assert client.post(endpoint, json=body).json()["id"] == draft["id"]
    assert calls == [("douyin", DOUYIN)]
    path = f"{root}/projects/{draft['id']}"
    assert client.get(f"{path}/source").content == replica["source"]
    review = plan(client, path, draft)

    payload = {
        "share_text": XHS,
        "request_id": str(uuid4()),
        "consent": True,
        "revision": review["revision"],
    }
    assert (
        client.post(
            f"{path}/reference-import", json={**payload, "revision": 0}
        ).status_code
        == 409
    )
    replacement = client.post(f"{path}/reference-import", json=payload)
    assert replacement.status_code == 200, replacement.text
    new_project = replacement.json()
    assert new_project["source_id"] != draft["source_id"]
    assert new_project["revision"] == review["revision"] + 1
    assert (
        client.post(f"{path}/reference-import", json=payload).json()["source_id"]
        == new_project["source_id"]
    )
    assert client.get(f"{path}/source").content == second_source
    historical = client.get(
        f"{path}/source", params={"version": review["version"]["id"]}
    )
    assert historical.content == replica["source"]
    assert calls == [("douyin", DOUYIN), ("xiaohongshu", XHS)]


def test_failed_import_leaves_no_draft(replica, monkeypatch):  # noqa: F811
    client, root = replica["client"], replica["root"]
    body = {"share_text": DOUYIN, "request_id": str(uuid4()), "consent": True}
    unavailable = client.post(f"{root}/reference-import", json=body)
    assert unavailable.status_code == 503
    settings = replica["settings"].model_copy(
        update={"video_replica_everyinfra_api_key": SecretStr("test-credential")}
    )
    monkeypatch.setattr(replica["app"].state, "settings", settings)
    monkeypatch.setattr(
        links, "_lookup_video", lambda *args: "https://example.test/malformed"
    )
    monkeypatch.setattr(
        links, "_download", lambda _name, _media, dest: dest.write_bytes(b"bad video")
    )
    response = client.post(f"{root}/reference-import", json=body)
    assert response.status_code == 422
    assert client.get(f"{root}/projects").json() == []
