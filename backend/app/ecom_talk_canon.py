"""商品定妆（12-05 稳定性小样；开关 ``Settings.ecom_talk_stability``，默认关）。

12-04 正式站口播 fa14a61b 商品走样的根因：首帧按上传顺序取前 2 张商品图当参考、
核对也拿这两张比，取到的是「整箱混色的货」和「开盖局部」。定妆这一步在写稿前把
「这件商品长什么样」定下来：

- 看一次用户传的商品图（一次看图调用），每张归类、打分：单件完整正面 / 局部细节 /
  背面 / 多件或多配色 / 用起来的样子 / 外包装；
- 挑一张单件、完整、正面的当**标准图**；首帧的第一参考、首帧核对都只认它；整箱、
  背面、多配色、外包装的图不再送进生图（``frame_products``）；
- 没有合格的正面图：用上传的图合成一张白底标准图（一次生图），这时才要用户确认
  （``confirm = pending``，确认前不能点生成）；重出最多 1 次（``MAX_REDOS``）；
  页面提示「建议补一张单件正面图」（``HINT``）；
- 商品本身就是软包装（湿巾、零食袋、面膜）：不排开箱头，外包装照不当包装用；
- 多部件商品（盒子 + 里面独立的小袋）：再挑一张看得清部件的图当**部件图**，首帧和
  核对带上它（12-05 小样：柠檬茶只拿盒子定妆，小袋画成了印着盒子图案的软袋）。

出片后（稳定性 full）抽首 / 中 / 末三帧和标准图比（``clip_check``），只看商品本身。

结果存在项目 ``product["canon"]``；标准图是项目目录里的一个文件（上传的那张，或
合成的 ``canon-N.*``）。旧项目、开关关着时没有这个键，一切照旧。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import ecom_video_provider as provider
from .config import Settings
from .ecom_video_provider import EcomVideoError

logger = logging.getLogger(__name__)

FRONT, DETAIL, BACK, MULTI, IN_USE, PACKAGE, OTHER = (
    "front",
    "detail",
    "back",
    "multi",
    "in_use",
    "package",
    "other",
)
KINDS = (FRONT, DETAIL, BACK, MULTI, IN_USE, PACKAGE, OTHER)
# 不送进生图的图：别的配色、整箱、背面、外包装（会把颜色和版式带歪）
DROP = frozenset({BACK, MULTI, PACKAGE})
PASS_SCORE = 7  # 合格正面图的分数线（满分 10）
MAX_REDOS = 1  # 合成的标准图用户说不像，最多重出 1 次
# 合成标准图被图片通道以「审核」拒绝：同一提示词原样再发 1 次（和首帧一样，不改写），
# 隔这么多秒；通道偶发的 477 再发常能过（12-05 第二轮小样柠檬茶就是这样）
MAKE_RETRY_WAIT = 6.0
AUTO, PENDING, CONFIRMED = "auto", "pending", "confirmed"
UPLOAD, MADE = "upload", "made"
HINT = "建议补一张单件正面图：只拍一件商品，完整入镜，正面朝向镜头。"
STABILITY = ("canon", "full")

CANON_SYSTEM = """你在帮电商卖家挑一张「标准图」：后面视频里每一个画面的商品都照这张图画。用户上传的商品图按顺序编号。只输出一个 JSON 对象，不要解释：
{"images": [{"kind": "front|detail|back|multi|in_use|package|other", "single": true或false, "complete": true或false, "front": true或false, "score": 0到10的整数, "note": "一句话：这张图拍的是什么"}], "soft_pack": true或false, "shape": "wide|tall|square", "look": "这件商品的外观要点，60 字以内：主体形状、配色和分布、品牌标志的位置、最容易画错的部件（例如盖子、浮雕、提手）是什么样子", "kit": "一句话或空串", "part": 图的编号或 null}
- images：一张图一项，顺序和图片一致。
- kind：front 单件商品的正面图（白底图、主图、实拍都算）；detail 只拍了商品的一部分（局部、特写、打开的盖子、纹理、材质）；back 背面、侧面、成分表或条码那一面；multi 画面里有不止一件商品，或者有不同颜色、不同款式的同类商品（整箱、两件并排、套装、多配色）；in_use 商品正在用、用出来的效果，商品不是画面主体；package 商品外面另外的包装盒或袋子（不是商品本身）；other 都不是。
- single：画面里是不是只有一件商品。complete：这件商品是不是整个都在画面里，边缘没有被裁掉。front：是不是正面朝向镜头（看得到品牌标志的那一面）。
- score：这张图当标准图合不合适。只有 single、complete、front 都是 true 才能给 7 分以上；越清楚、越正、背景越干净分越高。
- soft_pack：商品本身就是一个软包装（湿巾包、零食袋、面膜袋、洗衣凝珠袋这类，包装就是商品），没有另外可以打开的盒子。
- shape：商品正面的形状，横长写 wide，竖长写 tall，差不多方写 square。
- look：只写看得见的，不猜成分和功效。
- kit：商品除了主体之外还有单独的部件（例如盒子里装着一个个独立的小袋、一套里另外的配件），一句话写这个部件长什么样（形状、颜色、上面的图案）；没有单独的部件写空串。主体本身的盖子、提手不算。
- part：kit 不是空串时，写最能看清这个部件的那张图的编号（从 1 开始，可以是整套摆在一起的那张）；没有写 null。"""  # noqa: E501

MAKE_PROMPT = (
    "根据参考图，画一张这件商品的电商白底标准图：只有一件商品，整件完整入镜，"
    "四条边都留出明显的白边，正面正对镜头，纯白背景，柔和均匀的棚拍光，清晰锐利。"
    "商品的外形、比例、颜色、材质、品牌标志、包装上的文字和图案都和参考图一致，"
    "不改写、不增删任何文字和图案；参考图里有多件或多种颜色时，只画最常见、"
    "最完整的那一款。不要手、不要道具、不要阴影以外的任何东西，不要额外的文字和水印。"
)


def enabled(level: Any) -> bool:
    return str(level or "") in STABILITY


def canon_of(product: dict[str, Any] | None) -> dict[str, Any] | None:
    found = (product or {}).get("canon")
    return found if isinstance(found, dict) and found.get("standard") else None


def _bool(value: Any) -> bool:
    return value is True


def read_answer(raw: dict[str, Any], count: int) -> list[dict[str, Any]]:
    """看图回答 → 每张图一项（数量不够的补成 other、0 分）。"""
    answer = raw.get("images")
    items: list[Any] = answer if isinstance(answer, list) else []
    found: list[dict[str, Any]] = []
    for index in range(count):
        item = items[index] if index < len(items) else {}
        item = item if isinstance(item, dict) else {}
        kind = str(item.get("kind") or "").strip().lower()
        try:
            score = max(0, min(10, int(item.get("score") or 0)))
        except (TypeError, ValueError):
            score = 0
        found.append(
            {
                "kind": kind if kind in KINDS else OTHER,
                "single": _bool(item.get("single")),
                "complete": _bool(item.get("complete")),
                "front": _bool(item.get("front")),
                "score": score,
                "note": str(item.get("note") or "")[:60],
            }
        )
    return found


def qualified(item: dict[str, Any]) -> bool:
    """能当标准图：单件、完整、正面，分数过线。"""
    return (
        item["kind"] == FRONT
        and item["single"]
        and item["complete"]
        and item["front"]
        and item["score"] >= PASS_SCORE
    )


def choose(names: list[str], items: list[dict[str, Any]]) -> str | None:
    """挑标准图：合格的里面分最高的（同分取先传的）；没有合格的返回 None。"""
    best: tuple[int, int] | None = None
    chosen: str | None = None
    for index, (name, item) in enumerate(zip(names, items, strict=True)):
        if not qualified(item):
            continue
        rank = (item["score"], -index)
        if best is None or rank > best:
            best, chosen = rank, name
    return chosen


def look(settings: Settings, images: list[Path]) -> dict[str, Any]:
    """看一次商品图。看图服务不可用照常抛出（写稿失败，可以重试）。"""
    text = f"一共 {len(images)} 张商品图，按附图顺序判断。"
    answer = provider.chat(settings, CANON_SYSTEM, text, images)
    try:
        raw = provider.parse_json(answer)
    except EcomVideoError:
        raw = {}
    shape = str(raw.get("shape") or "").strip().lower()
    kit = str(raw.get("kit") or "").strip()[:60]
    try:
        part = int(raw.get("part") or 0) if kit else 0
    except (TypeError, ValueError):
        part = 0
    return {
        "items": read_answer(raw, len(images)),
        "soft_pack": raw.get("soft_pack") is True,
        "shape": shape if shape in ("wide", "tall", "square") else "tall",
        "look": str(raw.get("look") or "").strip()[:120],
        "kit": kit,
        "part": part if 1 <= part <= len(images) else 0,
    }


def make_refs(names: list[str], items: list[dict[str, Any]]) -> list[str]:
    """合成标准图带哪些上传图：先单件的（分高的在前），再别的；背面、外包装不带；
    最多 ``storyboard_image`` 能带的张数。"""
    order = sorted(
        range(len(names)),
        key=lambda i: (
            items[i]["kind"] in (BACK, PACKAGE),
            items[i]["kind"] == MULTI,
            -items[i]["score"],
            i,
        ),
    )
    keep = [names[i] for i in order if items[i]["kind"] not in (BACK, PACKAGE)]
    return (keep or names)[: provider.EDIT_REFERENCES]


def make(
    settings: Settings,
    directory: Path,
    refs: list[Path],
    shape: str,
    look_text: str,
    *,
    model: str,
    number: int,
) -> str:
    """合成一张白底标准图，存成 ``canon-N.*``，返回文件名。

    主通道额度不足、忙、连不上时，开了 ``ecom_frame_fallback`` 就改走首帧备用线路
    （12-06 走查：主通道连不上时口播一直卡在「正在写口播稿」）。标准图只存在本地、
    不送去出视频，所以不看视频型号；能切时主通道连不上不再原样重发（``fail_fast``）。
    审核拒绝照旧原样再发 1 次，不切备用。"""
    prompt = MAKE_PROMPT + (f"商品外观要点：{look_text}。" if look_text else "")
    aspect = "16:9" if shape == "wide" else "9:16"
    quick = provider.fallback_on(settings)
    try:
        try:
            data, _hosted = provider.storyboard_image(
                settings, prompt, refs, aspect, model, fail_fast=quick
            )
        except provider.ImageRejected as exc:
            if not exc.final:
                raise
            time.sleep(MAKE_RETRY_WAIT)
            data, _hosted = provider.storyboard_image(
                settings, prompt, refs, aspect, model, fail_fast=quick
            )
    except EcomVideoError as exc:
        if not provider.fallback_ready(settings, exc):
            raise
        data = provider.fallback_image(settings, prompt, refs, aspect)
        logger.warning(
            "ecom canon fallback used dir=%s main_code=%s", directory.name, exc.code
        )
    name = f"canon-{number}{provider.image_suffix(data)}"
    (directory / name).write_bytes(data)
    return name


def prepare(
    settings: Settings,
    directory: Path,
    names: list[str],
    *,
    model: str,
) -> dict[str, Any]:
    """定妆：看图归类挑标准图，没有合格的就合成一张（要用户确认）。返回存进
    ``product["canon"]`` 的东西。"""
    seen = look(settings, [directory / name for name in names])
    items = seen["items"]
    standard = choose(names, items)
    result: dict[str, Any] = {
        "images": [
            {"file": name, **item} for name, item in zip(names, items, strict=True)
        ],
        "soft_pack": seen["soft_pack"],
        "shape": seen["shape"],
        "look": seen["look"],
        "redos": 0,
        "kit": seen["kit"],
        "part": None,
    }
    if seen["part"] and names[seen["part"] - 1] != standard:
        # 多部件商品：看得清部件的那张一起带（整套摆在一起的图也行）
        result["part"] = names[seen["part"] - 1]
    if standard is not None:
        result.update(standard=standard, source=UPLOAD, confirm=AUTO, hint="")
        return result
    refs = [directory / name for name in make_refs(names, items)]
    made = make(
        settings, directory, refs, seen["shape"], seen["look"], model=model, number=1
    )
    result.update(standard=made, source=MADE, confirm=PENDING, hint=HINT)
    return result


def stand_in(names: list[str]) -> dict[str, Any]:
    """模拟通道：不看图，第一张当标准图（开发、测试用）。"""
    return {
        "images": [
            {
                "file": name,
                "kind": OTHER,
                "single": False,
                "complete": False,
                "front": False,
                "score": 0,
                "note": "",
            }
            for name in names
        ],
        "soft_pack": False,
        "shape": "tall",
        "look": "",
        "redos": 0,
        "kit": "",
        "part": None,
        "standard": names[0],
        "source": UPLOAD,
        "confirm": AUTO,
        "hint": "",
    }


def redo(
    settings: Settings, directory: Path, canon: dict[str, Any], *, model: str
) -> dict[str, Any]:
    """用户说合成的标准图不像：重出 1 次（``MAX_REDOS``）。"""
    if canon.get("source") != MADE:
        raise EcomVideoError(
            "ECOM_TALK_CANON_UPLOADED", "标准图是你上传的那张，不用重出。"
        )
    if int(canon.get("redos") or 0) >= MAX_REDOS:
        raise EcomVideoError(
            "ECOM_TALK_CANON_REDOS",
            "标准图已经重出过一次了。可以补传一张单件正面图再建项目。",
        )
    items = [dict(item) for item in canon.get("images") or []]
    names = [str(item["file"]) for item in items]
    refs = [directory / name for name in make_refs(names, items)]
    made = make(
        settings,
        directory,
        refs,
        str(canon.get("shape") or "tall"),
        str(canon.get("look") or ""),
        model=model,
        number=int(canon.get("redos") or 0) + 2,
    )
    return {
        **canon,
        "standard": made,
        "redos": int(canon.get("redos") or 0) + 1,
        "confirm": PENDING,
    }


def frame_products(
    product: dict[str, Any] | None, directory: Path
) -> list[Path] | None:
    """出首帧、核对用的商品图：标准图，多部件商品再加一张部件图。没定妆（旧项目、
    开关关着）返回 None，调用方照原来的取法。"""
    canon = canon_of(product)
    if canon is None:
        return None
    files = [str(canon["standard"])]
    if canon.get("part") and canon["part"] != canon["standard"]:
        files.append(str(canon["part"]))
    return [directory / name for name in files]


def write_images(product: dict[str, Any] | None, directory: Path) -> list[Path] | None:
    """写稿认品类时看的图：标准图在前，再加局部细节和用起来的图（背面、整箱、
    多配色、外包装不给）。没定妆返回 None。"""
    canon = canon_of(product)
    if canon is None:
        return None
    first = frame_products(product, directory) or []
    rest = [
        directory / str(item["file"])
        for item in canon.get("images") or []
        if item.get("kind") not in DROP
        and item.get("file") not in (canon["standard"], canon.get("part"))
    ]
    return [*first, *rest]


def unbox_allowed(product: dict[str, Any] | None) -> bool:
    """有包装照时要不要从开箱开始：定妆认出是软包装（包装就是商品）就不开箱。"""
    canon = canon_of(product)
    return not (canon is not None and canon.get("soft_pack"))


def waiting(product: dict[str, Any] | None) -> bool:
    """合成的标准图还等用户确认（确认前不能生成）。"""
    canon = canon_of(product)
    return canon is not None and canon.get("confirm") == PENDING


# 页面上每张图一句为什么没用上
UNUSED_WHY = {
    BACK: "背面或侧面",
    MULTI: "不止一件或有别的颜色",
    PACKAGE: "外包装",
}


def public(product: dict[str, Any] | None) -> dict[str, Any] | None:
    """给页面看的：标准图文件名、是不是合成的、要不要确认、提示语、还能不能重出、
    部件图、没用上的图（为什么没用上）。"""
    canon = canon_of(product)
    if canon is None:
        return None
    part = canon.get("part") or None
    return {
        "standard": canon["standard"],
        "source": canon.get("source"),
        "confirm": canon.get("confirm"),
        "hint": canon.get("hint") or "",
        "can_redo": canon.get("source") == MADE
        and int(canon.get("redos") or 0) < MAX_REDOS,
        "part": part,
        "kit": str(canon.get("kit") or ""),
        "dropped": [
            item["file"]
            for item in canon.get("images") or []
            if item.get("kind") in DROP and item.get("file") != part
        ],
        "unused": [
            {"file": item["file"], "why": UNUSED_WHY[item["kind"]]}
            for item in canon.get("images") or []
            if item.get("kind") in DROP and item.get("file") != part
        ],
    }


# ------------------------------------------------------------ 视频抽帧核对（full）
# 12-05 用户定：出片后抽首 / 中 / 末三帧和标准图比，不一致就自动重出 1 次（同一笔
# 预扣），还不过就标记，让用户决定要不要「跳过这一镜」。只看商品本身，不看手和道具。
# 12-05 第三轮放宽成两级：大变（品牌字或主要文字变了或认不出、主色变了、外形或包装
# 类型换了、关键部件少了或多了、换了商品）才不过、重出；小变（浮雕或图案细节、小字
# 模糊、光影反光、部件角度）算过，只记一笔。总控验收时收紧一处：某个部件的颜色或材质
# 变了（单色浮雕变成彩色图案、白盖变彩盖、哑光变亮面印刷）算大变「部件变色」；同色
# 浮雕的形状细节（多了嘴、凸片、表情变了）仍算小变。

CLIP_SYSTEM = """你是电商视频的核对员，只核对视频里的商品本身有没有变样。你会看到：先是这件商品的标准图（可能还有一张部件图），最后 3 张是同一段视频的开头、中间、结尾三帧。只输出一个 JSON 对象，不要解释：
{"changes": [{"frame": 1, "type": "种类", "what": "一句话：哪里变成了什么"}], "note": "一句话总结；没有变化写「无」"}
changes 列出商品本身每一处和标准图不一样的地方，没有就是空数组。type 只能是下面 10 种之一：
【大变】商品变成了别的样子：
- 品牌字：品牌名或包装正面最大的那几个主要文字被改成别的字、乱码，或者应该看得清却糊得认不出（那一面朝着镜头、没被挡住、在画面里不算太小）。
- 主色：商品主体的主要颜色换了（例如绿白配色变成蓝白、白瓶变成黄瓶）。部件或图案上一小块的颜色不算主色。
- 外形：整体外形、比例或包装类型换了（软包变成盒子、方瓶变成圆瓶、高矮胖瘦明显不同）。
- 部件数量：关键部件整个少了或多了一个（盖子、翻盖、泵头、提手、吸管、喷头）。
- 部件变色：某个部件的颜色或材质变了，普通人一眼看得出（单色浮雕变成彩色图案、白盖变成彩色盖、哑光变成亮面印刷）。
- 换了商品：已经是另一件商品。
【小变】商品还是这件，细节有出入：
- 浮雕图案：浮雕、图案、表情、花纹在原来的颜色和材质下，形状细节变了（例如同色浮雕的脸多了嘴巴、表情变了、浮雕变平）。上了别的颜色、变成彩色印刷的不算这一种，算「部件变色」。
- 小字：规格、容量、成分这类小字模糊、变了，或多了一处小标识。
- 光影：反光、阴影、明暗，或光线让颜色看起来不同。
- 部件角度：盖子、部件的角度、开合、朝向不同；小凸片、卡扣、贴标这类小结构的样子变了或多了少了。
规则：
- 不看手、手指、道具、背景、桌面、拍摄角度、远近；商品被手挡住、只拍到一部分、背对镜头、太小看不清，都不算变化，不写。
- 商品正常用起来不算变化：盖子掀开、袋口撕开、抽出一张、挤出一点、倒出来、冲好了，只比商品本身。
- 同一处变化在几帧里都有，只写一条（写最清楚的那一帧）。
- 拿不准算哪一种时，选最贴近的那一种，不要因为拿不准就往大里写。"""  # noqa: E501
CLIP_BIG = frozenset({"品牌字", "主色", "外形", "部件数量", "部件变色", "换了商品"})
CLIP_SMALL = frozenset({"浮雕图案", "小字", "光影", "部件角度"})


@dataclass(frozen=True)
class ClipVerdict:
    """视频核对的结论：``big`` 大变（不过，要重出）的一句话；``small`` 小变（算过，
    记一笔）的一句话；都没有是空串。"""

    big: str = ""
    small: str = ""


def clip_verdict(raw: dict[str, Any]) -> ClipVerdict:
    """看图回答 → 两级结论。认不出的种类按小变（只记一笔）。"""
    changes = raw.get("changes")
    big: list[str] = []
    small: list[str] = []
    for item in changes if isinstance(changes, list) else []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type") or "").strip()
        what = str(item.get("what") or "").strip() or kind
        frame = item.get("frame")
        text = f"第{frame}帧{what}" if isinstance(frame, int) else what
        (big if kind in CLIP_BIG else small).append(f"{kind}：{text}" if kind else text)
    return ClipVerdict(big="；".join(big)[:80], small="；".join(small)[:80])


def clip_check(
    settings: Settings, standards: list[Path], frames: list[Path], note: str = ""
) -> ClipVerdict:
    """一次看图：视频的三帧里商品和标准图比有没有变样，分大变、小变。``note``：多给
    的一句（消耗品拆开后的样子不算变样，``ecom_talk_use.check_note``）。看图失败不拦
    （返回没有变化）。"""
    try:
        answer = provider.chat(
            settings,
            CLIP_SYSTEM,
            f"前 {len(standards[:2])} 张是商品的标准图，"
            f"后 {len(frames)} 张是视频的开头、中间、结尾。" + note,
            [*standards[:2], *frames],
        )
        raw = provider.parse_json(answer)
    except EcomVideoError:
        return ClipVerdict()
    return clip_verdict(raw)
