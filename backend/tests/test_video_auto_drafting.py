"""第三轮自动写稿编排：按角度写、批量质检、只修点名句、去重、重试上限、不自动入库。

The model is faked at ``VideoAssistanceProvider.request``; tasks, documents,
revisions and the run checkpoint are the real ones (SQLite here, PG in CI).
"""

import json
from uuid import uuid4

import pytest

from app import video_auto_writing as auto
from app import video_brief_writing as bw
from app import video_writing_routes
from app.video_assistance_models import VideoAssistanceRecord
from app.video_assistance_provider import VideoAssistanceProvider
from app.video_writing_models import VideoWritingDocument
from tests.test_video_auto_writing import stored

pytest_plugins = ["tests.test_video_auto_writing"]

FACT_CARD = {
    "facts": [
        {
            "id": "f1",
            "category": "identity",
            "label": "店名",
            "value": "恒志欧式家具店",
            "status": "user_declared",
        },
        {
            "id": "f2",
            "category": "identity",
            "label": "位置",
            "value": "在新恒",
            "status": "user_declared",
        },
        {
            "id": "f3",
            "category": "product",
            "label": "风格",
            "value": "欧式家具",
            "status": "user_declared",
        },
        {
            "id": "f4",
            "category": "product",
            "label": "卖点",
            "value": "高端设计",
            "status": "user_declared",
        },
        {
            "id": "f5",
            "category": "product",
            "label": "材质",
            "value": "真皮家具",
            "status": "user_declared",
        },
        {
            "id": "f6",
            "category": "product",
            "label": "设计",
            "value": "名师设计",
            "status": "user_declared",
        },
    ]
}
ANGLES = [
    {
        "id": "a1",
        "name": "老板带看镇店款",
        "hook": "场景代入",
        "genre": "单品特写",
        "focus": ["真皮"],
        "platform": "douyin",
    },
    {
        "id": "a2",
        "name": "真皮怎么分好坏",
        "hook": "痛点提问",
        "genre": "选购避坑",
        "focus": ["真皮"],
        "platform": "douyin",
    },
    {
        "id": "a3",
        "name": "名师设计值在哪",
        "hook": "反常识",
        "genre": "单品特写",
        "focus": ["名师设计"],
        "platform": "douyin",
    },
    {
        "id": "a4",
        "name": "三句话介绍我的店",
        "hook": "结果前置",
        "genre": "门店介绍",
        "focus": ["高端设计"],
        "platform": "douyin",
    },
]
BRIEF = {
    "version": 1,
    "speaker": "merchant_self",
    "audience": "consumer",
    "goal": "store_visit",
    "category": "欧式真皮家具",
    "locality": "新恒",
    "summary": "你是新恒一家欧式家具店的老板，想让本地准备买家具的人到店看看。",
    "cta": {"action": "visit", "text": ""},
    "duration": 45,
    "word_range": [200, 260],
    "angles": ANGLES,
}

BODY = [
    "我是恒志欧式家具店的老板，店就在新恒。",
    "我们店只做欧式家具，主打真皮家具。",
    "很多人觉得欧式就是花哨，其实好的欧式家具靠的是比例和线条。",
    "我们的款都是名师设计，坐着舒服、看着耐看。",
    "真皮的好坏，光看照片是看不出来的，得用手摸、坐下去感受。",
    "所以我一直跟顾客说，买家具别急着在网上下单。",
    "先想清楚家里的面积和风格，再来店里一件一件对比。",
    "你要是正在准备装修，或者想换一套客厅家具。",
    "周末带上家里的尺寸，来新恒的店里坐一坐、摸一摸，主页有位置。",
]
OPENINGS = {
    "老板带看镇店款": (
        "今天带你看店里这套沙发",
        "今天带你看看我店里这一套镇店的沙发，坐下去就知道。",
    ),
    "真皮怎么分好坏": (
        "真皮好坏，摸一下就知道",
        "真皮和仿皮到底怎么分？很多人买回家才后悔。",
    ),
    "名师设计值在哪": (
        "名师设计到底贵在哪",
        "名师设计到底值在哪里？不是多几个花纹那么简单。",
    ),
    "三句话介绍我的店": (
        "三句话介绍新恒这家店",
        "用三句话说清楚我这家店，你就知道值不值得来。",
    ),
}


def script(angle):
    title, opening = OPENINGS[angle]
    return {
        "publish_title": title,
        "publish_body": f"{title}。想看实物的，主页有位置。"
        " #欧式家具 #真皮沙发 #家具店",
        "script": [opening, *BODY],
        "missing": ["店开了几年"],
    }


class Model:
    """Fake planner: answers by what the request is, and records every call."""

    def __init__(self):
        self.calls = []
        self.draft = {}  # angle name → list of answers, one per call
        self.review = {}  # key → verdict dict
        self.recheck_ok = {}
        self.recheck_bad = {}
        self.fixes = {}

    def __call__(self, service, owner, method, path, json=None, **_):  # noqa: A002
        messages = json["messages"]
        system, user = messages[0]["content"], messages[1]["content"]
        payload = __import__("json").loads(user)
        if payload.get("task") == "brief_draft":
            angle = payload["angle"]["name"]
            self.calls.append(("draft", angle, len(messages)))
            answers = self.draft.get(angle) or [script(angle)]
            n = sum(1 for c in self.calls if c[:2] == ("draft", angle)) - 1
            content = answers[min(n, len(answers) - 1)]
        elif "check_lines" in system:
            self.calls.append(("recheck", [d["key"] for d in payload["drafts"]]))
            content = {
                "reviews": [
                    {
                        "key": d["key"],
                        "ok": self.recheck_ok.get(d["key"], True),
                        "bad": [
                            {"line": i, "reason": "仍是编的"}
                            for i in self.recheck_bad.get(d["key"], [])
                        ],
                    }
                    for d in payload["drafts"]
                ]
            }
        elif "审稿编辑" in system:
            self.calls.append(("review", [d["key"] for d in payload["drafts"]]))
            content = {
                "reviews": [
                    {
                        "key": d["key"],
                        **self.review.get(
                            d["key"],
                            {
                                "speaker_ok": True,
                                "audience_ok": True,
                                "on_goal": True,
                                "readable": True,
                                "repetition": 2,
                                "invented": [],
                                "problems": [],
                            },
                        ),
                    }
                    for d in payload["drafts"]
                ]
            }
        elif "只改它自己fix里点名" in system:
            self.calls.append(
                (
                    "repair",
                    [
                        (d["key"], [f["line"] for f in d["fix"]])
                        for d in payload["drafts"]
                    ],
                )
            )
            content = {
                "fixes": [
                    {
                        "key": d["key"],
                        "line": f["line"],
                        "text": self.fixes.get(f["line"], "我们只说店里真有的东西。"),
                    }
                    for d in payload["drafts"]
                    for f in d["fix"]
                ]
            }
        elif "提炼出2到3个" in system:
            self.calls.append(("compare",))
            content = {"skeletons": []}
        else:
            raise AssertionError(system[:40])
        return {
            "id": str(uuid4()),
            "model": "fake",
            "usage": {"prompt_tokens": 1000, "completion_tokens": 300},
            "choices": [
                {
                    "message": {
                        "content": __import__("json").dumps(content, ensure_ascii=False)
                    }
                }
            ],
        }


@pytest.fixture
def pg_or_sqlite_client(tmp_path):
    """SQLite by default; a fresh PostgreSQL schema when
    POLARIS_TEST_ROUTE_DATABASE_URL / POLARIS_TEST_DATABASE_URL is set (CI)."""
    from fastapi.testclient import TestClient
    from pydantic import SecretStr

    from app.main import create_app
    from tests.test_auth_external import (
        FakeExternalAuthBackend,
        external_settings,
        verified_identity,
    )
    from tests.test_video_projects import EMAIL, payload
    from tests.test_video_work_item_lifecycle import _database_url

    for database_url in _database_url(tmp_path):
        settings = external_settings(tmp_path).model_copy(
            update={
                "video_writing_workflow_enabled": True,
                "video_script_planning_enabled": True,
                "video_benchmark_search_enabled": True,
                "video_extract_enabled": True,
                "video_extract_api_key": SecretStr("local-fixture"),
                **({"database_url": database_url} if database_url else {}),
            }
        )
        auth = FakeExternalAuthBackend(identity=verified_identity(email=EMAIL))
        app = create_app(settings, auth)
        with TestClient(app) as client:
            workspace_id = client.get("/api/v1/workspaces").json()[0]["id"]
            root = f"/api/v1/video-studio/workspaces/{workspace_id}"
            project = str(uuid4())
            put = client.put(f"{root}/projects/{project}", json=payload())
            assert put.status_code == 200
            yield app, client, root, project
        app.state.engine.dispose()


@pytest.fixture
def brief_run(pg_or_sqlite_client, monkeypatch):
    app, client, root, project = pg_or_sqlite_client
    monkeypatch.setattr(video_writing_routes, "verify_writing_package", lambda _: {})
    monkeypatch.setattr(bw, "verify_writing_package", lambda _: {})
    model = Model()
    monkeypatch.setattr(
        VideoAssistanceProvider,
        "request",
        lambda service, *a, **k: model(service, *a, **k),
    )
    facts = client.post(
        f"{root}/writing-documents/facts",
        json={"request_id": str(uuid4()), "project_id": project, "body": FACT_CARD},
    )
    assert facts.status_code == 200, facts.text
    facts_id = facts.json()["id"]

    def prep(run, inputs, state=None):
        run.save(brief=BRIEF, facts_document_id=facts_id)

    monkeypatch.setattr(auto, "STEPS", [("facts", prep), ("write", auto.step_write)])

    def go(count=4):
        body = {
            "request_id": str(uuid4()),
            "project_id": project,
            "expected_revision": 1,
            "platform": "douyin",
            "count": count,
            "query": "家具店",
            "facts_text": "恒志欧式家具店，在新恒。"
            "欧式家具，高端设计，真皮家具，名师设计。",
        }
        response = client.post(f"{root}/auto-writing", json=body)
        assert response.status_code == 200, response.text
        return stored(app, response.json()["id"])

    return app, client, root, model, go


def library_count(client, root):
    return len(client.get(f"{root}/script-library").json()["items"])


def test_four_angles_four_drafts_one_review_and_nothing_in_the_library(brief_run):
    app, client, root, model, go = brief_run
    row = go()
    assert row.status == "completed", row.result.get("message")
    drafts = row.result["drafts"]
    assert [d["angle"]["name"] for d in drafts] == [a["name"] for a in ANGLES]
    assert [d["label"] for d in drafts] == [a["name"] for a in ANGLES]
    for d in drafts:
        assert d["mode"] == "brief" and d["document_id"] and d["dropped_reason"] is None
        assert d["skeleton"]["kind"] == "generic" and d["skeleton"]["name"]
        assert d["duration"] == 45 and 200 <= d["chars"] <= 260
        assert d["seconds"] == round(d["chars"] / 4.8)
        assert d["quality"]["checked"] and d["quality"]["speaker_ok"]
        assert d["attempts"] == 1
        assert "library_entry_id" not in d
        assert d["notes"]["suggest"] == ["店开了几年"]
    assert [c[0] for c in model.calls].count("review") == 1  # one batch review
    assert library_count(client, root) == 0  # 不再自动入库
    stats = row.result["drafting"]
    assert stats["write_calls"] == 4 and stats["review_calls"] == 1
    assert stats["fix_calls"] == stats["rewrite_calls"] == 0
    assert stats["delivered"] == 4 and stats["dropped"] == 0
    assert stats["prompt_tokens"] == 5000 and stats["completion_tokens"] == 1500
    # Each brief task carries no benchmark text, only the skeleton.
    with app.state.session_factory() as session:
        tasks = session.query(VideoAssistanceRecord).filter_by(kind="fact_draft").all()
        assert len(tasks) == 4
        assert all(
            t.inputs["draft_mode"] == "brief" and "analysis" not in t.inputs
            for t in tasks
        )
        doc = session.get(VideoWritingDocument, drafts[0]["document_id"])
        assert doc.body["draft"]["schema_version"] == "tengli.brief-draft/1"
        assert doc.reference_document_id is None


def test_a_hard_rule_miss_is_corrected_once_inside_the_task(brief_run):
    app, client, root, model, go = brief_run
    visitor = script("真皮怎么分好坏")
    visitor["script"] = [
        visitor["script"][0],
        "最近朋友都在推荐这家店，我趁周末去看了看。",
        *BODY[1:],
    ]
    model.draft["真皮怎么分好坏"] = [visitor, script("真皮怎么分好坏")]
    row = go()
    d = row.result["drafts"][1]
    assert d["document_id"] and d["attempts"] == 2
    corrected = [c for c in model.calls if c[:2] == ("draft", "真皮怎么分好坏")]
    assert [c[2] for c in corrected] == [2, 4]  # the second call carries the correction
    assert row.result["drafting"]["fix_calls"] == 1


def test_review_names_a_line_and_only_that_line_is_rewritten(brief_run):
    app, client, root, model, go = brief_run
    model.review["v3"] = {
        "speaker_ok": True,
        "audience_ok": True,
        "on_goal": True,
        "readable": True,
        "repetition": 2,
        "invented": [{"line": 4, "text": BODY[3], "reason": "说了没写过的舒适度"}],
        "problems": [],
    }
    model.fixes = {4: "我们的款都是名师设计，看着耐看。"}
    row = go()
    d = row.result["drafts"][2]
    assert d["document_id"] and d["attempts"] == 2 and d["dropped_reason"] is None
    assert ("repair", [("v3", [4])]) in model.calls and (
        "recheck",
        ["v3"],
    ) in model.calls
    with app.state.session_factory() as session:
        doc = session.get(VideoWritingDocument, d["document_id"])
        lines = [s["text"] for s in doc.body["draft"]["sentences"]]
        parent = session.get(
            VideoWritingDocument, doc.body["revision"]["parent_document_id"]
        )
        before = [s["text"] for s in parent.body["draft"]["sentences"]]
    assert lines[4] == "我们的款都是名师设计，看着耐看。"
    assert [x for i, x in enumerate(lines) if i != 4] == [
        x for i, x in enumerate(before) if i != 4
    ]
    assert any("没写过" in n for n in d["notes"]["removed"])


def test_a_repair_that_still_fails_the_recheck_is_dropped_not_hidden(brief_run):
    app, client, root, model, go = brief_run
    model.review["v1"] = {
        "speaker_ok": True,
        "audience_ok": True,
        "on_goal": True,
        "readable": True,
        "repetition": 2,
        "invented": [{"line": 2, "text": BODY[1], "reason": "编的"}],
        "problems": [],
    }
    model.recheck_ok["v1"] = False
    row = go()
    d = row.result["drafts"][0]
    assert d["document_id"] is None and d["dropped_reason"] == "quality"
    assert d["dropped_message"] and "没写过" in d["dropped_message"]
    assert d["dropped_document_id"]  # kept for 「仍然保留」
    assert row.result["drafting"]["delivered"] == 3


def test_a_near_duplicate_is_rewritten_once_on_another_skeleton(brief_run):
    app, client, root, model, go = brief_run
    twin = script("老板带看镇店款")
    model.draft["三句话介绍我的店"] = [twin, script("三句话介绍我的店")]
    row = go()
    d = row.result["drafts"][3]
    assert d["document_id"] and d["attempts"] == 2 and d["dropped_reason"] is None
    with app.state.session_factory() as session:
        title = session.get(VideoWritingDocument, d["document_id"]).body["draft"][
            "publish_title"
        ]
    assert title == "三句话介绍新恒这家店"
    assert row.result["drafting"]["rewrite_calls"] == 1


def test_an_invented_number_is_cut_and_the_draft_delivered(brief_run):
    """正式站 6ced987c：重写仍写出没写过的数字时，删掉那一句交付，不再整条作废。"""
    app, client, root, model, go = brief_run
    bad = script("名师设计值在哪")
    bad["script"] = [bad["script"][0], "我们店开了十年。", *BODY]
    model.draft["名师设计值在哪"] = [bad]
    row = go()
    d = row.result["drafts"][2]
    assert d["document_id"] and d["dropped_reason"] is None
    assert any("没写过这个数字" in n for n in d["notes"]["removed"])
    with app.state.session_factory() as session:
        body = session.get(VideoWritingDocument, d["document_id"]).body
    lines = [s["text"] for s in body["draft"]["sentences"]]
    assert "我们店开了十年。" not in lines and lines[-1] == BODY[-1]
    # the task's write + correction; no rewrite was needed
    assert len([c for c in model.calls if c[:2] == ("draft", "名师设计值在哪")]) == 2
    assert row.result["drafting"]["delivered"] == 4


def test_never_more_than_three_calls_when_cutting_cannot_help(brief_run):
    app, client, root, model, go = brief_run
    bad = script("名师设计值在哪")
    bad["script"] = [line.rstrip("。") + "，我们做了十年。" for line in bad["script"]]
    model.draft["名师设计值在哪"] = [bad]
    row = go()
    d = row.result["drafts"][2]
    assert d["document_id"] is None and d["dropped_reason"] == "failed"
    assert "数字" in d["dropped_message"] and "dropped_document_id" not in d
    assert d["attempts"] == 3
    # the task's write + correction, then one rewrite on another skeleton
    assert len([c for c in model.calls if c[:2] == ("draft", "名师设计值在哪")]) == 3
    assert row.status == "completed"


def test_a_near_duplicate_that_stays_similar_is_delivered_with_a_note(brief_run):
    app, client, root, model, go = brief_run
    model.draft["三句话介绍我的店"] = [script("老板带看镇店款")]
    row = go()
    d = row.result["drafts"][3]
    assert d["document_id"] and d["dropped_reason"] is None
    assert any("比较像" in n for n in d["notes"]["suggest"])
    assert row.result["drafting"]["delivered"] == 4


def test_too_little_to_say_is_reported_as_insufficient_facts(brief_run):
    app, client, root, model, go = brief_run
    short = script("老板带看镇店款")
    short["script"] = short["script"][:3]
    model.draft["老板带看镇店款"] = [short]
    row = go()
    d = row.result["drafts"][0]
    assert d["dropped_reason"] == "insufficient_facts" and d["document_id"] is None


def test_review_call_failing_delivers_drafts_marked_unchecked(brief_run, monkeypatch):
    app, client, root, model, go = brief_run
    original = model.__call__

    def broken(service, owner, method, path, json=None, **kw):  # noqa: A002
        if "审稿编辑" in json["messages"][0]["content"]:
            return {"usage": None, "choices": [{"message": {"content": "不是JSON"}}]}
        return original(service, owner, method, path, json=json, **kw)

    monkeypatch.setattr(VideoAssistanceProvider, "request", broken)
    row = go()
    assert all(
        d["document_id"] and d["quality"]["checked"] is False
        for d in row.result["drafts"]
    )


def test_all_drafts_failing_stops_the_run_and_resume_keeps_the_brief_path(brief_run):
    app, client, root, model, go = brief_run
    bad = {"publish_title": "x", "publish_body": "", "script": ["我们店开了十年。"]}
    for angle in OPENINGS:
        model.draft[angle] = [bad]
    row = go(count=2)
    assert (row.status, row.error_code) == ("failed", "VIDEO_AUTO_DRAFTS_FAILED")
    model.draft.clear()
    resumed = client.post(f"{root}/auto-writing/{row.id}/resume")
    assert resumed.status_code == 200
    row = stored(app, row.id)
    assert row.status == "completed"
    assert all(d["document_id"] and d["mode"] == "brief" for d in row.result["drafts"])


def test_a_brief_draft_can_be_edited_line_by_line(brief_run):
    app, client, root, model, go = brief_run
    row = go(count=1)
    doc = row.result["drafts"][0]["document_id"]
    lines = [{"text": t, "fact_ids": []} for t in [*BODY, "欢迎来看看。"]]
    ok = client.post(
        f"{root}/writing-documents/{doc}/revise",
        json={"request_id": str(uuid4()), "title": "改过的", "sentences": lines},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["body"]["draft"]["schema_version"] == "tengli.brief-draft/1"
    bad = client.post(
        f"{root}/writing-documents/{doc}/revise",
        json={
            "request_id": str(uuid4()),
            "title": "改过的",
            "sentences": [*lines, {"text": "我们开了十年。", "fact_ids": []}],
        },
    )
    assert bad.status_code == 422 and "年" in bad.json()["error"]["message"]
    assert library_count(client, root) == 0


def test_without_a_brief_the_old_writer_runs_unchanged(app_client, monkeypatch):
    """开关关（run 没有 brief）：step_write 走 b2199c02 的旧路径，照旧入库。"""
    called = []
    monkeypatch.setattr(
        "app.video_auto_drafting.step_write_brief", lambda *a: called.append(a)
    )
    state = {"benchmarks": [], "facts_document_id": "x", "main_reference_id": "m"}

    class FakeRun:
        id = "r"

        def save(self, **values):
            raise auto.Stop("X", "旧路径")

    with pytest.raises(auto.Stop):
        auto.step_write(
            FakeRun(), {"platform": "douyin", "query": "q", "project_id": "p"}, state
        )
    assert called == []


def test_skeleton_payload_is_small(brief_run):
    """写稿请求只带简报、角度、事实和骨架。

    远小于旧的整份拆解 + 原文（约 8000 token）。
    """
    app, client, root, model, go = brief_run
    captured = []
    original = model.__call__

    def spy(service, owner, method, path, json=None, **kw):  # noqa: A002
        if '"brief_draft"' in json["messages"][1]["content"]:
            captured.append(json["messages"][1]["content"])
        return original(service, owner, method, path, json=json, **kw)

    import app.video_assistance_provider as vap

    vap.VideoAssistanceProvider.request = spy  # restored by monkeypatch teardown
    go(count=1)
    assert captured and len(captured[0]) < 6000
    payload = json.loads(captured[0])
    assert set(payload) >= {
        "brief",
        "angle",
        "facts",
        "skeleton",
        "rules",
        "word_range",
    }
    assert "reference" not in payload and "analysis" not in payload


def test_two_benchmarks_give_skeletons_by_label_and_drafts_point_at_them(
    brief_run, monkeypatch
):
    """有合格对标：对比只提炼骨架（对标N → id 由后端映射），写稿带骨架不带原文。"""
    from pathlib import Path

    from app.video_writing_routes import create_document

    app, client, root, model, go = brief_run
    data = json.loads(
        (
            Path(__file__).parent / "fixtures/writing_fact_draft_hand_cream.json"
        ).read_text("utf-8")
    )
    made = {}

    def prep(run, inputs, state=None):
        benches = []
        with run.factory() as session:
            for i in range(2):
                ref = create_document(
                    session,
                    run.workspace,
                    inputs["project_id"],
                    uuid4(),
                    "reference",
                    {
                        **data["reference"],
                        "source_metrics": {
                            "platform": "douyin",
                            "title": f"对标视频{i + 1}",
                            "author_name": "某某作者",
                        },
                    },
                )
                ana = create_document(
                    session,
                    run.workspace,
                    inputs["project_id"],
                    uuid4(),
                    "analysis",
                    data["analysis"],
                    reference_document_id=ref.id,
                )
                benches.append(
                    {"reference_id": ref.id, "analysis_id": ana.id, "role": "skeleton"}
                )
            facts = create_document(
                session,
                run.workspace,
                inputs["project_id"],
                uuid4(),
                "facts",
                FACT_CARD,
            )
        made["refs"] = [b["reference_id"] for b in benches]
        run.save(
            brief=BRIEF,
            facts_document_id=facts.id,
            benchmarks=[
                *benches,
                {
                    "reference_id": "x",
                    "analysis_id": "y",
                    "rejected": "audience_mismatch",
                },
            ],
        )

    monkeypatch.setattr(auto, "STEPS", [("facts", prep), ("write", auto.step_write)])
    original = model.__call__
    seen = []

    def compare(service, owner, method, path, json=None, **kw):  # noqa: A002
        system = json["messages"][0]["content"]
        if "提炼出2到3个" in system:
            seen.append(json["messages"][1]["content"])
            content = {
                "skeletons": [
                    {
                        "name": "痛点开场",
                        "hook": "痛点提问",
                        "sections": ["痛点", "卖点", "邀约"],
                        "refs": ["对标2"],
                    },
                    {
                        "name": "编的",
                        "hook": "反常识",
                        "sections": ["a", "b", "c"],
                        "refs": [made["refs"][0]],
                    },
                ]
            }
            return {
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                "choices": [
                    {
                        "message": {
                            "content": __import__("json").dumps(
                                content, ensure_ascii=False
                            )
                        }
                    }
                ],
            }
        if '"brief_draft"' in json["messages"][1]["content"]:
            seen.append(json["messages"][1]["content"])
        return original(service, owner, method, path, json=json, **kw)

    monkeypatch.setattr(VideoAssistanceProvider, "request", compare)
    row = go(count=2)
    assert row.status == "completed", row.result.get("message")
    skeletons = row.result["skeletons"]
    assert [s["refs"] for s in skeletons] == [
        [made["refs"][1]]
    ]  # the UUID «ref» was dropped
    assert all(d["skeleton"]["kind"] == "benchmark" for d in row.result["drafts"])
    assert {d["skeleton"]["reference_id"] for d in row.result["drafts"]} == {
        made["refs"][1]
    }
    assert row.result["drafting"]["compare_calls"] == 1
    compare_payload, *draft_payloads = seen
    assert data["reference"]["original_text"][:20] not in compare_payload
    for payload in draft_payloads:
        assert data["reference"]["original_text"][:20] not in payload
        assert "痛点开场" in payload or "痛点" in payload
    with app.state.session_factory() as session:
        doc = session.get(VideoWritingDocument, row.result["drafts"][0]["document_id"])
        assert doc.reference_document_id == made["refs"][1] and doc.analysis_document_id


@pytest.mark.parametrize("library_id", ["entry-1", None])
def test_old_writer_keeps_library_entry_id_only_when_there_is_one(
    monkeypatch, library_id
):
    """开关关：旧路径照旧写 library_entry_id；开关开（不入库）时不写这个键。"""
    from types import SimpleNamespace

    from app import video_writing_routes as routes

    saved = {}
    task = SimpleNamespace(
        id=str(uuid4()), status="completed", result={}, error_code=None
    )

    class OldRun:
        id = "run-1"

        def call(self, route, body):
            return SimpleNamespace(id=task.id)

        def wait(self, ids, timeout=0):
            return [task]

        def plain(self, route, body):
            return {"id": "doc-1", "library_entry_id": library_id}

        def revision(self, project):
            return 1

        def save(self, **values):
            saved.update(values)

        def save_draft(self, entry):  # W4 F 线：写好一条存一条
            saved.setdefault("checkpoints", []).append(entry["key"])

    monkeypatch.setattr(routes, "create_task", lambda *a: None)
    monkeypatch.setattr(routes, "store_result", lambda *a, **k: None)
    state = {
        "benchmarks": [{"reference_id": str(uuid4()), "analysis_id": str(uuid4())}],
        "main_reference_id": None,
        "facts_document_id": str(uuid4()),
    }
    state["main_reference_id"] = state["benchmarks"][0]["reference_id"]
    inputs = {
        "platform": "douyin",
        "query": "q",
        "project_id": str(uuid4()),
        "count": 1,
    }
    auto.step_write(OldRun(), inputs, state)
    (entry,) = saved["drafts"]
    assert entry["document_id"] == "doc-1" and entry["mode"] == "structure"
    if library_id:
        assert entry["library_entry_id"] == "entry-1"
    else:
        assert "library_entry_id" not in entry


def test_an_invented_title_is_caught_and_only_the_title_is_rewritten(brief_run):
    """标题也过编造检查：「老顾客都先看」这类标题被点名，只改标题，口播不动。"""
    app, client, root, model, go = brief_run
    model.review["v2"] = {
        "speaker_ok": True,
        "audience_ok": True,
        "on_goal": True,
        "readable": True,
        "repetition": 1,
        "invented": [{"line": -1, "text": "老顾客都先看", "reason": "顾客评价"}],
        "problems": [],
    }
    model.fixes = {-1: "真皮怎么分好坏，摸一下就知道"}
    row = go()
    d = row.result["drafts"][1]
    assert d["document_id"] and d["dropped_reason"] is None and d["attempts"] == 2
    assert ("repair", [("v2", [-1])]) in model.calls
    with app.state.session_factory() as session:
        doc = session.get(VideoWritingDocument, d["document_id"])
        parent = session.get(
            VideoWritingDocument, doc.body["revision"]["parent_document_id"]
        )
    assert doc.body["draft"]["publish_title"] == "真皮怎么分好坏，摸一下就知道"
    assert parent.body["draft"]["publish_title"] == "真皮好坏，摸一下就知道"
    assert doc.body["draft"]["sentences"] == parent.body["draft"]["sentences"]


def test_lines_the_recheck_still_names_are_cut_and_the_draft_delivered(brief_run):
    """修了一次复查仍点名：直接删掉点名句（不再调模型），剩下够长就交付并说明。"""
    app, client, root, model, go = brief_run
    model.review["v1"] = {
        "speaker_ok": True,
        "audience_ok": True,
        "on_goal": True,
        "readable": True,
        "repetition": 2,
        "invented": [{"line": 2, "text": BODY[1], "reason": "编的"}],
        "problems": [],
    }
    model.recheck_ok["v1"] = False
    model.recheck_bad["v1"] = [2]
    row = go()
    d = row.result["drafts"][0]
    assert d["document_id"] and d["dropped_reason"] is None
    assert any("去掉了1句" in n for n in d["notes"]["removed"])
    with app.state.session_factory() as session:
        doc = session.get(VideoWritingDocument, d["document_id"])
        lines = [s["text"] for s in doc.body["draft"]["sentences"]]
    assert len(lines) == len(BODY)  # opening + 9 lines, one cut
    assert row.result["drafting"]["fix_calls"] == 1  # the cut is not a model call


def test_a_too_long_draft_is_trimmed_and_stored(brief_run):
    """dev a4958d83：超长稿删句后按 15% 宽限交付，入库复核用同一宽限。"""
    app, client, root, model, go = brief_run
    long = script("真皮怎么分好坏")
    long["script"] = [long["script"][0], *BODY[:-1], *BODY[2:5], BODY[-1]]
    model.draft["真皮怎么分好坏"] = [long]
    row = go()
    assert row.status == "completed"
    d = row.result["drafts"][1]
    assert d["document_id"] and d["dropped_reason"] is None
    # longer than the 2% band, inside the delivery grace: stored as it is
    assert 260 * 1.02 < d["chars"] <= 260 * 1.15


def test_no_call_left_the_named_lines_are_cut_instead_of_dropping(brief_run):
    """dev a4958d83：调用用满后质检点名几句，删掉这几句交付，不整条丢。"""
    app, client, root, model, go = brief_run
    bad = script("名师设计值在哪")
    bad["script"] = [line.rstrip("。") + "，我们做了十年。" for line in bad["script"]]
    model.draft["名师设计值在哪"] = [bad, bad, script("名师设计值在哪")]
    model.review["v3"] = {
        "speaker_ok": True,
        "audience_ok": True,
        "on_goal": True,
        "readable": True,
        "repetition": 2,
        # line 3 = BODY[1] (the opening is two sentences)
        "invented": [{"line": 3, "text": BODY[1], "reason": "编的"}],
        "problems": [],
    }
    row = go()
    d = row.result["drafts"][2]
    assert d["attempts"] == 3
    assert d["document_id"] and d["dropped_reason"] is None
    assert any("没写过" in n for n in d["notes"]["removed"])
    with app.state.session_factory() as session:
        body = session.get(VideoWritingDocument, d["document_id"]).body
    lines = [s["text"] for s in body["draft"]["sentences"]]
    assert BODY[1] not in lines and BODY[2] in lines
