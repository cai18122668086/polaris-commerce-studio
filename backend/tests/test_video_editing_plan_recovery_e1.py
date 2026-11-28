"""E1 编排可靠性：分级修复、反馈重答、保底版式、代码切分字幕、否定词误伤。

全部离线：不调模型、不连网络。正式站真实失败输出的整体回归在
~/work/r4-plan-fix-tools/replay_new.py（断网容器）。
"""

import json

import pytest

from app import video_editing_apple_contracts as contracts
from app import video_editing_plan_recovery as recovery
from app.bihuo_suite.planning import verify_plan as bihuo_verify
from app.video_assistance_provider import editing_planner_settings
from app.video_editing_contracts import Transcript, TranscriptToken, TranscriptUtterance
from app.video_editing_word_bindings import negation_token_positions
from app.video_planner_policy import normalize_suite_output

WORDS = [
    "今天",
    "给",
    "大家",
    "讲讲",
    "怎么",
    "挑",
    "沙发。",
    "第一",
    "看",
    "面料，",
    "真皮",
    "更",
    "耐用。",
    "第二",
    "看",
    "做工，",
    "缝线",
    "要",
    "整齐。",
    "第三",
    "看",
    "尺寸，",
    "量好",
    "客厅",
    "再",
    "下单。",
    "记住",
    "这",
    "三点，",
    "挑",
    "沙发",
    "不",
    "踩坑。",
]


def transcript(words=WORDS, *, reference=True) -> Transcript:
    return Transcript(
        audio_sha256="a" * 64,
        source_sha256="b" * 64,
        duration_ms=len(words) * 400 + 600,
        provider="fixture",
        model="measured",
        language="zh",
        tokens=[
            TranscriptToken(
                id=f"w{i}", text=text, start_ms=i * 400, end_ms=i * 400 + 380
            )
            for i, text in enumerate(words)
        ],
        utterances=[
            TranscriptUtterance(
                id="u0",
                text="".join(words),
                token_ids=[f"w{i}" for i in range(len(words))],
                start_ms=0,
                end_ms=(len(words) - 1) * 400 + 380,
            )
        ],
        reference_text="".join(words) if reference else None,
        reference_reconciliation={"status": "applied"} if reference else {},
    )


def span(a, b=None):
    return {"first_token_id": f"w{a}", "last_token_id": f"w{a if b is None else b}"}


def ctx(tr, engine=contracts.ENGINE, *, code_captions=False, cards=None):
    verify = bihuo_verify if engine == "bihuo-full-suite" else contracts.verify_plan
    return recovery.SuiteContext(
        transcript=tr,
        cards=cards or [],
        engine=engine,
        verify=verify,
        normalize=normalize_suite_output,
        mixed_body=engine != contracts.ENGINE,
        independent_features=engine == "bihuo-full-suite",
        code_captions=code_captions,
    )


def model_plan(tr):
    cues = recovery.code_caption_cues(tr)
    assert cues
    cues[1]["emphasis"] = [span(10)]  # 真皮
    return {
        "schema_version": contracts.PLAN_VERSION,
        "opening": {
            "title": span(4, 6),
            "subtitle": span(0, 6),
            "intro_last_token_id": "w6",
        },
        "body_variant": "points",
        "materials": [],
        "points": [span(7, 9), span(13, 15), span(19, 21)],
        "features": [],
        "conclusion": None,
        "quote_start_token_id": None,
        "chapters": [],
        "emphasis": [],
        "captions": cues,
        "warnings": [],
    }


def test_code_cut_captions_pass_the_strict_caption_contract():
    tr = transcript()
    cues = recovery.code_caption_cues(tr)
    assert cues is not None
    positions = {t.id: i for i, t in enumerate(tr.tokens)}
    covered = []
    for cue in cues:
        covered.extend(
            range(positions[cue["first_token_id"]], positions[cue["last_token_id"]] + 1)
        )
    assert covered == list(range(len(tr.tokens)))
    plan = model_plan(tr)
    rows = contracts.semantic_caption_rows(
        contracts.AppleSuitePlan.model_validate(plan), tr
    )
    # Sentences never merge: every 。 ends a cue.
    ends = {positions[c["last_token_id"]] for c in cues}
    assert {i for i, t in enumerate(tr.tokens) if t.text.endswith("。")} <= ends
    assert all(len(line["text"]) <= 24 for row in rows for line in row["lines"])


def test_clean_plan_is_accepted_without_repairs():
    tr = transcript()
    result = recovery.accept_suite_raw(model_plan(tr), ctx(tr))
    assert result.ok and result.repairs == []


def test_soft_violations_are_dropped_and_recorded():
    tr = transcript()
    raw = model_plan(tr)
    raw["points"] = [span(13, 15), span(7, 9)]  # 第二张早于第一张：顺序颠倒
    raw["captions"][1]["emphasis"] = [span(10), span(0)]  # 第二个越出本条字幕
    raw["conclusion"] = {"first": span(26, 28), "second": span(29, 32)}  # 无引用起点
    result = recovery.accept_suite_raw(raw, ctx(tr))
    assert result.ok, result.hard
    rules = {r.rule for r in result.repairs}
    assert {"suite.point", "suite.caption_emphasis", "suite.conclusion"} <= rules
    assert [p["first_token_id"] for p in result.plan["points"]] == ["w13"]
    assert result.plan["conclusion"] is None
    rows = recovery.summarize(result.repairs)
    assert all(row["message"] for row in rows)


def test_text_title_is_bound_to_recorded_words_or_first_clause():
    tr = transcript()
    raw = model_plan(tr)
    raw["opening"]["title"] = "怎么挑沙发"
    raw["opening"]["subtitle"] = "完全不在口播里的标题"
    result = recovery.accept_suite_raw(raw, ctx(tr))
    assert result.ok, result.hard
    assert any(r.rule == "suite.opening_text" for r in result.repairs)
    title = result.plan["opening"]["title"]
    assert isinstance(title, dict) and title["first_token_id"].startswith("w")


def test_misplaced_field_is_moved_back_or_removed():
    tr = transcript()
    raw = model_plan(tr)
    raw["conclusion"] = {
        "first": span(26, 28),
        "second": span(29, 32),
        "quote_start_token_id": "w26",
    }
    result = recovery.accept_suite_raw(raw, ctx(tr, "bihuo-full-suite"))
    assert result.ok, result.hard
    assert any(r.rule == "suite.extra_field" for r in result.repairs)


def test_broken_model_captions_are_recut_by_code():
    tr = transcript()
    raw = model_plan(tr)
    raw["captions"] = raw["captions"][:2]  # 只规划了前半段
    result = recovery.accept_suite_raw(raw, ctx(tr))
    assert result.ok, result.hard
    assert any(r.rule == "suite.captions" for r in result.repairs)
    assert result.notes["captions"]["policy"] == recovery.CAPTION_POLICY


def test_keywords_only_response_gets_code_captions():
    tr = transcript()
    raw = model_plan(tr)
    raw.pop("captions")
    raw["caption_keywords"] = [span(10), span(16), span(22)]
    result = recovery.accept_suite_raw(raw, ctx(tr, code_captions=True))
    assert result.ok, result.hard
    marked = [c for c in result.plan.get("captions") or [] if c.get("emphasis")]
    assert result.notes["captions"]["keywords_offered"] == 3
    assert "caption_keywords" not in result.raw
    assert marked or result.raw["captions"]


def test_keywords_only_request_replaces_caption_instructions():
    tr = transcript()
    body, _ = contracts.build_request(tr, "gpt-6.1-sol", [])
    shaped = recovery.keywords_only_request(body, tr)
    system = shaped["messages"][0]["content"]
    payload = json.loads(shaped["messages"][1]["content"])
    assert recovery.CAPTION_REQUEST_MARK in system
    assert "captions必须在这一次全文规划中完成全片字幕" not in system
    assert (
        payload["caption_cues"]
        and "caption_keywords" in payload["output_schema"]["required"]
    )
    assert "captions" not in payload["output_schema"]["required"]
    # Deterministic: prepare and generate rebuild the identical body.
    assert recovery.keywords_only_request(body, tr) == shaped


def test_fallback_layout_always_passes_both_suite_contracts():
    tr = transcript()
    for engine in (contracts.ENGINE, "bihuo-full-suite"):
        context = ctx(tr, engine)
        raw = recovery.suite_fallback_raw(context)
        assert raw is not None
        plan = context.verify(
            raw, tr, [], require_semantic_captions=True, allow_mixed_body=True
        )
        assert plan["points"] == [] and plan["materials"] == []
        assert recovery.FALLBACK_WARNING in plan["warnings"]


def test_empty_answer_retries_once_with_feedback_then_uses_fallback():
    tr = transcript()
    calls = []

    def retry(violations, content):
        calls.append([v.rule for v in violations])
        return {"content": "", "usage": {"completion_tokens": 10}}

    plan, record = recovery.recover_suite("", ctx(tr), retry_call=retry)
    assert calls == [["suite.response_empty"]]
    assert record["fallback_layout"] is True and record["provider_calls"] == 2
    assert record["outcome"] == "fallback"
    assert record["repairs"][0]["rule"] == "fallback"
    assert plan["captions"]


def test_hard_violation_feedback_retry_accepts_the_corrected_answer():
    tr = transcript()
    bad = model_plan(tr)
    bad["body_variant"] = "materials"
    bad["points"] = []
    bad["materials"] = [
        {**span(7, 9), "asset_id": "ghost", "show_at_token_id": "w9", "edge": "end"}
    ]
    good = model_plan(tr)
    seen = {}

    def retry(violations, content):
        seen["rules"] = [v.rule for v in violations]
        body = {
            "messages": [
                {"role": "system", "content": "s"},
                {"role": "user", "content": "u"},
            ]
        }
        request = recovery.feedback_request(body, content, violations)
        seen["feedback"] = request["messages"][-1]["content"]
        return {"content": json.dumps(good, ensure_ascii=False), "usage": None}

    plan, record = recovery.recover_suite(
        json.dumps(bad, ensure_ascii=False), ctx(tr), retry_call=retry
    )
    assert seen["rules"] == ["suite.material_unknown"]
    assert "suite.material_unknown" in seen["feedback"]
    assert record["outcome"] == "retried" and record["fallback_layout"] is False
    assert len(plan["points"]) == 3


def test_unrecoverable_plan_raises_with_rule_names():
    tr = transcript(["好"], reference=False)  # 不足 1.6 秒，无法做开场
    with pytest.raises(recovery.PlanRecoveryFailed) as caught:
        recovery.recover_suite("{}", ctx(tr), retry_call=None)
    assert caught.value.violations


def test_question_forms_are_not_negations():
    words = [
        "买",
        "沙发",
        "是不是",
        "总怕",
        "挑花眼？",
        "要不要",
        "看看",
        "有没有",
        "货",
    ]
    tokens = transcript(words).tokens
    assert negation_token_positions(tokens) == set()
    plain = transcript(["这款", "不", "掉色", "也", "没", "异味"]).tokens
    assert negation_token_positions(plain) == {1, 4}
    mixed = transcript(["可不可以", "不", "买"]).tokens
    assert negation_token_positions(mixed) == {1}


def test_editing_planner_route_uses_its_own_key_file(tmp_path):
    from app.config import Settings

    key = tmp_path / "ooapi-text.key"
    key.write_text("sk-fixture\n")
    base = Settings(
        video_script_base_url="https://script.example",
        video_editing_plan_base_url="https://api.ooapi.cc/",
        video_editing_plan_api_key_file=key,
    )
    scoped = editing_planner_settings(base)
    assert scoped.video_script_base_url == "https://api.ooapi.cc"
    assert scoped.video_script_api_key.get_secret_value() == "sk-fixture"
    assert base.video_script_base_url == "https://script.example"
    missing = Settings(video_editing_plan_base_url="https://api.ooapi.cc")
    assert editing_planner_settings(missing) is missing
    assert Settings().video_editing_plan_model == "gpt-6.1-sol"


def test_lease_heartbeat_renews_during_a_blocking_call():
    import time

    beats = []
    with recovery.lease_heartbeat(lambda: beats.append(1), every=0.01):
        time.sleep(0.08)
    assert beats


def native_beat(i, a, b, group="Z-M00", **extra):
    return {
        "id": f"b{i}",
        "first_token_id": f"w{a}",
        "last_token_id": f"w{b}",
        "relation": "explanation",
        "group_id": group,
        "reason": "fixture",
        **extra,
    }


def test_native_downgrade_keeps_caption_shape_of_the_template():
    proto = native_beat(
        0,
        0,
        2,
        native_text=[{"path": "/content/captions/0/text", **span(0, 2)}],
        native_events=[
            {"path": "/content/captions/0/start", "token_id": "w0", "edge": "start"},
            {"path": "/content/captions/0/end", "token_id": "w2", "edge": "end"},
        ],
        native_media=[{"path": "/media/presenter/path", "asset_id": "source-x"}],
    )
    raw = {"beats": [proto, native_beat(1, 3, 6, "CX-G04", emphasis_token_ids=["w4"])]}
    assert recovery.plain_prototype(raw) is proto
    plain = recovery._plain(raw["beats"][1], proto)
    assert plain["group_id"] == "Z-M00" and plain["emphasis_token_ids"] == []
    assert plain["native_text"][0]["first_token_id"] == "w3"
    assert [e["token_id"] for e in plain["native_events"]] == ["w3", "w6"]
    assert plain["native_media"] == proto["native_media"]


def test_native_fallback_rebuilds_coverage_in_order():
    tr = transcript()
    raw = {
        "beats": [
            native_beat(0, 0, 6),
            native_beat(1, 5, 9, "CX-G04"),  # 与前段重叠
            native_beat(2, 13, 18, "CX-G04"),
        ]
    }
    repairs = []
    context = recovery.NativeContext(tr, None, None, None, [], None)
    assert recovery._native_coverage(raw, context, repairs)
    spans = [(b["first_token_id"], b["last_token_id"]) for b in raw["beats"]]
    assert spans[0] == ("w0", "w6") and spans[1] == ("w7", "w12")
    assert spans[-1][1] == f"w{len(tr.tokens) - 1}"
    assert {r.rule for r in repairs} == {"native.coverage"}


def test_native_extra_field_is_removed_before_validation():
    raw = {
        "audience_question": "怎么挑沙发",
        "argument_outline": ["面料", "做工"],
        "style_reason": "fixture",
        "beats": [{**native_beat(0, 0, 6), "warnings": []}],
    }
    repairs = []
    assert recovery._native_shape(raw, repairs) == []
    assert "warnings" not in raw["beats"][0]
    assert repairs[0].rule == "native.extra_field"


def test_apple_render_error_never_hangs_on_a_blocked_decoder(tmp_path, monkeypatch):
    """A frame error must release the decoder (which ignores SIGTERM while it
    is blocked on a full pipe) within seconds, not hold the worker."""
    import subprocess
    import sys
    import threading
    import time

    from app.apple_minimal import render as apple_render

    spawned = []
    real_popen = subprocess.Popen
    decoder = (
        "import signal,sys; signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "while True: sys.stdout.buffer.write(bytes(65536))"
    )
    encoder = "import sys; sys.stdin.buffer.read()"

    def popen(args, **kwargs):
        script = decoder if "pipe:1" in args else encoder
        process = real_popen([sys.executable, "-c", script], **kwargs)
        spawned.append(process)
        return process

    def broken(_component, _frame, n, _cfg):
        if n == 2:
            raise ValueError("fixture frame error")
        raise AssertionError("unexpected frame")

    monkeypatch.setattr(apple_render.subprocess, "Popen", popen)
    monkeypatch.setattr(
        apple_render.apple_visual,
        "render",
        lambda component, frame, n, cfg: (
            broken(component, frame, n, cfg)
            if n == 2
            else {
                "background": __import__("PIL.Image").Image.new("RGBA", (4, 8)),
                "presenter": __import__("PIL.Image").Image.new("RGBA", (4, 8)),
            }
        ),
    )
    monkeypatch.setattr(
        apple_render.apple_visual, "render_subtitle", lambda *_a, **_k: {}
    )
    outcome = {}

    def run():
        try:
            apple_render.render(
                {"size": [4, 8], "fps": 25, "duration": 1, "source": "fixture"},
                tmp_path / "out",
            )
        except Exception as error:  # noqa: BLE001 - recorded for the assert
            outcome["error"] = error

    started = time.monotonic()
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=5)
    try:
        assert not thread.is_alive(), "render hung on the blocked decoder"
        assert time.monotonic() - started < 5
        assert "fixture frame error" in str(outcome.get("error"))
        assert all(process.poll() is not None for process in spawned)
    finally:
        for process in spawned:
            if process.poll() is None:
                process.kill()


def test_render_capacity_probe_drops_a_conclusion_the_renderer_cannot_fit(
    monkeypatch,
):
    from app.apple_minimal import information

    # Line count = recorded line breaks + 1 (the renderer honours "\n").
    monkeypatch.setattr(
        information,
        "_wrap",
        lambda text, *_a, **_k: text.rstrip("\n").split("\n") if text else [],
    )
    words = [w + ("\n" if i % 2 else "") for i, w in enumerate(WORDS)]
    tr = transcript(words)
    raw = model_plan(tr)
    raw["conclusion"] = {"first": span(26, 28), "second": span(29, 32)}
    raw["quote_start_token_id"] = "w26"
    fonts = {"main": "m", "caption": "c", "caption_bold": "b"}
    context = ctx(tr)
    context.probe = recovery.apple_capacity_probe(fonts)
    result = recovery.accept_suite_raw(raw, context)
    assert result.ok and result.plan["conclusion"] is None
    drops = [r for r in result.repairs if r.rule == "suite.conclusion"]
    assert drops and "模板最多 3 行" in drops[0].detail
