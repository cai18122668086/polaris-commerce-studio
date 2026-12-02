"""抖音对标搜索：供应商 2026-12-07 起拒收 limit 参数，改为按令牌续翻。"""

import json
import logging
from datetime import UTC, datetime

import httpx
import pytest
from pydantic import SecretStr

from app import video_benchmark_platforms as platforms
from app.errors import ApiError
from app.video_assistance_provider import VideoAssistanceProvider
from app.video_benchmark import benchmark_page
from tests.test_auth_external import external_settings

BASE_ID = 7635624004494435000


def row(number, **changes):
    post = str(BASE_ID + number)
    return {
        "id": post,
        "url": "https://www.douyin.com/video/" + post,
        "text": f"第{number}条",
        "media_type": "video",
        "duration_sec": 20,
        "like_count": 1000 - number,
        "author_id": f"author-{number}",
        **changes,
    }


def page(numbers, token=None, cny=0.06, **extra):
    body = {
        "id": "receipt-" + "-".join(map(str, numbers[:1])),
        "results": [row(number) for number in numbers],
        "billing": {"charged": True, "charged_usd": 0.0083, "cny": cny},
        **extra,
    }
    if token is not None:
        body["next_page_token"] = token
    return httpx.Response(200, json=body)


def search(tmp_path, answers, params=None, platform="douyin"):
    """Run one site search against stubbed supplier pages keyed by page token."""
    settings = external_settings(tmp_path).model_copy(
        update={
            "video_benchmark_search_enabled": True,
            "video_extract_enabled": True,
            "video_extract_api_key": SecretStr("local-fixture"),
        }
    )
    calls = []

    def send(request):
        assert str(request.url) == "https://api.everyinfra.com/api/v1/social"
        body = json.loads(request.content)
        calls.append(body)
        return answers[body["params"].get("page_token", "")]

    provider = VideoAssistanceProvider(settings, httpx.MockTransport(send))
    query = {"keyword": "护手霜", "page_token": "", **(params or {})}
    if platform == "douyin":
        return provider.benchmark_search(query), calls
    return provider.benchmark_search(query, platform=platform), calls


def ids(data):
    return [int(item["id"]) - BASE_ID for item in data["results"]]


def test_no_search_body_carries_a_page_size():
    for platform in platforms.PLATFORMS:
        for token in ("", "t"):
            body = platforms.search_body(platform, "护手霜", token, "half_year")
            assert "limit" not in body["params"]
            assert "limit" not in json.dumps(body)
    assert platforms.search_body("douyin", "护手霜", "t", "half_year") == {
        "platform": "douyin",
        "action": "search",
        "params": {
            "keyword": "护手霜",
            "sort": "most_liked",
            "publish_time": "half_year",
            "page_token": "t",
        },
    }


def test_one_supplier_page_is_enough_when_it_has_the_expected_rows(tmp_path):
    answers = {"": page(list(range(20)), token="p2"), "p2": page([99])}
    data, calls = search(tmp_path, answers)
    assert len(calls) == 1 and "limit" not in calls[0]["params"]
    assert ids(data) == list(range(20)) and data["next_page_token"] == "p2"
    assert data["billing"]["cny"] == 0.06


def test_short_page_is_followed_merged_and_deduplicated(tmp_path):
    answers = {
        "": page(list(range(12)), token="p2"),
        # 3 条与上一页重复，另 11 条是新的
        "p2": page([9, 10, 11, *range(12, 23)], token="p3"),
        "p3": page([50]),
    }
    data, calls = search(tmp_path, answers, {"publish_time": "half_year"})
    assert [call["params"]["page_token"] for call in calls] == ["", "p2"]
    assert all("limit" not in call["params"] for call in calls)
    assert all(call["params"]["publish_time"] == "half_year" for call in calls)
    assert ids(data) == list(range(23))
    assert data["id"] == "receipt-0" and data["next_page_token"] == "p3"
    assert data["billing"] == {"charged": True, "charged_usd": 0.0166, "cny": 0.12}

    # 合并后的结果按原结构交给站内页面：一页 23 条、可继续「再看一页」
    inputs = {
        "search_params": {"keyword": "护手霜", "page_token": ""},
        "page": 1,
        "root_task_id": None,
        "previous_task_id": None,
        "seen_ids": [],
    }
    result, receipt = benchmark_page(data, "task-1", inputs, datetime.now(UTC))
    assert result["received_count"] == len(result["items"]) == 23
    assert result["has_more"] and receipt["next_page_token"] == "p3"
    assert receipt["billing"] == {"charged": True, "charged_usd": 0.0166}


def test_paging_stops_at_the_page_cap(tmp_path, monkeypatch):
    assert platforms.DOUYIN_SEARCH_MAX_PAGES == 2
    assert platforms.DOUYIN_SEARCH_TARGET_ROWS == 20
    answers = {
        "": page([0, 1, 2], token="p2"),
        "p2": page([3, 4, 5], token="p3"),
        "p3": page([6, 7, 8], token="p4"),
        "p4": page([9]),
    }
    data, calls = search(tmp_path, answers)
    assert [call["params"]["page_token"] for call in calls] == ["", "p2"]
    assert ids(data) == [0, 1, 2, 3, 4, 5] and data["next_page_token"] == "p3"

    monkeypatch.setattr(platforms, "DOUYIN_SEARCH_MAX_PAGES", 3)
    data, calls = search(tmp_path, answers)
    assert len(calls) == 3 and data["next_page_token"] == "p4"


def test_paging_stops_when_the_supplier_has_no_next_page(tmp_path):
    for last in (page([3, 4]), page([3, 4], token=""), page([3, 4], token="p2")):
        answers = {"": page([0, 1, 2], token="p2"), "p2": last}
        data, calls = search(tmp_path, answers)
        assert len(calls) == 2 and ids(data) == [0, 1, 2, 3, 4]
    data, calls = search(tmp_path, {"": page([0, 1, 2])})
    assert len(calls) == 1 and "next_page_token" not in data


def test_site_next_page_continues_from_the_stored_token(tmp_path):
    answers = {"p3": page(list(range(30, 45)), token="p4"), "p4": page([60, 61])}
    data, calls = search(tmp_path, answers, {"page_token": "p3"})
    assert [call["params"]["page_token"] for call in calls] == ["p3", "p4"]
    assert ids(data) == [*range(30, 45), 60, 61]


def test_failed_follow_up_page_keeps_the_first_page(tmp_path, caplog):
    for failure in (httpx.Response(504), httpx.Response(422), httpx.Response(429)):
        answers = {"": page(list(range(12)), token="p2"), "p2": failure}
        with caplog.at_level(logging.WARNING):
            data, calls = search(tmp_path, answers)
        assert len(calls) == 2 and ids(data) == list(range(12))
        # 令牌仍指向没取到的那一页，用户可以「再看一页」
        assert data["next_page_token"] == "p2" and data["billing"]["cny"] == 0.06


def test_supplier_422_is_a_clear_chinese_rejection(tmp_path):
    with pytest.raises(ApiError) as caught:
        search(tmp_path, {"": httpx.Response(422, json={"detail": "limit"})})
    error = caught.value
    # 「已拒绝」会让任务落到 failed 而不是 unknown，预扣积分随之释放
    assert error.code == "VIDEO_ASSISTANCE_REJECTED" and error.status_code == 502
    assert "对标搜索" in error.message and "422" in error.message
    assert "拒绝" in error.message and error.details is None


def test_other_supplier_failures_keep_their_codes(tmp_path):
    for status, code in (
        (504, "VIDEO_ASSISTANCE_OUTCOME_UNKNOWN"),
        (400, "VIDEO_ASSISTANCE_REJECTED"),
    ):
        with pytest.raises(ApiError) as caught:
            search(tmp_path, {"": httpx.Response(status)})
        assert caught.value.code == code and "422" not in caught.value.message


def test_other_platforms_still_take_one_supplier_page(tmp_path):
    answers = {"": page([0, 1], token="p2"), "p2": page([2, 3])}
    for platform in ("xiaohongshu", "bilibili"):
        data, calls = search(tmp_path, answers, platform=platform)
        assert len(calls) == 1 and data["next_page_token"] == "p2"
        assert "limit" not in calls[0]["params"]
