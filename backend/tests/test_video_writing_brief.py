"""第三轮爆款文案 · 内容简报与功能开关（W1 / A1+A2）。

开关关（或用户不在灰度名单）时，自动写稿与 b2199c02 完全一致：存下的 inputs、
result 的形态、步骤顺序都锁在这里。开关开时先写简报，再按简报的搜索词找对标。
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from app import video_auto_writing as auto
from app import video_writing_brief as briefing
from app import video_writing_routes as routes
from app.config import Settings
from tests.test_video_auto_writing import FACTS, stored

pytest_plugins = ["tests.test_video_auto_writing"]

REGRESSION = Path(__file__).parent / "fixtures" / "writing_regression"
OLD_INPUT_KEYS = {
    "request_id",
    "project_id",
    "expected_revision",
    "platform",
    "platforms",
    "count",
    "query",
    "facts_text",
    "forbidden_terms",
    "restricted_claims",
    "revision",
}
OLD_REQUEST_KEYS = {
    "platform",
    "platforms",
    "count",
    "query",
    "facts_text",
    "restricted_claims",
    "forbidden_terms",
}
OLD_STEPS = ["search", "pick", "extract", "analyse", "facts", "write"]


def body(project: str, **extra: Any) -> dict[str, Any]:
    return {
        "request_id": str(uuid4()),
        "project_id": project,
        "expected_revision": 1,
        "platform": "xiaohongshu",
        "query": "护手霜",
        "facts_text": FACTS,
        **extra,
    }


def owner(app: Any, client: Any, root: str, project: str, monkeypatch: Any) -> str:
    monkeypatch.setattr(auto, "orchestrate", lambda *a: None)
    run_id = client.post(f"{root}/auto-writing", json=body(project)).json()["id"]
    return stored(app, run_id).owner_user_id


def switch(app: Any, on: bool, users: list[str]) -> None:
    app.state.settings = app.state.settings.model_copy(
        update={
            "video_writing_brief_v2": on,
            "video_writing_brief_v2_users": ",".join(users),
        }
    )


def recording_steps(seen: list[str]) -> list[tuple[str, Any]]:
    def step(name: str) -> Any:
        def run(run: Any, inputs: dict[str, Any], state: Any = None) -> None:
            seen.append(name)
            run.save(**{auto.DONE_WHEN.get(name, name): f"{name}-done"})

        return run

    return [(name, step(name)) for name, _ in auto.STEPS]


# ------------------------------------------------------------- switch ----


def test_switch_reads_a_comma_separated_list(monkeypatch: Any) -> None:
    monkeypatch.setenv("POLARIS_VIDEO_WRITING_BRIEF_V2", "true")
    monkeypatch.setenv("POLARIS_VIDEO_WRITING_BRIEF_V2_USERS", " usr_a, usr_b ,,")
    settings = Settings()
    assert settings.video_writing_brief_v2 is True
    assert briefing.enabled(settings, "usr_a") and briefing.enabled(settings, "usr_b")
    assert not briefing.enabled(settings, "usr_c")
    assert not briefing.enabled(settings, None)
    off = settings.model_copy(update={"video_writing_brief_v2": False})
    assert not briefing.enabled(off, "usr_a")  # 开关关时名单无效
    nobody = settings.model_copy(update={"video_writing_brief_v2_users": ""})
    assert not briefing.enabled(nobody, "usr_a")


@pytest.mark.parametrize("state", ["off", "off-but-listed", "on-not-listed"])
def test_switch_off_is_exactly_the_old_run(app_client, monkeypatch, state) -> None:
    app, client, root, project = app_client
    user = owner(app, client, root, project, monkeypatch)
    switch(
        app,
        on=state == "on-not-listed",
        users=[user] if state == "off-but-listed" else ["usr_someone_else"],
    )
    monkeypatch.undo()
    seen: list[str] = []
    steps = recording_steps(seen)
    monkeypatch.setattr(auto, "STEPS", steps)
    monkeypatch.setattr(auto, "step_search", steps[0][1])
    sent = body(project)
    response = client.post(f"{root}/auto-writing", json=sent)
    assert response.status_code == 200, response.text
    row = stored(app, response.json()["id"])
    assert row.status == "completed"
    assert seen == OLD_STEPS
    assert set(row.inputs) == OLD_INPUT_KEYS
    assert row.inputs["query"] == "护手霜" and row.inputs["facts_text"] == FACTS
    assert set(row.result["request"]) == OLD_REQUEST_KEYS
    assert row.result["request"]["query"] == "护手霜"
    assert "brief" not in row.result and "funnel" not in row.result
    assert row.result["stage"] == "done"


def test_switch_off_new_page_without_keyword_falls_back(app_client, monkeypatch):
    app, client, root, project = app_client
    monkeypatch.setattr(auto, "orchestrate", lambda *a: None)

    def post(**extra: Any) -> Any:
        return client.post(f"{root}/auto-writing", json=body(project, **extra))

    offered = post(query="", facts_text="", facts={"offering": "欧式家具、真皮沙发"})
    assert offered.status_code == 200, offered.text
    row = stored(app, offered.json()["id"])
    assert row.inputs["query"] == "欧式家具、真皮沙发"
    assert row.inputs["facts_text"] == "卖什么：欧式家具、真皮沙发"
    assert row.inputs["facts"]["offering"] == "欧式家具、真皮沙发"
    assert row.result["request"]["query"] == "欧式家具、真皮沙发"
    assert "brief_v2" not in row.inputs and row.result["stage"] == "queued"

    first_line = post(query="", facts_text="在新恒开了家恒志欧式家具店\n高端设计")
    row = stored(app, first_line.json()["id"])
    assert row.inputs["query"] == "在新恒开了家恒志欧式家具店"

    nothing = post(query="", facts_text="", facts={"cta": "visit", "store_name": " "})
    assert nothing.status_code == 422  # 没有任何事实

    only_name = post(query="", facts_text="", facts={"store_name": "恒志"})
    assert only_name.status_code == 422
    assert only_name.json()["error"]["code"] == "VIDEO_AUTO_QUERY_REQUIRED"


def test_new_fields_are_validated(app_client, monkeypatch):
    app, client, root, project = app_client
    monkeypatch.setattr(auto, "orchestrate", lambda *a: None)
    for bad in (
        {"goal": "sell"},
        {"speaker": "boss"},
        {"duration": 90},
        {"facts": {"cta": "call"}},
        {"facts": {"offering": "x" * 501}},
        {"facts_text": "abc"},
    ):
        response = client.post(f"{root}/auto-writing", json=body(project, **bad))
        assert response.status_code == 422, bad
    ok = client.post(
        f"{root}/auto-writing",
        json=body(project, goal="store_visit", speaker="merchant_self", duration=0),
    )
    assert ok.status_code == 200
    row = stored(app, ok.json()["id"])
    # sent with the switch off: kept in the inputs, the result keeps its old shape
    assert row.inputs["duration"] == 0 and row.inputs["goal"] == "store_visit"
    assert set(row.result["request"]) == OLD_REQUEST_KEYS


# ------------------------------------------------------- switch on: run ----

BRIEF_ANSWER = {
    "speaker": "visitor",  # 用户选了 merchant_self，以用户为准
    "goal": "store_visit",
    "category": "欧式真皮家具",
    "locality": "新恒",
    "genres": ["门店介绍", "单品特写", "同行经验", "乱写"],
    "search_queries": {
        "douyin": ["欧式家具 展厅", "家具店探店", "家具店怎么拍"],
        "xiaohongshu": ["欧式家具店"],
    },
    "facts": [
        {"category": "identity", "label": "店名", "value": "恒志欧式家具店"},
        {"category": "identity", "label": "位置", "value": "新恒"},
        {"category": "product", "label": "卖点", "value": "真皮家具"},
        {"category": "product", "label": "卖点", "value": "名师设计"},
        {"category": "product", "label": "卖点", "value": "高端设计"},
        {"category": "story", "label": "编的", "value": "进门先喝茶"},
    ],
    "cta": {"action": "visit", "text": "地址在新恒大道88号"},
    "audience_note": "本地准备买家具的人",
    "angles": [
        {
            "name": "老板带看镇店款",
            "hook": "场景代入",
            "genre": "单品特写",
            "focus": ["真皮家具"],
        },
        {
            "name": "三句话介绍我的店",
            "hook": "结果前置",
            "genre": "门店介绍",
            "focus": [],
        },
        {"name": "三句话介绍我的店", "hook": "清单", "genre": "门店介绍"},
        {
            "name": "名师设计值在哪",
            "hook": "反常识",
            "genre": "选购避坑",
            "focus": ["名师设计"],
        },
    ],
    "summary": "你是新恒一家欧式家具店的老板，想让本地准备买家具的人到店看看。",
}


def fake_provider(answer: Any) -> Any:
    calls: list[dict[str, Any]] = []

    def request(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs["json"])
        if isinstance(answer, Exception):
            raise answer
        content = answer
        if callable(answer):  # answer by what was asked
            content = answer(json.loads(kwargs["json"]["messages"][1]["content"]))
        return {
            "choices": [
                {"message": {"content": json.dumps(content, ensure_ascii=False)}}
            ],
            "usage": {"prompt_tokens": 900, "completion_tokens": 300},
        }

    return SimpleNamespace(request=request, calls=calls)


def start_v2(
    app_client,
    monkeypatch,
    answer: Any,
    lane_steps: list[tuple[str, Any]] | None = None,
    after: list[tuple[str, Any]] | None = None,
    **extra: Any,
):
    app, client, root, project = app_client
    user = owner(app, client, root, project, monkeypatch)
    monkeypatch.undo()
    switch(app, on=True, users=[user])
    service = fake_provider(answer)
    monkeypatch.setattr(auto, "provider", lambda request: service)
    saved_facts: list[Any] = []

    def save_facts(body: Any, *rest: Any) -> dict[str, str]:
        saved_facts.append(body)
        return {"id": f"facts-{len(saved_facts)}"}

    monkeypatch.setattr(routes, "save_facts", save_facts)
    service.saved_facts = saved_facts
    seen: list[tuple[str, dict[str, Any]]] = []

    def lane_step(name: str) -> Any:
        def run(lane: Any, inputs: dict[str, Any], state: Any = None) -> None:
            seen.append((name, inputs))
            lane.save(**{auto.DONE_WHEN.get(name, name): f"{name}-done"})

        return run

    lane = lane_steps or [
        (n, lane_step(n)) for n in ("search", "screen", "extract", "analyse")
    ]
    monkeypatch.setattr(auto, "step_search", lane[0][1])
    monkeypatch.setattr(auto, "lane_steps_v2", lambda: lane)
    writes = after or [("write", lane_step("write"))]
    monkeypatch.setattr(auto, "after_lanes_v2", lambda: writes)
    sent = body(
        project,
        platform="douyin",
        platforms=["douyin", "xiaohongshu"],
        count=10,
        query="",
        facts_text="在新恒开了家恒志欧式家具店\n高端设计，真皮家具，名师设计",
        goal="store_visit",
        speaker="merchant_self",
        **extra,
    )
    response = client.post(f"{root}/auto-writing", json=sent)
    assert response.status_code == 200, response.text
    return app, stored(app, response.json()["id"]), seen, service


def test_switch_on_writes_the_brief_first(app_client, monkeypatch):
    app, row, seen, service = start_v2(app_client, monkeypatch, BRIEF_ANSWER)
    assert row.status == "completed", (row.error_code, row.result.get("message"))
    assert row.inputs["brief_v2"] is True and row.inputs["query"] == ""
    brief = row.result["brief"]
    assert (brief["speaker"], brief["speaker_source"]) == ("merchant_self", "user")
    assert (brief["goal"], brief["audience"]) == ("store_visit", "consumer")
    assert brief["genres"] == ["门店介绍", "单品特写"]  # 词表外和同行经验去掉
    assert [f["value"] for f in brief["facts"]] == [
        "恒志欧式家具店",
        "新恒",
        "真皮家具",
        "名师设计",
        "高端设计",
    ]  # 「进门先喝茶」不是用户写的
    assert brief["cta"] == {"action": "visit", "text": ""}  # 地址是编的
    # 28 字的事实：信息偏少 → 30 秒、最多 5 条；模型只给了 3 个不同角度
    assert brief["thin_facts"] is True and brief["duration"] == 30
    assert brief["word_range"] == [130, 170]
    assert (brief["count_requested"], brief["count_planned"]) == (10, 3)
    assert [(a["id"], a["name"], a["platform"]) for a in brief["angles"]] == [
        ("a1", "老板带看镇店款", "douyin"),
        ("a2", "三句话介绍我的店", "xiaohongshu"),
        ("a3", "名师设计值在哪", "douyin"),
    ]
    # 「家具店怎么拍」是同行信号词，受众是顾客时不拿去搜
    assert brief["search_queries"]["douyin"] == ["欧式家具 展厅", "家具店探店"]
    assert brief["search_queries"]["xiaohongshu"][0] == "欧式家具店"
    assert len(brief["search_queries"]["xiaohongshu"]) == 2
    assert brief["fallback"] is False
    assert row.result["facts_document_id"] == "facts-1"
    (saved,) = service.saved_facts
    assert [f.value for f in saved.body.facts] == [f["value"] for f in brief["facts"]]
    assert row.result["funnel"] == {
        "brief_calls": 1,
        "prompt_tokens": 900,
        "completion_tokens": 300,
    }
    assert row.result["stage"] == "done"
    assert row.result["request"]["goal"] == "store_visit"
    assert row.result["request"]["query"] == ""
    assert set(row.result["request"]) >= {
        "query",
        "platforms",
        "count",
        "goal",
        "speaker",
        "duration",
        "facts",
        "facts_text",
    }
    # later steps read the brief and the planned count; one call, user data only
    names = [name for name, _ in seen]
    assert names.count("search") == 2 and names[-1] == "write"
    write_inputs = seen[-1][1]
    assert write_inputs["count"] == 3 and write_inputs["brief"] == brief
    assert len(service.calls) == 1
    sent = json.loads(service.calls[0]["messages"][1]["content"])
    assert sent["goal"] == "store_visit" and "恒志欧式家具店" in sent["user_text"]


def test_switch_on_a_failed_brief_call_still_gives_a_brief(app_client, monkeypatch):
    app, row, seen, _ = start_v2(app_client, monkeypatch, RuntimeError("down"))
    assert row.status == "completed"
    brief = row.result["brief"]
    assert brief["fallback"] is True
    assert [f["value"] for f in brief["facts"]] == [
        "在新恒开了家恒志欧式家具店",
        "高端设计",
        "真皮家具",
        "名师设计",
    ]
    assert brief["thin_facts"] is True and brief["count_planned"] <= 5
    assert all(len(v) >= 2 for v in brief["search_queries"].values())
    assert brief["summary"].startswith("你是")
    assert row.result["funnel"]["brief_calls"] == 1


def test_switch_on_resume_keeps_the_brief(app_client, monkeypatch):
    app, row, _, service = start_v2(app_client, monkeypatch, BRIEF_ANSWER)
    run = auto.Run(app, SimpleNamespace(), row.id)
    calls = len(service.calls)
    auto.run_v2(run, row.inputs)
    assert len(service.calls) == calls  # brief and facts are not asked again


def test_search_keyword_uses_the_brief_for_the_lane() -> None:
    brief = {
        "search_queries": {"douyin": ["家具店探店"], "xiaohongshu": ["欧式家具店"]}
    }
    assert (
        auto.search_keyword({"query": "", "platform": "douyin", "brief": brief})
        == "家具店探店"
    )
    assert auto.search_keyword({"query": "家具店", "platform": "douyin"}) == "家具店"


# ------------------------------------------------------- normalise ----


def test_peer_share_keeps_peer_genres_and_audience() -> None:
    brief = briefing.normalise(
        {"genres": ["门店介绍"]},
        {
            "goal": "peer_share",
            "facts_text": "我在佛山开家具店12年，现在三家门店。",
            "count": 3,
        },
    )
    assert brief["audience"] == "peer" and brief["genres"][0] == "同行经验"
    assert brief["avoid"] == briefing.AVOID["peer"]


def test_duration_and_structured_facts() -> None:
    inputs = {
        "count": 4,
        "platforms": ["douyin"],
        "duration": 0,
        "facts": {
            "store_name": "小鹿美甲",
            "location": "杭州滨江",
            "offering": "日式简约和猫眼美甲",
            "highlights": "日本进口胶，卸甲不磨甲面",
            "numbers": "单色89元起，款式200多款",
            "cta": "dm",
        },
    }
    brief = briefing.normalise(None, inputs)
    assert brief["thin_facts"] is False
    assert brief["duration"] == 0 and brief["word_range"] is None
    assert brief["goal"] == "store_visit" and brief["cta"]["action"] == "dm"
    assert brief["locality"] == "杭州滨江"
    assert [f["label"] for f in brief["facts"]][:2] == ["店名或品牌", "在哪"]
    assert brief["count_planned"] == 4 and len(brief["angles"]) == 4
    assert brief["summary"] == "你是杭州滨江小鹿美甲的老板，想让附近的顾客到店看看。"
    assert briefing.normalise(None, {**inputs, "duration": None})["duration"] == 45


def regression() -> list[dict[str, Any]]:
    return [json.loads(p.read_text()) for p in sorted(REGRESSION.glob("*.json"))]


@pytest.mark.parametrize("scenario", regression(), ids=lambda s: s["id"])
def test_regression_requests_are_valid_and_briefs_follow_them(scenario) -> None:
    request = {k: v for k, v in scenario["request"].items() if k != "legacy_query"}
    body = auto.AutoWritingRequest.model_validate(
        {
            "request_id": str(uuid4()),
            "project_id": str(uuid4()),
            "expected_revision": 1,
            **request,
        }
    )
    inputs = body.model_dump(mode="json")
    brief = briefing.normalise(None, inputs)  # rules alone, as when the call fails
    expect = scenario["expect"]
    assert brief["audience"] == expect["audience"]
    assert brief["speaker"] == expect["speaker"] and brief["goal"] == expect["goal"]
    assert brief["thin_facts"] == expect["thin_facts"]
    if expect["thin_facts"]:
        assert brief["count_planned"] <= expect["max_count_planned"]
        assert brief["duration"] == expect["duration_locked"]
    for words in brief["search_queries"].values():
        assert 2 <= len(words) <= 3
    assert set(brief["search_queries"]) == set(body.platforms)
    assert sum(1 for a in brief["angles"]) == brief["count_planned"]


# 正式站 6ced987c（11-29）：要 10 条，模型只给 5 个角度，事实不少却只排了 5 条。
PROD_10_INPUTS = {
    "goal": "store_visit",
    "count": 10,
    "speaker": "merchant_self",
    "duration": 45,
    "platforms": ["douyin", "xiaohongshu"],
    "query": "家具店",
    "facts": {
        "store_name": "恒志家具店",
        "location": "广州",
        "offering": "欧式家具、真皮沙发",
        "highlights": "高端设计、欧式风格",
        "numbers": "8念",
        "extra": "在新恒开了家恒志欧式家具店\n高端设计，真皮家具，名师设计",
    },
    "facts_text": "店名：恒志家具店\n在哪：广州\n卖什么：欧式家具、真皮沙发\n"
    "最想让人记住的：高端设计、欧式风格\n能公开说的数字：8念\n"
    "在新恒开了家恒志欧式家具店\n高端设计，真皮家具，名师设计",
}


def test_asked_for_ten_with_enough_facts_plans_ten() -> None:
    answer = {
        "genres": ["门店介绍", "单品特写", "探店体验", "选购避坑"],
        "facts": [
            {"category": "identity", "label": "店名", "value": "恒志家具店"},
            {"category": "identity", "label": "在哪", "value": "广州"},
            {"category": "product", "label": "卖什么", "value": "欧式家具、真皮沙发"},
            {"category": "product", "label": "卖点", "value": "高端设计、欧式风格"},
            {
                "category": "product",
                "label": "卖点",
                "value": "高端设计，真皮家具，名师设计",
            },
            {"category": "story", "label": "数字", "value": "8念"},
        ],
        "angles": [
            {"name": n, "hook": "场景代入", "genre": "门店介绍", "focus": []}
            for n in [
                "老板带看镇店款",
                "广州欧式家具探店",
                "三句话介绍我的店",
                "真皮沙发怎么挑",
                "新恒开店这些年",
            ]
        ],
    }
    brief = briefing.normalise(answer, PROD_10_INPUTS)
    assert brief["thin_facts"] is False
    assert (brief["count_requested"], brief["count_planned"]) == (10, 10)
    names = [a["name"] for a in brief["angles"]]
    assert len(set(names)) == 10 and names[:5] == [a["name"] for a in answer["angles"]]
    assert all(len(n) <= 20 for n in names)
    platforms = [a["platform"] for a in brief["angles"]]
    assert platforms.count("douyin") == 5 and platforms.count("xiaohongshu") == 5
    # the extra angles focus only on the user's own selling points
    points = {f["value"][:20] for f in brief["facts"]}
    assert all(set(a["focus"]) <= points for a in brief["angles"][5:])


def test_thin_facts_still_cap_at_five_without_padding() -> None:
    brief = briefing.normalise(
        {"angles": [{"name": "三句话介绍我的店", "hook": "清单", "genre": "门店介绍"}]},
        {"count": 10, "facts_text": "卖沙发"},
    )
    assert brief["thin_facts"] is True and brief["count_planned"] == 1
