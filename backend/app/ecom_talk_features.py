"""电商视频各功能的规则表：同一条流程，按功能 id 换一套规则。

手持讲解（``handheld``）和穿搭上身（``wear``）走的是同一条流程、同一套接口、编排和
扣费（``ecom_talk_script.write_script`` / ``ecom_talk_flow``）；不同的只有这里登记的
这些：怎么认品类、取什么场景、写稿的提示词和规格检查、首帧和出视频的提示词。
新功能 = 在这里再登记一份规则，不复制流程。

手持讲解的规则就是 ``ecom_talk_script`` 里原来那些函数，这里只做转接（调用时才取
模块属性，测试里打桩照常生效）；穿搭上身的在 ``ecom_talk_wear``。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import ecom_library as library_data
from . import ecom_talk_script as scripts
from . import ecom_talk_wear as wear
from .config import Settings
from .ecom_library import Library

Found = dict[str, Any]  # 认品类的结果 + 这个功能的设置（+ product），写稿各步共用


@dataclass(frozen=True)
class FeatureRules:
    id: str
    title: str
    summary: str
    # 建项目时这个功能多存的设置（不合法抛 ValueError，中文原因）
    options: Callable[..., dict[str, Any]]
    # 写稿时从项目设置里带上的东西
    context: Callable[[dict[str, Any]], dict[str, Any]]
    identify: Callable[[Settings, Library, dict[str, Any], list[Path]], Found]
    # 上一次认过的结果（重写时不再看图）；没有返回 None
    known: Callable[[dict[str, Any]], Found | None]
    pick_scene: Callable[[Library, str, list[str], int, Found], dict[str, Any]]
    # 选话术组合时不看品类组的分布（这个功能的样本太少）
    general_combo: Callable[[Library], bool]
    guides: Callable[[], dict[str, dict[str, str]]]
    examples: Callable[[Library, str, dict[str, Any], list[str]], list[dict[str, Any]]]
    system_prompt: Callable[[int, Found], str]
    user_text: Callable[
        [dict[str, Any], str, Found, dict[str, Any], str, list[dict[str, Any]]], str
    ]
    problems: Callable[[dict[str, Any], int, Found], tuple[int, list[str]]]
    # 稿子上多存的字段、商品上多存的字段
    extras: Callable[[dict[str, Any], Found], dict[str, Any]]
    product_extras: Callable[[dict[str, Any]], dict[str, Any]]
    frame_prompt: Callable[[dict[str, Any], int], str]
    beat_prompt: Callable[[dict[str, Any], int, int], str]
    # 带上另一个镜头的首帧做参考时，加在提示词最前面的话
    follow: Callable[[], str]
    # 重出第 1 镜首帧时，要不要带上别的镜头的首帧（画面里有人时要，保持同一个人）
    first_follows_peer: bool
    # 用户改的一条画面说明能不能用（不配音的片子在确认页改）；空串表示可以
    action_problem: Callable[[str], str] = lambda _action: ""


def _no_options(**_ignored: Any) -> dict[str, Any]:
    return {}


def _handheld_known(product: dict[str, Any]) -> Found | None:
    if not product.get("category"):
        return None
    return {
        "category": product["category"],
        "dense_text": bool(product.get("dense_text")),
    }


HANDHELD = FeatureRules(
    id=scripts.FEATURE,
    title=scripts.FEATURE_TITLE,
    summary="不露脸，手拿着商品边展示边讲，像普通人在家随手拍的。",
    options=_no_options,
    context=lambda _settings: {},
    identify=lambda settings, library, product, images: scripts.identify(
        settings, library, product, images
    ),
    known=_handheld_known,
    pick_scene=lambda library, category, taken, skip, _found: scripts.pick_scene(
        library, category, taken, skip
    ),
    general_combo=lambda _library: False,
    guides=lambda: scripts.GUIDES,
    examples=lambda library, category, combo, used: library_data.pick_examples(
        library, category, None, combo, used, k=3
    ),
    system_prompt=lambda target, _found: scripts.system_prompt(target),
    user_text=lambda product, category, found, pick, brief, rows: scripts._user_text(
        product, category, bool(found.get("dense_text")), pick, brief, rows
    ),
    problems=lambda raw, target, _found: scripts.script_problems(raw, target),
    extras=lambda _raw, _found: {},
    product_extras=lambda _script: {},
    frame_prompt=lambda script, index: scripts.frame_prompt(script, index),
    beat_prompt=lambda script, index, seconds: scripts.beat_prompt(
        script, index, seconds
    ),
    follow=lambda: scripts.FOLLOW,
    first_follows_peer=False,
)

WEAR = FeatureRules(
    id=wear.FEATURE,
    title=wear.FEATURE_TITLE,
    summary=wear.SUMMARY,
    options=wear.options,
    context=wear.context,
    identify=lambda settings, library, product, images: wear.identify(
        settings, library, product, images
    ),
    known=wear.known,
    pick_scene=wear.pick_scene,
    general_combo=wear.general_combo,
    guides=lambda: wear.GUIDES,
    examples=wear.examples,
    system_prompt=wear.system_prompt,
    user_text=wear.user_text,
    problems=wear.script_problems,
    extras=wear.extras,
    product_extras=wear.product_extras,
    frame_prompt=wear.frame_prompt,
    beat_prompt=wear.beat_prompt,
    follow=lambda: wear.FOLLOW,
    first_follows_peer=True,
    action_problem=wear.action_problem,
)

RULES: dict[str, FeatureRules] = {HANDHELD.id: HANDHELD, WEAR.id: WEAR}


def get(feature: str | None) -> FeatureRules:
    """功能 id → 规则。不认识的 id（旧项目没存 feature）按手持讲解。"""
    return RULES.get(str(feature or ""), HANDHELD)


def of(settings_json: dict[str, Any] | None) -> FeatureRules:
    """项目的 ``settings`` → 它的规则。"""
    return get((settings_json or {}).get("feature"))
