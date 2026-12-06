"""电商视频各功能的规则表：同一条流程，按功能 id 换一套规则。

桌拍带货（``desk``，12-04 起代替手持讲解，旧的手持讲解项目仍按 ``handheld``）、
手持讲解（``handheld``）、穿搭上身（``wear``）和口播带货（``koubo``）走的是同一条流程、同一套接口、编排和
扣费（``ecom_talk_script.write_script`` / ``ecom_talk_flow``）；不同的只有这里登记的
这些：怎么认品类、取什么场景、写稿的提示词和规格检查、首帧和出视频的提示词。
新功能 = 在这里再登记一份规则，不复制流程。

手持讲解的规则就是 ``ecom_talk_script`` 里原来那些函数，这里只做转接（调用时才取
模块属性，测试里打桩照常生效）；穿搭上身的在 ``ecom_talk_wear``。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from . import ecom_library as library_data
from . import ecom_talk_canon as canon_kit
from . import ecom_talk_desk as desk
from . import ecom_talk_koubo as koubo
from . import ecom_talk_refs as refs_kit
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
    # ---- 以下几项只有「人对镜头说话」的功能（口播带货）用，别的功能保持默认 ----
    # 这一镜的片段至少要多长（给的是这一镜配音的时长）；默认就是配音的时长
    clip_need: Callable[[dict[str, Any], int, float], float] = (
        lambda _script, _index, need: need
    )
    # 片段里留给配音的秒数 → 这一镜配音最长多长（``clip_need`` 反过来）
    voice_limit: Callable[[dict[str, Any], int, float], float] = (
        lambda _script, _index, room: room
    )
    # 配音校语速时的目标总长；默认是用户选的成片时长
    voice_target: Callable[[dict[str, Any], float], float] = lambda _script, target: (
        target
    )
    # 首帧出图后看一次（稿子、第几镜、商品图、刚出的图）：有问题返回一句话，
    # 带进提示词重出；没问题返回空串。None = 不看
    frame_check: (
        Callable[[Settings, dict[str, Any], int, list[Path], Path], str] | None
    ) = None
    # 核对没过最多重出几次（桌拍 1 次）
    frame_redos: int = 2
    # 这一镜的首帧拿哪一镜对齐、并等那一镜出好：(稿子, 第几镜) → 第几镜（第 1 镜
    # 返回 None）。桌拍：前面最近一个状态变了的镜头。None = 第 1 镜好了其余一起出，
    # 都拿第 1 镜对齐
    frame_anchor: Callable[[dict[str, Any], int], int | None] | None = None
    # 合成前换声音：照片段里实际的人声重排配音和每镜的长度（稿子、各镜片段、
    # 配音通道的音色）→ ``ecom_talk_dub.Retimed``。None = 配音照配好的时间放
    dub: Callable[[Settings, Path, dict[str, Any], list[Path], str], Any] | None = None
    # 成片后在某一镜上给用户的一句提示（这一镜的记录、首帧是不是没过核对）；
    # 没有要说的返回空串。None = 这个功能没有这种提示
    shot_note: Callable[[dict[str, Any], bool], str] | None = None
    # ---- 以下两项只有收用户参考图（人物照、场景照，见 ``ecom_talk_refs``）的功能登记；
    # 登记了 ``frame_refs`` 的功能，建项目接口才收 ``roles`` ----
    # 写稿前看一次用户给的参考图：(设置, 认品类的结果, 参考图) → 并进认品类结果的东西
    look: Callable[[Settings, Found, dict[str, list[Path]]], dict[str, Any]] | None = (
        None
    )
    # 出首帧时参考图怎么带、提示词前面怎么说明每张图是什么：(提示词, 商品图,
    # 用户给的参考图, 另一个镜头的首帧或 None) → (提示词, 参考图)
    frame_refs: (
        Callable[
            [str, list[Path], dict[str, list[Path]], Path | None],
            tuple[str, list[Path]],
        ]
        | None
    ) = None
    # ---- 「口型精修」（可选，用户开了才做；现在只有口播带货登记） ----
    # 合成前把人物镜头的片段交给视频数字人按配音重画嘴部：(设置, 项目目录, 稿子,
    # 各镜片段) → (每镜换用的片段或 None, 这次新做成几镜)
    refine: (
        Callable[
            [Settings, Path, dict[str, Any], list[Path]],
            tuple[list[Path | None], int],
        ]
        | None
    ) = None
    # 开精修多花多少：(稿子, 只算这几镜或 None=全部) → {"credits", "shots", "minutes"}
    refine_quote: (
        Callable[[dict[str, Any], list[int] | None], dict[str, int]] | None
    ) = None
    # 哪几个人物镜头的片段已经精修过、结果还在：(项目目录, 稿子, 各镜片段或 None) →
    # 镜头序号。单镜重做时用它算这次合成要补扣几镜
    refine_cached: (
        Callable[[Path, dict[str, Any], list[Path | None]], list[int]] | None
    ) = None
    # 自己的话术组合（桌拍：按 desk_scripts.json 的品类组权重抽）：
    # (话术库, 品类, 商品, 最近几条稿子, seed, 这一轮被否掉的组合) → 组合；
    # 和 (话术库, 组合, 最近几条稿子) → (【这一条的写法】, 引用的样本原句)。
    # 不设就用 ``ecom_talk_script`` 按 E5 话术分布抽的那套
    choose_combo: (
        Callable[
            [
                Library,
                str,
                dict[str, Any],
                list[dict[str, Any]],
                str,
                list[dict[str, Any]],
            ],
            dict[str, Any],
        ]
        | None
    ) = None
    combo_brief: (
        Callable[[Library, dict[str, Any], list[dict[str, Any]]], tuple[str, list[str]]]
        | None
    ) = None
    # 建项目时这个功能收哪几种参考图（``ecom_talk_refs`` 的角色，商品图以外的）
    ref_roles: tuple[str, ...] = (refs_kit.PERSON, refs_kit.SCENE)
    # 成片顶部标题条的几行（稿子、项目设置）；空 = 不加。只有桌拍带货有
    title_rows: Callable[[dict[str, Any], dict[str, Any]], list[str]] = (
        lambda _script, _settings: []
    )
    # 尺子里「语速」一项的合理范围（字每秒）
    ruler_rate: tuple[float, float] = (5.0, 6.5)
    # 可选的成片时长（秒），第一个是默认；``about``：页面上写「约 N 秒」
    seconds: tuple[int, ...] = (30,)
    about: bool = False
    # ---- 稳定性改动（12-05，``ecom_talk_canon``；只有项目设置里 ``stability`` 是 full
    # 的桌拍 / 口播用，见 ``of``） ----
    # 写完稿、建镜头之前改一遍稿子（桌拍：同一个状态相邻的两镜并成一个生成镜头）
    merge: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    # 合成时一个镜头切成几个画面：(稿子, 第几镜) → [(从这一镜的第几句开始, 放大倍数,
    # 中心 x, 中心 y)]，空 = 不切（整镜一个画面）
    cuts: (
        Callable[[dict[str, Any], int], list[tuple[int, float, float, float]]] | None
    ) = None
    # 合成时这一镜原画面里从哪个高度往下不能压字幕（口播桌上的商品）：(稿子, 第几镜)
    # → 高度比例或 None（字幕照常），见 ``gen_compose.Clip.clear_from``
    caption_clear: Callable[[dict[str, Any], int], float | None] | None = None
    # 出片后抽首 / 中 / 末三帧和标准图比，商品变了样自动重出 1 次，还不过就标记
    # （``ecom_talk_flow.clip_problem``；12-05 用户定，稳定性 full）
    check_clip: bool = False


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
    look=lambda settings, found, refs: refs_kit.look(settings, found, refs),
    frame_refs=wear.frame_refs,
)

KOUBO = FeatureRules(
    id=koubo.FEATURE,
    title=koubo.FEATURE_TITLE,
    summary=koubo.SUMMARY,
    options=koubo.options,
    context=koubo.context,
    identify=lambda settings, library, product, images: scripts.identify(
        settings, library, product, images
    ),
    known=koubo.known,
    pick_scene=koubo.pick_scene,
    general_combo=lambda _library: False,
    guides=lambda: scripts.GUIDES,
    examples=lambda _library, _category, _combo, _used: [],
    system_prompt=koubo.system_prompt,
    user_text=koubo.user_text,
    problems=koubo.script_problems,
    extras=koubo.extras,
    product_extras=koubo.product_extras,
    frame_prompt=koubo.frame_prompt,
    beat_prompt=koubo.beat_prompt,
    follow=lambda: koubo.FOLLOW,
    first_follows_peer=True,
    clip_need=koubo.clip_need,
    voice_limit=koubo.voice_limit,
    voice_target=koubo.voice_target,
    frame_check=lambda settings, script, index, products, frame: koubo.frame_check(
        settings, script, index, products, frame
    ),
    dub=lambda settings, directory, script, clips, voice: koubo.dub(
        settings, directory, script, clips, voice
    ),
    shot_note=koubo.shot_note,
    # 用户的人物照（或从「我的形象」「固定形象」里选的）、场景照（ecom_talk_refs）
    look=lambda settings, found, refs: refs_kit.look(settings, found, refs),
    frame_refs=koubo.frame_refs,
    refine=lambda settings, directory, script, clips: koubo.refine(
        settings, directory, script, clips
    ),
    refine_quote=koubo.lip_quote,
    refine_cached=koubo.lip_cached,
    ruler_rate=koubo.RULER_RATE,
    seconds=koubo.SECONDS,
    about=True,
)

DESK = FeatureRules(
    id=desk.FEATURE,
    title=desk.FEATURE_TITLE,
    summary=desk.SUMMARY,
    options=desk.options,
    context=desk.context,
    identify=lambda settings, library, product, images: desk.identify(
        settings, library, product, images
    ),
    known=desk.known,
    pick_scene=lambda library, category, taken, skip, _found: scripts.pick_scene(
        library, category, taken, skip
    ),
    general_combo=lambda _library: False,
    guides=lambda: scripts.GUIDES,
    examples=lambda library, category, combo, used: library_data.pick_examples(
        library, category, None, combo, used, k=2
    ),
    system_prompt=desk.system_prompt,
    user_text=desk.user_text,
    problems=desk.script_problems,
    extras=desk.extras,
    product_extras=desk.product_extras,
    frame_prompt=desk.frame_prompt,
    beat_prompt=desk.beat_prompt,
    follow=lambda: desk.FOLLOW,
    first_follows_peer=False,
    voice_target=desk.voice_target,
    clip_need=desk.clip_need,  # 只对稳定性 full 并过的镜头起作用
    frame_check=lambda settings, script, index, products, frame: desk.frame_check(
        settings, script, index, products, frame
    ),
    frame_redos=desk.FRAME_REDOS,
    frame_anchor=desk.frame_anchor,
    shot_note=desk.shot_note,
    look=desk.look,
    frame_refs=desk.frame_refs,
    ref_roles=(refs_kit.PACKAGE,),
    choose_combo=desk.choose_combo,
    combo_brief=desk.combo_brief,
    title_rows=desk.title_rows,
    seconds=desk.SECONDS,
)

# 手持讲解、功能演示、开箱三个入口合成了桌拍带货（12-04）：新项目都走桌拍带货；
# 手持讲解的规则留着，旧项目照常打开、续做
RULES: dict[str, FeatureRules] = {
    DESK.id: DESK,
    HANDHELD.id: HANDHELD,
    WEAR.id: WEAR,
    KOUBO.id: KOUBO,
}


def get(feature: str | None) -> FeatureRules:
    """功能 id → 规则。不认识的 id（旧项目没存 feature）按手持讲解。"""
    return RULES.get(str(feature or ""), HANDHELD)


# 稳定性改动（12-05 小样，``Settings.ecom_talk_stability``，默认关）：只有建项目时开关
# 开着、记了 ``settings["stability"]`` 的桌拍 / 口播项目换用这几份规则；旧项目照旧。
# canon = 只加商品定妆（首帧参考和核对只认标准图，见 ``ecom_talk_canon``；核对没过
# 最多重出 1 次）；full = 定妆 + 母版 + 少生成多裁切
STABLE: dict[tuple[str, str], FeatureRules] = {
    (DESK.id, "canon"): replace(DESK, frame_redos=1),
    (KOUBO.id, "canon"): replace(KOUBO, frame_redos=1),
    (DESK.id, "full"): replace(
        DESK,
        frame_redos=1,
        merge=desk.merge,
        cuts=desk.cuts,
        check_clip=True,
        system_prompt=desk.full_system_prompt,
        problems=desk.full_script_problems,
        extras=desk.full_extras,  # 记消耗品种类 use（第三轮按品类放开）
    ),
    (KOUBO.id, "full"): replace(
        KOUBO,
        frame_redos=1,
        seconds=koubo.FULL_SECONDS,
        cuts=koubo.cuts,
        caption_clear=koubo.caption_clear,
        check_clip=True,
    ),
}


def stable_level(settings_json: dict[str, Any] | None) -> str:
    """项目记下的稳定性档位（没有 = 空串，旧项目）。"""
    level = str((settings_json or {}).get("stability") or "")
    return level if canon_kit.enabled(level) else ""


def rules_for(feature: str | None, level: str = "") -> FeatureRules:
    """功能 id + 稳定性档位 → 规则（建项目时还没有项目设置，用这个）。"""
    rules = get(feature)
    return STABLE.get((rules.id, level), rules)


def of(settings_json: dict[str, Any] | None) -> FeatureRules:
    """项目的 ``settings`` → 它的规则。记了 ``stability`` 的桌拍 / 口播换用
    ``STABLE`` 里的那一份。"""
    return rules_for((settings_json or {}).get("feature"), stable_level(settings_json))


# 用户另外给的参考图（人物照、场景照）：通用的那套在 ``ecom_talk_refs``
REF_FILES = refs_kit.REF_FILES
refs_of = refs_kit.refs_of
