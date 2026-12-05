"""桌拍带货（不露脸）的功能规则：手持讲解、功能演示、开箱三个入口合成的这一个。

流程、接口、扣费和手持讲解是同一条（``ecom_talk_script.write_script`` /
``ecom_talk_flow``），这里只放换掉的那套规则。做法来自 12-04 的桌拍打法手册和
三条小样（``~/polaris-ecom-video/数据集/桌拍打法手册-12-04.md``）：

- 认品类时顺带做「准入」：对着商品图和卖点，从动作可行性表里给每条卖点挑一个
  做得出来的动作（A 档直接做；B 档把中间状态画进首帧，视频里只做一个小动作），
  做不了的放进「只能讲」。能演示的卖点不到 2 条就降级成 6 镜短版，页面上写明
  哪几条只能讲。
- 标准版 35 秒 8 镜、每镜一个动作；短版 25 秒 6 镜。用户上传了包装照时，前两镜
  换成「合着的包装 → 打开的盒子」两张首帧硬切（不拍拆的过程）。
- 写稿规则（共用的 ``ecom_talk_lines.check``）：手只是拿着、指、按、摸的镜头
  （通用动作和多件摆开）合计最多 2 镜（开头亮相、结尾推荐），其余镜头是使用过程的
  中间状态或使用结果；相邻两镜不同动作（过程的一步一步、不同的结果画面除外）；结尾
  两镜是完成后的状态、状态只能往前走、多件摆开不报数量。
- 首帧只在状态变化的镜头串行：每镜拿前面最近一个「状态变了」的镜头的首帧对齐、
  等它出好；状态不变的几镜一起出（``frame_anchor``）。盒子打开、袋子撕开这类变化
  一路带下去，提示词里也写上一镜的状态，不准画回去。
- 特写和结尾两镜出图后核对一次：商品像不像、有没有脸、这一镜的「关键状态」
  （写稿时每镜一句，只说商品本身）对不对。道具、手、盒子开合不算不通过。没过最多
  重出 1 次（12-04 实测重出第 2 次 6 次只过 1 次）。
- 顶部标题条（两行，默认加，建项目时可以选不加）。
- 话术（防「太统一」）：开头、结尾按桌拍话术表 ``desk_scripts.json`` 里品类组的
  权重加权随机抽，卖点讲法偏向这一组爱用的；同一工作区最近 5 条桌拍用过的降权，
  开头不和上一条相同，没给价格时带价格的类型不抽，下单引导不抽。写出来和最近几条
  相似度到 0.4 就换组合重写（``ecom_talk_script.write_script`` 的循环）。
"""

from __future__ import annotations

import json
import random
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import ecom_library as library_data
from . import ecom_talk_lines as rules_kit
from . import ecom_talk_refs as refs_kit
from . import ecom_talk_script as scripts
from . import ecom_talk_use as use_kit
from . import ecom_video_provider as provider
from .config import Settings
from .ecom_library import Library
from .ecom_video_provider import EcomVideoError

FEATURE = "desk"
FEATURE_TITLE = "桌拍带货"
SUMMARY = "不露脸，两只手在桌上把商品用给人看：上手、演示功能、开箱，画外音讲解。"

STANDARD, SHORT = "standard", "short"
SECONDS = (35,)
SHORT_SECONDS = 25
CHARS = {STANDARD: (175, 205), SHORT: (125, 150)}
SHOT_CHARS = (18, 30)
# 12-04 去掉俯拍：图片模型不听「正俯拍」，写明了也画成 45 度
SCALES = ("近景", "特写", "中景")
GENERIC = frozenset({"hold", "point", "detail", "pinch"})
GENERIC_MAX = 2  # 手只是拿着、指、按、摸的镜头：开头亮相 1 镜、结尾推荐 1 镜
DONE_TAIL = 2
TITLE_MAX = 9
CHECK_MAX = 20  # 每镜「关键状态」（核对用）最多几个字

# 动作可行性表（手册第 4 节）：A 档直接做；B 档把中间状态画进首帧，视频里只做一个
# 小动作。C 档（转动、拿起、拆的过程、倒、折叠、对比、屏幕）一律不做，不在表里。
FEASIBLE: dict[str, tuple[str, str, str]] = {
    "hold": (
        "A",
        "拿着展示（只拿着、不转）",
        "首帧商品就在手里；握法、朝向不变，另一只手指点或轻碰",
    ),  # noqa: E501
    "point": ("A", "指点介绍", "手指指着或轻点商品图上看得见的部位"),
    "pinch": ("A", "捏一下软的部位", "捏一下回弹、沿边滑过；全片最多 1 镜"),
    "detail": ("A", "细节特写", "首帧就画成特写（局部占满画面），视频里手指轻碰"),
    "plug": (
        "A",
        "插上、卡上",
        "两样东西在首帧里已经对准，视频里推进去；接口必须在商品图上看得见",
    ),  # noqa: E501
    "result": (
        "B",
        "展示用完的结果",
        "首帧画成用完后的样子（冲好在杯里、放好在格里、冷热两杯并排），视频里的小动作是用的动作"
        "（勺子轻搅、手握着杯子），不是手指去点",
    ),  # noqa: E501
    "take_out": ("B", "取出摆好", "首帧商品已经在盒外桌上或手里；视频里手扶稳或轻放"),
    "squeeze_spread": ("B", "挤出推开", "首帧手背上已有一小团，视频里手指慢慢推开"),
    "swatch": ("B", "涂抹试色", "首帧前臂已有 2–3 道色条，指腹抹开其中一道"),
    "stir": ("B", "冲泡加工", "首帧已冲好或已做好，勺子慢慢搅、筷子夹起一块；不冒热气"),
    "press_on": (
        "B",
        "按键开关",
        "首帧已是开着的状态，手指停在按键上轻按；不拍亮起来的变化",
    ),
    "put_in": ("B", "装入收纳", "首帧已经装了一半，手把最后一件小东西放进去"),
    "steps": (
        "B",
        "过程中的一步",
        "冲泡、调配这类要几步才用好的：首帧画成其中一步刚做完的样子"
        "（小袋已撕开放在空杯旁 → 粉已在杯底 → 水加了一半），视频里手只扶稳或轻放；"
        "一步一镜，按顺序往前走",
    ),
    "draw_line": ("B", "书写绘画", "首帧纸上已有线条，笔尖再画一道；不写可读的字"),
    "worn": ("B", "戴好的状态", "首帧已经戴好，手指轻碰"),
    "page": ("B", "翻开的书页", "首帧书已翻开，手指压着页角"),
    "lay_out": ("B", "多件摆开", "首帧已经摆开，手指点其中一件；口播不报具体件数"),
}
OPEN_BOX = "open_box"  # 只在开箱头里用（用户上传了包装照）
ALWAYS = GENERIC | {"result"}  # 每件商品都能用的动作
TOUCH = GENERIC | {"lay_out"}  # 手只是拿着、指、按、摸商品或包装的镜头，合计算上限
SAME_OK = frozenset({"steps", "result"})  # 相邻可以同动作：过程的下一步、另一个结果画面
NO_COUNT = frozenset({"lay_out"})

# 分镜表（手册第 5 节）：(景别, 秒数, 这一镜做什么, shows 怎么用)
PLANS: dict[str, tuple[tuple[str, float, str, str], ...]] = {
    STANDARD: (
        ("近景", 4.5, "钩子+亮相", "拿着展示；结论先行时可以是效果"),
        ("特写", 4, "卖点细节", "插入特写"),
        ("近景", 5, "上手1", "上手"),
        ("特写", 4, "结果1", "效果"),
        ("中景", 5, "上手2 或 卖点2", "上手"),
        ("近景", 4, "结果2", "效果"),
        (
            "中景",
            4,
            "使用场景 / 适合谁",
            "拿着展示（商品放在用的位置，已是用好的状态）",
        ),
        ("近景", 4, "收尾", "效果 或 拿着展示（完成后的状态）"),
    ),
    SHORT: (
        ("近景", 4.5, "钩子+亮相", "拿着展示"),
        ("特写", 4, "卖点细节", "插入特写"),
        ("近景", 5, "上手", "上手"),
        ("特写", 4, "结果", "效果"),
        ("中景", 4, "使用场景", "拿着展示（已是用好的状态）"),
        ("近景", 3.5, "收尾", "效果 或 拿着展示（完成后的状态）"),
    ),
}
# 用户上传了包装照：前两镜换成这两镜，中间硬切（不拍拆的过程）
UNBOX_HEAD = (
    (
        "近景",
        4,
        "钩子+包装亮相",
        "拿着展示",
        "hold",
        "合着的包装盒放在桌上，双手扶着盒子两侧，盒盖没打开",
    ),  # noqa: E501
    (
        "特写",
        4,
        "打开后第一眼",
        "上手",
        OPEN_BOX,
        "盒盖已经掀开放在一边，商品躺在盒里的衬垫上",
    ),  # noqa: E501
)
UNBOX_CHECK = ("包装盒合着", "盒子打开了，商品在盒里")  # 开箱头两镜核对用的关键状态

BAN_ACT = re.compile(
    r"拿起|举起|举高|抬起|拎起|提起|托起|端起|离开桌面|换手|换一只手|放下再|转一圈|转过来|"
    r"转动商品|翻面|翻转|翻过来|背面|底部|侧过来|倒过来|倒入|倒进|倒出|倒水|流出|流下|喷|"
    r"起泡|泡沫|冒热气|热气|蒸汽|撕开|撕|划开|剪开|拆开|掀开|打开盖|打开盒|折叠|折起|伸缩|"
    r"拉长|拆下|取下|写字|写出|屏幕上|亮起|灯亮|对比|前后"
)
BAN_TEXT = re.compile(r"链接|购物车|小黄车|下单|拍下|我先把|再把|先把|然后把")
_PRICE = re.compile(r"\d+\s*(?:元|块)|价格|多少钱|便宜")
_DEIXIS = re.compile(r"你看|像这样|这样一")


def points_of(product: dict[str, Any]) -> tuple[str, ...]:
    """用户写的卖点，一条一条（和 ``ecom_talk_script._user_text`` 同一个拆法）。"""
    return tuple(rules_kit.split_points(product.get("info")))


# ------------------------------------------------------------------ 设置


def options(*, title: str = "", **_ignored: Any) -> dict[str, Any]:
    """建项目时多存的设置：要不要顶部标题条（默认要）。"""
    value = title.strip()
    if value not in ("", "on", "off"):
        raise ValueError("标题条只能选加或不加。")
    return {"title_bar": value != "off"}


def context(settings_json: dict[str, Any]) -> dict[str, Any]:
    return {"title_bar": settings_json.get("title_bar") is not False}


def look(
    _settings: Settings, _found: dict[str, Any], refs: dict[str, list[Path]]
) -> dict[str, Any]:
    """用户给了包装照：这一条从开箱开始。不调模型，包装照出首帧时直接带。"""
    return {"unbox": bool(refs.get(refs_kit.PACKAGE))}


# ------------------------------------------------------------------ 话术组合

TABLE = "desk_scripts.json"
BUILTIN_TABLE = library_data.BUILTIN_DIR / TABLE
CTA = "下单引导"  # 默认关，不抽
DECAY = 0.35  # 最近几条用过一次就乘一次（和 ``ecom_talk_script._weights`` 同一个数）


@lru_cache(maxsize=4)
def _read_table(directory: str) -> dict[str, Any]:
    """话术库目录里的完整版；没有或读不出来用随代码发布的精简版。"""
    for path in ([Path(directory) / TABLE] if directory else []) + [BUILTIN_TABLE]:
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        groups = (data.get("templates") or {}).get("groups")
        if isinstance(groups, dict) and groups:
            return dict(data)
    raise ValueError(f"{BUILTIN_TABLE}: 桌拍话术表坏了")


def table(library: Library) -> dict[str, Any]:
    return _read_table(library.directory)


def group_of(templates: dict[str, Any], category: str) -> str:
    """桌拍的品类组（5 组）；不在任何一组的品类返回空串（用 5 组的平均权重）。"""
    for name, group in (templates.get("groups") or {}).items():
        if category in (group.get("categories") or []):
            return str(name)
    return ""


def _base_weights(templates: dict[str, Any], group: str, dim: str) -> dict[str, float]:
    groups = templates.get("groups") or {}
    rows = [groups[group]] if group else list(groups.values())
    total: dict[str, float] = {}
    for row in rows:
        for key, value in (row.get(f"{dim}_weights") or {}).items():
            total[key] = total.get(key, 0.0) + float(value) / len(rows)
    return total


def choose_combo(
    library: Library,
    category: str,
    product: dict[str, Any],
    recent: list[dict[str, Any]],
    seed: str,
    avoid: list[dict[str, Any]],
) -> dict[str, Any]:
    """这一条的话术组合 ``{group, opening, ending, selling}``（``seed`` 相同结果相同）。

    开头、结尾按品类组权重抽；``recent``（同工作区最近 5 条桌拍，新的在前）用过的
    每用一次权重乘 0.35，开头不和上一条相同；``avoid`` 是这一轮因为太像被否掉的
    组合，开头和结尾都换。卖点讲法抽两种：这一组爱用的权重高、最近用过的降权。
    """
    templates = table(library)["templates"]
    common = templates.get("common") or {}
    group = group_of(templates, category)
    rng = random.Random(seed)
    has_price = bool(str(product.get("price") or "").strip())
    price_only = set(templates.get("needs_price") or [])
    past = [dict(item.get("combo") or {}) for item in recent[: scripts.RECENT]]
    combo: dict[str, Any] = {"group": group}
    for dim in ("opening", "ending"):
        weights = {
            key: weight
            for key, weight in _base_weights(templates, group, dim).items()
            if key in (common.get(dim) or {})
            and key != CTA
            and (has_price or key not in price_only)
        }
        used = [str(item.get(dim)) for item in past if item.get(dim)]
        for key in weights:
            weights[key] = max(weights[key], 0.01) * DECAY ** used.count(key)
        banned = {str(item.get(dim)) for item in avoid}
        if dim == "opening" and used:
            banned.add(used[0])
        combo[dim] = scripts._draw(rng, weights, banned) if weights else None
    prefer = list(
        (templates.get("groups") or {}).get(group, {}).get("selling_prefer") or []
    )
    used_selling = [str(x) for item in past for x in item.get("selling") or []]
    selling: dict[str, float] = {}
    for key in common.get("selling") or {}:
        if key == "价格" and not has_price:
            continue
        liked = any(word in key or key in word for word in prefer)
        selling[key] = (2.0 if liked else 0.6) * DECAY ** used_selling.count(key)
    picked: list[str] = []
    while selling and len(picked) < 2:
        key = scripts._draw(rng, selling, set())
        picked.append(key)
        selling.pop(key)
    combo["selling"] = picked
    return combo


def combo_brief(
    library: Library, combo: dict[str, Any], recent: list[dict[str, Any]]
) -> tuple[str, list[str]]:
    """【这一条的写法】：开头、结尾、卖点讲法各给类型和改写过的句式模板（不是样本
    原句，不用查照抄），再列最近几条的首句和末句，让这一条换个说法。"""
    common = table(library)["templates"].get("common") or {}
    labels = {"opening": "开头", "ending": "结尾"}
    rows: list[str] = []
    for dim, label in labels.items():
        key = combo.get(dim)
        if not key:
            continue
        shapes = [str(x) for x in (common.get(dim) or {}).get(key) or []]
        rows.append(
            f"- {label}：{key}。"
            + (
                "句式参考（槽位换成这件商品的内容，用自己的话改写，不要原样套）："
                + " / ".join(f"「{x}」" for x in shapes)
                if shapes
                else ""
            )
        )
    selling = [
        key
        for key in combo.get("selling") or []
        if key in (common.get("selling") or {})
    ]
    if selling:
        rows.append(
            "- 卖点讲法：这一条主要用「"
            + "」「".join(selling)
            + "」两种，例如："
            + " / ".join(
                f"「{x}」" for key in selling for x in common["selling"][key][:1]
            )
        )
    firsts = [
        str(item["lines"][0].get("text"))
        for item in recent[: scripts.RECENT]
        if item.get("lines") and item["lines"][0].get("text")
    ]
    lasts = [
        str(item["lines"][-1].get("text"))
        for item in recent[: scripts.RECENT]
        if item.get("lines") and item["lines"][-1].get("text")
    ]
    if firsts:
        rows.append(
            "- 最近几条桌拍的第一句是："
            + " / ".join(f"「{x}」" for x in firsts)
            + "。这一条的第一句不要和它们同一个句式、同样的起头。"
        )
    if lasts:
        rows.append(
            "- 最近几条桌拍的最后一句是："
            + " / ".join(f"「{x}」" for x in lasts)
            + "。这一条的最后一句换一种收法。"
        )
    return "【这一条的写法】\n" + "\n".join(rows), []


# ------------------------------------------------------------------ 认品类 + 准入

IDENTIFY_SYSTEM = """你在给一条「桌拍带货」短视频做准备。桌拍带货：不露脸，两只手在家里的桌面上把商品用给人看，画外音讲。画面由 AI 视频模型从一张首帧图生成。
它做得稳的只有很少几类动作；为了完成做不了的动作，它会改掉商品结构（例如把固定件画成能折叠的），或者凭空变出东西。所以只允许用下面这张表里的动作（A 档能稳定做；B 档要把「中间状态」直接画进首帧，视频里只做一个很小的连续动作）：
{table}
表外的动作一律不能用：转动或翻面、拿起提起、撕开或掀开的过程、倒水或液体流动、喷雾、起泡、冒热气、折叠伸缩拆部件、同一件东西用前用后的对比、屏幕内容。
两种用法的结果并排摆着（冷水冲的一杯、热水冲的一杯都已冲好）不是前后对比，用 result 能拍。
要做三件事：
1. 品类：从给出的品类里选最接近的一个，都不合适写「其他」。dense_text：商品或包装正面是不是印满了字（成分表、多行宣传语、密集小字）。
2. 给每条卖点找最合适的一个动作来演示（op 只能从表里选），写清首帧里画成什么状态、视频里手做什么小动作。优先选能拍出使用过程的 B 档动作（装入收纳、挤出推开、涂抹试色、冲泡加工、取出摆好、多件摆开、书写……；冲泡、调配这类要几步才用好的商品，至少一条卖点用 steps 把过程拍出来），其次 A 档。result（只拍用完的结果）只给「结果本身就是卖点、而且画得出来」的那条用（例如冷热两杯并排都冲开、格子都装满），不要拿它去凑别的卖点；hold、point、detail、pinch、lay_out 这种手只是拿着、指、摸的尽量不选。有画面价值的卖点（并排、对比两种用法、用完的效果）优先排成镜头，不要放进 cant；只有香味、口感、耐用、安全这类画面真的演示不了的，或者表里没有合适动作的，才放进 cant。
   state 只写商品和最多一件必要的道具，不写手指的位置和姿势；不写商品图上看不出来的材质或工艺（例如「冻干」「磨砂」「真皮」），写看得见的样子。
3. fixed_parts：商品上固定、不能动的部位（视频里不能被画成能动的）。
4. structure：商品图上数得清的结构，一句话，数清楚（例如「5 个格子，左右两端的格子更宽」「软管，翻盖在下面」「一个外盒，里面是独立小袋」）。只写一件商品本身，不报包装里有几袋几个；说不出来写空串。
只输出一个 JSON 对象，不要解释：
{{"category": "品类", "dense_text": true 或 false,
 "ops": [{{"point": "卖点原文", "op": "表里的 key", "state": "首帧里商品和周围的状态，具体到能画出来（例如：左手手背上已经挤好一小团白色乳霜）", "action": "视频里手做的一个小动作，不超过 20 字"}}],
 "cant": [{{"point": "卖点原文", "why": "为什么演示不了，一句话"}}],
 "fixed_parts": ["固定部位"], "structure": "数清楚的结构"}}"""  # noqa: E501


def _table() -> str:
    return "\n".join(
        f"- {key}｜{hand}｜{tier} 档｜做法：{how}"
        for key, (tier, hand, how) in FEASIBLE.items()
    )


def admit(raw: dict[str, Any], points: tuple[str, ...]) -> dict[str, Any]:
    """模型的准入回答 → 存下来的准入结果。

    ``ops`` 只留表里的动作、对得上用户卖点的、每条卖点一个；``cant`` 是只能讲的
    卖点（模型放进去的，加上选了表外动作的、哪儿都没放的）。能演示的卖点（不算
    通用动作）不到 2 条就是短版（``SHORT``）。
    """
    ops: list[dict[str, Any]] = []
    cant: list[dict[str, str]] = []
    taken: set[str] = set()
    for item in raw.get("ops") or []:
        if not isinstance(item, dict):
            continue
        point = rules_kit.match_point(item.get("point"), points)
        if point is None or point in taken:
            continue
        op = str(item.get("op") or "").strip()
        if op not in FEASIBLE:
            cant.append({"point": point, "why": "找不到能稳定做出来的动作"})
            taken.add(point)
            continue
        taken.add(point)
        ops.append(
            {
                "point": point,
                "op": op,
                "state": scripts._trim(item.get("state"))[:80],
                "action": scripts._trim(item.get("action"))[:30],
            }
        )
    for item in raw.get("cant") or []:
        if not isinstance(item, dict):
            continue
        point = rules_kit.match_point(item.get("point"), points)
        if point is None or point in taken:
            continue
        taken.add(point)
        cant.append({"point": point, "why": scripts._trim(item.get("why"))[:60]})
    for point in points:
        if point not in taken:
            cant.append({"point": point, "why": "画面里演示不了"})
    shown = [item for item in ops if item["op"] not in GENERIC]
    fixed = [
        scripts._trim(part)[:20]
        for part in raw.get("fixed_parts") or []
        if scripts._trim(part)
    ]
    return {
        "ops": ops,
        "cant": cant,
        "fixed_parts": fixed[:6],
        "structure": scripts._trim(raw.get("structure"))[:60],
        # 标准版 8 镜里通用动作最多 3 镜、相邻不能同动作：只有 result 一种演示动作时
        # 排不出来，所以还要至少一个 result 以外的动作
        "mode": STANDARD
        if len(shown) >= 2 and any(item["op"] not in ALWAYS for item in shown)
        else SHORT,
    }


def identify(
    settings: Settings, library: Library, product: dict[str, Any], images: list[Path]
) -> dict[str, Any]:
    """品类、满版文字、准入，一次看图调用。看图服务不可用照常抛出（重试即可）；
    回答读不出来时按「没有能演示的卖点」走短版。"""
    categories = [c for c in library.categories if c != library_data.OTHER]
    points = points_of(product)
    text = (
        f"商品名：{product.get('name')}\n卖点：\n"
        + "\n".join(f"- {point}" for point in points)
        + f"\n品类（选一个）：{'、'.join(categories)}、{library_data.OTHER}\n"
        "商品图见附图。"
    )
    answer = provider.chat(
        settings, IDENTIFY_SYSTEM.format(table=_table()), text, images[:3]
    )
    try:
        raw = provider.parse_json(answer)
    except EcomVideoError:
        raw = {}
    return {
        "category": library_data.known_category(
            library, str(raw.get("category") or "")
        ),
        "dense_text": raw.get("dense_text") is True,
        "admit": admit(raw, points),
    }


def known(product: dict[str, Any]) -> dict[str, Any] | None:
    """重写时不再看图：上一次的品类和准入结果存在商品上。"""
    if not product.get("category") or not isinstance(product.get("desk_admit"), dict):
        return None
    return {
        "category": product["category"],
        "dense_text": bool(product.get("dense_text")),
        "admit": product["desk_admit"],
    }


def product_extras(script: dict[str, Any]) -> dict[str, Any]:
    return {"desk_admit": script.get("admit") or {}}


# ------------------------------------------------------------------ 分镜表


def mode_of(found: dict[str, Any]) -> str:
    return SHORT if (found.get("admit") or {}).get("mode") == SHORT else STANDARD


def plan(found: dict[str, Any]) -> list[dict[str, Any]]:
    """这一条的分镜表：标准版或短版；有包装照时前两镜换成开箱头。"""
    rows: list[dict[str, Any]] = [
        {"scale": scale, "seconds": seconds, "role": role, "shows": shows}
        for scale, seconds, role, shows in PLANS[mode_of(found)]
    ]
    if found.get("unbox"):
        for position, (scale, seconds, role, shows, op, state) in enumerate(UNBOX_HEAD):
            rows[position] = {
                "scale": scale,
                "seconds": seconds,
                "role": role,
                "shows": shows,
                "op": op,
                "state": state,
                "check": UNBOX_CHECK[position],
            }
    return rows


def suggested_ops(found: dict[str, Any]) -> list[str]:
    """每镜建议用的 op。手只是拿着、指、摸的只放 2 镜：开头亮相 hold、结尾推荐 point；
    中间都是使用过程（准入动作、steps）和结果（result）交替。开箱头的两镜用分镜表里
    固定的 op。

    准入里有 steps（要几步才用好的，如冲泡）时，标准版第 2–4 镜是过程的三步
    （粉在杯底 → 水加一半 → 冲好），接着是 1 镜别的演示动作和两个结果画面。"""
    admitted: list[str] = []
    for item in (found.get("admit") or {}).get("ops") or []:
        op = str(item["op"])
        if op not in ALWAYS and op not in admitted:
            admitted.append(op)
    others = [op for op in admitted if op not in ("steps", "lay_out")]
    # lay_out 也是手指点着摆开的包装，算「摸表面」，不排进中间
    first = others[0] if others else "result"
    second = others[1] if len(others) > 1 else first
    if mode_of(found) == STANDARD and "steps" in admitted:
        # 别的演示动作只排 1 镜（12-04 柠茶 tea4：take_out 排了两镜，画出来都是手按着
        # 小袋）；空出来的给另一个结果画面（杯子特写、冷热两杯并排）
        use = others[0] if others else "result"
        ops = ["hold", "steps", "steps", "steps", use, "result", "result", "point"]
    elif mode_of(found) == SHORT:
        ops = ["hold", first, "result", second, "result", "point"]
    else:
        ops = ["hold", first, "result", second, "result", first, "result", "point"]
    for position, row in enumerate(plan(found)):
        if row.get("op"):
            ops[position] = str(row["op"])
    return ops


def target_of(found: dict[str, Any]) -> int:
    return SHORT_SECONDS if mode_of(found) == SHORT else SECONDS[0]


def _plan_text(rows: list[dict[str, Any]], ops: list[str] | None = None) -> str:
    return "\n".join(
        f"镜头{number}：{row['scale']}，约 {row['seconds']:g} 秒，{row['role']}，"
        f"shows 用「{row['shows']}」"
        + (
            f"，op 固定用 {row['op']}，首帧状态：{row['state']}"
            if row.get("op")
            else (f"，op 用 {ops[number - 1]}" if ops else "")
        )
        for number, row in enumerate(rows, 1)
    )


# ------------------------------------------------------------------ 写稿


def system_prompt(target: int, found: dict[str, Any]) -> str:
    del target
    mode = mode_of(found)
    count = len(PLANS[mode])
    low, high = CHARS[mode]
    return f"""你在给一条「桌拍带货」短视频写口播稿和分镜。样子：不露脸，只有两只手，在家里的桌面上把商品用给人看；全程是画外音，像普通人用手机随手拍的，不是广告片。
规格来自 62 条真实桌拍的统计和我们自己的出片经验，必须遵守：
【结构】恰好 {count} 个镜头，按用户消息里的分镜表来（景别、秒数、这一镜做什么、shows）。一镜只做一个动作，每镜 1–2 句口播。
【口播】
- 全片口播 {low}–{high} 字（不算标点），每镜 {SHOT_CHARS[0]}–{SHOT_CHARS[1] - 2} 字，每句 8–22 字。
- 第一句里说出商品的品类词。开头方式、结尾方式、语气按【这一条的写法】。
- 每句讲卖点或感受，不描述手上的操作步骤（不写「我先把…再把…」）。每镜最多一句用「你看」「像这样」指着画面。
- 画面做不出来的过程（倒、挤、撕开、冲）口播不说正在进行，改说结果或感受。
- 只讲用户给的卖点和商品图上看得见的东西；不编功效、数据、成分、用了多久、别人的评价。没给价格就完全不提价格。不说点链接、购物车、下单。
- 【只能讲的卖点】照样可以讲，shows 写「只讲」，画面配别的镜头的动作。
- 口语、第一人称，不要广告腔、排比。参考样本只学节奏和语气，一句都不能照抄。
【画面】
- 每镜的 op 只能从【可用动作】里选。hold（拿着不转）、point（手指点）、detail（特写局部，手指轻碰）、pinch（捏一下）、lay_out（多件摆开、手指点一件）都是手只是拿着、指、按、摸商品或包装，全片合计最多 {GENERIC_MAX} 镜：开头亮相 1 镜、结尾推荐 1 镜。其余镜头必须是使用过程的中间状态（steps 和准入动作）或使用结果（result：杯子特写、冷热两杯并排、格子装满……），result 镜头的手是在用（勺子轻搅、手握着杯子），不是手指去点。相邻两镜不用同一个 op；steps（过程的下一步）和 result（另一个结果画面）可以接着用。
- state 写这一镜首帧里商品和周围的样子（中间状态直接画好，比如「手背上已有一小团乳霜」「收纳盒里已经放了一半」），视频里不发生结构和物质的变化。state 只写商品和最多一件必要的道具，不写手指的位置和姿势、勺子放在哪这类细节；不写商品图上看不出来的材质或工艺（「冻干」「磨砂」），写看得见的样子。
- check 写这一镜商品本身的关键状态，一句话不超过 {CHECK_MAX} 个字，只说商品和它用到哪一步（例如「软管已经放进包里」「杯里的茶已经冲好」「笔插在格子里」）；不写手、道具、包装盒开没开。出图后只按这一句核对状态。
- op 是 steps（过程中的一步）的镜头：一步一镜，按用的顺序往前走，每一步的 state 都不一样（例如冲泡：「小袋撕开放在空杯旁」→「粉已在杯底」→「水加了一半，粉还没全化」），口播不说正在撕、正在倒，说这一步的感受或卖点。
- stage 写这一镜的状态走到哪一步：0 原样（还没用、盒子空着、东西没摆开）、1 用到一半、2 用完（结果已经出来：放满了、摆好了、冲好了、推开了）。状态只能往前走：前一镜已经放进去、推开、冲好的，后面的镜头不能变回空的或原样。最后 {DONE_TAIL} 镜必须是 2。
- 多件摆开（lay_out）的镜头，口播不报具体件数（画面里数不准）。
- action 写这句话期间手做的一个小动作，慢、幅度小；不写拿起、举起、转动、翻面、撕开、倒、喷、折叠、写字、对比这类动作。
- 相邻两个镜头景别不同。全片同一双手、同一张桌子、同一种光线。
- shows 取值：插入特写 | 上手 | 效果 | 拿着展示 | 只讲。讲功能、效果的句子必须是上手或效果；讲参数、场景、推荐的可以是拿着展示。讲卖点的句子里至少 70% 要在演示（插入特写、上手、效果）。
- point 写这句讲的是哪条卖点（用卖点原文），不讲卖点写 null。
- point_kinds 给用户的每条卖点标类型：功能（商品能做什么、怎么用）| 体验（用起来的感受）| 细节（做工、材质、外观）| 参数（规格、数量、尺寸）| 场景（在哪用、适合谁）| 价格。讲「功能」卖点的句子 shows 必须是上手或效果。
- 再写一个顶部标题条 title：两行，每行不超过 {TITLE_MAX} 个字，第一行是商品品类词，第二行是一句最打动人的卖点；不写价格。
只输出一个 JSON 对象，不要解释：
{{"title": ["第一行", "第二行"], "point_kinds": [{{"point": "卖点原文", "kind": "功能|体验|细节|参数|场景|价格"}}], "product_word": "口播里称呼商品的词", "scene": "主场景一句话（桌面的材质颜色、周围两三件日常小物、可以有点乱）", "light": "光线", "hand": "手的描述（例如：年轻女性的双手，浅色短美甲，不戴首饰）",
 "shots": [{{"scale": "近景|特写|中景", "op": "动作 key", "state": "首帧状态", "check": "商品本身的关键状态", "stage": 0, "view": "镜头开始时的画面，不超过 40 字", "lines": [{{"text": "口播原句", "action": "画面动作，不超过 20 字", "shows": "…", "point": "卖点原文或 null"}}]}}]}}"""  # noqa: E501


def _scene_text(pick: dict[str, Any]) -> str:
    text = f"主场景参考（{pick['name']}）：{pick['scene']}。"
    if pick.get("surface"):
        text += f"承托面：{pick['surface']}。"
    props = "、".join(pick.get("props") or [])
    if props:
        text += f"周围常有：{props}。"
    if pick.get("variant"):
        text += f"这次用的具体样子：{pick['variant']}。"
    text += f"光线：{pick.get('light') or '看不出，自己定一个具体的'}。"
    return text + "桌拍是在桌面上拍：scene 里写清这张桌子和桌上周围的东西。"


def user_text(
    product: dict[str, Any],
    category: str,
    found: dict[str, Any],
    pick: dict[str, Any],
    brief: str,
    examples: list[dict[str, Any]],
) -> str:
    admitted = found.get("admit") or {}
    points = points_of(product)
    price = str(product.get("price") or "").strip()
    ops = "\n".join(
        f"- op={item['op']}｜卖点：{item['point']}｜首帧状态：{item['state']}"
        f"｜小动作：{item['action']}"
        for item in admitted.get("ops") or []
    )
    cant = "\n".join(
        f"- {item['point']}（{item['why']}）" for item in admitted.get("cant") or []
    )
    text = (
        f"商品名：{product.get('name')}\n品类：{category}\n卖点：\n"
        + "\n".join(f"- {point}" for point in points)
        + f"\n价格：{price or '（用户没给，不要提价格）'}\n"
        f"【可用动作】（准入结果；另外 hold、point、detail、pinch、result 随时可用）\n"
        f"{ops or '- 没有和卖点对应的动作，只用通用动作和 result'}\n"
        f"【只能讲、不能演示的卖点】\n{cant or '- 无'}\n"
        "【分镜表】（op 照表里的用：通用动作已经排好只有 3 镜，别的镜头不要再换成"
        "hold、point、detail、pinch）\n"
        f"{_plan_text(plan(found), suggested_ops(found))}\n"
        f"{_scene_text(pick)}\n"
    )
    if found.get("dense_text"):
        text += (
            "这件商品的包装上字很多：特写不要对着密密麻麻的小字，包装正面正对镜头。\n"
        )
    text += f"\n{brief}\n\n商品图见附图。"
    if examples:
        text += "\n\n" + "\n\n".join(
            scripts._sample_block(number, row) for number, row in enumerate(examples, 1)
        )
    return text


def normalize(raw: dict[str, Any], found: dict[str, Any]) -> None:
    """按分镜表把每镜的用途写回去（开箱头的 op 和状态也是固定的），
    每句带上这镜的 op。"""
    shots = raw.get("shots")
    if not isinstance(shots, list):
        return
    rows = plan(found)
    for position, shot in enumerate(shots[: len(rows)]):
        if not isinstance(shot, dict):
            continue
        row = rows[position]
        shot["role"] = shot["kind"] = row["role"]
        shot["where"] = "主场景"
        if row.get("op"):
            shot["op"] = row["op"]
            shot["state"] = str(shot.get("state") or row["state"])
            shot["check"] = str(shot.get("check") or row["check"])
            shot.setdefault("stage", 0)
        for line in shot.get("lines") or []:
            if isinstance(line, dict):
                line["op"] = shot.get("op")


def line_rules(found: dict[str, Any], raw: dict[str, Any]) -> rules_kit.LineRules:
    """这一条的逐句检查项。功能卖点取模型在 ``point_kinds`` 里标成「功能」的。"""
    admitted = found.get("admit") or {}
    points = points_of(found.get("product") or {})
    ops = {str(item["op"]) for item in admitted.get("ops") or []}
    forced = {
        position: str(row["op"])
        for position, row in enumerate(plan(found))
        if row.get("op")
    }
    return rules_kit.LineRules(
        points=points,
        function_points=rules_kit.function_points(raw, points),
        need_op=True,
        ops=frozenset(ops | ALWAYS | set(forced.values())),
        generic_ops=TOUCH,
        generic_max=GENERIC_MAX,
        forced_ops=forced,
        # 相邻同动作桌拍自己查（过程的一步一步、不同的结果画面可以接着用）
        no_repeat_op=False,
        progress=True,
        done_tail=DONE_TAIL,
        no_count_ops=NO_COUNT,
    )


def script_problems(
    raw: dict[str, Any], target: int, found: dict[str, Any]
) -> tuple[int, list[str]]:
    """(总字数, 不合规格的地方)。桌拍自己的规格 + 共用的逐句检查。"""
    del target
    normalize(raw, found)
    shots = raw.get("shots")
    if not isinstance(shots, list):
        return 0, ["没有 shots 数组"]
    mode = mode_of(found)
    count = len(PLANS[mode])
    problems: list[str] = []
    if len(shots) != count:
        problems.append(f"镜头数是 {len(shots)}，必须恰好 {count} 个")
    has_price = bool(str((found.get("product") or {}).get("price") or "").strip())
    total = 0
    for number, shot in enumerate(shots, 1):
        if not isinstance(shot, dict):
            problems.append(f"镜头 {number} 不是对象")
            continue
        lines = [line for line in shot.get("lines") or [] if isinstance(line, dict)]
        said = "".join(str(line.get("text") or "") for line in lines)
        chars = len(scripts.plain(said))
        total += chars
        if not 1 <= len(lines) <= 2:
            problems.append(f"镜头 {number} 有 {len(lines)} 句，要 1–2 句")
        if any(not scripts.plain(line.get("text", "")) for line in lines):
            problems.append(f"镜头 {number} 有空的口播句")
        if not SHOT_CHARS[0] <= chars <= SHOT_CHARS[1]:
            problems.append(
                f"镜头 {number} 口播 {chars} 字，"
                f"要 {SHOT_CHARS[0]}–{SHOT_CHARS[1] - 2} 字"
            )
        scale = shot.get("scale")
        if scale not in SCALES:
            problems.append(f"镜头 {number} 的景别必须是 {'/'.join(SCALES)}")
        previous = shots[number - 2] if number > 1 else None
        if isinstance(previous, dict) and scale == previous.get("scale"):
            problems.append(f"镜头 {number - 1} 和镜头 {number} 景别相同")
        op = shot.get("op")
        if (
            isinstance(previous, dict)
            and op
            and op == previous.get("op")
            and op not in SAME_OK
        ):
            problems.append(
                f"镜头 {number - 1} 和镜头 {number} 用了同一个动作 {op}，"
                "相邻两镜换一个动作"
            )
        if len(_DEIXIS.findall(said)) > 1:
            problems.append(f"镜头 {number} 的「你看 / 像这样」超过一句")
        check = str(shot.get("check") or "").strip()
        if not check or len(check) > CHECK_MAX:
            problems.append(
                f"镜头 {number} 的 check 要写，只说商品本身的关键状态，"
                f"不超过 {CHECK_MAX} 个字"
            )
        for line in lines:
            act = BAN_ACT.search(str(line.get("action") or ""))
            if act:
                problems.append(f"镜头 {number} 的动作里有「{act.group(0)}」")
            bad = BAN_TEXT.search(str(line.get("text") or ""))
            if bad:
                problems.append(f"镜头 {number} 的口播里有「{bad.group(0)}」")
            if not has_price and _PRICE.search(str(line.get("text") or "")):
                problems.append(f"镜头 {number} 提到了价格，用户没给价格")
    low, high = CHARS[mode]
    if not low <= total <= high + 5:
        problems.append(f"全片 {total} 字，要 {low}–{high} 字")
    word = str(raw.get("product_word") or "").strip()
    first = shots[0] if shots and isinstance(shots[0], dict) else {}
    opening = "".join(
        str(line.get("text") or "")
        for line in first.get("lines") or []
        if isinstance(line, dict)
    )
    if word and word not in opening:
        problems.append("第一镜没有说出商品的品类词")
    title = raw.get("title")
    if (
        not isinstance(title, list)
        or len(title) != 2
        or any(not str(row).strip() or len(str(row)) > TITLE_MAX for row in title)
    ):
        problems.append(f"title 要两行、每行 1–{TITLE_MAX} 个字")
    for field in ("scene", "light", "hand", "product_word"):
        if not str(raw.get(field) or "").strip():
            problems.append(f"缺少 {field}")
    problems += scripts.opening_problems(raw)
    problems += rules_kit.check(raw, line_rules(found, raw))
    return total, problems


def extras(raw: dict[str, Any], found: dict[str, Any]) -> dict[str, Any]:
    """桌拍的稿子比手持讲解多存的：准入、模式、只能讲的卖点、标题条、开箱。"""
    admitted = found.get("admit") or {}
    mode = mode_of(found)
    low, high = CHARS[mode]
    title = [str(row).strip()[:TITLE_MAX] for row in (raw.get("title") or [])][:2]
    return {
        "feature": FEATURE,
        "admit": admitted,
        "mode": mode,
        "speak_only": [str(item["point"]) for item in admitted.get("cant") or []],
        "point_kinds": rules_kit.point_kinds(
            raw, points_of(found.get("product") or {})
        ),
        "title": title,
        "unbox": bool(found.get("unbox")),
        "target_seconds": target_of(found),
        "chars_min": low,
        "chars_max": high,
    }


def voice_target(script: dict[str, Any], target: float) -> float:
    """短版 25 秒：配音按稿子自己的时长校。"""
    return float(script.get("target_seconds") or target)


def title_rows(script: dict[str, Any], settings_json: dict[str, Any]) -> list[str]:
    """顶部标题条的两行；建项目时选了不加、或稿子没写就是空。"""
    if settings_json.get("title_bar") is False:
        return []
    return [row for row in script.get("title") or [] if str(row).strip()][:2]


# ------------------------------------------------------------------ 首帧

STYLE = (
    "这是普通人在自己家里用手机竖着随手拍的一帧真实画面，不是广告、不是棚拍，"
    "构图不必端正，桌上的东西不用摆整齐。"
)
KEEP = scripts.KEEP
NOTXT = (
    "画面里不要出现任何额外的文字、字幕、水印、贴纸、边框。不出现人脸，只出现手和前臂。"
)
SCALE_TEXT = {
    "近景": "景别是近景，手机在桌子斜上方 45 度往下拍：手和整件商品占画面一半左右，周围看得到桌面和一部分环境。",  # noqa: E501
    "特写": "景别是特写，手机贴近往下拍：被拍的这个局部占满大半个画面，商品有一部分在画面外，边缘露出一点虚化的桌面。",  # noqa: E501
    "中景": "景别是中景，手机在稍远处斜上方拍：商品放在它会被用到的位置，占画面三分之一左右，周围环境看得清楚。",  # noqa: E501
    "俯拍": (
        "机位是正俯拍（顶视），不是 45 度斜拍：手机举在桌面正上方，镜头垂直朝下。"
        "画面就是一张桌面的平面图：桌面铺满整个画面，看不到桌子的侧面、桌沿外的墙和远处；"
        "杯子、罐子从上往下看是圆口，盒子只看得到顶面；商品和手在画面中间偏下，占画面一半左右。"
    ),
}
# 开箱头两镜的提示词里各有一句固定的话：出首帧时据此决定带不带包装照、带不带商品图
PACKAGE_CLOSED = "包装盒合着，看不到里面，画面里不出现商品本身。"
PACKAGE_OPEN = "盒子就是包装照里的这一个，盒盖已经掀开放在旁边；盒里只有这件商品和衬垫，没有说明书、赠品和别的东西。"  # noqa: E501
FOLLOW = (
    "最后一张参考图是同一条视频前面的一个镜头，用来对齐：同一双手、同一张桌面、"
    "同一种光线，以及已经做完的事（盒子开着、袋子撕开、东西放好的，这一镜还是这样）。"
    "现在是另一个镜头，机位、景别都换了，不要画成和它一样的构图。"
)


def frame_prompt(script: dict[str, Any], index: int) -> str:
    """一镜的首帧提示词：这一镜的状态直接画好；比前一镜的状态不能退回去。"""
    spec = script["shots"][index]
    first = script["lines"][spec["lines"][0]]
    scale = str(spec.get("scale") or "近景")
    props = list((script.get("props") or {}).get("main") or [])
    around = (
        f"桌上周围有：{'、'.join(props)}，随手放着，上面没有能看清的文字。"
        if props and scale != "特写"
        else ""
    )
    state = str(spec.get("state") or "")
    structure = str((script.get("admit") or {}).get("structure") or "")
    body = (
        f"地点：{(script.get('scene') or {}).get('text') or ''}。{around}"
        f"光线：{script.get('light') or ''}。{scripts.EVEN_LIGHT}"
        f"{SCALE_TEXT.get(scale, SCALE_TEXT['近景'])}画面：{spec.get('view') or ''}。"
        f"这一帧里商品和周围的状态：{state}（这个状态已经完成，直接画出来）。"
        + (f"商品的结构照商品图数清楚：{structure}。" if structure else "")
        + f"{script.get('hand') or ''}，正要做的动作是：{first.get('action') or ''}"
        "（画动作刚开始的那一刻）。"
    )
    if index > 0 and int(spec.get("stage") or 0) > 0:
        before = script["shots"][index - 1]
        body += (
            f"前一个镜头里已经是：{before.get('state') or ''}。"
            "这一镜的状态只能比它更往前，"
            "已经放进去、推开、冲好、摆好的东西不能变回空的或没用过的样子。"
        )
    if spec.get("op") == "lay_out":
        body += "摆开几件都可以，不用凑具体的数量。"
    if script.get("merged") is not None:
        body += frame_hands_off(script)  # 稳定性 full：少碰商品（消耗品放开使用动作）
    if script.get("unbox") and index == 0:
        return f"{STYLE}{body}{PACKAGE_CLOSED}{NOTXT}"
    if script.get("unbox") and index == 1:
        return f"{STYLE}{body}{KEEP}{PACKAGE_OPEN}{NOTXT}"
    return f"{STYLE}{body}{KEEP}{NOTXT}"


def frame_anchor(script: dict[str, Any], index: int) -> int | None:
    """这一镜的首帧拿哪一镜的首帧对齐，也要等那一镜出好（第 1 镜返回 None）：
    前面最近一个「状态变了」的镜头（stage 比前一镜往前走了，或者是开箱打开的那一镜）。

    状态不变的几镜拿同一张对齐、一起出；只在状态变化处串行。例如 stage 为
    0、1、1、2、2、2、2、2 时：第 2 镜等第 1 镜，第 3、4 镜等第 2 镜，
    第 5–8 镜等第 4 镜。
    """
    if index <= 0:
        return None
    if script.get("merged"):
        # 稳定性 full：第 1 镜是母版，其余镜头都拿它对齐、等它出好后一起出
        return 0
    shots = script.get("shots") or []

    def changed(position: int) -> bool:
        if position == 0:
            return True
        here, before = shots[position], shots[position - 1]
        return (
            int(here.get("stage") or 0) != int(before.get("stage") or 0)
            or here.get("op") == OPEN_BOX
        )

    return (
        max(position for position in range(min(index, len(shots))) if changed(position))
        if shots
        else 0
    )


def frame_refs(
    prompt: str,
    products: list[Path],
    refs: dict[str, list[Path]],
    peer: Path | None,
) -> tuple[str, list[Path]]:
    """有包装照的片子出首帧时带哪些参考图（没有包装照时流程走默认的那套）。

    合着的那一镜只带包装照（不出现商品）；打开的那一镜带商品图、包装照和上一镜
    （合着的那一镜）；其余镜头和平常一样：商品图 + 上一个已经出好的首帧。
    """
    body = refs_kit._REFS_BLOCK.sub("", prompt, count=1).removeprefix(FOLLOW)
    package = refs.get(refs_kit.PACKAGE, [])[:1]
    parts: list[str] = []
    references: list[Path] = []
    if PACKAGE_CLOSED in body:
        references = list(package)
        parts.append(
            "第 1 张是包装照：画面里的包装盒必须就是这一个，"
            "形状、比例、颜色、材质和盒面上的字都一样"
        )
    else:
        with_package = PACKAGE_OPEN in body
        tail = [peer] if peer is not None else []
        room = max(1, refs_kit.MAX_REFS - len(tail) - (1 if with_package else 0))
        goods = products[: min(room, 2)]
        references = [*goods, *(package if with_package else []), *tail]
        number = 1
        parts.append(
            f"{refs_kit._numbers(number, len(goods))}是商品图：只用来看这件商品的外观、"
            "颜色和细节，不照搬商品图的背景和摆法"
        )
        number += len(goods)
        if with_package and package:
            parts.append(f"第 {number} 张是包装照：画面里打开的盒子就是这一个")
            number += 1
        if tail:
            parts.append(
                f"第 {number} 张是同一条视频前面的一个镜头：用来对齐同一双手、"
                "同一张桌面、同一种光线和已经做完的事（盒子开着、东西放好的，这一镜还是这样）；"
                "现在是另一个镜头，机位、景别都换了"
            )
    head = (
        f"{refs_kit.REFS_HEAD}参考图一共 {len(references)} 张，各有用处："
        + "；".join(parts)
        + f"。{refs_kit.REFS_TAIL}"
    )
    return head + body, references


CHECK_SYSTEM = """你是电商视频首帧的核对员。你会看到：先是用户上传的商品图（1–2 张），最后一张是我们生成的首帧（桌面上两只手和这件商品）。只输出一个 JSON 对象，不要解释：
{"face": true或false, "color": "一致|轻微偏差|明显不同", "shape": "一致|轻微偏差|明显不同", "text": "一致|部分走样|明显走样|看不清|商品本身没有文字", "state_ok": true或false, "note": "一句话：具体哪里不对；都没问题就写「无」"}
- face：画面里出现了人的脸。
- color、shape、text：画面里的商品和商品图比。光线造成的明暗算一致；只拍到一部分、角度不同不算不同；部件换了款式、多了或少了部件、可数的结构数不对（用户消息里写了结构时照它数）算明显不同。只看商品本身。
- state_ok：只看商品本身是不是用户消息里写的「关键状态」（例如「笔插在格子里」：盒子是空的就是 false）。周围的道具、包装盒开没开、袋子撕没撕、手的位置和姿势、勺子在哪，都不算 state_ok 的理由。
- note：只写商品本身和关键状态的问题，不提道具和手。"""  # noqa: E501


def checks_frame(script: dict[str, Any], index: int) -> bool:
    """哪几镜出图后要核对：特写（商品最容易走样）和结尾两镜（最容易画回原样）。
    合着的包装那一镜看不到商品，不核对。"""
    shots = script.get("shots") or []
    if script.get("unbox") and index == 0:
        return False
    if script.get("merged"):
        return True  # 稳定性 full：生成的镜头少，每镜都核对（母版从严，见 frame_check）
    return shots[index].get("scale") == "特写" or index >= len(shots) - DONE_TAIL


def frame_check(
    settings: Settings,
    script: dict[str, Any],
    index: int,
    products: list[Path],
    frame: Path,
) -> str:
    """看一次刚出的首帧；有问题返回一句话（带进提示词重出），没问题或不用核对
    返回空串。只拦明显的：商品换了样子、出现人脸、商品的关键状态不对（只看稿子里
    这一镜的 ``check``，道具和手不算）。看图失败不拦。"""
    if not checks_frame(script, index):
        return ""
    spec = script["shots"][index]
    # 写稿时每镜一句只说商品本身的关键状态；12-04 之前的稿子没有，退回整段 state
    state = str(spec.get("check") or spec.get("state") or "")
    structure = str((script.get("admit") or {}).get("structure") or "")
    try:
        answer = provider.parse_json(
            provider.chat(
                settings,
                CHECK_SYSTEM,
                f"这一镜商品的关键状态：{state}。"
                + (f"商品的结构：{structure}。" if structure else "")
                + "前面是商品图，最后一张是生成的首帧。",
                [*products[:2], frame],
            )
        )
    except EcomVideoError:
        return ""
    note = str(answer.get("note") or "").strip()
    note = note if note and note != "无" else ""
    if answer.get("face") is True:
        return "画面里出现了人脸。只拍手和商品，不能出现脸"
    if (
        answer.get("color") == "明显不同"
        or answer.get("shape") == "明显不同"
        or answer.get("text") == "明显走样"
    ):
        return note or "商品和商品图不一致"
    if script.get("merged") and index == master_index(script) and not master_ok(answer):
        # 母版从严：外形要完全一致、文字不能走样（其余镜头都照它画）
        return note or "商品的外形或包装上的字和标准图不完全一样"
    if answer.get("state_ok") is False:
        return note or f"画面不是这个状态：{state}"
    return ""


# 核对没过最多重出几次：12-04 实测第 2 次重出 6 次只过了 1 次
# （道具类问题重出也改不过来）
FRAME_REDOS = 1
FRAME_NOTE = "这一镜的商品或状态可能和原图有出入，可重出画面"


def shot_note(_spec: dict[str, Any], frame_unsure: bool) -> str:
    return FRAME_NOTE if frame_unsure else ""


# ------------------------------------------------------------------ 出视频

CAMERA = {
    "近景": "近景，手机在桌子斜上方 45 度手持拍摄，只有很轻微的晃动",
    "特写": "特写，镜头贴近局部，浅景深，只有很轻微的晃动",
    "中景": "中景，手机在稍远处手持拍摄，只有很轻微的晃动",
    "俯拍": (
        "正俯拍（顶视），手机在桌面正上方垂直朝下，画面是桌面的平面图，只有很轻微的晃动"
    ),
}


def beat_prompt(script: dict[str, Any], index: int, seconds: int) -> str:
    """一镜的出视频提示词：按配音时间排动作；首帧的状态已经完成，视频里不再变。"""
    spec = script["shots"][index]
    last = index == len(script["shots"]) - 1
    scale = str(spec.get("scale") or "近景")
    timed = scripts.beats(script, index, seconds)
    fixed = "、".join((script.get("admit") or {}).get("fixed_parts") or [])
    if script.get("unbox") and index == 0:
        rule = (
            "盒子始终合着，盒盖不打开，看不到里面，画面里不出现盒里的东西；"
            "盒子的形状、颜色和盒面上的字不变。"
        )
    else:
        rule = (
            f"画面一开始的状态（{spec.get('state') or ''}）就是已经完成的状态："
            "视频里不再发生新的变化，不多出也不少掉任何东西，没有液体流动、没有新的颜色出现。"
            "每一帧里的商品都和第一帧是同一件：颜色、形状比例、部件的数量和位置、上面的文字都不变。"
            "商品不被拿起、不转动、不翻面、不倾斜，保持第一帧里的朝向和位置；扶着它的手不换握法。"
            + (f"这些部位固定不动、不变形：{fixed}。" if fixed else "")
            + (clip_hands_off(script) if script.get("merged") is not None else "")
        )
    return (
        f"普通人在家里用手机竖拍的真实生活视频，{CAMERA.get(scale, CAMERA['近景'])}，"
        f"{script.get('light') or ''}。"
        f"{(script.get('scene') or {}).get('text') or ''}。"
        f"全程只有{script.get('hand') or '一双手'}和这件商品，不出现人脸。"
        f"整个镜头保持{scale}，镜头不推拉、不切换画面。"
        + ("第 0 秒手就已经在动，不要先停着不动。" if index == 0 else "")
        + "按时间依次做这些动作，动作慢、幅度小、连贯自然，手指数量和形状正常："
        + f"{timed}。"
        + (
            "结束时手停稳。"
            if last
            else (
                MERGED_REST
                if script.get("merged")
                else "小动作一直持续到最后一秒，手不要提前停住，画面不要静止。"
            )
        )
        + rule
        + "没有人说话，没有音乐，只有很轻的环境声和手接触物品的声音。不要字幕。"
    )


# ------------------------------------------------------------ 稳定性 full（12-05）
# 用户 12-05 定：桌拍生成 4–5 镜，每个状态只生成 1 镜，特写从同镜头裁切推近，成片仍有
# 6–8 个画面。写稿规格不动（仍按 8 镜 / 6 镜写，口播和画面逐句对上），写完后把同一个
# 状态里相邻的两镜并成一个生成镜头（``merge``），合成时按句切成两个画面、其中一个放大
# （``cuts``）。第 1 个生成镜头是母版：其余镜头都拿它对齐，母版核对从严。

# 并起来的镜头按字数估的配音不超过这么多秒。字数估计比真实配音长 15–20%（甲组实测
# 53 字估 10.8 秒、真实 8.9 秒），真实配音超了还能整体加快最多 20%，所以放到 11 秒；
# 预扣按 ``clip_need`` 封顶 ``MERGE_CLIP``（Muse 一段最长 10 秒）
MERGE_SECONDS = 11.0
MERGE_CLIP = 9.9
MERGE_MAX = 2  # 一个生成镜头最多并几镜
WIDE = {"中景": 2, "近景": 1, "特写": 0}
# 特写那一段从近景 / 中景放大多少：12-05 小样 1.5 倍小字变软，用户定上限 1.35
CLOSE_ZOOM = 1.35
STEP_ZOOM = 1.3  # 同景别的两段：后一段推近一点，换个画面
ZOOM_CENTER = (0.5, 0.55)  # 桌拍商品多在画面中间偏下
MERGED_REST = "动作做完手就停稳，不要再去做别的动作，商品保持不动。"
# 手只是拿着、指着的动作：和前后一个动作并成一镜也接得上（手停在原地也说得通）。
# 两个不同的使用动作并成一镜接不上（12-05 小样把「送进包」和「擦手」并在一起）
STILL_OPS = frozenset({"hold", "point", "detail", "lay_out"})

# 少碰商品（12-05 用户定，稳定性 full）：视频里手碰着商品、商品被拿着动的镜头最容易
# 走样（12-04 正式站 7/7），所以不撕盖、不摸浮雕、不转动、不往镜头前送，手托着或在
# 旁边比划；能放着拍的就放着拍
HANDS_OFF = """【少碰商品】（这一版的要求，和上面冲突时以这里为准）
- 手尽量不碰商品本身：不撕封口、不掀盖子、不摸也不抠商品表面的图案、浮雕和文字，不转动、不翻面、不把商品往镜头前送。
- 要拿的时候手从底部托着商品；更多时候商品放在桌上不动，两只手在旁边比划、指着讲到的地方（手指不碰到商品）。
- 能放着拍的就放着拍：用的动作做在商品旁边（例如手里拿着已经抽出来的一张、杯子已经冲好放在旁边、手背上已经涂好）。
- op 不用 pinch（捏一下）；detail 和 point 的手指只指、不碰。
- action 里不写摸、抚、摩挲、滑过、捏、抠商品表面这类动作。"""  # noqa: E501
HANDS_OFF_FRAME = (
    "手不捏、不摸商品表面的图案和文字：要拿就从底部托着，或者商品放在桌上、手在旁边。"
)
HANDS_OFF_CLIP = (
    "手不去摸、抠商品表面的图案、浮雕和文字，不撕、不掀盖子，不转动商品，"
    "不把商品往镜头前送；要拿就从底部托着，或者手在商品旁边比划。"
)
_TOUCH_ACT = re.compile(r"摸|抚|摩挲|滑过|划过|捏|抠|往镜头|递到|凑近镜头")

# 少碰商品按品类放开（12-05 第三轮用户定，见 ``ecom_talk_use``）：消耗品允许使用动作，
# 用的过程照可用动作表的做法拍（中间状态画进首帧，视频里只做一个小动作）
HANDS_OFF_USE = """【少碰商品】（这一版的要求，和上面冲突时以这里为准）
- 这件商品是{label}，是用掉的东西：允许做它的使用动作（{actions}），要把用的过程拍出来；拆开以后的样子（开了盖、撕开的袋口、抽出来的一张、挤出来的一点）可以出现在画面里。
- 视频模型做不好「正在撕、正在倒、正在挤」的过程：照可用动作表的做法，把中间状态画进首帧（steps 一步一镜，按顺序往前走），视频里手只做一个小动作。
- {how}
- 除了使用动作，手不摸、不抠商品表面的图案、浮雕和文字，不转动、不翻面、不把商品往镜头前送；要拿就从底部或侧面拿稳。外包装（印着品牌的那一面）放在桌上时正面朝镜头。
- op 不用 pinch（捏一下）；detail 和 point 的手指只指、不碰。
- action 里不写摸、抚、摩挲、滑过、捏、抠商品表面这类动作。"""  # noqa: E501
USE_HOW = {
    use_kit.FOOD: "冲泡、调配类至少 2 镜用 steps 把过程拍出来（例如「小袋撕开放在空杯旁」→「粉或料已在杯底」→「冲上水、勺子正在搅」），再有一镜冲好的结果。",  # noqa: E501
    use_kit.WIPES: "湿巾、纸巾要拍出开盖、抽一张（首帧盖子已经掀开、一张已抽出一半），再拿这一张用（擦手、擦桌面）。",  # noqa: E501
    use_kit.SKIN: "护肤、个护要拍出开盖、挤出、涂抹（首帧盖子已打开，或手背上已挤好一小团），视频里手指慢慢推开。",  # noqa: E501
}
HANDS_OFF_FRAME_USE = (
    "拆开以后的样子（开了盖、撕开的袋口、抽出的一张、挤出的一点）照这一镜的状态画；"
    "手不捏、不摸商品表面的图案和文字。"
)
HANDS_OFF_CLIP_USE = (
    "手只做这一镜写的那个使用动作（{actions}里的一步，幅度小）；"
    "除此之外不去摸、抠商品表面的图案、浮雕和文字，不转动商品，不把商品往镜头前送。"
)


def hands_off_rules(kind: str) -> str:
    """写稿提示词最后的【少碰商品】：消耗品放开使用动作，展示类照旧。"""
    if not kind:
        return HANDS_OFF
    return HANDS_OFF_USE.format(
        label=use_kit.LABEL[kind], actions=use_kit.ACTIONS[kind], how=USE_HOW[kind]
    )


def frame_hands_off(script: dict[str, Any]) -> str:
    return HANDS_OFF_FRAME_USE if use_kit.of_script(script) else HANDS_OFF_FRAME


def clip_hands_off(script: dict[str, Any]) -> str:
    kind = use_kit.of_script(script)
    if not kind:
        return HANDS_OFF_CLIP
    return HANDS_OFF_CLIP_USE.format(actions=use_kit.ACTIONS[kind])


def full_system_prompt(target: int, found: dict[str, Any]) -> str:
    """稳定性 full 的写稿提示词：原来那份 + 【少碰商品】（按品类放开）。"""
    return (
        system_prompt(target, found)
        + "\n"
        + hands_off_rules(use_kit.kind_of_found(found))
    )


def full_extras(raw: dict[str, Any], found: dict[str, Any]) -> dict[str, Any]:
    """稳定性 full 的稿子多记一项 ``use``：消耗品的种类（展示类为空串），出首帧、
    出视频、核对时按它放开使用动作。"""
    return {**extras(raw, found), "use": use_kit.kind_of_found(found)}


STEPS_MIN = 2  # 冲饮类桌拍至少几个步骤镜头（12-05 第四轮总控定）


def steps_problems(raw: dict[str, Any], found: dict[str, Any]) -> list[str]:
    """冲饮类（吃喝冲泡组，准入里有 steps）至少 ``STEPS_MIN`` 个步骤镜头，而且每一步
    的状态都不一样（拆袋或倒出 → 冲水或搅开）。第三轮柠檬茶只拍了 1 步就跳到冲好。"""
    admitted = {
        str(item.get("op"))
        for item in (found.get("admit") or {}).get("ops") or []
        if isinstance(item, dict)
    }
    if use_kit.kind_of_found(found) != use_kit.FOOD or "steps" not in admitted:
        return []
    shots = [shot for shot in raw.get("shots") or [] if isinstance(shot, dict)]
    states = [str(shot.get("state") or "").strip() for shot in shots]
    steps = [
        state
        for shot, state in zip(shots, states, strict=True)
        if shot.get("op") == "steps"
    ]
    if len(steps) < STEPS_MIN:
        return [
            f"冲泡、调配类至少 {STEPS_MIN} 镜用 steps 拍过程（例如"
            "「小袋撕开、料已倒进空杯」→「冲上水、勺子正在搅」），"
            f"现在只有 {len(steps)} 镜"
        ]
    if len(set(steps)) < len(steps):
        return ["steps 镜头每一步的 state 要不一样，按用的顺序往前走"]
    return []


def full_script_problems(
    raw: dict[str, Any], target: int, found: dict[str, Any]
) -> tuple[int, list[str]]:
    """稳定性 full：原来的检查 + 少碰商品（不用 pinch，动作里不摸、不捏、不往前送）
    + 冲饮类至少 2 个步骤镜头。"""
    total, problems = script_problems(raw, target, found)
    problems += steps_problems(raw, found)
    for number, shot in enumerate(raw.get("shots") or [], 1):
        if not isinstance(shot, dict):
            continue
        if shot.get("op") == "pinch":
            problems.append(
                f"镜头 {number} 用了 pinch（捏一下）：这一版手不碰商品，换成别的动作"
            )
        for line in shot.get("lines") or []:
            if not isinstance(line, dict):
                continue
            touch = _TOUCH_ACT.search(str(line.get("action") or ""))
            if touch:
                problems.append(
                    f"镜头 {number} 的动作里有「{touch.group(0)}」：这一版手不碰商品，"
                    "改成手托着、放在桌上或在旁边指"
                )
    return total, problems


def actions_join(before: Any, after: Any) -> bool:
    """两个镜头的动作并成一镜接不接得上：同一个动作接着做，或者其中一个手只是
    拿着、指着。两个不同的使用动作不并。"""
    if not before or not after or before == after:
        return True
    return before in STILL_OPS or after in STILL_OPS


def _can_join(script: dict[str, Any], group: list[int], index: int) -> bool:
    shots = script["shots"]
    if len(group) >= MERGE_MAX:
        return False
    if script.get("unbox") and (index <= 1 or group[0] <= 1):
        return False  # 开箱头两镜状态不同（合着 / 打开），各出各的
    here, first = shots[index], shots[group[0]]
    if here.get("op") == OPEN_BOX or int(here.get("stage") or 0) != int(
        first.get("stage") or 0
    ):
        return False
    if not actions_join(shots[group[-1]].get("op"), here.get("op")):
        return False  # 两个动作接不上（例如送进包 → 擦手）
    if here.get("op") == "steps" and any(shots[i].get("op") == "steps" for i in group):
        return False  # 过程的每一步状态不同，各出各的（第三轮柠檬茶两步并成了一镜）
    lines = script.get("lines") or []
    picked = [i for at in (*group, index) for i in shots[at].get("lines") or []]
    chars = sum(len(scripts.plain(str(lines[i].get("text") or ""))) for i in picked)
    return scripts.estimate_seconds(chars, len(picked)) <= MERGE_SECONDS


def merge(script: dict[str, Any]) -> dict[str, Any]:
    """写好的稿子 → 生成镜头更少的稿子：同一个状态（stage 相同）里相邻的镜头两两并成
    一个，配音估计不超过 ``MERGE_SECONDS``。并起来的镜头景别取宽的那个，首帧和状态照
    第一镜；``parts`` 记下原来每一镜的句子和景别（合成时切画面用）。已经并过的不再并。
    """
    if script.get("merged") is not None:
        return script
    shots = list(script.get("shots") or [])
    groups: list[list[int]] = []
    for index in range(len(shots)):
        if groups and _can_join(script, groups[-1], index):
            groups[-1].append(index)
        else:
            groups.append([index])
    merged: list[dict[str, Any]] = []
    for group in groups:
        members = [shots[i] for i in group]
        base = dict(members[0])
        scale = max(
            (str(m.get("scale") or "近景") for m in members),
            key=lambda value: WIDE.get(value, 1),
        )
        base.update(
            scale=scale,
            lines=[i for m in members for i in m.get("lines") or []],
            role=" + ".join(str(m.get("role") or "") for m in members if m.get("role")),
            parts=[
                {
                    "lines": list(m.get("lines") or []),
                    "scale": str(m.get("scale") or "近景"),
                    "op": m.get("op"),
                    "from": at,
                }
                for at, m in zip(group, members, strict=True)
            ],
        )
        if len(members) > 1:
            base["seconds"] = round(
                sum(float(m.get("seconds") or 0) for m in members), 1
            )
        merged.append(base)
    # 句子上记的镜头号跟着改成并过以后的
    owner = {at: number for number, group in enumerate(groups) for at in group}
    lines = [
        {**line, "shot": owner.get(int(line.get("shot") or 0), 0)}
        for line in script.get("lines") or []
    ]
    return {
        **script,
        "shots": merged,
        "lines": lines,
        "merged": [list(g) for g in groups],
    }


def clip_need(script: dict[str, Any], index: int, need: float) -> float:
    """这一镜的片段至少要多长：并过的镜头按字数估多了也封顶 ``MERGE_CLIP``（真实
    配音超了会整体加快）；别的镜头（旧项目都是）照配音时长。"""
    shots = script.get("shots") or []
    if index < len(shots) and len(shots[index].get("parts") or []) > 1:
        return min(need, MERGE_CLIP)
    return need


def master_index(script: dict[str, Any]) -> int:
    """母版是哪一镜：第 1 镜；开箱头的第 1 镜是合着的盒子、看不到商品，就是第 2 镜。"""
    return 1 if script.get("unbox") and len(script.get("shots") or []) > 1 else 0


def master_ok(answer: dict[str, Any]) -> bool:
    """母版核对：外形一致，颜色最多轻微偏差，文字一致或看不清（低头看不清不怪它）。"""
    return (
        answer.get("shape") == "一致"
        and answer.get("color") in ("一致", "轻微偏差")
        and answer.get("text") in ("一致", "看不清", "商品本身没有文字")
    )


def zoom_of(shot_scale: str, part_scale: str, previous: float | None) -> float:
    """这一段画面从整镜放大多少：特写段 1.5 倍；同景别的后一段推近 1.3 倍。"""
    if WIDE.get(part_scale, 1) < WIDE.get(shot_scale, 1):
        return CLOSE_ZOOM if part_scale == "特写" else STEP_ZOOM
    if previous is not None and previous <= 1.0:
        return STEP_ZOOM
    return 1.0


def cuts(script: dict[str, Any], index: int) -> list[tuple[int, float, float, float]]:
    """合成时这一镜切成几个画面：[(从第几句开始, 放大倍数, 中心 x, 中心 y)]。
    只有并过的镜头才切；第一段不放大时不写（整镜原样开始）。"""
    shots = script.get("shots") or []
    if index >= len(shots):
        return []
    spec = shots[index]
    parts = spec.get("parts") or []
    if len(parts) < 2:
        return []
    found: list[tuple[int, float, float, float]] = []
    previous: float | None = None
    for part in parts:
        lines = part.get("lines") or []
        if not lines:
            continue
        zoom = zoom_of(
            str(spec.get("scale") or "近景"), str(part.get("scale")), previous
        )
        if previous is not None or zoom > 1.0:
            found.append((int(lines[0]), zoom, *ZOOM_CENTER))
        previous = zoom
    return found
