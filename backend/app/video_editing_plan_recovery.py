"""编排结果的分级校验、自动修复、反馈重答与保底版式（剪辑路线 A · E1）。

模型只负责「选择」（重点词、标题、卡片、素材时机、动效组）；任何选择不合规时，
代码按下表处理，而不是整条视频失败。修复只删除或按原词边界改写模型给出的选择，
从不编造文字、时间或素材；修复后的编排仍经原合同（verify_plan / validate_plan）
完整校验一次才会保存。

违规分级表（规则名 → 级别 → 自动处理）
====================================================================
硬（会让成片字幕缺失/错位、素材错配、改写原话、歪曲否定/数字/条件）：
  suite.response_empty  模型没有返回正文（含输出被截断） → 反馈重答一次 → 保底版式
  suite.response_not_json  返回的不是 JSON 对象 → 反馈重答一次 → 保底版式
  suite.schema  结构无法识别（缺开场且无法补等） → 反馈重答一次 → 保底版式
  suite.material_unknown  引用了不存在/不可用的素材 → 反馈重答一次 → 保底版式
  suite.contract  其余未分类的合同拒绝点 → 反馈重答一次 → 保底版式
  native.coverage  动效段落没有按顺序完整覆盖口播 → 反馈重答一次 → 保底（代码补齐段落）
  native.asset_unknown  动效段落引用了不存在的素材 → 反馈重答一次 → 保底（该段退回人物）
  native.response_*/schema    同上 suite → 反馈重答一次 → 保底
软（装饰项，丢掉或按规则修正后继续出片）：
  suite.extra_field  多余字段/字段放错层级 → 移回正确层级或删除
  suite.opening_text  片头标题写成了文字 → 原话里找到同文词段则对齐，否则改用首句
  suite.opening  开场范围/标题长度不合规 → 片头标题改用首句
  suite.caption_emphasis  字幕重点词越界、乱序、跨行或过长 → 丢掉这处重点词
  suite.caption_keywords  全片没有任何重点词 → 按原词补齐
  suite.captions  字幕覆盖/边界/行宽不合规 → 全片字幕由代码按标点重新切分
  suite.point / feature       要点卡、功能卡顺序或长度不合规 → 丢掉这张卡
  suite.material_order  配图位置/顺序/重复不合规 → 丢掉这张配图（素材本身存在）
  suite.body_variant  资料/要点两种正文混用（苹果极简） → 只保留所选那一种
  suite.conclusion  结论卡与引用起点不成对或顺序不对 → 去掉结论卡
  suite.chapter / comparison / legacy_emphasis / warnings → 丢掉该项
  native.emphasis  重点词不连续、越界、漏带否定/数字/条件 → 清空该段重点词
  native.extra_field  多余字段 → 删除
  native.beat  某段动效参数不合规（槽位、关系项等） → 该段退回「人物 + 字幕」(Z-M00)
====================================================================
"""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import re
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from . import video_editing_apple_contracts as contracts
from .video_editing_captioning import text_boundaries
from .video_editing_contracts import Transcript
from .video_editing_reference_text import caption_boundaries

logger = logging.getLogger(__name__)

RECOVERY_VERSION = "plan-recovery/1"
CAPTION_POLICY = "code-cut-captions/1"
CAPTION_REQUEST_MARK = "全片字幕已由服务端切好"
LINE_CAPACITY = 18
EMPHASIS_CAPACITY = 10
MAX_ROUNDS = 40
FALLBACK_WARNING = "本条使用简化版式：人物与全片字幕，片头标题取口播首句。"

# 给用户看的人话（E2 直接显示）。{n} 为处数。
USER_TEXT: dict[str, str] = {
    "suite.extra_field": "编排里有字段放错了位置，已自动纠正，不影响画面。",
    "suite.opening_text": "片头标题已改用口播原话。",
    "suite.opening": "片头标题已改用口播首句。",
    "suite.caption_emphasis": (
        "有 {n} 处字幕重点词位置不对，已去掉这几处蓝色强调，字幕本身完整。"
    ),
    "suite.caption_keywords": "字幕重点词已按口播原话自动补齐。",
    "suite.captions": "全片字幕已按标点和停顿重新切分，内容与时间不变。",
    "suite.point": "有 {n} 张要点卡顺序或长度不合适，已省略，原话仍在字幕里。",
    "suite.feature": "有 {n} 张功能卡顺序或长度不合适，已省略，原话仍在字幕里。",
    "suite.material_order": "有 {n} 张配图出现时机不合适，已省略这几张。",
    "suite.body_variant": "正文只保留了一种展示方式。",
    "suite.conclusion": "结尾结论卡不合适，已省略，原话仍在字幕里。",
    "suite.chapter": "有 {n} 个章节标签不合适，已省略。",
    "suite.comparison": "有 {n} 组对比卡不合适，已省略。",
    "suite.legacy_emphasis": "有 {n} 处旧版重点词不合适，已省略。",
    "suite.warnings": "编排备注过长，已截短。",
    "native.emphasis": "有 {n} 段的重点词标注不合适，已去掉这几处强调，字幕完整。",
    "native.extra_field": "编排里有多余字段，已自动删除，不影响画面。",
    "native.beat": "有 {n} 段动效参数不合适，这几段改为人物口播加字幕。",
    "fallback": (
        "这条用了简化版式（人物 + 全片字幕 + 片头标题取首句），"
        "可以点「换一版」重新编排。"
    ),
    "retry": "第一次编排有问题，系统已自动重新编排一次。",
}


@dataclass
class Violation:
    """A hard violation (see the table above); soft ones become Repair rows."""

    rule: str
    location: str
    expected: str
    detail: str = ""
    severity: str = "hard"

    def as_dict(self) -> dict[str, str]:
        return {
            "rule": self.rule,
            "severity": self.severity,
            "location": self.location,
            "expected": self.expected,
            "detail": self.detail[:400],
        }


@dataclass
class Repair:
    rule: str
    location: str
    action: str
    detail: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "rule": self.rule,
            "location": self.location,
            "action": self.action,
            "detail": self.detail[:400],
        }


@dataclass
class Acceptance:
    raw: dict[str, Any] | None = None
    plan: Any = None
    repairs: list[Repair] = field(default_factory=list)
    hard: list[Violation] = field(default_factory=list)
    notes: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.plan is not None and not self.hard


class PlanRecoveryFailed(ValueError):
    """Hard violations remained after feedback and the fallback layout."""

    code = "EDITING_PLAN_CONTRACT_INVALID"

    def __init__(self, violations: list[Violation]) -> None:
        self.violations = violations
        if violations and all(v.rule.endswith(".response_empty") for v in violations):
            # Keep the existing code when the model never returned a body.
            self.code = "EDITING_PLAN_EMPTY_RESPONSE"
        super().__init__(
            "; ".join(f"{v.rule}@{v.location}" for v in violations)[:1000]
            or "plan recovery failed"
        )


# ---------------------------------------------------------------- helpers


def _tokens(transcript: Transcript) -> tuple[list[int], dict[str, int], list[int]]:
    offsets = [0]
    for token in transcript.tokens:
        offsets.append(offsets[-1] + len(token.text))
    positions = {t.id: i for i, t in enumerate(transcript.tokens)}
    widths = [len(re.findall(r"\w", t.text)) for t in transcript.tokens]
    return offsets, positions, widths


def _text(transcript: Transcript, a: int, b: int) -> str:
    return contracts._join([t.text for t in transcript.tokens[a : b + 1]])


def _pos(value: Any, positions: dict[str, int]) -> int | None:
    return positions.get(value) if isinstance(value, str) else None


def _span_pos(row: Any, positions: dict[str, int]) -> tuple[int, int] | None:
    if not isinstance(row, dict):
        return None
    a = _pos(row.get("first_token_id"), positions)
    b = _pos(row.get("last_token_id"), positions)
    if a is None or b is None or a > b:
        return None
    return a, b


def _readable(widths: list[int], a: int, b: int) -> int:
    return sum(widths[a : b + 1])


def summarize(repairs: list[Repair]) -> list[dict[str, Any]]:
    """Merge repairs into E2's `repairs` rows: {rule, location, action, message}."""
    grouped: dict[str, list[Repair]] = {}
    for repair in repairs:
        grouped.setdefault(repair.rule, []).append(repair)
    rows = []
    for rule, items in grouped.items():
        template = USER_TEXT.get(rule)
        rows.append(
            {
                "rule": rule,
                "location": ", ".join(dict.fromkeys(r.location for r in items))[:300],
                "action": items[0].action,
                "count": len(items),
                "message": template.format(n=len(items)) if template else "",
            }
        )
    return rows


def log_outcome(task_id: str, outcome: dict[str, Any]) -> None:
    """One greppable line per planning outcome: editing_plan_recovery ..."""
    rules = sorted(
        {r["rule"] for r in outcome.get("actions", [])}
        | {v["rule"] for v in outcome.get("violations", [])}
    )
    logger.warning(
        "editing_plan_recovery task=%s outcome=%s fallback=%s calls=%s rules=%s",
        task_id,
        outcome.get("outcome"),
        outcome.get("fallback_layout"),
        outcome.get("provider_calls"),
        ",".join(rules) or "-",
    )


@contextlib.contextmanager
def lease_heartbeat(
    guard: Callable[[], None] | None, every: float = 30
) -> Iterator[None]:
    """Keep the planning lease alive while one blocking provider call runs."""
    if guard is None:
        yield
        return
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(every):
            try:
                guard()
            except Exception:  # the caller re-checks the lease after the call
                return

    thread = threading.Thread(target=beat, name="planning-lease", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=5)


# ---------------------------------------------------------------- captions


def code_caption_cues(transcript: Transcript) -> list[dict[str, Any]] | None:
    """Cut full-script captions by code under the strict suite caption contract.

    Same constraints as ``semantic_caption_rows``: every word once in order,
    cues end at verified clause ends (when a reference policy exists), never
    merge two sentences, never split a lexical word or number unit, at most two
    lines of 18 readable characters.  Returns None when no cut satisfies them.
    """
    tokens = transcript.tokens
    n = len(tokens)
    if not n:
        return None
    offsets, _positions, widths = _tokens(transcript)
    text = "".join(t.text for t in tokens)
    lexical, preferred = text_boundaries(text)
    policy = caption_boundaries(transcript)
    ends = set(policy.get("cue_end_token_ids", [])) | set(
        policy.get("long_clause_token_ids", [])
    )
    sentence_ends = set(policy.get("sentence_end_token_ids", []))
    prefix = [0]
    for w in widths:
        prefix.append(prefix[-1] + w)

    def width(a: int, b: int) -> int:
        return prefix[b + 1] - prefix[a]

    def can_end(i: int) -> bool:
        if i == n - 1:
            return True
        return offsets[i + 1] in lexical and (not policy or tokens[i].id in ends)

    def line_cut(a: int, b: int) -> int | None | bool:
        """None = one line; int = break after token; False = cannot fit."""
        total = width(a, b)
        if 0 < total <= LINE_CAPACITY:
            return None
        best = None
        for cut in range(a, b):
            if offsets[cut + 1] not in lexical:
                continue
            left, right = width(a, cut), width(cut + 1, b)
            if not (0 < left <= LINE_CAPACITY and 0 < right <= LINE_CAPACITY):
                continue
            key = (
                offsets[cut + 1] not in preferred,
                max(left, right),
                abs(left - right),
            )
            if best is None or key < best[0]:
                best = (key, cut)
        return False if best is None else best[1]

    inf = float("inf")
    cost = [inf] * (n + 1)
    back: list[tuple[int, int | None] | None] = [None] * (n + 1)
    cost[0] = 0.0
    for j in range(n):
        if cost[j] == inf or (j and offsets[j] not in lexical):
            continue
        for i in range(j, n):
            if width(j, i) > 2 * LINE_CAPACITY:
                break
            if i > j and tokens[i - 1].id in sentence_ends:
                break
            if not can_end(i) or width(j, i) == 0:
                continue
            cut = line_cut(j, i)
            if cut is False:
                continue
            step = 1.0
            if cut is not None:
                step += 0.6
            if width(j, i) < 6 and i != n - 1 and tokens[i].id not in sentence_ends:
                step += 0.8
            if i != n - 1 and offsets[i + 1] not in preferred:
                step += 2.0
            if cost[j] + step < cost[i + 1]:
                cost[i + 1] = cost[j] + step
                back[i + 1] = (j, cut if isinstance(cut, int) else None)
    if cost[n] == inf:
        return None
    cues = []
    i = n
    while i > 0:
        entry = back[i]
        assert entry is not None
        j, cut = entry
        cue: dict[str, Any] = {
            "first_token_id": tokens[j].id,
            "last_token_id": tokens[i - 1].id,
            "emphasis": [],
        }
        if cut is not None:
            cue["line_break_after_token_id"] = tokens[cut].id
        cues.append(cue)
        i = j
    cues.reverse()
    return cues


def _emphasis_candidates(raw: dict[str, Any]) -> list[Any]:
    spans: list[Any] = []
    for cue in raw.get("captions") or []:
        if isinstance(cue, dict):
            spans.extend(cue.get("emphasis") or [])
    spans.extend(raw.get("caption_keywords") or [])
    return spans


def place_emphasis(
    cues: list[dict[str, Any]],
    spans: list[Any],
    transcript: Transcript,
) -> tuple[list[dict[str, Any]], int]:
    """Attach model keyword spans to code cues; returns (cues, dropped count)."""
    offsets, positions, widths = _tokens(transcript)
    bounds = []
    for cue in cues:
        a, b = positions[cue["first_token_id"]], positions[cue["last_token_id"]]
        cut = _pos(cue.get("line_break_after_token_id"), positions)
        bounds.append((a, b, cut))
    placed: list[list[tuple[int, int]]] = [[] for _ in cues]
    dropped = 0
    seen = set()
    for span in spans:
        got = _span_pos(span, positions)
        if got is None:
            dropped += 1
            continue
        a, b = got
        if (a, b) in seen:
            continue
        seen.add((a, b))
        if len(_text(transcript, a, b)) > EMPHASIS_CAPACITY or not re.search(
            r"\w", _text(transcript, a, b)
        ):
            dropped += 1
            continue
        index = next(
            (k for k, (x, y, _c) in enumerate(bounds) if x <= a and b <= y), None
        )
        if index is None:
            dropped += 1
            continue
        cut = bounds[index][2]
        if cut is not None and a <= cut < b:
            dropped += 1
            continue
        placed[index].append((a, b))
    tokens = transcript.tokens
    for cue, rows in zip(cues, placed, strict=True):
        rows.sort()
        keep: list[tuple[int, int]] = []
        for a, b in rows:
            if keep and a <= keep[-1][1]:
                dropped += 1
                continue
            if len(keep) == 2:
                dropped += 1
                continue
            keep.append((a, b))
        cue["emphasis"] = [
            {"first_token_id": tokens[a].id, "last_token_id": tokens[b].id}
            for a, b in keep
        ]
    return cues, dropped


# ---------------------------------------------------------------- opening


def fallback_opening(transcript: Transcript) -> dict[str, Any] | None:
    """Opening whose title is the first spoken clause (保底：片头标题取首句)."""
    tokens = transcript.tokens
    offsets, _positions, widths = _tokens(transcript)
    text = "".join(t.text for t in tokens)
    lexical, preferred = text_boundaries(text)
    n = len(tokens)
    # Opening end: first clause end at or after 1.6 s that leaves a body interval.
    intro = None
    for i, token in enumerate(tokens):
        if token.end_ms < 1600 or token.end_ms >= transcript.duration_ms:
            continue
        if i == n - 1 or offsets[i + 1] in preferred:
            intro = i
            break
    if intro is None:
        intro = next(
            (
                i
                for i, t in enumerate(tokens)
                if 1600 <= t.end_ms < transcript.duration_ms
                and (i == n - 1 or offsets[i + 1] in lexical)
            ),
            None,
        )
    if intro is None:
        return None

    def longest(start: int, capacity: int) -> int | None:
        best = None
        for b in range(start, intro + 1):
            label = _text(transcript, start, b)
            if len(label) > capacity:
                break
            if not re.search(r"[\w㐀-鿿]", label):
                continue
            if b == n - 1 or offsets[b + 1] in lexical:
                best = b
                if offsets[b + 1] in preferred if b + 1 < len(offsets) else True:
                    break
        return best

    title_end = longest(0, 20)
    if title_end is None:
        return None
    sub_start = title_end + 1
    sub_end = longest(sub_start, 32) if sub_start <= intro else None
    if sub_end is None:
        sub_start, sub_end = 0, title_end
    return {
        "title": {
            "first_token_id": tokens[0].id,
            "last_token_id": tokens[title_end].id,
        },
        "subtitle": {
            "first_token_id": tokens[sub_start].id,
            "last_token_id": tokens[sub_end].id,
        },
        "intro_last_token_id": tokens[intro].id,
    }


def _bind_text(value: str, transcript: Transcript, limit: int) -> dict[str, str] | None:
    """Find verbatim text (punctuation ignored) among the first `limit` tokens."""
    clean = re.sub(r"[\W_]+", "", value)
    if not clean:
        return None
    tokens = transcript.tokens
    for i in range(min(limit + 1, len(tokens))):
        acc = ""
        for j in range(i, min(limit + 1, len(tokens))):
            acc += re.sub(r"[\W_]+", "", tokens[j].text)
            if acc == clean:
                return {"first_token_id": tokens[i].id, "last_token_id": tokens[j].id}
            if not clean.startswith(acc):
                break
    return None


# ---------------------------------------------------------------- suite


@dataclass
class SuiteContext:
    transcript: Transcript
    cards: list[dict[str, Any]]
    engine: str
    verify: Callable[..., dict[str, Any]]
    normalize: Callable[..., tuple[dict[str, Any], list[dict[str, Any]]]]
    mixed_body: bool
    independent_features: bool
    code_captions: bool  # request asked for keywords only (new prompt)
    # Render-capacity probe: (plan, transcript) -> [(rule, location, detail)].
    probe: Callable[[dict[str, Any], Transcript], list[tuple[str, str, str]]] | None = (
        None
    )


def _location(loc: tuple[Any, ...]) -> str:
    return ".".join(str(part) for part in loc)


def _repair_shape(
    raw: dict[str, Any], ctx: SuiteContext, repairs: list[Repair]
) -> list[Violation]:
    """Fix pydantic-level slips (extra/misplaced fields, text instead of spans)."""
    for _round in range(8):
        probe = {k: v for k, v in raw.items() if k != "caption_keywords"}
        try:
            contracts.AppleSuitePlan.model_validate(probe)
            return []
        except ValidationError as error:
            hard: list[Violation] = []
            changed = False
            for item in error.errors():
                loc = tuple(item["loc"])
                kind = item["type"]
                parent: Any = raw
                try:
                    for key in loc[:-1]:
                        parent = parent[key]
                except (KeyError, IndexError, TypeError):
                    parent = None
                last = loc[-1] if loc else None
                where = _location(loc)
                if kind == "extra_forbidden" and isinstance(parent, dict):
                    value = parent.pop(last, None)
                    moved = False
                    if (
                        len(loc) == 2
                        and isinstance(last, str)
                        and last in contracts.AppleSuitePlan.model_fields
                        and raw.get(last) in (None, [], "")
                    ):
                        raw[last] = value
                        moved = True
                    repairs.append(
                        Repair(
                            "suite.extra_field",
                            where,
                            "移回顶层" if moved else "删除多余字段",
                        )
                    )
                    changed = True
                elif (
                    loc[:1] == ("opening",)
                    and last in {"title", "subtitle"}
                    and isinstance(parent, dict)
                    and isinstance(parent.get(last), str)
                ):
                    words = parent[last]
                    bound = _bind_text(
                        words, ctx.transcript, len(ctx.transcript.tokens) - 1
                    )
                    if bound is None:
                        opening = fallback_opening(ctx.transcript)
                        if opening is None:
                            hard.append(
                                Violation(
                                    "suite.schema", where, "开场标题需为原话词段", words
                                )
                            )
                            continue
                        raw["opening"] = opening
                        repairs.append(
                            Repair(
                                "suite.opening_text",
                                where,
                                "改用首句",
                                f"模型自写文字「{words}」不在口播原话中",
                            )
                        )
                    else:
                        parent[last] = bound
                        repairs.append(
                            Repair("suite.opening_text", where, "对齐到原话词段", words)
                        )
                    changed = True
                elif loc[:1] == ("opening",):
                    opening = fallback_opening(ctx.transcript)
                    if opening is None:
                        hard.append(
                            Violation(
                                "suite.schema", where, "需要可用的开场", item["msg"]
                            )
                        )
                        continue
                    raw["opening"] = opening
                    repairs.append(Repair("suite.opening", where, "改用首句"))
                    changed = True
                elif loc[:1] in {
                    ("points",),
                    ("features",),
                    ("materials",),
                    ("chapters",),
                    ("comparisons",),
                    ("emphasis",),
                    ("warnings",),
                }:
                    name = str(loc[0])
                    rule = {
                        "points": "suite.point",
                        "features": "suite.feature",
                        "materials": "suite.material_order",
                        "chapters": "suite.chapter",
                        "comparisons": "suite.comparison",
                        "emphasis": "suite.legacy_emphasis",
                        "warnings": "suite.warnings",
                    }[name]
                    rows = raw.get(name)
                    if kind == "too_long" and isinstance(rows, list):
                        cap = {
                            "points": 3,
                            "features": 3,
                            "materials": 10,
                            "chapters": 12,
                            "comparisons": 3,
                            "emphasis": 120,
                            "warnings": 12,
                        }[name]
                        for _ in rows[cap:]:
                            repairs.append(Repair(rule, where, "超出数量上限，丢弃"))
                        raw[name] = rows[:cap]
                    elif (
                        len(loc) >= 2
                        and isinstance(rows, list)
                        and isinstance(loc[1], int)
                        and loc[1] < len(rows)
                    ):
                        if name == "warnings" and isinstance(rows[loc[1]], str):
                            rows[loc[1]] = rows[loc[1]][:300]
                            if not rows[loc[1]].strip():
                                rows.pop(loc[1])
                        else:
                            rows.pop(loc[1])
                        repairs.append(
                            Repair(rule, where, "格式不对，丢弃这一项", item["msg"])
                        )
                    else:
                        raw[name] = []
                        repairs.append(
                            Repair(rule, where, "格式不对，整组丢弃", item["msg"])
                        )
                    changed = True
                    break  # indices shift; validate again
                elif loc[:1] == ("conclusion",) or loc[:1] == ("quote_start_token_id",):
                    raw["conclusion"] = None
                    raw["quote_start_token_id"] = None
                    repairs.append(
                        Repair("suite.conclusion", where, "去掉结论卡", item["msg"])
                    )
                    changed = True
                elif loc[:1] == ("captions",):
                    # Captions are code-owned; rebuilt later from transcript words.
                    raw["captions"] = None
                    repairs.append(
                        Repair(
                            "suite.captions", where, "字幕由代码重新切分", item["msg"]
                        )
                    )
                    changed = True
                elif loc[:1] == ("body_variant",):
                    raw["body_variant"] = (
                        "materials" if raw.get("materials") else "points"
                    )
                    repairs.append(
                        Repair("suite.body_variant", where, "按实际内容设定正文方式")
                    )
                    changed = True
                elif loc[:1] == ("schema_version",):
                    raw["schema_version"] = contracts.PLAN_VERSION
                    changed = True
                else:
                    hard.append(
                        Violation("suite.schema", where, "符合编排结构", item["msg"])
                    )
            if hard:
                return hard
            if not changed:
                return [
                    Violation("suite.schema", "plan", "符合编排结构", str(error)[:300])
                ]
    return [Violation("suite.schema", "plan", "符合编排结构", "结构修复轮数超限")]


def _ensure_captions(
    raw: dict[str, Any], ctx: SuiteContext, repairs: list[Repair], notes: dict[str, Any]
) -> list[Violation]:
    """Code-cut captions when the request asked for keywords only, or when the
    model's own cue list violates the caption contract."""
    raw["schema_version"] = contracts.PLAN_VERSION
    spans = _emphasis_candidates(raw)
    raw.pop("caption_keywords", None)
    model_cues = raw.get("captions")
    if not ctx.code_captions and model_cues:
        try:
            probe = contracts.AppleSuitePlan.model_validate(raw)
            contracts.semantic_caption_rows(probe, ctx.transcript)
            notes["captions"] = {"policy": "model-cues", "cues": len(model_cues)}
            return []
        except (ValidationError, ValueError) as error:
            message = str(error)
            if "Caption emphasis" in message or "keyword emphasis" in message:
                return []  # emphasis-only problems are repaired item by item later
            repairs.append(
                Repair(
                    "suite.captions", "captions", "字幕由代码重新切分", message[:200]
                )
            )
    cues = code_caption_cues(ctx.transcript)
    if cues is None:
        return [
            Violation("suite.captions", "captions", "字幕可按合同切分", "代码切分无解")
        ]
    cues, dropped = place_emphasis(cues, spans, ctx.transcript)
    raw["captions"] = cues
    notes["captions"] = {
        "policy": CAPTION_POLICY,
        "cues": len(cues),
        "model_cues": len(model_cues or []),
        "keywords_offered": len(spans),
        "keywords_dropped": dropped,
    }
    return []


def _sanitize_suite(
    raw: dict[str, Any], ctx: SuiteContext, repairs: list[Repair]
) -> None:
    """Drop or fix each decorative selection that the strict contract would reject."""
    tr = ctx.transcript
    tokens = tr.tokens
    _offsets, positions, widths = _tokens(tr)
    n = len(tokens)

    def text_ok(span: tuple[int, int] | None, capacity: int | None) -> bool:
        if span is None:
            return False
        label = _text(tr, *span)
        return bool(re.search(r"[\w㐀-鿿]", label)) and (
            capacity is None or len(label) <= capacity
        )

    # Opening -------------------------------------------------------------
    opening: dict[str, Any] = (
        raw["opening"] if isinstance(raw.get("opening"), dict) else {}
    )
    intro = _pos(opening.get("intro_last_token_id"), positions)
    title = _span_pos(opening.get("title"), positions)
    subtitle = _span_pos(opening.get("subtitle"), positions)
    valid_opening = (
        intro is not None
        and 1600 <= tokens[intro].end_ms < tr.duration_ms
        and text_ok(title, 20)
        and text_ok(subtitle, 32)
        and title is not None
        and subtitle is not None
        and max(title[1], subtitle[1]) <= intro
    )
    if not valid_opening:
        fallback = fallback_opening(tr)
        if fallback is not None:
            raw["opening"] = fallback
            repairs.append(Repair("suite.opening", "opening", "改用首句"))
    intro = _pos(raw["opening"].get("intro_last_token_id"), positions)
    if intro is None:
        return
    intro_ms = tokens[intro].end_ms

    # Conclusion / quote ----------------------------------------------------
    conclusion = raw.get("conclusion")
    quote_id = raw.get("quote_start_token_id")
    quote = _pos(quote_id, positions)
    keep_conclusion = False
    if conclusion and quote is not None and isinstance(conclusion, dict):
        first = _span_pos(conclusion.get("first"), positions)
        second = _span_pos(conclusion.get("second"), positions)
        keep_conclusion = (
            tokens[quote].start_ms >= intro_ms
            and text_ok(first, 32)
            and text_ok(second, 32)
            and first is not None
            and second is not None
            and first[0] >= quote
            and first[1] < second[0]
        )
    if (conclusion or quote_id) and not keep_conclusion:
        raw["conclusion"] = None
        raw["quote_start_token_id"] = None
        repairs.append(Repair("suite.conclusion", "conclusion", "去掉结论卡"))
    quote = _pos(raw.get("quote_start_token_id"), positions)
    quote_pos = quote if quote is not None else n
    quote_ms = tokens[quote].start_ms if quote is not None else tr.duration_ms

    # Body variant ------------------------------------------------------------
    if not ctx.mixed_body:
        variant = raw.get("body_variant")
        other = "points" if variant == "materials" else "materials"
        if raw.get(other):
            raw[other] = []
            repairs.append(Repair("suite.body_variant", other, f"只保留{variant}"))

    # Materials -----------------------------------------------------------------
    known = {c["id"] for c in contracts._material_cards(ctx.cards)}
    kept, used, prior = [], set(), -1
    material_starts = []
    for i, row in enumerate(raw.get("materials") or []):
        where = f"materials.{i}"
        span = _span_pos(row, positions)
        if row.get("asset_id") not in known:
            kept.append(row)  # hard: let the strict contract report it
            continue
        point = _pos(row.get("show_at_token_id"), positions)
        reason = None
        if span is None or point is None or not span[0] <= point <= span[1]:
            reason = "出现词不在所配句子内"
        elif row["asset_id"] in used:
            reason = "重复使用同一素材"
        else:
            word = tokens[point]
            start = word.start_ms if row.get("edge", "end") == "start" else word.end_ms
            if start < intro_ms or start >= quote_ms or start <= prior:
                reason = "出现时机不在开场后、结论前或顺序颠倒"
        if reason:
            repairs.append(
                Repair("suite.material_order", where, "丢掉这张配图", reason)
            )
            continue
        used.add(row["asset_id"])
        prior = start
        material_starts.append(start)
        kept.append(row)
    if "materials" in raw:
        raw["materials"] = kept

    # Points / features ----------------------------------------------------------
    def order_rows(name: str, capacity: int, after: int, rule: str) -> int:
        kept_rows, last = [], after
        for i, row in enumerate(raw.get(name) or []):
            span = _span_pos(row, positions)
            if not text_ok(span, capacity) or span is None:
                repairs.append(
                    Repair(rule, f"{name}.{i}", "丢掉这张卡", "文字超长或词段无效")
                )
                continue
            if span[0] <= last or span[1] >= quote_pos:
                repairs.append(
                    Repair(rule, f"{name}.{i}", "丢掉这张卡", "不按口播顺序或越过结论")
                )
                continue
            last = span[1]
            kept_rows.append(row)
        raw[name] = kept_rows
        return last

    last = order_rows("points", 24, intro, "suite.point")
    order_rows(
        "features", 20, intro if ctx.independent_features else last, "suite.feature"
    )
    if not ctx.independent_features and material_starts and raw.get("features"):
        kept_rows: list[Any] = []
        for i, row in enumerate(raw["features"]):
            span = _span_pos(row, positions)
            assert span is not None
            if tokens[span[0]].start_ms <= material_starts[-1] and not kept_rows:
                repairs.append(
                    Repair(
                        "suite.feature",
                        f"features.{i}",
                        "丢掉这张卡",
                        "功能卡须在配图之后",
                    )
                )
                continue
            kept_rows.append(row)
        raw["features"] = kept_rows

    # Chapters / legacy emphasis / comparisons / warnings --------------------
    for name, capacity, rule, anchor in (
        ("chapters", 22, "suite.chapter", "at_token_id"),
        ("emphasis", 10, "suite.legacy_emphasis", None),
    ):
        kept_rows = []
        prior_pos = -1
        for i, row in enumerate(raw.get(name) or []):
            span = _span_pos(row, positions)
            mark = (
                _pos(row.get(anchor), positions)
                if anchor
                else (span[0] if span else None)
            )
            if not text_ok(span, capacity) or mark is None or mark <= prior_pos:
                repairs.append(Repair(rule, f"{name}.{i}", "丢弃"))
                continue
            prior_pos = mark if anchor else span[1]  # type: ignore[index]
            kept_rows.append(row)
        raw[name] = kept_rows
    kept_rows = []
    for i, row in enumerate(raw.get("comparisons") or []):
        if (
            isinstance(row, dict)
            and text_ok(_span_pos(row.get("left"), positions), 6)
            and text_ok(_span_pos(row.get("right"), positions), 6)
        ):
            kept_rows.append(row)
        else:
            repairs.append(Repair("suite.comparison", f"comparisons.{i}", "丢弃"))
    raw["comparisons"] = kept_rows
    warnings = [
        w[:300] for w in raw.get("warnings") or [] if isinstance(w, str) and w.strip()
    ]
    if warnings != (raw.get("warnings") or []):
        repairs.append(Repair("suite.warnings", "warnings", "截短"))
    raw["warnings"] = warnings[:12]

    # Caption emphasis ------------------------------------------------------------
    dropped_at = []
    for k, cue in enumerate(raw.get("captions") or []):
        a = _pos(cue.get("first_token_id"), positions)
        b = _pos(cue.get("last_token_id"), positions)
        if a is None or b is None:
            continue
        cut = _pos(cue.get("line_break_after_token_id"), positions)
        keep: list[Any] = []
        prior_pos = a - 1
        for span_row in cue.get("emphasis") or []:
            span = _span_pos(span_row, positions)
            if (
                span is None
                or not (a <= span[0] <= span[1] <= b)
                or span[0] <= prior_pos
                or (cut is not None and span[0] <= cut < span[1])
                or not text_ok(span, EMPHASIS_CAPACITY)
                or len(keep) == 2
            ):
                dropped_at.append(f"captions.{k}")
                continue
            keep.append(span_row)
            prior_pos = span[1]
        cue["emphasis"] = keep
    for where in dropped_at:
        repairs.append(Repair("suite.caption_emphasis", where, "丢掉这处重点词"))


def _auto_keywords(
    raw: dict[str, Any], ctx: SuiteContext, repairs: list[Repair]
) -> None:
    captions = raw.get("captions") or []
    if any(c.get("emphasis") for c in captions):
        return
    from .bihuo_suite.planning import repair_provider_shapes

    patched = repair_provider_shapes(raw, ctx.transcript)
    if patched is not raw and any(
        c.get("emphasis") for c in patched.get("captions") or []
    ):
        raw.clear()
        raw.update(patched)
        repairs.append(Repair("suite.caption_keywords", "captions", "按原词补齐重点词"))


def _drop_unrenderable(
    work: dict[str, Any], issues: list[tuple[str, str, str]], repairs: list[Repair]
) -> None:
    drops: dict[str, set[int]] = {}
    for rule, location, detail in issues:
        name, _, index = location.partition(".")
        if name == "conclusion":
            work["conclusion"] = None
            work["quote_start_token_id"] = None
        elif index.isdigit():
            drops.setdefault(name, set()).add(int(index))
        repairs.append(Repair(rule, location, "画面放不下，丢掉这一项", detail))
    for name, indexes in drops.items():
        work[name] = [
            row for i, row in enumerate(work.get(name) or []) if i not in indexes
        ]


def apple_capacity_probe(
    fonts: dict[str, str],
) -> Callable[[dict[str, Any], Transcript], list[tuple[str, str, str]]]:
    """Measure Apple text cards with the renderer's own wrap rule and fonts.

    The planning contract counts characters; the renderer measures glyph
    width and honours recorded line breaks (multi-line scripts carry "\n"
    inside tokens).  A card that would raise at render time is reported here
    so planning drops it instead of failing the whole video after paying.
    Mirrors apple_minimal.information T02 / T03 / T04 (read-only import).
    """
    from .apple_minimal import information

    # Same mapping as apple_minimal.recipes.compile_recipe info_fonts.
    paths = {
        "title": fonts["main"],
        "body": fonts["caption"],
        "card": fonts["caption_bold"],
        "header": fonts["caption_bold"],
    }
    widths = [736, 320, 320]  # T04 card boxes: r - x - 76

    def probe(
        plan: dict[str, Any], transcript: Transcript
    ) -> list[tuple[str, str, str]]:
        positions = {t.id: i for i, t in enumerate(transcript.tokens)}

        def text(row: Any) -> str | None:
            got = _span_pos(row, positions)
            return None if got is None else _text(transcript, *got)

        issues: list[tuple[str, str, str]] = []
        for i, row in enumerate(plan.get("points") or []):
            try:
                information._wrap(text(row) or "", paths["body"], 42, 600)
            except ValueError as error:
                issues.append(("suite.point", f"points.{i}", str(error)[:120]))
        for i, row in enumerate(plan.get("features") or []):
            try:
                information._wrap(text(row) or "", paths["card"], 45, widths[min(i, 2)])
            except ValueError as error:
                issues.append(("suite.feature", f"features.{i}", str(error)[:120]))
        conclusion = plan.get("conclusion")
        if isinstance(conclusion, dict):
            try:
                lines = sum(
                    len(
                        information._wrap(
                            text(conclusion.get(key)) or "", paths["title"], 93, 812
                        )
                    )
                    for key in ("first", "second")
                )
            except ValueError:
                lines = 99
            if lines > 3:
                issues.append(
                    (
                        "suite.conclusion",
                        "conclusion",
                        f"结论需要 {lines} 行，模板最多 3 行",
                    )
                )
        return issues

    return probe


def _classify_suite(error: Exception) -> Violation:
    message = str(error)
    if isinstance(error, ValidationError):
        return Violation("suite.schema", "plan", "符合编排结构", message[:300])
    if "Unknown or unsupported project material ID" in message:
        return Violation(
            "suite.material_unknown", "materials", "只引用提供的素材 asset_id", message
        )
    return Violation("suite.contract", "plan", "通过编排合同", message[:300])


def accept_suite_raw(raw: Any, ctx: SuiteContext) -> Acceptance:
    """Normalize, repair soft violations and verify one parsed suite response."""
    result = Acceptance()
    if not isinstance(raw, dict):
        result.hard.append(
            Violation("suite.response_not_json", "plan", "返回一个 JSON 对象")
        )
        return result
    plan: Any = None
    try:
        # A valid answer takes exactly the unchanged strict path (no repairs).
        direct, adaptations = ctx.normalize(
            copy.deepcopy(raw),
            ctx.transcript,
            features_follow_materials=ctx.engine == contracts.ENGINE,
        )
        plan = ctx.verify(
            direct,
            ctx.transcript,
            ctx.cards,
            require_semantic_captions=True,
            allow_mixed_body=ctx.mixed_body,
        )
    except (ValueError, KeyError, TypeError):
        pass
    else:
        if ctx.probe is not None and ctx.probe(plan, ctx.transcript):
            plan = None  # a decoration does not fit the renderer: repair below
    if plan is not None:
        result.raw, result.plan = direct, plan
        result.notes.update(
            adaptations=adaptations,
            captions={
                "policy": "model-cues",
                "cues": len(direct.get("captions") or []),
            },
        )
        return result
    work = copy.deepcopy(raw)
    opening = work.get("opening")
    if isinstance(opening, dict) and any(
        isinstance(opening.get(k), str) for k in ("title", "subtitle")
    ):
        # Bind text titles to the verbatim (or closest) recorded opening clause.
        from .bihuo_suite.planning import repair_provider_shapes

        texts = {
            k: opening.get(k)
            for k in ("title", "subtitle")
            if isinstance(opening.get(k), str)
        }
        patched = repair_provider_shapes(work, ctx.transcript)
        bound = patched.get("opening") if isinstance(patched, dict) else None
        if isinstance(bound, dict) and not any(
            isinstance(bound.get(k), str) for k in texts
        ):
            work["opening"] = bound
            for key, words in texts.items():
                result.repairs.append(
                    Repair(
                        "suite.opening_text",
                        f"opening.{key}",
                        "对齐到开场原话词段",
                        f"模型自写文字「{words}」",
                    )
                )
    hard = _repair_shape(work, ctx, result.repairs)
    if hard:
        result.hard = hard
        return result
    try:
        work, adaptations = ctx.normalize(
            work,
            ctx.transcript,
            features_follow_materials=ctx.engine == contracts.ENGINE,
        )
    except (ValueError, KeyError, TypeError) as error:
        result.notes["normalize_error"] = str(error)[:200]
        adaptations = []
    result.notes["adaptations"] = adaptations
    hard = _ensure_captions(work, ctx, result.repairs, result.notes)
    if hard:
        result.hard = hard
        return result
    for _round in range(MAX_ROUNDS):
        try:
            plan = ctx.verify(
                work,
                ctx.transcript,
                ctx.cards,
                require_semantic_captions=True,
                allow_mixed_body=ctx.mixed_body,
            )
            issues = ctx.probe(plan, ctx.transcript) if ctx.probe else []
            if issues:
                _drop_unrenderable(work, issues, result.repairs)
                continue
            result.raw, result.plan = work, plan
            return result
        except (ValueError, KeyError, TypeError) as error:
            before = json.dumps(work, sort_keys=True, ensure_ascii=False)
            count = len(result.repairs)
            if isinstance(error, ValidationError):
                hard = _repair_shape(work, ctx, result.repairs)
                if hard:
                    result.hard = hard
                    return result
            _sanitize_suite(work, ctx, result.repairs)
            _auto_keywords(work, ctx, result.repairs)
            if (
                json.dumps(work, sort_keys=True, ensure_ascii=False) == before
                and len(result.repairs) == count
            ):
                message = str(error)
                if (
                    "Caption" in message
                    and work.get("captions")
                    and ctx.code_captions is False
                ):
                    # Model cues passed the first check but a later rule rejects
                    # them: switch to code-cut captions once.
                    ctx = SuiteContext(**{**ctx.__dict__, "code_captions": True})
                    hard = _ensure_captions(work, ctx, result.repairs, result.notes)
                    if not hard:
                        continue
                result.hard.append(_classify_suite(error))
                return result
    result.hard.append(
        Violation("suite.contract", "plan", "通过编排合同", "修复轮数超限")
    )
    return result


def accept_suite_content(content: Any, ctx: SuiteContext) -> Acceptance:
    if not isinstance(content, str) or not content.strip():
        result = Acceptance()
        result.hard.append(
            Violation(
                "suite.response_empty",
                "response",
                "返回完整 JSON 正文",
                "输出被截断或为空",
            )
        )
        return result
    try:
        raw = json.loads(content)
    except ValueError as error:
        result = Acceptance()
        result.hard.append(
            Violation(
                "suite.response_not_json", "response", "返回合法 JSON", str(error)
            )
        )
        return result
    return accept_suite_raw(raw, ctx)


def suite_fallback_raw(ctx: SuiteContext) -> dict[str, Any] | None:
    """保底版式：人物 + 全片字幕（代码切分）+ 片头标题取首句。"""
    opening = fallback_opening(ctx.transcript)
    cues = code_caption_cues(ctx.transcript)
    if opening is None or cues is None:
        return None
    raw: dict[str, Any] = {
        "schema_version": contracts.PLAN_VERSION,
        "opening": opening,
        "body_variant": "points",
        "materials": [],
        "points": [],
        "features": [],
        "conclusion": None,
        "quote_start_token_id": None,
        "chapters": [],
        "comparisons": [],
        "emphasis": [],
        "captions": cues,
        "warnings": [FALLBACK_WARNING],
    }
    _auto_keywords(raw, ctx, [])
    return raw


# ---------------------------------------------------------------- request shaping


def keywords_only_request(
    body: dict[str, Any], transcript: Transcript
) -> dict[str, Any]:
    """Ask the model for caption keywords only; captions are cut by code.

    Applied to the suite request outside the template bundle files, so template
    identity hashes do not change.  Leaves the body untouched when the prompt
    does not carry the expected caption paragraph.
    """
    cues = code_caption_cues(transcript)
    if cues is None:
        return body
    try:
        system = body["messages"][0]["content"]
        payload = json.loads(body["messages"][1]["content"])
    except (KeyError, IndexError, TypeError, ValueError):
        return body
    start = system.find("captions必须在这一次全文规划中完成全片字幕")
    stop = system.find("主字幕必须以普通正文为主")
    if start < 0 or stop < start:
        return body
    positions = {t.id: i for i, t in enumerate(transcript.tokens)}
    system = (
        system[:start]
        + CAPTION_REQUEST_MARK
        + "（按标点、停顿和每行字数切分），见caption_cues，"
        "按顺序给出每条字幕的first_token_id、last_token_id与文字；"
        "你不要输出captions字段。caption_keywords按口播顺序列出字幕重点词词段{first_token_id,last_token_id}，"
        "每个词段必须完整落在某一条caption_cues之内、不跨条，每条最多2个，每个最多10字符。"
        + system[stop:]
    ).replace(
        "主字幕重点词写在每条captions.emphasis", "主字幕重点词写在caption_keywords"
    )
    payload["caption_cues"] = [
        {
            "first_token_id": cue["first_token_id"],
            "last_token_id": cue["last_token_id"],
            "text": _text(
                transcript,
                positions[cue["first_token_id"]],
                positions[cue["last_token_id"]],
            ),
        }
        for cue in cues
    ]
    schema = payload.get("output_schema")
    if isinstance(schema, dict):
        schema.setdefault("properties", {}).pop("captions", None)
        schema["properties"]["caption_keywords"] = {
            "type": "array",
            "maxItems": 500,
            "items": {"$ref": "#/$defs/AppleSpan"},
        }
        schema["required"] = [
            *(r for r in schema.get("required", []) if r != "captions"),
            "caption_keywords",
        ]
    messages = list(body["messages"])
    messages[0] = {**messages[0], "content": system}
    messages[1] = {**messages[1], "content": json.dumps(payload, ensure_ascii=False)}
    return {**body, "messages": messages}


def feedback_request(
    body: dict[str, Any], content: str | None, violations: list[Violation]
) -> dict[str, Any]:
    """Same request plus the rejected answer and the concrete violations."""
    lines = [
        f"{i}. 规则 {v.rule}，位置 {v.location}：期望 {v.expected}"
        + (f"（{v.detail[:160]}）" if v.detail else "")
        for i, v in enumerate(violations[:12], 1)
    ]
    feedback = (
        "上一版编排没有通过服务端校验，具体问题：\n"
        + "\n".join(lines)
        + "\n请只修正这些问题，其余选择尽量保持不变，"
        "重新输出完整的最终JSON对象，不要解释。"
    )
    messages = list(body.get("messages") or [])
    if isinstance(content, str) and content.strip():
        messages.append({"role": "assistant", "content": content[:60000]})
    messages.append({"role": "user", "content": feedback})
    return {**body, "messages": messages}


def outcome_record(
    *,
    first: Acceptance,
    final: Acceptance | None,
    retried: bool,
    retry: Acceptance | None,
    fallback: bool,
    provider_calls: int,
    usage: list[Any],
) -> dict[str, Any]:
    chosen = final or first
    repairs = summarize(chosen.repairs)
    if retried:
        repairs.insert(
            0,
            {
                "rule": "retry",
                "location": "plan",
                "action": "反馈违规后重答一次",
                "count": 1,
                "message": USER_TEXT["retry"],
            },
        )
    if fallback:
        repairs.insert(
            0,
            {
                "rule": "fallback",
                "location": "plan",
                "action": "保底版式",
                "count": 1,
                "message": USER_TEXT["fallback"],
            },
        )
    outcome = (
        "fallback"
        if fallback
        else "retried"
        if retried
        else "repaired"
        if chosen.repairs
        else "clean"
    )
    return {
        "version": RECOVERY_VERSION,
        "outcome": outcome,
        "fallback_layout": fallback,
        "provider_calls": provider_calls,
        "usage": usage,
        "repairs": repairs,
        "actions": [r.as_dict() for r in chosen.repairs],
        "violations": [v.as_dict() for v in first.hard],
        "retry": {
            "attempted": retried,
            "violations": [v.as_dict() for v in (retry.hard if retry else [])],
        },
        "captions": chosen.notes.get("captions"),
        "_adaptations": chosen.notes.get("adaptations") or [],
    }


# ---------------------------------------------------------------- native (动效原库)

NATIVE_PLAIN = "Z-M00"
_NATIVE_EMPHASIS = (
    "Emphasis must reference one contiguous",
    "Emphasis falls outside",
    "Negation needs explicit emphasis review",
    "强调词须保留",
)
_NATIVE_COVERAGE = (
    "Semantic spans must cover the real transcript once in order",
    "Model omitted the end of the actual speech",
    "Unknown measured word anchor",
)


@dataclass
class NativeContext:
    transcript: Transcript
    settings: Any
    template: dict[str, Any] | None
    runtime: dict[str, Any] | None
    cards: list[dict[str, Any]]
    choice_snapshot: dict[str, Any] | None


def native_check(
    raw: dict[str, Any], ctx: NativeContext
) -> tuple[Any, list, list, Any]:
    """Exactly the post-response checks of ``video_editing_planner.generate``."""
    from . import video_editing_planner as planner

    plan, asset_repairs, window_repairs = planner.normalize_response_plan(
        copy.deepcopy(raw),
        ctx.transcript,
        ctx.settings,
        ctx.template,
        ctx.runtime,
        ctx.cards,
    )
    if ctx.template is None and any(b.question_gloss is not None for b in plan.beats):
        raise ValueError("English question gloss requires an AH-S03 template")
    if ctx.template is None and plan.chapter_start_token_ids:
        raise ValueError("Chapter boundaries require the selected chapter template")
    if ctx.template is None and any(
        b.translation_gloss is not None for b in plan.beats
    ):
        raise ValueError("Bilingual glosses require the selected contrast template")
    plan, relation = planner.adapt_style_text_relations(
        plan, ctx.transcript, ctx.runtime
    )
    planner.validate_plan(
        plan,
        ctx.transcript,
        ctx.settings.video_editing_library_dir,
        {a["id"] for a in ctx.cards},
        ctx.choice_snapshot,
        (ctx.runtime or {}).get("unavailable_template_groups"),
        require_yy08_question=True,
    )
    planner.validate_template_images(plan, ctx.runtime, ctx.cards)
    planner.validate_template_style(plan, ctx.runtime, ctx.transcript, ctx.cards)
    if ctx.template is not None:
        planner.validate_template_plan(plan, ctx.template, complete=False)
    return plan, asset_repairs, window_repairs, relation


def plain_prototype(raw: Any) -> dict[str, Any] | None:
    """A Z-M00 beat of this plan that carries native caption/presenter fields.

    Cohesive unified templates bind their captions through Z-M00 native text;
    a downgraded beat must keep that shape or its captions would disappear.
    """
    for beat in (raw.get("beats") if isinstance(raw, dict) else None) or []:
        if (
            isinstance(beat, dict)
            and beat.get("group_id") == NATIVE_PLAIN
            and (beat.get("native_text") or beat.get("native_media"))
        ):
            return beat
    return None


def _plain(beat: dict[str, Any], proto: dict[str, Any] | None = None) -> dict[str, Any]:
    keep = {k: beat[k] for k in ("id", "first_token_id", "last_token_id") if k in beat}
    first, last = keep.get("first_token_id"), keep.get("last_token_id")
    row: dict[str, Any] = {
        **keep,
        "emphasis_token_ids": [],
        "relation": "explanation",
        "group_id": NATIVE_PLAIN,
        "reason": (str(beat.get("reason") or "") or "人物口播与字幕")[:1000],
        "asset_ids": [],
        "native_text": [],
        "native_events": [],
        "native_media": [],
        "relation_items": [],
    }
    if proto is not None:
        row["native_text"] = [
            {**a, "first_token_id": first, "last_token_id": last}
            for a in proto.get("native_text") or []
            if isinstance(a, dict)
        ]
        row["native_events"] = [
            {**e, "token_id": first if e.get("edge") == "start" else last}
            for e in proto.get("native_events") or []
            if isinstance(e, dict)
        ]
        row["native_media"] = [
            dict(m) for m in proto.get("native_media") or [] if isinstance(m, dict)
        ]
    return row


def _motion_left(raw: dict[str, Any], skip: int | None = None) -> bool:
    return any(
        isinstance(b, dict) and b.get("group_id") != NATIVE_PLAIN
        for i, b in enumerate(raw.get("beats") or [])
        if i != skip
    )


def _native_shape(
    raw: dict[str, Any], repairs: list[Repair], proto: dict[str, Any] | None = None
) -> list[Violation]:
    from .video_editing_contracts import SemanticPlan

    for _round in range(10):
        try:
            SemanticPlan.model_validate(raw)
            return []
        except ValidationError as error:
            changed = False
            for item in error.errors():
                loc = tuple(item["loc"])
                where = _location(loc)
                if item["type"] == "extra_forbidden":
                    parent: Any = raw
                    try:
                        for key in loc[:-1]:
                            parent = parent[key]
                        parent.pop(loc[-1], None)
                    except (KeyError, IndexError, TypeError, AttributeError):
                        continue
                    repairs.append(Repair("native.extra_field", where, "删除多余字段"))
                    changed = True
                elif (
                    loc[:1] == ("beats",) and len(loc) >= 2 and isinstance(loc[1], int)
                ):
                    beats = raw.get("beats") or []
                    if loc[1] < len(beats) and isinstance(beats[loc[1]], dict):
                        if _plain(beats[loc[1]], proto) == beats[loc[1]]:
                            return [
                                Violation(
                                    "native.schema", where, "段落结构有效", item["msg"]
                                )
                            ]
                        beats[loc[1]] = _plain(beats[loc[1]], proto)
                        repairs.append(
                            Repair(
                                "native.beat",
                                where,
                                "该段退回人物口播加字幕",
                                item["msg"],
                            )
                        )
                        changed = True
                        break
                elif (
                    loc
                    and isinstance(loc[0], str)
                    and loc[0]
                    in {
                        "audience_question",
                        "style_reason",
                    }
                ):
                    raw[loc[0]] = "围绕口播原话组织画面。"
                    changed = True
                elif (
                    loc
                    and loc[0] == "argument_outline"
                    and not raw.get("chapter_start_token_ids")
                ):
                    raw["argument_outline"] = ["口播内容"]
                    changed = True
                elif (
                    loc
                    and isinstance(loc[0], str)
                    and loc[0]
                    in {
                        "warnings",
                        "missing_materials",
                    }
                ):
                    raw[loc[0]] = []
                    changed = True
                else:
                    return [
                        Violation("native.schema", where, "符合编排结构", item["msg"])
                    ]
            if not changed:
                return [
                    Violation("native.schema", "plan", "符合编排结构", str(error)[:300])
                ]
    return [Violation("native.schema", "plan", "符合编排结构", "结构修复轮数超限")]


def _culprit(
    raw: dict[str, Any], ctx: NativeContext, proto: dict[str, Any] | None = None
) -> int | None:
    """Index of the first beat that the per-beat strict check rejects.

    Beats are checked in order: the probe keeps beats[:k+1] and covers the rest
    of the speech with one plain beat, so only beat-level rules can fail here.
    """
    from . import video_editing_planner as planner
    from .video_editing_contracts import SemanticPlan

    tokens = ctx.transcript.tokens
    positions = {t.id: i for i, t in enumerate(tokens)}
    beats = raw.get("beats") or []
    for k in range(len(beats)):
        span = _span_pos(beats[k], positions)
        if span is None:
            return k
        probe_beats = copy.deepcopy(beats[: k + 1])
        if span[1] + 1 < len(tokens):
            probe_beats.append(
                _plain(
                    {
                        "id": "__tail__",
                        "first_token_id": tokens[span[1] + 1].id,
                        "last_token_id": tokens[-1].id,
                    },
                    proto,
                )
            )
        probe = {**copy.deepcopy(raw), "beats": probe_beats}
        try:
            try:
                plan = planner.normalize_response_plan(
                    probe,
                    ctx.transcript,
                    ctx.settings,
                    ctx.template,
                    ctx.runtime,
                    ctx.cards,
                )[0]
            except ValidationError:
                raise
            except Exception:
                plan = SemanticPlan.model_validate(probe)
            plan, _relation = planner.adapt_style_text_relations(
                plan, ctx.transcript, ctx.runtime
            )
            planner.validate_plan(
                plan,
                ctx.transcript,
                ctx.settings.video_editing_library_dir,
                {a["id"] for a in ctx.cards},
                ctx.choice_snapshot,
                (ctx.runtime or {}).get("unavailable_template_groups"),
                require_yy08_question=True,
            )
        except Exception:
            return k
    return None


def _native_coverage(
    raw: dict[str, Any],
    ctx: NativeContext,
    repairs: list[Repair],
    proto: dict[str, Any] | None = None,
) -> bool:
    """保底：按顺序保留不重叠的段落，口播缺口用人物段补齐。"""
    tokens = ctx.transcript.tokens
    positions = {t.id: i for i, t in enumerate(tokens)}
    rows = []
    for i, beat in enumerate(raw.get("beats") or []):
        span = _span_pos(beat, positions)
        if span is None:
            repairs.append(
                Repair("native.coverage", f"beats.{i}", "词段无效，丢弃该段")
            )
            continue
        rows.append((span, beat))
    rows.sort(key=lambda r: r[0])
    kept: list[dict[str, Any]] = []
    cursor, fill = 0, 0
    for (a, b), beat in rows:
        if a < cursor:
            repairs.append(
                Repair("native.coverage", str(beat.get("id")), "与前段重叠，丢弃该段")
            )
            continue
        if a > cursor:
            fill += 1
            kept.append(
                _plain(
                    {
                        "id": f"fill-{fill}",
                        "first_token_id": tokens[cursor].id,
                        "last_token_id": tokens[a - 1].id,
                        "reason": "保底：补齐口播段落",
                    },
                    proto,
                )
            )
            repairs.append(
                Repair("native.coverage", f"fill-{fill}", "补齐漏掉的口播段落")
            )
        kept.append(beat)
        cursor = b + 1
    if cursor < len(tokens):
        fill += 1
        kept.append(
            _plain(
                {
                    "id": f"fill-{fill}",
                    "first_token_id": tokens[cursor].id,
                    "last_token_id": tokens[-1].id,
                    "reason": "保底：补齐口播段落",
                },
                proto,
            )
        )
        repairs.append(Repair("native.coverage", f"fill-{fill}", "补齐漏掉的口播段落"))
    ids: set[Any] = set()
    for beat in kept:
        while beat.get("id") in ids:
            beat["id"] = f"{beat.get('id')}-b"
        ids.add(beat.get("id"))
    raw["beats"] = kept[:60]
    return bool(kept)


def accept_native_raw(
    raw: Any, ctx: NativeContext, *, fallback: bool = False
) -> Acceptance:
    """Repair soft native violations beat by beat; with fallback=True also
    rebuild coverage and downgrade any beat with a hard violation."""
    result = Acceptance()
    if not isinstance(raw, dict):
        result.hard.append(
            Violation("native.response_not_json", "plan", "返回一个 JSON 对象")
        )
        return result
    if not fallback:
        try:
            plan, assets, windows, relation = native_check(raw, ctx)
        except Exception:  # graded repairs below
            pass
        else:
            result.raw, result.plan = copy.deepcopy(raw), plan
            result.notes.update(
                asset_repairs=assets, window_repairs=windows, relation=relation
            )
            return result
    work = copy.deepcopy(raw)
    proto = copy.deepcopy(plain_prototype(raw))
    hard = _native_shape(work, result.repairs, proto)
    if hard:
        result.hard = hard
        return result
    if fallback:
        _native_coverage(work, ctx, result.repairs, proto)
    for _round in range(MAX_ROUNDS):
        try:
            plan, assets, windows, relation = native_check(work, ctx)
            result.raw, result.plan = work, plan
            result.notes.update(
                asset_repairs=assets, window_repairs=windows, relation=relation
            )
            return result
        except ValidationError:
            hard = _native_shape(work, result.repairs, proto)
            if hard:
                result.hard = hard
                return result
            continue
        except Exception as error:  # ValueError / ApiError subclasses alike
            message = str(error)
            code = str(getattr(error, "code", "") or "")
            if any(m in message for m in _NATIVE_COVERAGE):
                if fallback and _native_coverage(work, ctx, result.repairs, proto):
                    continue
                result.hard.append(
                    Violation(
                        "native.coverage",
                        "beats",
                        "段落按顺序完整覆盖口播一次",
                        message[:200],
                    )
                )
                return result
            k = _culprit(work, ctx, proto)
            if k is None:
                rule = "native.template" if code else "native.contract"
                result.hard.append(
                    Violation(
                        rule, "plan", "通过动效模板校验", f"{code} {message}"[:300]
                    )
                )
                return result
            beat = work["beats"][k]
            where = f"beats.{k}({beat.get('id')}/{beat.get('group_id')})"
            emphasis_issue = any(m in message for m in _NATIVE_EMPHASIS) or code in {
                "EDITING_NEGATION_ANCHOR_INCOMPLETE",
                "EDITING_QUANTITY_ANCHOR_INCOMPLETE",
                "EDITING_CONDITION_ANCHOR_INCOMPLETE",
            }
            if emphasis_issue and beat.get("emphasis_token_ids"):
                beat["emphasis_token_ids"] = []
                result.repairs.append(
                    Repair("native.emphasis", where, "清空本段重点词", message[:200])
                )
                continue
            if (
                "Model invented an unavailable project asset" in message
                and not fallback
            ):
                result.hard.append(
                    Violation(
                        "native.asset_unknown", where, "只引用提供的素材", message
                    )
                )
                return result
            if beat.get("group_id") == NATIVE_PLAIN or not _motion_left(work, skip=k):
                result.hard.append(
                    Violation(
                        "native.contract",
                        where,
                        "通过动效模板校验",
                        f"{code} {message}"[:300],
                    )
                )
                return result
            work["beats"][k] = _plain(beat, proto)
            result.repairs.append(
                Repair(
                    "native.beat",
                    where,
                    "该段退回人物口播加字幕",
                    f"{code} {message}"[:200],
                )
            )
    result.hard.append(
        Violation("native.contract", "plan", "通过动效模板校验", "修复轮数超限")
    )
    return result


def accept_native_content(
    content: Any, ctx: NativeContext, *, fallback: bool = False
) -> Acceptance:
    if not isinstance(content, str) or not content.strip():
        result = Acceptance()
        result.hard.append(
            Violation(
                "native.response_empty",
                "response",
                "返回完整 JSON 正文",
                "输出被截断或为空",
            )
        )
        return result
    try:
        raw = json.loads(content)
    except ValueError as error:
        result = Acceptance()
        result.hard.append(
            Violation(
                "native.response_not_json", "response", "返回合法 JSON", str(error)
            )
        )
        return result
    return accept_native_raw(raw, ctx, fallback=fallback)


# ------------------------------------------------ paid calls & orchestration


def paid_call(
    folder: Any,
    prefix: str,
    body: dict[str, Any],
    provider: Any,
    *,
    gateway: Any,
    read_timeout: float,
    guard: Callable[[], None] | None,
) -> dict[str, Any] | None:
    """One billed provider call with the same intent/response persistence as
    the first planning call.  Returns the saved response, or None when an
    earlier attempt already submitted without a saved answer (never resubmit)."""
    from .motion_library import atomic_json, read_json

    intent = folder / f"{prefix}-submit-intent.json"
    response_path = folder / f"{prefix}-response.json"
    if response_path.is_file():
        saved = read_json(response_path)
        return saved if isinstance(saved, dict) else None
    if intent.exists():
        return None
    digest = (
        __import__("hashlib")
        .sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode())
        .hexdigest()
    )
    try:
        with intent.open("x", encoding="utf-8") as stream:
            json.dump(
                {"request_sha256": digest, "gateway": gateway},
                stream,
                ensure_ascii=False,
                indent=2,
            )
    except FileExistsError:
        return None
    atomic_json(folder / f"{prefix}-request.json", body)
    if guard:
        guard()
    with lease_heartbeat(guard):
        data = provider.request(
            "planner",
            "POST",
            "/v1/chat/completions",
            json=body,
            read_timeout=read_timeout,
        )
    choices = data.get("choices")
    message = (
        choices[0].get("message")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict)
        else None
    )
    content = message.get("content") if isinstance(message, dict) else None
    response = {
        "request_sha256": digest,
        "content": content if isinstance(content, str) else None,
        "provider_envelope_valid": isinstance(content, str) and bool(content.strip()),
        "model": data.get("model"),
        "usage": data.get("usage"),
        "provider_id": data.get("id"),
        "finish_reason": choices[0].get("finish_reason")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict)
        else None,
        "gateway": gateway,
        "provider_route": data.get("_polaris_planner_route"),
    }
    atomic_json(response_path, response)
    return response


RetryCall = Callable[[list[Violation], Any], "dict[str, Any] | None"]


def recover_suite(
    content: Any,
    ctx: SuiteContext,
    *,
    retry_call: RetryCall | None,
    first_usage: Any = None,
    preprocess: Callable[[Any], Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """分级修复 → 反馈重答一次 → 保底版式。Returns (plan, plan_recovery record)."""

    def accept(text: Any) -> Acceptance:
        if preprocess is not None and isinstance(text, str):
            with contextlib.suppress(json.JSONDecodeError):
                text = json.dumps(preprocess(json.loads(text)), ensure_ascii=False)
        return accept_suite_content(text, ctx)

    usage = [first_usage]
    first = accept(content)
    if first.ok:
        return first.plan, outcome_record(
            first=first,
            final=first,
            retried=False,
            retry=None,
            fallback=False,
            provider_calls=1,
            usage=usage,
        )
    second = None
    calls = 1
    if retry_call is not None:
        response = retry_call(first.hard, content)
        if response is not None:
            calls = 2
            usage.append(response.get("usage"))
            second = accept(response.get("content"))
            if second.ok:
                return second.plan, outcome_record(
                    first=first,
                    final=second,
                    retried=True,
                    retry=second,
                    fallback=False,
                    provider_calls=calls,
                    usage=usage,
                )
    raw = suite_fallback_raw(ctx)
    if raw is not None:
        try:
            plan = ctx.verify(
                raw,
                ctx.transcript,
                ctx.cards,
                require_semantic_captions=True,
                allow_mixed_body=ctx.mixed_body,
            )
        except (ValueError, KeyError, TypeError) as error:
            logger.warning(
                "editing_plan_fallback_invalid engine=%s error=%s", ctx.engine, error
            )
        else:
            final = Acceptance(
                raw=raw,
                plan=plan,
                notes={"captions": {"policy": CAPTION_POLICY, "fallback": True}},
            )
            return plan, outcome_record(
                first=first,
                final=final,
                retried=second is not None,
                retry=second,
                fallback=True,
                provider_calls=calls,
                usage=usage,
            )
    raise PlanRecoveryFailed(first.hard + (second.hard if second else []))


def recover_native(
    content: Any,
    ctx: NativeContext,
    *,
    retry_call: RetryCall | None,
    first_usage: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Native counterpart. Returns (effective raw, record); the effective raw is
    saved so preview provenance replays exactly the accepted plan."""
    usage = [first_usage]
    first = accept_native_content(content, ctx)
    if first.ok:
        assert first.raw is not None
        return first.raw, outcome_record(
            first=first,
            final=first,
            retried=False,
            retry=None,
            fallback=False,
            provider_calls=1,
            usage=usage,
        )
    second = None
    calls = 1
    response: dict[str, Any] | None = None
    if retry_call is not None:
        response = retry_call(first.hard, content)
        if response is not None:
            calls = 2
            usage.append(response.get("usage"))
            second = accept_native_content(response.get("content"), ctx)
            if second.ok:
                assert second.raw is not None
                return second.raw, outcome_record(
                    first=first,
                    final=second,
                    retried=True,
                    retry=second,
                    fallback=False,
                    provider_calls=calls,
                    usage=usage,
                )
    retried_content = response.get("content") if response is not None else None
    for candidate in ((second, retried_content), (first, content)):
        attempt, text = candidate
        if attempt is None or not isinstance(text, str):
            continue
        try:
            raw = json.loads(text)
        except ValueError:
            continue
        final = accept_native_raw(raw, ctx, fallback=True)
        if final.ok:
            assert final.raw is not None
            return final.raw, outcome_record(
                first=first,
                final=final,
                retried=second is not None,
                retry=second,
                fallback=True,
                provider_calls=calls,
                usage=usage,
            )
    raise PlanRecoveryFailed(first.hard + (second.hard if second else []))
