"""口播稿逐句、逐镜的统一字段，和各功能共用的那一个规则检查（``check``）。

桌拍带货和口播带货的写稿引擎用同一套字段：

- 每句 ``point``：这句讲的是哪条卖点（用户写的卖点原文），不讲卖点写 null；
- 每句 ``shows``：这句话期间画面怎么配合它（``SHOWS``）；
- 桌拍每句再加 ``op``：这句期间手做的动作（动作可行性表的 key，同一镜各句相同）；
- 每镜 ``state``：首帧里商品和周围的样子（中间状态直接画好），桌拍还有 ``stage``：
  这一镜的状态走到哪一步了（``STAGES``），用来查「状态只能往前走」。

规则检查只有 ``check`` 一个函数：各功能把自己要查的写进 ``LineRules``，没写的项
不查。口播带货只用到卖点和 shows 那几项（``LineRules(points=…)``）；桌拍带货把
动作、状态递进那几项也打开（``ecom_talk_desk``）。返回中文的问题列表，写稿时
带回去让模型改。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

# 这句话期间画面怎么配合它
INSERT, HANDS_ON, RESULT, TOWARD, HOLDING, TALK_ONLY = (
    "插入特写",
    "上手",
    "效果",
    "往镜头前送",
    "拿着展示",
    "只讲",
)
SHOWS = (INSERT, HANDS_ON, RESULT, TOWARD, HOLDING, TALK_ONLY)
# 算「这句讲的卖点在画面里演示了」的几种
DEMO = frozenset({INSERT, HANDS_ON, RESULT})
# 讲功能、效果的卖点必须是这两种
FUNCTION_SHOWS = frozenset({HANDS_ON, RESULT})

# 每条卖点的类型：写稿时让模型标在 ``points[].kind``；只有「功能」算功能卖点
# （必须上手或效果），判断不出来的按非功能处理
POINT_KINDS = ("功能", "体验", "细节", "参数", "场景", "价格")
FUNCTION_KIND = "功能"

# 每镜首帧的状态走到哪一步：0 原样（还没用、盒子空着、东西没摆）、1 用到一半、
# 2 用完（结果已经出来：放满了、摆好了、冲好了、推开了）。只能往前走
STAGES = {0: "原样", 1: "一半", 2: "完成"}
DONE = 2

_NUMBER = re.compile(
    r"[0-9０-９]+|[一二两三四五六七八九十几]\s*(?:袋|包|片|个|支|件|颗|粒|盒|瓶|条|块|张|只|根|双|套|份|罐|杯)"
)


@dataclass(frozen=True)
class LineRules:
    """一个功能要查哪些项。默认值都是「不查」。"""

    # 用户写的卖点（原文），``point`` 要从里面取
    points: tuple[str, ...] = ()
    # 讲卖点的句子里，shows 是演示（DEMO）的至少占多少
    shown_share: float = 0.7
    # 讲功能、效果的卖点：shows 必须是上手或效果
    function_points: frozenset[str] = frozenset()
    # ---- 以下只有桌拍带货打开 ----
    # 每镜要有 op、state、stage
    need_op: bool = False
    # 允许的 op（空 = 不查）
    ops: frozenset[str] = frozenset()
    # 不对应卖点的通用动作（拿着、指、特写、捏），合计最多几镜（None = 不限）
    generic_ops: frozenset[str] = frozenset()
    generic_max: int | None = None
    # 某几镜（从 0 数）必须用某个 op（开箱头）
    forced_ops: Mapping[int, str] = field(default_factory=dict)
    # 相邻两镜不用同一个 op
    no_repeat_op: bool = False
    # 首帧状态只能往前走；最后几镜必须是完成后的状态（0 = 不查）
    progress: bool = False
    done_tail: int = 0
    # 这些 op 的口播里不报具体数量（多件摆开：画面里的件数常常不对）
    no_count_ops: frozenset[str] = frozenset()


def _lines(shot: Any) -> list[dict[str, Any]]:
    if not isinstance(shot, dict):
        return []
    return [line for line in shot.get("lines") or [] if isinstance(line, dict)]


def _stage(value: Any) -> int | None:
    try:
        stage = int(value)
    except (TypeError, ValueError):
        return None
    return stage if stage in STAGES else None


# 用户按行粘贴的商品介绍：Windows 换行（\r\n）、空行、小标题都不是卖点（12-04 正式站
# 桌拍 46664457：「只能讲」里 22 条是空行和「主要成分」「适用场景」这类标题）
_POINT_SPLIT = re.compile(r"[\r\n；;]+")
_POINT_STRIP = " -·•\t　*#>【】[]"
_HEADING_WORDS = re.compile(
    r"卖点|成分|配料|场景|规格|参数|特点|亮点|介绍|说明|功效|功能|用法|适用|人群|"
    r"产品|商品|详情|信息|注意|优势|材质|尺寸|包装|核心|主要"
)
_HEADING_MAX = 8


def is_heading(text: str) -> bool:
    """一行是不是小标题：以冒号结尾，或者很短、没有标点和数字、带「卖点」「成分」
    「适用场景」这类标题词（「产品核心卖点」「主要成分」）。"""
    line = text.strip()
    if not line:
        return True
    if line.endswith(("：", ":")):
        return True
    if len(line) > _HEADING_MAX or re.search(r"[，,。.！!？?、0-9０-９]", line):
        return False
    return bool(_HEADING_WORDS.search(line))


def split_points(info: Any) -> list[str]:
    """用户写的卖点，一条一条：按换行（含 \\r）和分号拆，去掉空行、只有符号的行和
    小标题（``is_heading``）。各功能写稿、规格检查、准入都用这一个拆法。"""
    points: list[str] = []
    for part in _POINT_SPLIT.split(str(info or "")):
        text = part.strip(_POINT_STRIP)
        if not text or is_heading(text) or not re.search(r"\w", text):
            continue
        points.append(text)
    return points


def match_point(value: Any, points: tuple[str, ...]) -> str | None:
    """模型写的 point → 用户卖点原文。对不上（改了几个字、只写了一半）按包含关系
    找最像的一条；空、null、对不上任何一条都返回 None。"""
    text = str(value or "").strip()
    if not text or text.lower() in {"null", "none", "无"}:
        return None
    if text in points:
        return text
    hits = [point for point in points if text in point or point in text]
    return min(hits, key=len) if hits else None


def point_kinds(raw: dict[str, Any], points: tuple[str, ...]) -> dict[str, str]:
    """模型给每条卖点标的类型（``raw["point_kinds"] = [{"point", "kind"}]``）→
    {卖点原文: 类型}。对不上卖点的、类型不在 ``POINT_KINDS`` 里的不要。"""
    kinds: dict[str, str] = {}
    for item in raw.get("point_kinds") or []:
        if not isinstance(item, dict):
            continue
        point = match_point(item.get("point"), points)
        kind = str(item.get("kind") or "").strip()
        if point is not None and kind in POINT_KINDS:
            kinds.setdefault(point, kind)
    return kinds


def function_points(raw: dict[str, Any], points: tuple[str, ...]) -> frozenset[str]:
    """标成「功能」的卖点（给 ``LineRules.function_points``）。"""
    return frozenset(
        point
        for point, kind in point_kinds(raw, points).items()
        if kind == FUNCTION_KIND
    )


def check(raw: dict[str, Any], rules: LineRules) -> list[str]:
    """按 ``rules`` 查一份模型写的稿子（``raw["shots"][i]["lines"]``），返回问题。

    只查这里管的统一字段：point、shows、op、state、stage。字数、景别、开头这些
    各功能自己的规格不在这里。``point`` 对得上的会原地改成卖点原文。
    """
    problems: list[str] = []
    shots = raw.get("shots")
    if not isinstance(shots, list):
        return ["没有 shots 数组"]
    spoken: list[dict[str, Any]] = []
    generic = 0
    previous_op: str | None = None
    previous_stage: int | None = None
    for number, shot in enumerate(shots, 1):
        lines = _lines(shot)
        for line in lines:
            shows = line.get("shows")
            if shows not in SHOWS:
                problems.append(
                    f"镜头 {number} 有一句的 shows「{shows}」不对，只能是 "
                    + " | ".join(SHOWS)
                )
            line["point"] = match_point(line.get("point"), rules.points)
            if line["point"]:
                spoken.append(line)
                if (
                    line["point"] in rules.function_points
                    and shows not in FUNCTION_SHOWS
                ):
                    problems.append(
                        f"镜头 {number} 讲的是功能卖点「{line['point'][:12]}」，"
                        f"shows 必须是{HANDS_ON}或{RESULT}"
                    )
        if not rules.need_op or not isinstance(shot, dict):
            continue
        op = str(shot.get("op") or "").strip()
        forced = rules.forced_ops.get(number - 1)
        if forced and op != forced:
            problems.append(f"镜头 {number} 的 op 必须是 {forced}")
        elif rules.ops and op not in rules.ops:
            problems.append(f"镜头 {number} 的 op「{op}」不在可用动作里")
        if op in rules.generic_ops:
            generic += 1
        if rules.no_repeat_op and op and op == previous_op:
            problems.append(
                f"镜头 {number - 1} 和镜头 {number} 用了同一个动作 {op}，"
                "相邻两镜换一个动作"
            )
        previous_op = op
        if not str(shot.get("state") or "").strip():
            problems.append(f"镜头 {number} 缺少 state（首帧里商品和周围的样子）")
        if op in rules.no_count_ops:
            said = "".join(str(line.get("text") or "") for line in lines)
            found = _NUMBER.search(said)
            if found:
                problems.append(
                    f"镜头 {number} 是多件摆开，口播里不要报具体数量"
                    f"（「{found.group(0)}」），画面里的件数对不上；"
                    "改说「一盒里分好多小袋」这类说法"
                )
        if not rules.progress:
            continue
        stage = _stage(shot.get("stage"))
        if stage is None:
            problems.append(
                f"镜头 {number} 的 stage 必须是 0、1、2 之一（0 原样、1 一半、2 完成）"
            )
            continue
        if previous_stage is not None and stage < previous_stage:
            problems.append(
                f"镜头 {number} 的状态比上一镜退回去了（{STAGES[previous_stage]} → "
                f"{STAGES[stage]}）；状态只能往前走，前面已经放进去、推开、冲好的"
                "不能在后面的镜头里变回原样"
            )
        previous_stage = stage
        if rules.done_tail and number > len(shots) - rules.done_tail and stage != DONE:
            problems.append(
                f"镜头 {number} 是结尾的镜头，首帧必须是用完、装好、摆好之后的状态"
                "（stage 写 2），不能画回空的或没用过的样子"
            )
    if rules.generic_max is not None and generic > rules.generic_max:
        problems.append(
            f"拿着、指、特写、捏这类通用动作用了 {generic} 镜，"
            f"最多 {rules.generic_max} 镜；"
            "其余镜头要做跟卖点对应的动作，或者拍用完后的结果"
        )
    if spoken and rules.shown_share > 0:
        shown = sum(1 for line in spoken if line.get("shows") in DEMO)
        if shown / len(spoken) < rules.shown_share:
            problems.append(
                f"讲卖点的句子里画面在演示的（{'、'.join(sorted(DEMO))}）只有 "
                f"{shown}/{len(spoken)}，至少要 {round(rules.shown_share * 100)}%"
            )
    return problems


def line_fields(line: dict[str, Any], shot: dict[str, Any]) -> dict[str, Any]:
    """存进稿子的一句多带的统一字段（有才带，旧稿子没有这些键）。"""
    extra: dict[str, Any] = {}
    if "point" in line:
        extra["point"] = line.get("point") or None
    if line.get("shows") in SHOWS:
        extra["shows"] = line["shows"]
    op = str(line.get("op") or shot.get("op") or "").strip()
    if op:
        extra["op"] = op
    return extra


def shot_fields(shot: dict[str, Any]) -> dict[str, Any]:
    """存进稿子的一镜多带的统一字段（有才带）。"""
    extra: dict[str, Any] = {}
    for key in ("op", "state", "role", "check"):
        value = str(shot.get(key) or "").strip()
        if value:
            extra[key] = value
    stage = _stage(shot.get("stage"))
    if stage is not None:
        extra["stage"] = stage
    return extra
