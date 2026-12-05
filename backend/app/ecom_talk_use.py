"""少碰商品按品类放开（桌拍 / 口播稳定性 full，12-05 第三轮用户定）。

第二轮「少碰商品」对所有商品一刀切：手不撕、不掀、不碰，柠檬茶因此丢了拆袋冲泡的
演示。用户定：消耗品允许使用动作——

* 冲饮 / 食品（``FOOD``）：拆袋、倒出、冲泡；
* 湿巾 / 纸品（``WIPES``）：开盖、抽一张；
* 护肤 / 个护（``SKIN``）：开盖、挤出、涂抹。

展示类商品（电子、容器、服饰配件等）仍按「少碰」。拆开以后的样子（开了盖、撕开的
袋）核对时不算走样，只比商品本身。

品类判断沿用现有品类组（桌拍话术表 ``desk_scripts.json``）：「吃喝冲泡」组是食品，
「抹涂试色」组是护肤个护；湿巾纸品在品类表里没有单独的品类（多落在母婴用品、清洁
用品、家居日用收纳），按商品名认。都没认出来按展示类（空串）。
"""

from __future__ import annotations

import re
from typing import Any

FOOD, WIPES, SKIN = "food", "wipes", "skin"
# 桌拍话术表的「吃喝冲泡」「抹涂试色」两组（个护电器在「电器数码」组，按展示类）
FOOD_CATEGORIES = frozenset({"饮料冲调", "生鲜速食", "零食", "保健品"})
SKIN_CATEGORIES = frozenset({"彩妆", "面部护肤", "身体护理", "洗护发", "香水香氛"})
WIPES_NAME = re.compile(
    r"湿巾|湿纸巾|纸巾|抽纸|卷纸|面巾纸|棉柔巾|洗脸巾|厨房纸|擦手纸"
)

LABEL = {FOOD: "冲饮食品", WIPES: "湿巾纸品", SKIN: "护肤个护"}
ACTIONS = {FOOD: "拆袋、倒出、冲泡", WIPES: "开盖、抽一张", SKIN: "开盖、挤出、涂抹"}
# 口播稿子检查里「视频模型做不好、一律不写」的动作，这一类商品在不出脸镜头里可以写
ALLOWED_WORDS = {
    FOOD: frozenset({"拆开", "撕开", "倒出", "撕"}),
    WIPES: frozenset({"开盖", "打开盖", "掀开", "掀"}),
    SKIN: frozenset({"开盖", "打开盖", "挤出"}),
}
# 拆开以后的样子：核对时不算走样
OPENED = {
    FOOD: "小袋撕开、粉或料倒进杯里、冲好的饮品",
    WIPES: "盖子掀开、抽出来的一张",
    SKIN: "盖子打开、挤出来的一点、涂开的一层",
}


def kind_of(category: str, name: str = "") -> str:
    """品类 + 商品名 → 消耗品的种类（``FOOD`` / ``WIPES`` / ``SKIN``）；
    展示类返回空串。"""
    if category in FOOD_CATEGORIES:
        return FOOD
    if WIPES_NAME.search(name or ""):
        return WIPES
    if category in SKIN_CATEGORIES:
        return SKIN
    return ""


def kind_of_found(found: dict[str, Any]) -> str:
    """写稿时的认品类结果（带 ``product``）→ 种类。"""
    product = found.get("product") or {}
    return kind_of(str(found.get("category") or ""), str(product.get("name") or ""))


def of_script(script: dict[str, Any]) -> str:
    """稿子上记的种类（第三轮起 full 档写稿时记 ``use``；之前的稿子没有 = 展示类）。"""
    value = str(script.get("use") or "")
    return value if value in LABEL else ""


def allowed(kind: str, word: str) -> bool:
    """这个「做不好的动作」词，这一类商品在不出脸镜头里能不能写。"""
    return word in ALLOWED_WORDS.get(kind, frozenset())


def check_note(kind: str) -> str:
    """视频 / 首帧核对时多给的一句：拆开以后的样子不算走样。展示类返回空串。"""
    if kind not in LABEL:
        return ""
    return (
        f"这件商品是{LABEL[kind]}，允许被用起来（{ACTIONS[kind]}）："
        f"{OPENED[kind]}这些用起来的样子不算变样，只比商品本身（包装、瓶身、盒子）。"
    )
