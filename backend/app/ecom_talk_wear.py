"""穿搭上身的功能规则（电商视频的第二个功能）。

流程和手持讲解是同一条（建项目 → 写稿 → 确认稿 → 配音 → 逐镜首帧 → 逐镜视频 →
合成），这里只放「换掉的那套规则」：认品类时多认一个穿在哪、取适合全身出镜的场景、
写稿提示词和规格检查、首帧和出视频的提示词。做法来自小样 ``ruler/people.py``
（``wear-*`` 三条）：生图以商品图为第一参考出「模特穿着这件衣服」的首帧，第 2 镜起
再带上第 1 镜的首帧保持同一个人；视频只给首帧；配音是画外音，人物不说话。

``ecom_talk_features`` 把这里的函数登记成 ``wear`` 的规则；编排、扣费、接口不在这里。

用户可以另外给一张模特照、一张场景照（项目 ``files`` 里的 ``person_images`` /
``scene_images``，都可选；通用部分在 ``ecom_talk_refs``）。给了模特照：画面里的人
就是这位模特，不再写「虚构的普通人」；给了场景照：场景用它（看图模型先描述一遍），不再从场景池里选，也不能换场景。出首帧时
每张参考图是什么在提示词最前面写清楚（``frame_refs``），模特和场景的原图每一镜都带上。
都没给时和原来完全一样。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import ecom_library as library_data
from . import ecom_talk_refs as refs_kit
from . import ecom_talk_script as scripts
from . import ecom_video_provider as provider
from .config import Settings
from .ecom_library import Library
from .ecom_video_provider import EcomVideoError

FEATURE = "wear"
FEATURE_TITLE = "穿搭上身"
SUMMARY = "模特把衣服或鞋穿上身展示，全程画外音讲解。"

# 这件商品穿戴在哪：决定镜头怎么取景（鞋只拍小腿以下）
SHOES = "鞋"
LOWER = "下装"
BAG = "包"
ACCESSORY = "配饰"
OTHER_PART = "其他"
PARTS = ("上装", LOWER, "连体或套装", SHOES, BAG, ACCESSORY, OTHER_PART)
DEFAULT_PART = "上装"

GENDERS = {"female": "女", "male": "男"}
DEFAULT_GENDER = "female"

KINDS = ("全身亮相", "细节特写", "侧身走动", "正面收尾")
SCALES = ("全景", "特写", "全景", "中景")
SHOE_KINDS = ("上脚亮相", "细节特写", "侧面走动", "正面收尾")
SHOE_SCALES = ("近景", "特写", "中景", "近景")

FIT_NOTE = "这个功能适合衣服、鞋、包这类穿戴的商品，这件商品看起来不是，效果可能不好。"

TAGS = "亮相|面料或材质特写|细节特写|上手摸或整理|侧身展示|走动展示|回正定格"

# 服饰样本少于这个数时，话术组合不按品类组的分布加权、范例也不取（退回通用规则）
MIN_GROUP_SAMPLES = 10
MIN_EXAMPLES = 3
GROUP = "靠穿上身"

IDENTIFY_SYSTEM = """你在给电商商品归品类，并判断它穿戴在身上的哪里。看商品名、卖点和商品图，只输出一个 JSON 对象，不要解释：
{"category": "从给出的品类里选最接近的一个，都不合适就写「其他」", "part": "上装|下装|连体或套装|鞋|包|配饰|其他"}
part：上衣、外套、开衫、衬衫、卫衣写「上装」；裤子、半身裙写「下装」；连衣裙、连体裤、成套的衣服写「连体或套装」；各种鞋写「鞋」；背的、拎的包写「包」；帽子、围巾、腰带、首饰写「配饰」；不是穿戴在身上的东西（杯子、护肤品、数码产品、食品等）写「其他」。"""  # noqa: E501


def is_shoes(data: dict[str, Any]) -> bool:
    return data.get("part") == SHOES


def layout(data: dict[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(每镜的用途, 每镜的景别)。镜头设计是固定的，不让模型自己排。"""
    return (SHOE_KINDS, SHOE_SCALES) if is_shoes(data) else (KINDS, SCALES)


def _gender(data: dict[str, Any]) -> str:
    return GENDERS.get(str(data.get("gender") or ""), GENDERS[DEFAULT_GENDER])


# 用户给的人物（模特）照、场景照：通用的那套在 ``ecom_talk_refs``，这里只用它
MODEL, SCENE = refs_kit.PERSON, refs_kit.SCENE
_has = refs_kit.has


NARRATION = {"": True, "on": True, "off": False}


def options(
    *, gender: str = "", narration: str = "", **_ignored: Any
) -> dict[str, Any]:
    """建项目时这个功能多存的设置：模特的性别（默认女）、加不加配音（默认加）。"""
    value = gender.strip() or DEFAULT_GENDER
    if value not in GENDERS:
        raise ValueError("模特只能选女或男。")
    spoken = NARRATION.get(narration.strip())
    if spoken is None:
        raise ValueError("配音只能选加或不加。")
    return {"gender": value, "narration": spoken}


def context(settings_json: dict[str, Any]) -> dict[str, Any]:
    gender = str(settings_json.get("gender") or DEFAULT_GENDER)
    return {
        "gender": gender if gender in GENDERS else DEFAULT_GENDER,
        "narration": settings_json.get("narration") is not False,
    }


def silent(found: dict[str, Any]) -> bool:
    """这一条不加配音（建项目时选的）。"""
    return found.get("narration") is False


# ------------------------------------------------------------------ 认品类


def identify(
    settings: Settings, library: Library, product: dict[str, Any], images: list[Path]
) -> dict[str, Any]:
    """品类和穿在哪。一次看图调用。认不出穿在哪时按上装的镜头设计走。"""
    categories = [c for c in library.categories if c != library_data.OTHER]
    text = (
        f"商品名：{product.get('name')}\n卖点：{product.get('info')}\n"
        f"品类（选一个）：{'、'.join(categories)}、{library_data.OTHER}\n商品图见附图。"
    )
    answer = provider.chat(settings, IDENTIFY_SYSTEM, text, images[:3])
    try:
        raw = provider.parse_json(answer)
    except EcomVideoError:
        raw = {}
    part = str(raw.get("part") or "").strip()
    category = library_data.known_category(library, str(raw.get("category") or ""))
    if part not in PARTS:
        part = SHOES if category == "鞋靴" else DEFAULT_PART
    return {"category": category, "dense_text": False, "part": part}


def known(product: dict[str, Any]) -> dict[str, Any] | None:
    """重写时不再花一次看图调用：品类和穿在哪、模特和场景照上一次已经认过。"""
    if not product.get("category") or product.get("part") not in PARTS:
        return None
    found: dict[str, Any] = {
        "category": product["category"],
        "dense_text": False,
        "part": product["part"],
    }
    if isinstance(product.get("seen"), dict) and product["seen"]:
        found["seen"] = product["seen"]
    return found


# ------------------------------------------------------------------ 取场景

# 场景池里适合全身出镜的类型（卧室、门前或走廊、窗帘前）。穿衣镜前自拍没有放进来：
# 镜子里会多出一个人和一件衣服，小样没验证过。
POOL_SCENES = ("stand_bedroom", "stand_door", "stand_curtain")

BODY_SCENES: tuple[dict[str, Any], ...] = (
    {
        "key": "wear_bedroom",
        "name": "卧室衣柜前",
        "prompt": "卧室里站在衣柜前展示上身效果，全身入镜，旁边是床和日常陈设",
        "surface": "站在木地板上",
        "light": "白天窗边的自然光",
        "props": ["白色衣柜", "铺着素色床品的床", "床头的小台灯"],
    },
    {
        "key": "wear_entry",
        "name": "玄关门前",
        "prompt": "站在玄关的房门和白墙前展示上身效果，全身入镜，背景简洁",
        "surface": "站在浅色瓷砖地面上",
        "light": "室内的暖色顶灯",
        "props": ["房门和门框", "矮鞋柜", "墙上挂着的帆布包"],
    },
    {
        "key": "wear_fitting",
        "name": "试衣间布帘前",
        "prompt": "站在试衣间的布帘前展示上身效果，全身入镜",
        "surface": "站在浅灰色地毯上",
        "light": "试衣间顶上的柔和灯光",
        "props": ["米色布帘", "墙上的挂钩", "一张小圆凳"],
    },
    {
        "key": "wear_street",
        "name": "街边墙前",
        "prompt": "站在安静街边的一面浅色外墙前展示上身效果，全身入镜",
        "surface": "站在人行道的地砖上",
        "light": "白天阴天的柔和自然光",
        "props": ["浅色外墙", "路边的绿植", "一辆停着的自行车"],
    },
)
# 鞋只拍小腿以下：场景池里没有干净的「低机位拍地面」类型，用内置的
SHOE_SCENES: tuple[dict[str, Any], ...] = (
    {
        "key": "wear_rug",
        "name": "客厅地毯上",
        "prompt": "客厅里站在米色地毯上，低机位拍地面，只拍小腿以下",
        "surface": "米色短绒地毯",
        "light": "白天窗边的自然光",
        "props": ["沙发一角", "搭在沙发上的毯子", "木地板"],
    },
    {
        "key": "wear_doormat",
        "name": "玄关地垫上",
        "prompt": "玄关里站在入户地垫上，低机位拍地面，只拍小腿以下",
        "surface": "灰色入户地垫和浅色瓷砖",
        "light": "室内的暖色顶灯",
        "props": ["鞋柜的下半截", "一双拖鞋", "门框"],
    },
    {
        "key": "wear_floor",
        "name": "卧室木地板上",
        "prompt": "卧室里站在木地板上，低机位拍地面，只拍小腿以下",
        "surface": "浅色木地板",
        "light": "白天窗边的自然光",
        "props": ["床脚", "一块圆形小地毯", "穿衣镜的底座"],
    },
)


def _pool_scenes(library: Library) -> list[dict[str, Any]]:
    pool = (library.scene_pool.get("pools") or {}).get(GROUP) or {}
    by_key = {str(s.get("key")): s for s in pool.get("scenes") or []}
    return [by_key[key] for key in POOL_SCENES if key in by_key]


def pick_scene(
    library: Library,
    category: str,
    taken: list[str],
    skip: int,
    found: dict[str, Any],
) -> dict[str, Any]:
    """一个适合全身出镜的场景（鞋是低机位拍地面）。全片只用这一个地方。

    衣服从场景池的「靠穿上身」池里取站立出镜的类型，池里没有就用内置的 4 个；
    鞋用内置的 3 个。轮换办法和手持讲解一样：本工作区最近没用过的优先，同一类型
    再次用到时换下一个 ``variants``；``skip`` = 用户点了几次「换场景」。
    """
    del category  # 取景只看穿在哪，不看品类
    uploaded = (found.get("seen") or {}).get(SCENE)
    if uploaded:
        return refs_kit.upload_scene(uploaded, pool=GROUP, source="wear-upload")
    if is_shoes(found):
        scenes, source = list(SHOE_SCENES), "内置（鞋）"
    else:
        scenes = _pool_scenes(library)
        source = "数据目录的场景池"
        if not scenes:
            scenes, source = list(BODY_SCENES), "内置"
        elif library.sources.get("scene_pool.json") != "dir":
            source = "内置小表"
    used = [ref.split("#")[0] for ref in taken if ref]
    order = sorted(
        range(len(scenes)), key=lambda i: (used.count(str(scenes[i]["key"])), i)
    )
    scene = scenes[order[skip % len(order)]]
    nth = used.count(str(scene["key"]))
    variants = [str(v) for v in scene.get("variants") or [] if "下半身" not in str(v)]
    return {
        "source": f"{source}（{library.scene_pool.get('generated_at')}）",
        "ref": f"{scene['key']}#{nth}",
        "key": scene["key"],
        "name": scene["name"],
        "pool": GROUP,
        "from": "wear",
        "thin": bool(scene.get("thin")),
        "category_low_sample": False,
        "scene": scene["prompt"],
        "surface": scene.get("surface"),
        "props": list(scene.get("props") or []),
        "variant": variants[(nth + skip) % len(variants)] if variants else None,
        "light": scene.get("light"),
        "use_candidates": [],
        "choices": len(order),
    }


# ------------------------------------------------------------------ 话术

# 穿搭类的讲法。开头、结尾、语气沿用话术库的类别（``scripts.GUIDES``）。
STRUCTURE_GUIDE = {
    "show_then_points": "先说上身效果，再讲版型和面料细节，然后说怎么搭、什么场合穿，最后收尾",  # noqa: E501
    "try_then_talk": "先说穿上身的感受，再回头讲版型、看得见的细节和怎么搭",
}
SELLING_GUIDE = {
    "detail": "讲版型和图上看得见的细节（领口、扣子、口袋、裙摆、鞋头这些，只用用户给的和图上有的）",  # noqa: E501
    "feeling": "讲穿上身、摸上去的感受",
    "usage_scene": "讲怎么搭、什么场合穿",
    "value": "讲为什么划算（只用用户给的价格）",
}
GUIDES: dict[str, dict[str, str]] = {
    **scripts.GUIDES,
    "structure": STRUCTURE_GUIDE,
    "selling": SELLING_GUIDE,
}


def group_samples(library: Library) -> dict[str, int]:
    """话术库和范例库里服饰（靠穿上身）各有几条样本。"""
    counts = library_data.group_counts(library, "opening", GROUP)
    rows = [row for row in library.benchmarks if row.get("group") == GROUP]
    return {"patterns": sum(counts.values()), "examples": len(rows)}


def general_combo(library: Library) -> bool:
    """服饰样本太少：选话术组合时不看品类组的分布，按全体样本的占比抽。"""
    return group_samples(library)["patterns"] < MIN_GROUP_SAMPLES


def examples(
    library: Library, category: str, combo: dict[str, Any], used: list[str]
) -> list[dict[str, Any]]:
    """范例只用服饰类的；不够 3 条就不给（别的品类的手持讲解稿会带偏穿搭的结构）。"""
    rows = [row for row in library.benchmarks if row.get("group") == GROUP]
    if len(rows) < MIN_EXAMPLES:
        return []
    picked = library_data.pick_examples(library, category, None, combo, used, k=6)
    return [row for row in picked if row.get("group") == GROUP][:3]


# ------------------------------------------------------------------ 写稿提示词


def _shot_plan(found: dict[str, Any]) -> str:
    if is_shoes(found):
        return (
            "- 镜头 1：kind「上脚亮相」，scale「近景」。低机位拍地面，只拍小腿以下，"
            "鞋穿在脚上，双脚正面或斜侧面站着，轻轻动一下脚尖或换一下重心。\n"
            "- 镜头 2：kind「细节特写」，scale「特写」。贴近拍一只鞋的局部"
            "（鞋头、鞋带、鞋面、鞋底侧边这类商品图上看得见的部位），"
            "手伸进画面按一下鞋头或摸一下鞋面。\n"
            "- 镜头 3：kind「侧面走动」，scale「中景」。低机位，镜头退后一些，"
            "膝盖以下入镜，原地踩两步或往前走两步，把脚转到侧面再转回来。\n"
            "- 镜头 4：kind「正面收尾」，scale「近景」。低机位，小腿以下，"
            "双脚回到正面站定。\n"
            "- 全片只拍腿和脚，不出现脸和上半身。"
        )
    lower = found.get("part") == LOWER
    close = (
        "镜头近一些，从腰部往上一点到脚入镜（不拍到脸），正面站着"
        if lower
        else "镜头近一些，膝盖以上入镜，正面站着"
    )
    return (
        "- 镜头 1：kind「全身亮相」，scale「全景」。手机架在两三米外，人从头到脚完整"
        "入镜，正面站着，穿着这件商品；整理一下衣摆、轻轻晃一下身体这类小动作。\n"
        "- 镜头 2：kind「细节特写」，scale「特写」。镜头贴近，只拍这件商品的一个局部"
        "（不拍到脸）：手摸面料、捏一下扣子、手插进口袋、拉一下下摆这类。"
        "只拍商品图上看得见的部位。\n"
        "- 镜头 3：kind「侧身走动」，scale「全景」。全身入镜，慢慢向一侧转到侧身再"
        "转回正面，或朝镜头走两步后站定。\n"
        f"- 镜头 4：kind「正面收尾」，scale「中景」。{close}，"
        "手轻轻整理一下衣服；最后一句结束时正面站稳。"
    )


def _person_rule(found: dict[str, Any]) -> str:
    model = (found.get("seen") or {}).get(MODEL)
    if model is not None:
        described = str(model.get("person") or "")
        person = (
            "画面里的人就是用户上传照片里的这位模特本人。"
            + (
                f"照着这段写，大概年龄、发型、发色、身材都不改：{described}。"
                if described
                else f"写一句{_gender(found)}性的大概年龄、发型、身材。"
            )
            + "不要写名字，不要写身上原来穿的衣服。"
        )
    else:
        person = (
            f"一位虚构的普通{_gender(found)}性，写清大概年龄（二十多岁到三十出头）、"
            "发型、身材。长相普通自然；不要写成明星、网红或任何真实人物的样子，"
            "不要写名字。"
        )
    if is_shoes(found):
        person += (
            "全片只拍到腿和脚，再写一句腿上的样子（裤脚或裙摆到哪、有没有露脚踝）。"  # noqa: E501
        )
    return person


def _turn_rule(found: dict[str, Any]) -> str:
    return (
        "脚最多转到侧面就转回来。禁止：把鞋脱下来、把鞋翻过来看鞋底、展示鞋的内里。"
        if is_shoes(found)
        else "转身最多转到侧面（不超过 90 度）就转回来。禁止：背对镜头、转一整圈、"
        "展示背面、脱下来、翻内里、拉开拉链看里面、换衣服。"
        "动作里不要出现「背面、背后、后背、转一圈」这些词。"
    )


def _model_rule(found: dict[str, Any]) -> str:
    """用户给了模特照：动作按真人模特试穿来设计（加在【人物和搭配】前面）。"""
    if not _has(found, MODEL):
        return ""
    return (
        "【真人模特】画面里的人是用户上传照片里的这位模特本人，不是虚构的人。动作按真人"
        "模特试穿来设计：自然、放松、幅度小，不摆夸张造型，不做夸张表情；不改模特的发型"
        "（不扎起、不剪短、不戴帽子），不遮脸。\n"
    )


_SCENE_RULE = (
    "- scene：用户消息里的「主场景」，用你自己的话写成一句完整的画面描述：人站在哪、"
    "身后看得到什么；用户消息里给的周围的东西保留两三件；不出现带可读文字的东西和别的人。\n"
    "- light：沿用主场景的光线，写具体（例如「白天窗边的自然光」）。"
)
_UPLOAD_SCENE_RULE = (
    "- scene：用户上传了拍摄地点的照片，「主场景」就是照片里的这个地方（用户消息里有"
    "看过照片后的描述）。用你自己的话写成一句完整的画面描述：人站在哪、身后看得到什么；"
    "只写照片里有的东西，不添大件东西，不换地方。照片里原有的招牌、门牌照原样保留，"
    "不新加带字的东西，不写别的人。四个镜头都在这个地方拍，只换机位和景别。\n"
    "- light：照片里的光线，写具体。"
)


def _scene_rule(found: dict[str, Any]) -> str:
    return _UPLOAD_SCENE_RULE if _has(found, SCENE) else _SCENE_RULE


SILENT_ACTIONS = 2  # 不配音时每镜写几条画面说明


def silent_system_prompt(found: dict[str, Any]) -> str:
    """不加配音的穿搭上身：只设计镜头，不写口播。镜头设计和加配音时是同一套。"""
    total = round(scripts.SHOTS * scripts.SILENT_NEED)
    return f"""你在给一条「穿搭上身」短视频设计分镜。这种视频的样子：一个普通人把手机架好，穿着这件商品站在镜头前展示上身效果，摸一摸面料、侧个身、走两步。这一条不配音、没有旁白、没有字幕，只靠画面，像随手拍的，不是广告片。
【分镜】恰好 {scripts.SHOTS} 个镜头，每个镜头约 {scripts.SILENT_NEED:g} 秒，成片约 {total} 秒。四个镜头的 kind 和 scale 是固定的，按顺序照抄：
{_shot_plan(found)}
- view 写这个镜头一开始的画面：机位在哪、人在画面里多大、周围看得到什么，不超过 40 字。
- 一条片子里始终是同一个人、同一身搭配、同一个地方、同一种光线；换的只是机位和景别。不换衣服，不换人，不换地方。
【画面说明】每个镜头写恰好 {SILENT_ACTIONS} 条 actions，每条不超过 25 字：这个镜头里人依次做的两个动作，前一个自然接到后一个，在原地连着做完。
- 没有口播，卖点要靠画面看出来：用户给的卖点里看得见的（领口、扣子、口袋、裙摆、鞋头、鞋底、颜色、版型这些），安排进细节特写和其他镜头的动作里去展示。
- 动作要简单、慢、幅度小，AI 视频模型才做得稳。
- 视频模型只见过商品图上的这一面。{_turn_rule(found)}
- 人不说话：动作里不要写说话、讲解、对镜头打招呼、对镜头比手势。
{_model_rule(found)}【人物和搭配】
- person：{_person_rule(found)}
- outfit：除了这件商品以外身上还穿什么（和商品好搭的纯色基础款，没有任何文字和标志），写具体颜色和款式，全片不变。
- hand：手的描述（和人物一致，指甲干净无美甲）。
【场景】
{_scene_rule(found)}
只输出一个 JSON 对象，不要解释：
{{"scene": "场景，一句话", "light": "光线", "person": "人物", "outfit": "搭配", "hand": "手", "product_word": "称呼这件商品的词（例如：开衫、小白鞋）", "shots": [{{"kind": "按上面的顺序", "scale": "按上面的顺序", "view": "镜头开始时的画面", "actions": ["第一个动作", "第二个动作"]}}]}}"""  # noqa: E501


def system_prompt(target: int, found: dict[str, Any]) -> str:
    if silent(found):
        return silent_system_prompt(found)
    low, high = scripts.chars_range(target)
    person = _person_rule(found)
    turn = _turn_rule(found)
    return f"""你在给一条「穿搭上身」带货短视频写口播稿和分镜。这种视频的样子：一个普通人把手机架好，穿着这件商品站在镜头前展示上身效果，摸一摸面料、侧个身、走两步；配的是画外音讲解，画面里的人不对镜头说话。像随手拍的，不是广告片。
【口播】
- 成片 {target} 秒。口播总字数（不算标点）{low}–{high} 字，从第一秒讲到最后一秒，不留空。
- 每句 10–{scripts.LINE_MAX} 字，一句一个意思。共 9–10 句。
- 这是穿搭类的话：讲版型和上身效果、摸上去和穿起来的感觉、商品图上看得见的细节（领口、扣子、口袋、裙摆、鞋头、鞋底这些）、怎么搭、什么场合穿。
- 开头方式、段落顺序、卖点讲法、结尾方式和语气，按用户消息里【这一条的写法】来。不要每条都写成「今天分享…」开头、「可以去试一下」结尾。
- 不要打招呼，不要用「你是不是也…」这种痛点提问开头。
- 第一句里就说出商品名或品类词。
- 只讲用户给的卖点和商品图上看得见的东西。不编面料成分（纯棉、羊毛、真皮这类，用户没写就不说），不编尺码、身高体重和「显瘦几斤」这类数字，不编功效、不编别人的评价。用户没给价格就完全不提价格。
- 不催单，不说点链接、点购物车、下单。
- 口语、第一人称、有个人感受，像真人随口说的。不要书面语、排比、广告腔，不要「它不仅…还…」。
- 口播是画外音，是穿的人事后配的讲解：不要写「你看我现在…」「我转过去给你看」这种要画面里的人对镜头说话、或要展示背面的句子。背面长什么样商品图上没有，口播里不讲背面。
【分镜】恰好 {scripts.SHOTS} 个镜头，每个镜头 2–3 句，每个镜头的口播（不算标点）{scripts.SHOT_CHARS[0]}–{scripts.SHOT_CHARS[1]} 字。四个镜头的 kind 和 scale 是固定的，按顺序照抄：
{_shot_plan(found)}
- view 写这个镜头一开始的画面：机位在哪、人在画面里多大、周围看得到什么，不超过 40 字。
- 一条片子里始终是同一个人、同一身搭配、同一个地方、同一种光线；换的只是机位和景别。不换衣服，不换人，不换地方。
【动作】每句话配一个动作（action，不超过 25 字）：这句话期间画面里的人看得见的动作，要「说到哪、展示到哪」。
- 动作要简单、慢、幅度小，AI 视频模型才做得稳。同一个镜头里的两三个动作要能在原地连着做完。
- 视频模型只见过商品图上的这一面。{turn}
- 口播讲到商品图上看不见的部位时，画面不去展示它，动作写成站好或整理一下看得见的部位。
- 人不说话：动作里不要写说话、讲解、对镜头打招呼、对镜头比手势。
- tag 从这些里选：{TAGS}
{_model_rule(found)}【人物和搭配】
- person：{person}
- outfit：除了这件商品以外身上还穿什么（和商品好搭的纯色基础款，没有任何文字和标志），写具体颜色和款式，全片不变。
- hand：手的描述（和人物一致，指甲干净无美甲）。
【场景】
{_scene_rule(found)}
参考样本（如果有）是同品类的真实视频（自动转写，有错字）。只学它们的节奏和语气；样本里的句子一句都不能照抄，也不要只改几个字。
只输出一个 JSON 对象，不要解释：
{{"scene": "场景，一句话", "light": "光线", "person": "人物", "outfit": "搭配", "hand": "手", "product_word": "口播里用来称呼商品的那个词", "shots": [{{"kind": "按上面的顺序", "scale": "按上面的顺序", "view": "镜头开始时的画面", "lines": [{{"text": "口播原句", "action": "画面动作", "tag": "动作标签"}}]}}]}}"""  # noqa: E501


def user_text(
    product: dict[str, Any],
    category: str,
    found: dict[str, Any],
    pick: dict[str, Any],
    brief: str,
    rows: list[dict[str, Any]],
) -> str:
    model = (
        f"用户上传的真人模特（{_gender(found)}性）"
        if _has(found, MODEL)
        else f"{_gender(found)}性"
    )
    extra = f"这件商品穿戴在：{found.get('part') or DEFAULT_PART}。模特：{model}。"
    if _has(found, SCENE):
        extra += "主场景来自用户上传的场景照（上面是看过照片后的描述），不要换地方。"
    extra += "\n\n"
    if silent(found):
        # 不配音：话术写法和范例都用不上
        note = "这一条不加配音：只设计镜头和画面说明，不写口播。"
        return scripts._user_text(product, category, False, pick, extra + note, [])
    return scripts._user_text(product, category, False, pick, extra + brief, rows)


# ------------------------------------------------------------------ 规格检查

_BACK = re.compile(
    r"背面|背后|后背|背影|背对|背身|转(?:一|个|整|了一)圈|转过去|转身一圈|"
    r"脱下|脱掉|翻内里|翻开内|拉开拉链|换(?:一|上)(?:件|身|套)"
)
_SPEAK = re.compile(r"说话|讲解|开口|对(?:着)?镜头(?:说|讲|打招呼|挥手)|打招呼")
# 用户没写就不能说的：面料成分、尺码和身材数字
_MATERIALS = (
    "纯棉|全棉|棉质|精梳棉|羊毛|羊绒|马海毛|兔毛|真丝|桑蚕丝|亚麻|棉麻|聚酯|涤纶|"
    "氨纶|锦纶|尼龙|莫代尔|莱赛尔|天丝|粘纤|腈纶|真皮|牛皮|羊皮|头层|二层皮|麂皮|"
    "羽绒|鹅绒|鸭绒|摇粒绒|灯芯绒|牛仔布|雪纺|蕾丝|EVA|橡胶底|牛筋底"
)
_MATERIAL = re.compile(_MATERIALS)
_SIZE = re.compile(
    r"[SMLsml]{1,2}码|[xX]{1,3}[lL]码?|\d{2,3}\s*码|均码|\d{2,3}\s*(?:斤|公斤|kg|KG|厘米|cm|CM)"
    r"|(?:显瘦|瘦)\s*[\d一二三四五六七八九十两]+\s*斤"
)


def invented(raw: dict[str, Any], product: dict[str, Any]) -> list[str]:
    """口播里出现了用户没写的面料成分或尺码数字。"""
    given = f"{product.get('name') or ''}\n{product.get('info') or ''}"
    problems: list[str] = []
    number = 0
    for shot in raw.get("shots") or []:
        for line in (shot.get("lines") or []) if isinstance(shot, dict) else []:
            number += 1
            text = str(line.get("text") or "") if isinstance(line, dict) else ""
            for rule, what in ((_MATERIAL, "面料成分"), (_SIZE, "尺码或身材数字")):
                hit = rule.search(text)
                if hit and hit.group(0) not in given:
                    problems.append(
                        f"第 {number} 句说了「{hit.group(0)}」，用户的卖点里没有这个"
                        f"{what}，不能编，删掉或换成看得见的说法"
                    )
    return problems


def normalize(raw: dict[str, Any], found: dict[str, Any]) -> None:
    """镜头的用途和景别是固定的：按位置写回去，不靠模型抄对。"""
    kinds, scales = layout(found)
    shots = raw.get("shots")
    if not isinstance(shots, list):
        return
    for position, shot in enumerate(shots[: len(kinds)]):
        if isinstance(shot, dict):
            shot["kind"], shot["scale"] = kinds[position], scales[position]
            shot["where"] = "主场景"


def action_problem(action: str) -> str:
    """一条画面说明能不能用（用户在确认页改的时候查）；空串表示可以。"""
    if _BACK.search(action):
        return (
            "画面说明里不能有背对镜头、转整圈、脱下或换衣服：商品图上没有背面，"
            "转身只能到侧面再转回来。"
        )
    if _SPEAK.search(action):
        return "这条视频没有配音，画面里的人不说话，不要写说话或对镜头打招呼。"
    return ""


def silent_problems(
    raw: dict[str, Any], found: dict[str, Any]
) -> tuple[int, list[str]]:
    """不配音的稿子：四个镜头、每镜两条画面说明；动作同样查背面和说话。

    模型写的 ``actions`` 在这里改成和口播稿一样的 ``lines``（``text`` 是空的），
    后面组装、出首帧、排动作时间都走同一条路。
    """
    normalize(raw, found)
    problems: list[str] = []
    shots = raw.get("shots")
    if not isinstance(shots, list):
        return 0, ["没有 shots 数组"]
    if len(shots) != scripts.SHOTS:
        problems.append(f"镜头数是 {len(shots)}，必须恰好 {scripts.SHOTS} 个")
    for number, shot in enumerate(shots, 1):
        if not isinstance(shot, dict):
            problems.append(f"镜头 {number} 不是对象")
            continue
        source = shot.get("actions")
        if not isinstance(source, list):
            source = [
                line.get("action")
                for line in shot.get("lines") or []
                if isinstance(line, dict)
            ]
        actions = [scripts._trim(item) for item in source if str(item or "").strip()]
        shot["lines"] = [{"text": "", "action": item, "tag": ""} for item in actions]
        if len(actions) != SILENT_ACTIONS:
            problems.append(
                f"镜头 {number} 有 {len(actions)} 条画面说明，"
                f"必须恰好 {SILENT_ACTIONS} 条"
            )
        if not str(shot.get("view") or "").strip():
            problems.append(f"镜头 {number} 缺少 view")
        problem = action_problem("；".join(actions))
        if problem:
            problems.append(f"镜头 {number}：{problem}")
    for field in ("scene", "light", "person", "outfit"):
        if not str(raw.get(field) or "").strip():
            problems.append(f"缺少 {field}")
    return 0, problems


def script_problems(
    raw: dict[str, Any], target: int, found: dict[str, Any]
) -> tuple[int, list[str]]:
    """(总字数, 不合规格的地方)。字数规则和手持讲解一样；动作查背面和说话。"""
    if silent(found):
        return silent_problems(raw, found)
    normalize(raw, found)
    problems: list[str] = []
    shots = raw.get("shots")
    if not isinstance(shots, list):
        return 0, ["没有 shots 数组"]
    if len(shots) != scripts.SHOTS:
        problems.append(f"镜头数是 {len(shots)}，必须恰好 {scripts.SHOTS} 个")
    low_shot, high_shot = scripts.SHOT_CHARS
    total = 0
    for number, shot in enumerate(shots, 1):
        if not isinstance(shot, dict):
            problems.append(f"镜头 {number} 不是对象")
            continue
        lines = [line for line in shot.get("lines") or [] if isinstance(line, dict)]
        count = sum(len(scripts.plain(line.get("text", ""))) for line in lines)
        total += count
        actions = "；".join(str(line.get("action") or "") for line in lines)
        if not 2 <= len(lines) <= 3:
            problems.append(f"镜头 {number} 有 {len(lines)} 句，必须 2–3 句")
        if any(not scripts.plain(line.get("text", "")) for line in lines):
            problems.append(f"镜头 {number} 有空的口播句")
        if not low_shot - 2 <= count <= high_shot + 1:
            problems.append(
                f"镜头 {number} 口播 {count} 字，必须 {low_shot}–{high_shot} 字"
            )
        if _BACK.search(actions):
            problems.append(
                f"镜头 {number} 的动作里有背对镜头、转整圈、脱下或换衣服；"
                "转身只能到侧面再转回来，不展示背面"
            )
        if _SPEAK.search(actions):
            problems.append(
                f"镜头 {number} 的动作里有说话或对镜头打招呼；配音是画外音，人不说话"
            )
    low, high = scripts.chars_range(target)
    if not target * 5.15 <= total <= target * 5.75:
        problems.append(f"总字数 {total}，必须在 {low}–{high} 之间")
    for field in ("scene", "light", "person", "outfit"):
        if not str(raw.get(field) or "").strip():
            problems.append(f"缺少 {field}")
    problems += invented(raw, dict(found.get("product") or {}))
    problems += scripts.opening_problems(raw)
    return total, problems


def extras(raw: dict[str, Any], found: dict[str, Any]) -> dict[str, Any]:
    """穿搭上身的稿子比手持讲解多存的字段。"""
    part = str(found.get("part") or DEFAULT_PART)
    data: dict[str, Any] = {
        "feature": FEATURE,
        "part": part,
        "gender": str(found.get("gender") or DEFAULT_GENDER),
        "person": scripts._trim(raw.get("person")),
        "outfit": scripts._trim(raw.get("outfit")),
    }
    if part == OTHER_PART:
        data["fit_note"] = FIT_NOTE
    # 用了用户的模特 / 场景照：出首帧、出视频的提示词按它写；看图的结果存起来，
    # 重写时不再看
    data.update(refs_kit.script_fields(found))
    if silent(found):
        # 不配音：没有字数，成片长度是四个镜头固定时长加起来
        data.update(
            silent=True,
            target_seconds=round(scripts.SHOTS * scripts.SILENT_NEED),
            chars=0,
            chars_min=0,
            chars_max=0,
        )
    return data


def product_extras(script: dict[str, Any]) -> dict[str, Any]:
    data: dict[str, Any] = {"part": script.get("part") or DEFAULT_PART}
    if script.get("seen"):
        data["seen"] = script["seen"]
    return data


# ------------------------------------------------------------------ 首帧和视频提示词

STYLE = (
    "这是普通人用手机竖着随手拍的一帧真实画面，不是广告、不是棚拍，构图不必端正，"
    "画质是手机直出的样子，皮肤有正常的纹理，不磨皮。"
)
NOTXT = "画面里不要出现任何文字、字幕、水印、贴纸、边框。"
# 用了用户的场景照：照片里本来有的招牌照原样保留，只是不另加字
NOTXT_SCENE = "不要加任何字幕、水印、贴纸、边框，不新添文字；场景照里本来就有的招牌、门牌照原样保留。"  # noqa: E501
FICT = "人物是虚构的普通人，长相普通自然，不像任何明星或公众人物。"
# 用了用户的模特照：人就是这位模特（替换掉 FICT）
REAL = "人物就是模特照里的这个人：脸、五官、发型、发色、肤色和身材都和模特照一致，不换成别人。"  # noqa: E501
KEEP = (
    "身上这件{w}必须就是参考图里的这一件：颜色、版型、长度、领口、纽扣的数量和位置、"
    "口袋、织法或花纹都和参考图完全一样，不改款式，不多出任何图案、文字和标志。"
)
KEEP_SHOES = (
    "脚上这双{w}必须就是参考图里的这一双：颜色、鞋型、鞋头、鞋带、鞋底的厚度、"
    "拼色的位置都和参考图完全一样，不改款式，不多出任何图案、文字和标志。"
)
# 人物露脸的镜头：配音是画外音，嘴型对不上，所以人不说话
MOUTH = (
    "人物表情自然，嘴闭着或带一点很淡的微笑，没有在说话，视线看向自己身上或镜头旁边。"  # noqa: E501
)
# 第 2 镜起（以及重出第 1 镜时）带上同一条片子里的另一个镜头做参考，加在提示词最前面
FOLLOW = (
    "最后一张参考图是同一条视频里的另一个镜头，只用来对齐这几样：同一个人"
    "（脸、发型、身材）、同一身搭配、同一件商品、同一个地方、同一种光线。"
    "现在是另一个镜头，机位和景别换了，不要画成和它一样的构图。"
)

_BODY_FRAMING = (
    "景别是全景：手机架在两三米外，人物从头到脚完整入镜，正面朝镜头，头顶和脚下都留一点空。",
    "景别是特写：镜头贴得很近，只拍这件商品的一个局部，这个局部占满大半个画面；不拍到脸。",
    "景别是全景：手机架在两三米外，人物从头到脚完整入镜，头顶和脚下都留一点空。",
    "景别是中景：镜头近一些，人物膝盖以上入镜，正面朝镜头。",
)
_LOWER_CLOSE = "景别是中景：镜头近一些，从腰部往上一点到脚入镜，正面朝镜头，不拍到脸。"
_SHOE_FRAMING = (
    "景别是近景：低机位贴近地面，只拍小腿以下，双脚和鞋完整入镜。",
    "景别是特写：镜头贴得很近，只拍一只鞋的一个局部，这个局部占满大半个画面。",
    "景别是中景：低机位，镜头退后一些，膝盖以下入镜，双脚和鞋完整入镜。",
    "景别是近景：低机位贴近地面，只拍小腿以下，双脚正面朝镜头，鞋完整入镜。",
)


def _framing(script: dict[str, Any], index: int) -> str:
    if is_shoes(script):
        return _SHOE_FRAMING[index % len(_SHOE_FRAMING)]
    if script.get("part") == LOWER and index == len(_BODY_FRAMING) - 1:
        return _LOWER_CLOSE
    return _BODY_FRAMING[index % len(_BODY_FRAMING)]


def shows_face(script: dict[str, Any], index: int) -> bool:
    """这一镜里看不看得到脸（看得到才需要说「嘴闭着」）。"""
    if is_shoes(script) or index == 1:
        return False
    return not (script.get("part") == LOWER and index == len(_BODY_FRAMING) - 1)


def _word(script: dict[str, Any]) -> str:
    return str(script.get("product_word") or "商品")


def _who(script: dict[str, Any], *, reference: bool) -> str:
    word = _word(script)
    part = script.get("part")
    # 参考图不止商品图时（还有模特、场景照）说清是商品图里的
    many = _has(script, MODEL) or _has(script, SCENE)
    ref = ("商品图里的" if many else "参考图里的") if reference else ""
    person, outfit = script.get("person") or "一位普通人", script.get("outfit") or ""
    with_outfit = f"，搭配{outfit}" if outfit else ""
    if part == SHOES:
        return f"画面里是{person}的腿和脚，脚上穿着{ref}这双{word}{with_outfit}"
    verb = {BAG: "背着或拎着", ACCESSORY: "戴着"}.get(str(part), "穿着")
    unit = "这只" if part == BAG else "这件"
    return f"画面里是{person}，身上{verb}{ref}{unit}{word}{with_outfit}"


def _keep(script: dict[str, Any]) -> str:
    template = KEEP_SHOES if is_shoes(script) else KEEP
    return template.format(w=_word(script))


def frame_prompt(script: dict[str, Any], index: int) -> str:
    """一镜的首帧提示词（小样 ``people.py frame_prompt`` 的穿搭分支）。

    商品图是第一参考；``FOLLOW`` 在出图时按有没有带上另一个镜头再加。
    """
    spec = script["shots"][index]
    first = script["lines"][spec["lines"][0]]
    place = str((script.get("scene") or {}).get("text") or "")
    props = list((script.get("props") or {}).get("main") or [])
    close = spec.get("scale") == "特写"
    around = scripts.PROPS.format(props="、".join(props)) if props and not close else ""
    face = shows_face(script, index)
    limit = "" if face else ("不出现脸和上半身。" if is_shoes(script) else "不拍到脸。")
    real, scene = _has(script, MODEL), _has(script, SCENE)
    where = f"地点就是场景照里的这个地方：{place}" if scene else f"地点：{place}"
    return (
        f"{STYLE}{where}。{around}光线：{script['light']}。"
        f"{_framing(script, index)}{_who(script, reference=True)}。{limit}"
        f"画面：{spec['view']}。{first['action']}。"
        + (MOUTH if face else "")
        + _keep(script)
        + ((REAL if real else FICT) if face else "")
        + (NOTXT_SCENE if scene else NOTXT)
    )


def frame_refs(
    prompt: str,
    products: list[Path],
    refs: dict[str, list[Path]],
    peer: Path | None,
) -> tuple[str, list[Path]]:
    """用了模特 / 场景照时首帧的参考图（``ecom_talk_refs.frame_refs``）：模特要换上
    商品，不照搬模特照里的衣服。"""
    return refs_kit.frame_refs(prompt, products, refs, peer, follow=FOLLOW)


def beat_prompt(script: dict[str, Any], index: int, seconds: int) -> str:
    """一镜的出视频提示词，按配音时间排动作（小样 ``video_prompt`` 的穿搭分支）。

    只给首帧。转身只到侧面；露脸的镜头里人不说话（配音是画外音）。
    """
    specs = script["shots"]
    last = index == len(specs) - 1
    place = str((script.get("scene") or {}).get("text") or "")
    shoes = is_shoes(script)
    face = shows_face(script, index)
    word = _word(script)
    turn = (
        "脚最多转到侧面就转回来；鞋不脱下来，不翻过来露出鞋底和内里。"
        if shoes
        else "转身最多转到侧面就转回来，全程不背对镜头，不露出后背，不转整圈；"
        "不脱下来，不翻内里。"
    )
    mouth = (
        "人物全程不说话：嘴闭着或带一点自然的微笑，嘴唇不开合，不对着镜头讲话。"
        if face
        else ("全程不出现脸和上半身。" if shoes else "全程不拍到脸。")
    )
    same = (
        f"这双{word}的颜色、鞋型、鞋带、鞋底和拼色从头到尾保持不变"
        if shoes
        else f"这件{word}的颜色、版型、长度、纽扣、口袋、织法或花纹从头到尾保持不变"
    )
    return (
        "普通人用手机竖拍的真实穿搭视频，手机固定在支架上，机位不动，"
        f"{script['light']}。{place}。{_who(script, reference=False)}。"
        f"{_framing(script, index)}"
        + ("第 0 秒人就已经在动，不要先站着不动。" if index == 0 else "")
        + "按时间依次做这些动作，动作慢、自然、幅度不大："
        f"{scripts.beats(script, index, seconds)}。"
        + ("结束时正面站稳。" if last else "动作一直持续到最后一秒，画面不要静止。")
        + f"镜头不推拉、不切换画面。{turn}{mouth}"
        f"{same}，不变款式，不多出任何图案和文字；"
        + ("" if shoes else "人物的脸、发型和身材从头到尾是同一个人；")
        + "身上的搭配从头到尾不变。"
        # 用了用户的模特 / 场景照：首帧里已经是这个人、这个地方，视频里不能换掉
        + (
            "人物就是首帧里的这个人，长相、发型和身材以首帧为准，不换人。"
            if _has(script, MODEL) and not shoes
            else ""
        )
        + (
            "地点以首帧为准，背景、墙面、门窗和陈设不变，不换地方。"
            if _has(script, SCENE)
            else ""
        )
        + "声音：没有人说话，没有旁白，没有画外音，没有任何人声，没有音乐；"
        "只有很轻的环境声、衣料摩擦声和脚步声。不要字幕。"
    )
