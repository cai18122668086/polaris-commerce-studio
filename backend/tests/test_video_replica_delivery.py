from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app import video_replica_delivery as delivery
from app.config import Settings


def test_delivery_requires_publisher_key_and_expires_opaque_video_url(
    tmp_path, monkeypatch
):
    now = 1_800_000_000
    monkeypatch.setattr(delivery, "time", lambda: now)
    settings = Settings(
        video_replica_delivery_origin="https://media.example.test",
        video_replica_delivery_key=SecretStr("test-publisher"),
        video_replica_delivery_storage_dir=tmp_path,
        video_replica_delivery_ttl_seconds=180,
    )
    app = FastAPI()
    app.include_router(delivery.media_router(settings))
    video = b"\0\0\0\x18ftypmp42" + bytes(80)
    headers = {"Content-Type": "video/mp4"}
    with TestClient(app) as client:
        assert (
            client.post(
                delivery.UPLOAD_PATH, headers=headers, content=video
            ).status_code
            == 401
        )
        response = client.post(
            delivery.UPLOAD_PATH,
            headers={**headers, "Authorization": "Bearer test-publisher"},
            content=video,
        )
        assert response.status_code == 201
        asset = f"{delivery.DELIVERY_PATH}/{response.json()['name']}"
        metadata = client.head(asset)
        assert metadata.headers["content-type"] == "video/mp4"
        assert metadata.headers["cache-control"] == "private, no-store"
        assert client.get(asset).content == video
        assert (
            client.get(asset.replace("1800000180-", "1800000280-")).status_code == 404
        )
        now += 180
        assert client.get(asset).status_code == 404
