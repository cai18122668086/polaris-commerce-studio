"""第三轮爆款文案 · 对标筛选（W1 / A3+A4）：多搜索词、规则预筛、逐条判定、
转写后复核补位、0 条合格时走通用骨架、screening 留痕。

候选标题取自方案第二节记录的 11-28「家具店」那次（抖音 24 条里的同行教学、
品牌横评、游戏内容）以及「家具店探店」对照搜索里的商家自述。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from app import video_auto_writing as auto
from app import video_writing_brief as briefing
from app import video_writing_screening as screening
from app.video_assistance_models import VideoAssistanceRecord
from tests.test_video_writing_brief import BRIEF_ANSWER, start_v2

pytest_plugins = ["tests.test_video_auto_writing"]

BRIEF = {
    "audience": "consumer",
    "speaker": "merchant_self",
    "goal": "store_visit",
    "category": "欧式真皮家具",
    "genres": ["门店介绍", "单品特写", "探店体验"],
    "summary": "你是新恒一家欧式家具店的老板，想让本地准备买家具的人到店看看。",
    "search_queries": {"douyin": ["家具店探店", "欧式真皮沙发", "家具店"]},
}


def item(
    pid: str, title: str, author: str = "某店", likes: int = 1000, seconds: int = 40
) -> dict[str, Any]:
    return {
        "platform_id": pid,
        "title": title,
        "description": title,
        "author_name": author,
        "like_count": likes,
        "duration_seconds": seconds,
    }


PEER = item("p1", "卖家具的你就这么整 #家具实体店 #自媒体", "李大成IP打造", 4510, 60)
PEER2 = item("p2", "2分钟教会你家具行业怎么拍短视频", "家具老王", 3000)
BRANDS = item(
    "b1", "一口气讲清楚！买实木家具绕不开的15大品牌", "老陈懂家居", 19452, 108
)
GAME = item("g1", "洛克王国 清空古拉拉家具店", "游戏君", 9000)
LONG = item("l1", "家具城逛一整天vlog", "逛逛", 800, 600)
ODD = item("o1", "好舒服", "猎奇", 430000, 26)
SHOP1 = item("s1", "绵阳简物甄选家具工场 新品实拍", "绵阳简物甄选家具工场", 1200)
SHOP2 = item("s2", "欧式真皮沙发 展厅实拍", "淮安华胜家具工厂店", 4593)
SHOP3 = item("s3", "带你逛逛我们的欧式家具展厅", "洛阳曼物生活家居馆", 900)


def test_merge_takes_search_words_in_turn_and_keeps_its_search() -> None:
    merged = screening.merge(
        [("t1", [SHOP1, PEER, SHOP2]), ("t2", [SHOP2, SHOP3]), ("t3", [])]
    )
    assert [(m["platform_id"], m["search_task_id"]) for m in merged] == [
        ("s1", "t1"),
        ("s2", "t2"),
        ("p1", "t1"),
        ("s3", "t2"),
    ]


def test_prefilter_drops_peer_game_and_long_for_consumers_only() -> None:
    words = screening.terms()
    pool = [PEER, PEER2, GAME, LONG, SHOP1, BRANDS]
    kept, dropped = screening.prefilter(pool, "consumer", words)
    assert [k["platform_id"] for k in kept] == ["s1", "b1"]
    assert dropped == {"peer": 2, "game": 1, "too_long": 1}
    # 受众是同行时，同行教学正是要找的
    kept, dropped = screening.prefilter(pool, "peer", words)
    assert {k["platform_id"] for k in kept} == {"p1", "p2", "s1", "b1"}
    assert dropped == {"game": 1, "too_long": 1}


def test_terms_file_and_extra_terms_from_settings() -> None:
    words = screening.terms(
        SimpleNamespace(
            video_writing_peer_terms="团购代运营, ", video_writing_off_topic_terms=""
        )
    )
    assert "IP打造" in words["peer"] and "团购代运营" in words["peer"]
    assert "洛克王国" in words["off_topic"]


def verdict(label: str, **fields: Any) -> dict[str, Any]:
    return {
        "id": label,
        "audience": "consumer",
        "speaker": "merchant",
        "genre": "门店介绍",
        "category_match": 2,
        "has_speech": True,
        "reason": "家具店老板介绍自己的展厅",
        **fields,
    }


def test_judge_applies_hard_rules_and_ranks_genre_before_likes() -> None:
    pool = [ODD, BRANDS, SHOP1, SHOP2, SHOP3, PEER]
    answer = {
        "items": [
            verdict("c1", genre="其他", speaker="other", category_match=1),
            verdict("c2", speaker="creator", genre="选购避坑", category_match=1),
            verdict("c3"),
            verdict("c4", genre="单品特写"),
            verdict("c5", has_speech=False),
            verdict("c6", audience="peer"),
            verdict("c99"),  # 不在候选里
            verdict("c3", audience="peer"),  # 重复的只认第一次
        ]
    }
    kept, dropped, judged = screening.judge(BRIEF, pool, answer)
    assert judged == 6
    assert dropped == {"no_speech": 1, "peer": 1}
    order = [k["platform_id"] for k in kept]
    # 同体裁、店主自述的排前面；43 万赞的猎奇视频排最后
    assert order[:2] == ["s2", "s1"] and order[-1] == "o1"
    assert kept[0]["fit"]["score"] > kept[-1]["fit"]["score"]
    assert set(kept[0]["fit"]) == {
        "audience_type",
        "speaker_type",
        "genre",
        "category_match",
        "has_speech_likely",
        "reason",
        "score",
    }


def test_judge_for_peer_audience_drops_consumer_content() -> None:
    brief = {**BRIEF, "audience": "peer", "genres": ["同行经验"], "goal": "peer_share"}
    kept, dropped, _ = screening.judge(
        brief,
        [PEER, SHOP1],
        {"items": [verdict("c1", audience="peer", genre="同行经验"), verdict("c2")]},
    )
    assert [k["platform_id"] for k in kept] == ["p1"]
    assert dropped == {"audience_mismatch": 1}


def test_judge_off_category() -> None:
    _, dropped, _ = screening.judge(
        BRIEF, [GAME], {"items": [verdict("c1", category_match=0)]}
    )
    assert dropped == {"off_category": 1}


def test_analysis_recheck() -> None:
    peer = screening.analysis_mismatch(BRIEF, {"audience_type": "peer"})
    assert peer == "audience_mismatch"
    assert screening.analysis_mismatch(BRIEF, {"audience_type": "consumer"}) is None
    assert screening.analysis_mismatch(BRIEF, {}) is None  # 旧拆解没有这个字段


# ----------------------------------------------------- lane steps, faked ----


class FakeLane:
    def __init__(
        self,
        state: dict[str, Any],
        pages: dict[str, list[dict[str, Any]]],
        answer: Any,
    ) -> None:
        self.id = "run-1:douyin"
        self.data = dict(state)
        self.pages = pages
        self.answer = answer
        self.asked: list[dict[str, Any]] = []
        self.app = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace()))

    def save(self, stage: str | None = None, **values: Any) -> dict[str, Any]:
        self.data.update(values)
        return self.data

    def state(self) -> dict[str, Any]:
        return dict(self.data)

    def task(self, task_id: str) -> Any:
        return SimpleNamespace(result={"items": self.pages[task_id]})

    def ask(
        self,
        system: str,
        payload: dict[str, Any],
        max_tokens: int = 1500,
        counter: str | None = None,
    ) -> Any:
        self.asked.append({"payload": payload, "counter": counter})
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def screened(answer: Any) -> FakeLane:
    pages = {"t1": [PEER, ODD, SHOP1, GAME], "t2": [SHOP2, PEER2, SHOP3]}
    lane = FakeLane(
        {
            "mode": "search",
            "search_task_id": "t1",
            "screening": {
                "queries": ["家具店", "家具店探店"],
                "searched": 2,
                "search_task_ids": list(pages),
                "candidates": 0,
                "judged": 0,
                "dropped": {},
                "kept": 0,
                "fallback": None,
            },
        },
        pages,
        answer,
    )
    auto.step_screen(lane, {"brief": BRIEF, "platform": "douyin"}, lane.state())  # type: ignore[arg-type]
    return lane


def test_screen_step_keeps_only_fitting_ones_and_leaves_a_trail() -> None:
    lane = screened(
        {
            "items": [
                verdict("c1", genre="单品特写"),  # 淮安华胜
                verdict(
                    "c2", genre="其他", speaker="other", category_match=1
                ),  # 好舒服
                verdict("c3"),  # 绵阳简物
                verdict("c4", has_speech=False),  # 洛阳曼物
            ]
        }
    )
    sent = lane.asked[0]
    assert sent["counter"] == "judge_calls"
    # 同行教学、游戏已经在规则里剔掉，没送去判
    assert [c["title"] for c in sent["payload"]["candidates"]] == [
        "欧式真皮沙发 展厅实拍",
        "好舒服",
        "绵阳简物甄选家具工场 新品实拍",
        "带你逛逛我们的欧式家具展厅",
    ]
    ranked = lane.data["ranked"]
    assert [(r["platform_id"], r["search_task_id"]) for r in ranked] == [
        ("s2", "t2"),
        ("s1", "t1"),
        ("o1", "t1"),
    ]
    assert ranked[0]["reason"] == "家具店老板介绍自己的展厅" and ranked[0]["fit"]
    assert lane.data["screening"] == {
        "queries": ["家具店", "家具店探店"],
        "searched": 2,
        "search_task_ids": ["t1", "t2"],
        "candidates": 7,
        "judged": 4,
        "dropped": {"peer": 2, "game": 1, "no_speech": 1},
        "kept": 0,
        "fallback": None,
    }
    assert not lane.data.get("generic_skeleton")


def test_screen_step_falls_back_to_rules_when_the_call_fails() -> None:
    lane = screened(RuntimeError("timeout"))
    ranked = lane.data["ranked"]
    assert [r["platform_id"] for r in ranked] == ["o1", "s2", "s1", "s3"]
    assert all(r["reason"] == "点赞靠前的备选" and "fit" not in r for r in ranked)
    assert lane.data["screening"]["judged"] == 0


def test_screen_step_with_nothing_fitting_goes_generic() -> None:
    lane = screened({"items": [verdict(f"c{i}", audience="peer") for i in range(1, 5)]})
    assert lane.data["ranked"] == []
    assert lane.data["generic_skeleton"] is True
    assert lane.data["main_reference_id"] == ""
    assert lane.data["screening"]["fallback"] == "generic_skeleton"
    assert lane.data["screening"]["kept"] == 0
    assert lane.data["screening"]["dropped"]["peer"] == 6


def test_extract_and_analyse_skip_for_generic() -> None:
    lane = FakeLane({"generic_skeleton": True}, {}, None)
    auto.step_extract_v2(lane, {"brief": BRIEF}, lane.state())  # type: ignore[arg-type]
    auto.step_analyse_v2(lane, {"brief": BRIEF}, lane.state())  # type: ignore[arg-type]
    assert "benchmarks" not in lane.data


def test_no_transcript_becomes_generic(monkeypatch) -> None:
    def fail(*args: Any) -> None:
        raise auto.Stop("VIDEO_AUTO_NO_TRANSCRIPT", "x")

    monkeypatch.setattr(auto, "step_extract", fail)
    lane = FakeLane(
        {"ranked": [{"platform_id": "a"}, {"platform_id": "b"}], "screening": {}},
        {},
        None,
    )
    auto.step_extract_v2(lane, {"brief": BRIEF}, lane.state())  # type: ignore[arg-type]
    assert lane.data["generic_skeleton"] is True
    assert lane.data["screening"]["dropped"] == {"no_speech": 2}


def test_analyse_rejects_a_peer_analysis_and_backfills(monkeypatch) -> None:
    bodies = {
        "an-a": {"audience_type": "peer"},
        "an-b": {"audience_type": "consumer"},
        "an-c": {},
    }
    analysed: list[str] = []

    def analyse(lane: Any, inputs: Any, state: Any, bench: dict[str, Any]) -> Any:
        if bench.get("analysis_id"):
            return bench
        analysed.append(bench["reference_id"])
        return {**bench, "analysis_id": f"an-{bench['platform_id']}"}

    def extract(lane: Any, inputs: Any, state: dict[str, Any]) -> None:
        new = {"platform_id": "c", "reference_id": "ref-c", "role": "skeleton"}
        lane.save(benchmarks=[*state["benchmarks"], new], tried=[*state["tried"], "c"])

    monkeypatch.setattr(auto, "analyse_benchmark", analyse)
    monkeypatch.setattr(auto, "step_extract", extract)
    monkeypatch.setattr(auto, "analysis_body", lambda lane, aid: bodies[aid])
    lane = FakeLane(
        {
            "ranked": [{"platform_id": p} for p in "abcd"],
            "tried": ["a", "b"],
            "benchmarks": [
                {"platform_id": "a", "reference_id": "ref-a"},
                {"platform_id": "b", "reference_id": "ref-b"},
            ],
            "screening": {"dropped": {"peer": 1}, "kept": 0},
        },
        {},
        None,
    )
    auto.step_analyse_v2(lane, {"brief": BRIEF}, lane.state())  # type: ignore[arg-type]
    benches = {b["platform_id"]: b for b in lane.data["benchmarks"]}
    assert benches["a"]["rejected"] == "audience_mismatch"
    assert "rejected" not in benches["b"] and "rejected" not in benches["c"]
    assert analysed == ["ref-a", "ref-b", "ref-c"]
    assert lane.data["main_reference_id"] == "ref-b"
    assert lane.data["screening"] == {
        "dropped": {"peer": 1, "audience_mismatch": 1},
        "kept": 2,
    }


def test_analyse_all_rejected_goes_generic(monkeypatch) -> None:
    monkeypatch.setattr(
        auto, "analyse_benchmark", lambda lane, i, s, b: {**b, "analysis_id": "an"}
    )
    monkeypatch.setattr(
        auto, "analysis_body", lambda lane, aid: {"audience_type": "peer"}
    )
    lane = FakeLane(
        {
            "ranked": [{"platform_id": "a"}],
            "tried": ["a"],
            "benchmarks": [{"platform_id": "a", "reference_id": "ref-a"}],
            "screening": {},
        },
        {},
        None,
    )
    auto.step_analyse_v2(lane, {"brief": BRIEF}, lane.state())  # type: ignore[arg-type]
    assert lane.data["generic_skeleton"] is True
    assert lane.data["screening"]["fallback"] == "generic_skeleton"


def test_search_step_searches_every_brief_word(monkeypatch) -> None:
    from app import video_benchmark_routes as routes

    calls: list[Any] = []
    lane = FakeLane({}, {}, None)
    first = str(auto.rid(lane.id, "search", 0))

    def call(route: Any, body: Any) -> Any:
        calls.append(body)
        return SimpleNamespace(id=str(body.request_id))

    def wait(ids: list[str], timeout: float = 0) -> list[Any]:
        items = [SHOP1, SHOP2] if ids[0] == first else [SHOP2, SHOP3]
        return [SimpleNamespace(id=ids[0], status="completed", result={"items": items})]

    lane.revision = lambda project: 1  # type: ignore[attr-defined]
    lane.call = call  # type: ignore[attr-defined]
    lane.wait = wait  # type: ignore[attr-defined]
    monkeypatch.setattr(routes, "submit_search", object())
    auto.step_search_v2(
        lane,  # type: ignore[arg-type]
        {"brief": BRIEF, "platform": "douyin", "query": "", "project_id": str(uuid4())},
    )
    # 三个词并行搜，每个词一次、请求号按序号推导（续跑时不重复搜）
    assert sorted(c.keyword for c in calls) == sorted(BRIEF["search_queries"]["douyin"])
    assert sorted(str(c.request_id) for c in calls) == sorted(
        str(auto.rid(lane.id, "search", n)) for n in range(3)
    )
    info = lane.data["screening"]
    assert info["queries"] == ["家具店探店", "欧式真皮沙发", "家具店"]
    assert info["searched"] == 3 and len(info["search_task_ids"]) == 3
    assert info["candidates"] == 3 and lane.data["candidate_count"] == 3
    assert lane.data["search_task_id"] == first


def test_brief_search_words_for_consumers_leave_out_peer_words() -> None:
    brief = briefing.normalise(
        {"search_queries": {"douyin": ["家具店怎么拍", "家具店探店", "家具获客"]}},
        {
            "facts_text": "在新恒开了家恒志欧式家具店",
            "platforms": ["douyin"],
            "goal": "store_visit",
        },
    )
    assert "家具店怎么拍" not in brief["search_queries"]["douyin"]
    assert brief["search_queries"]["douyin"][0] == "家具店探店"


# -------------------------------------------------- the whole run (v2) ----


def test_cold_word_with_nothing_fitting_completes_with_generic_skeleton(
    app_client, monkeypatch
):
    """冷门词：候选全不合适 → run 以 completed 结束，带通用骨架标记，不报错。"""
    app = app_client[0]

    def search(lane: Any, inputs: dict[str, Any]) -> None:
        with app.state.session_factory() as session:
            row = session.get(VideoAssistanceRecord, lane.run.id)
            page = VideoAssistanceRecord(
                id=str(uuid4()),
                workspace_id=row.workspace_id,
                owner_user_id=row.owner_user_id,
                project_id=row.project_id,
                request_id=str(uuid4()),
                request_hash="x",
                kind="benchmark_search",
                status="completed",
                stage="done",
                inputs={},
                result={"items": [PEER, GAME, ODD]},
            )
            session.add(page)
            session.commit()
            page_id = page.id
        lane.save(
            search_task_id=page_id,
            mode="search",
            screening={
                "queries": ["冷门词"],
                "searched": 1,
                "search_task_ids": [page_id],
            },
        )

    def answer(payload: dict[str, Any]) -> Any:
        if "candidates" in payload:
            return {"items": [verdict("c1", genre="其他", category_match=0)]}
        return BRIEF_ANSWER

    written: list[dict[str, Any]] = []

    def write(run: Any, inputs: dict[str, Any], state: dict[str, Any]) -> None:
        written.append(state)
        run.save(drafts=[])

    real = auto.lane_steps_v2()
    _, row, _, service = start_v2(
        app_client,
        monkeypatch,
        answer,
        lane_steps=[("search", search), *real[1:]],
        after=[("write", write)],
    )
    assert row.status == "completed", (row.error_code, row.result.get("message"))
    for platform in ("douyin", "xiaohongshu"):
        lane = row.result["lanes"][platform]
        assert lane["generic_skeleton"] is True and lane["status"] == "completed"
        assert lane["screening"]["fallback"] == "generic_skeleton"
        assert lane["screening"]["dropped"] == {"peer": 1, "game": 1, "off_category": 1}
        assert lane["ranked"] == []
    assert row.result["funnel"]["brief_calls"] == 1
    assert row.result["funnel"]["judge_calls"] == 2
    assert written and row.result["stage"] == "done"
    sent = [json.loads(c["messages"][1]["content"]) for c in service.calls]
    assert sum("candidates" in s for s in sent) == 2
