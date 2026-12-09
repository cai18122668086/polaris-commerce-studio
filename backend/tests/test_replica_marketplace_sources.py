import json
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from app import amazon_product, commerce_sources, everyinfra
from app.aliexpress_images import AliExpressImageDownloader
from app.errors import ApiError


def test_aliexpress_provider_keeps_only_product_image_groups(monkeypatch):
    item_id = "1005001234567890"
    canonical = f"https://www.aliexpress.com/item/{item_id}.html"
    main = "https://ae01.alicdn.com/kf/main.jpg"
    detail = "https://ae01.alicdn.com/kf/detail.jpg"
    sku = "https://ae01.alicdn.com/kf/variant.jpg"

    def request(key, platform, action, params):
        assert (key, platform, action) == (
            "fixture-key",
            "aliexpress",
            "product_detail",
        )
        assert params == {"url": canonical}
        return {
            "results": {
                "id": item_id,
                "images": [main, main],
                "description_images": [detail],
                "variants": [{"photo": sku}],
                "review_images": ["https://ae01.alicdn.com/kf/review.jpg"],
            }
        }

    monkeypatch.setattr(everyinfra, "_request", request)
    item = commerce_sources.fetch_product(
        "fixture-token",
        "aliexpress",
        item_id,
        canonical,
        everyinfra_key="fixture-key",
    )
    assert item["supplier"] == "everyinfra"
    assert item["imageUrls"] == [main]
    assert item["descImageUrls"] == [detail]
    assert item["skuImageUrls"] == [sku]


def test_amazon_provider_rejects_another_asin(monkeypatch):
    item_id = "B0ABCDE123"
    canonical = f"https://www.amazon.co.uk/dp/{item_id}"
    photo = "https://m.media-amazon.com/images/I/sample.jpg"
    results = {
        "code": 0,
        "data": {"asin": item_id, "country": "GB", "product_photo": photo},
    }

    def open_request(request, *, timeout):
        params = parse_qs(urlparse(request.full_url).query)
        assert params["asin"] == [item_id]
        assert params["country"] == ["GB"]
        return BytesIO(json.dumps(results).encode())

    monkeypatch.setattr(
        amazon_product,
        "build_opener",
        lambda *_handlers: SimpleNamespace(open=open_request),
    )
    platform, parsed_id, url = commerce_sources.parse_product_link(canonical)
    item = commerce_sources.fetch_product("fixture-token", platform, parsed_id, url)
    assert item["imageUrls"] == [photo]

    results["data"]["asin"] = "B0OTHER123"
    with pytest.raises(ApiError) as caught:
        commerce_sources.fetch_product("fixture-token", platform, parsed_id, url)
    assert caught.value.code == "PRODUCT_ID_MISMATCH"


def test_aliexpress_download_reuses_cached_response(monkeypatch):
    downloader = AliExpressImageDownloader()
    image_url = "https://ae01.alicdn.com/kf/sample.jpg"
    calls = []

    def fetch(url, max_bytes):
        calls.append((url, max_bytes))
        return b"fixture-image"

    monkeypatch.setattr(downloader, "_fetch", fetch)
    assert downloader.download(image_url, 128) == b"fixture-image"
    assert downloader.download(image_url, 128) == b"fixture-image"
    assert calls == [(image_url, 128)]


def test_restored_sources_do_not_change_the_replica_platforms(client):
    response = client.get("/api/v1/workspaces/ws_test/replica/product-platforms")
    assert response.status_code == 200
    assert [platform["code"] for platform in response.json()] == [
        "taobao",
        "tmall",
        "1688",
        "jd",
    ]
