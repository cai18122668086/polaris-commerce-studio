import subprocess
from datetime import timedelta

import httpx
import pytest
from pydantic import SecretStr

from app import ecom_video_pipeline as pipeline
from app import video_replica_upscale as upscale
from app import video_replica_upscale_media as media
from app.ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from app.video_providers import RENDERFUL_MEDIA_HOST, VideoProviders
from tests.test_ecom_ref import _make_video
from tests.test_gen_project_billing import set_balance
from tests.test_video_replica import plan, ref, replica, upload  # noqa: F401


@pytest.mark.parametrize("provider_succeeds", [True, False])
def test_selected_resolution_is_delivered_through_the_regular_film_route(
    replica,  # noqa: F811
    monkeypatch,
    provider_succeeds,
):
    client, app, root = replica["client"], replica["app"], replica["root"]
    factory = app.state.session_factory
    draft = upload(replica).json()
    path = f"{root}/projects/{draft['id']}"
    review = plan(client, path, draft)
    version = review["version"]["id"]
    endpoint = f"{path}/versions/{version}"
    selection = {
        "revision": review["revision"],
        "credits": review["credits"],
        "output_resolution": "1080p",
    }
    set_balance(app, replica["ledger"], 1000)
    assert client.get(f"{root}/output-resolutions").json() == ["720p"]
    unavailable = client.post(f"{endpoint}/produce", json=selection)
    assert unavailable.status_code == 503
    assert unavailable.json()["error"]["code"] == "REPLICA_RESOLUTION_UNAVAILABLE"
    assert client.get(f"{root}/upscale-options").status_code == 404

    settings = replica["settings"].model_copy(
        update={
            "video_replica_renderful_api_key": SecretStr("private-renderful-test-key"),
            "video_replica_delivery_origin": "https://replica-material.test",
            "video_replica_delivery_key": SecretStr("publisher-test-key"),
        }
    )
    monkeypatch.setattr(app.state, "settings", settings)
    monkeypatch.setattr(upscale, "POLL", timedelta())
    assert client.get(f"{root}/output-resolutions").json() == [
        "720p",
        "1080p",
        "2k",
        "4k",
    ]

    response = client.post(f"{endpoint}/produce", json=selection)
    assert response.status_code == 200, response.text
    assert response.json()["version"]["output_resolution"] == "1080p"
    assert response.json()["version"]["film_resolution"] is None
    assert upscale._claim(factory) is None

    directory = pipeline.project_dir(settings, version)
    directory.mkdir(parents=True, exist_ok=True)
    source = _make_video(directory / "base-film.mp4", [("teal", 1)], True)
    with factory.begin() as session:
        record = session.get(EcomVideoProjectRecord, version)
        assert record is not None
        record.final_status, record.final_file = "ready", source.name
        record.plan_error = "raw-provider-error: private-renderful-test-key"
        shot = session.get(EcomVideoShotRecord, review["shots"][0]["id"])
        assert shot is not None
        shot.video_error = "raw-provider-error: private-renderful-test-key"

    response = client.post(f"{endpoint}/produce", json=selection)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "composing"
    assert not response.json()["version"]["has_film"]
    assert client.get(f"{endpoint}/film").status_code == 404
    listed = client.get(f"{root}/projects").json()
    assert listed[0]["status"] == "composing"
    assert (
        "base-film.mp4" not in response.text
        and "raw-provider-error" not in response.text
    )
    assert "private-renderful-test-key" not in response.text
    assert (
        client.post(
            f"{endpoint}/produce", json={**selection, "output_resolution": "2k"}
        ).status_code
        == 409
    )

    published = "https://replica-material.test/limited-film.mp4"
    output_url = f"https://{RENDERFUL_MEDIA_HOST}/private-renderful-result.mp4"
    calls = []

    def publish(_settings, path):
        assert path == source
        return published

    def request_provider(key, method, url, **kwargs):
        assert key == "private-renderful-test-key"
        calls.append(method)
        if method == "POST":
            assert url == upscale.API
            assert kwargs["json"] == {
                "type": "video-to-video",
                "model": upscale.MODEL,
                "video_url": published,
                "target_resolution": "1080p",
                "resolution": "1080p",
                "num_outputs": 1,
            }
            if not provider_succeeds:
                raise httpx.ReadTimeout("Unknown submission state")
            return httpx.Response(
                200, request=httpx.Request(method, url), json={"id": "test-opaque-job"}
            )
        assert url.endswith("/test-opaque-job")
        return httpx.Response(
            200,
            request=httpx.Request(method, url),
            json={
                "id": "test-opaque-job",
                "model": upscale.MODEL,
                "status": "completed",
                "outputs": [output_url],
            },
        )

    monkeypatch.setattr(upscale.delivery, "publish", publish)
    monkeypatch.setattr(upscale, "_request", request_provider)
    if provider_succeeds:
        enhanced = replica["tmp"] / "enhanced-fixture.mp4"
        subprocess.run(
            [
                settings.video_editing_ffmpeg,
                "-v",
                "error",
                "-i",
                str(source),
                "-an",
                "-vf",
                "scale=1080:1920,setsar=1",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-threads",
                "2",
                str(enhanced),
            ],
            check=True,
            timeout=30,
        )

        def fetch(request):
            assert str(request.url) == output_url
            assert "authorization" not in request.headers
            return httpx.Response(200, content=enhanced.read_bytes())

        monkeypatch.setattr(
            upscale,
            "VideoProviders",
            lambda config: VideoProviders(config, transport=httpx.MockTransport(fetch)),
        )

    for _ in range(3):
        upscale.run_due(factory, settings)

    detail = client.get(path)
    assert (
        "test-opaque-job" not in detail.text
        and "replica-material.test" not in detail.text
    )
    assert (
        "private-renderful-result" not in detail.text
        and upscale.MODEL not in detail.text
    )
    assert "upscale" not in detail.text.lower()
    version_view = detail.json()["version"]
    assert version_view["output_resolution"] == "1080p"
    assert version_view["has_film"] and version_view["status"] == "ready"
    download = client.get(f"{endpoint}/film", params={"download": True})
    assert download.status_code == 200
    if not provider_succeeds:
        assert calls == ["POST"]
        assert version_view["film_resolution"] == "720p"
        assert "720p.mp4" in download.headers["content-disposition"]
        assert download.content == source.read_bytes()
        return

    assert calls == ["POST", "GET"]
    assert version_view["film_resolution"] == "1080p"
    assert "1080p.mp4" in download.headers["content-disposition"]
    delivered = replica["tmp"] / "upscaled.mp4"
    delivered.write_bytes(download.content)
    assert media.dimensions(settings, delivered) == (1080, 1920)
    assert media._audio_signature(settings, delivered) == media._audio_signature(
        settings, source
    )
