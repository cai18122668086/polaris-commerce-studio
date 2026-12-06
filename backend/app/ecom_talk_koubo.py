"""口播带货的功能规则（电商视频的第三个功能），对标抖音「真人出镜带货」。

流程和手持讲解、穿搭上身是同一条，这里只放「换掉的那套规则」和这个功能特有的几步：

- 镜头结构：标准版 7 镜（约 35 秒）、短版 4 镜（约 18 秒）。人物口播镜头和不出脸的
  插入镜头交替；插入镜头分「特写 / 上手 / 效果」三种，都是拿着商品的人自己低头看
  的第一人称视角，画面演示的就是这一句讲的卖点（``PLANS``）。
- 人物镜头由视频模型自己说台词（口型自然），成片时去掉它的原声换成我们的配音，
  并把配音在时间上对到它的人声上（``ecom_talk_dub``；变速只在 0.9–1.15 倍之间）；
  插入镜头不出脸，只放配音。
- 「口型精修」（默认关，``refine``）：开了的话，人物镜头再交给视频数字人按我们的
  配音重画嘴部，按实际成本另算积分。
- 出镜的人：用户上传的人物照（或「我的形象」「固定形象」里选的一张，建项目时存成
  人物照），没有就写一个虚构的普通人；场景：用户上传的场景照，没有就用内置的几个。
  参考图的通用做法在 ``ecom_talk_refs``。
- 首帧出图后看一次：人物镜头和商品原图比（颜色、外形比例、文字标识），有人物照时
  再比发型、发色和衣服；插入镜头看有没有脸。不过就带着问题重出。

做法来自小样 ``ruler/koubo.py``（12-03，三条）和真人出镜小样（12-03，
``dataset-tools/live/run/koubo_live.py``，手提包、保温杯、耳机三条）。
``ecom_talk_features`` 把这里的函数登记成 ``koubo`` 的规则；编排、扣费、接口不在这里。

旧项目（12-03 之前写的稿子，4 镜、没有 ``plan``）照常能打开、出片：镜头的用途和
景别存在稿子里，下面的函数都按稿子里存的走；只有重写时才按新结构写。
"""

from __future__ import annotations

import hashlib
import logging
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import ecom_talk_dub as dubbing
from . import ecom_talk_lines as lines_kit
from . import ecom_talk_refs as refs_kit
from . import ecom_talk_script as scripts
from . import ecom_talk_usage as usage
from . import ecom_talk_use as use_kit
from . import ecom_video_provider as provider
from .config import Settings
from .ecom_library import Library
from .ecom_video_provider import EcomVideoError
from .gen_voice import DEFAULT_SPEED, _speak, media_seconds

logger = logging.getLogger(__name__)

FEATURE = "koubo"
FEATURE_TITLE = "口播带货"
SUMMARY = "真人出镜拿着商品对镜头讲，中间插不出脸的镜头演示卖点。"

GENDERS = {"female": "女", "male": "男"}
DEFAULT_GENDER = "female"
PERSON, SCENE = refs_kit.PERSON, refs_kit.SCENE

TALK = "人物口播"
CLOSE = "手持特写"  # 不出脸的插入镜头（旧稿子里只有这一种，景别是「特写」）
# 插入镜头的三种（存在镜头的 scale 里）
CLOSE_UP, HANDS_ON, IN_USE = "特写", "上手", "效果"
INSERTS = (CLOSE_UP, HANDS_ON, IN_USE)
# 每句的 point / shows 是各功能共用的字段（``ecom_talk_lines``）。插入镜头里的句子
# shows 由镜头定；人物镜头里的句子只能是这几种
INSERT_SHOWS = {
    CLOSE_UP: lines_kit.INSERT,
    HANDS_ON: lines_kit.HANDS_ON,
    IN_USE: lines_kit.RESULT,
}
SEND, JUST_TALK = lines_kit.TOWARD, lines_kit.TALK_ONLY
TALK_SHOWS = (SEND, lines_kit.HANDS_ON, lines_kit.HOLDING, JUST_TALK)
# 稳定性 full（12-05 第四轮用户定）：商品摆在主播面前的桌上，主播不拿、不碰，
# 「拿着展示」在这一版就是指着桌上的商品给人看
FULL_TALK_SHOWS = (lines_kit.HOLDING, JUST_TALK)
# 口播带货自己的门槛（12-03 真人出镜手册）：讲卖点的句子里至少这么多有画面配合，
# 「往镜头前送」也算（人物镜头多，只算插入镜头的话写不出来）；只讲、拿着展示不算。
# 共用检查的 DEMO 门槛因此不开（``LineRules(shown_share=0)``）
SHOW_SHARE = 0.7
NOT_SHOWN = (JUST_TALK, lines_kit.HOLDING)
# 每条卖点的种类（写稿时模型标在 point_kinds 里，和桌拍线同一套，
# ``ecom_talk_lines``）：「功能」的卖点必须配上手或效果镜头
POINT_KINDS, FUNCTION_KIND = lines_kit.POINT_KINDS, lines_kit.FUNCTION_KIND


@dataclass(frozen=True)
class Beat:
    """镜头结构里的一镜：用途、景别（插入镜头是哪一种）、几句、这一镜讲什么。"""

    kind: str
    scale: str
    lines: int
    role: str


STANDARD = (
    Beat(TALK, "近景", 2, "钩子和亮相：第一句就点出场景或结论，前两句之内说出品类词"),
    Beat(CLOSE, CLOSE_UP, 1, "卖点 1 的演示"),
    Beat(TALK, "中景", 2, "卖点 2"),
    Beat(CLOSE, HANDS_ON, 1, "卖点 2 或 3 的演示"),
    Beat(TALK, "近景", 2, "卖点 3，或者适合谁、什么场景用"),
    Beat(CLOSE, IN_USE, 1, "用起来的样子"),
    Beat(TALK, "近景", 1, "收尾"),
)
SHORT = (
    Beat(TALK, "近景", 2, "钩子和亮相：第一句就点出场景或结论，前两句之内说出品类词"),
    Beat(CLOSE, CLOSE_UP, 1, "卖点 1 的演示"),
    Beat(TALK, "中景", 2, "卖点 2"),
    Beat(CLOSE, IN_USE, 1, "用起来的样子，这一句同时是全片的收尾"),
)
# 成片时长（秒）→ 镜头结构。标准版实测约 35 秒（12-03 总控定：不为凑 40 秒加字）
# 短版实测约 17 秒（12-04 dev），页面和尺子的目标都写 18（12-04 总控定：写稿规格不动）；
# 旧项目存的 25 也按短版
# 稳定性 full（12-05 用户定）：只生成 4 镜——2 个主播镜头各约 8 秒（3 句，商品拿稳
# 不转不前送，成片裁成中景 / 近景两个画面）+ 2 个插入（各 2 句）；标准版标「约 28 秒」。
# 只有开关开着新建的项目用（``ecom_talk_features.STABLE``），旧项目照旧
FULL = (
    Beat(
        TALK,
        "中景",
        3,
        "钩子和亮相：第一句就点出场景或结论，前两句之内说出品类词；再讲卖点 1",
    ),
    Beat(CLOSE, HANDS_ON, 2, "卖点 1 或 2 的演示"),
    Beat(TALK, "中景", 3, "卖点 2、3，或者适合谁、什么场景用"),
    Beat(CLOSE, IN_USE, 2, "用起来的样子，最后一句同时是全片的收尾"),
)
FULL_TARGET = 28
FULL_SECONDS = (FULL_TARGET, 18)
PLANS = {35: ("standard", STANDARD), 18: ("short", SHORT), FULL_TARGET: ("full", FULL)}
SECONDS = (35, 18)

TALK_LINE = (9, 17)  # 人物口播每句字数（提示词里写 10–16，这里各放宽 1）
TALK_PAIR = (23, 32)  # 人物口播两句合计（提示词 24–31）：再长，模型在 8 秒里说不完
CLOSE_LINE = (13, 23)  # 插入镜头一句（提示词 14–22）：再长就要多一档片段
# 稳定性 full：主播镜头 3 句合计、插入镜头 2 句合计（Muse 一段最长 10 秒）
TALK_TRIO = (29, 37)  # 估 7.8 秒 × 1.22 + 0.5 ≤ 10（``clip_need``，再长预扣就超一段）
CLOSE_PAIR = (25, 37)
FULL_SHOW_SHARE = 0.6  # 主播镜头不再往镜头前送，演示只靠插入和上手，门槛放低一点
# 配音校语速时按每秒几个字算目标总长：取配音允许范围里偏慢的一头，
# 画外音的语速和人物镜头里（照模型的语速重配的）更接近
VOICE_RATE = 5.3
# 人物镜头的片段要比配音长：模型说话比配音慢，两句之间还会停一下、开口前也有一点空
TALK_SLOWER = 1.22
TALK_EXTRA = 0.5
CLOSE_EXTRA = 0.4  # 插入镜头多留一点，接上一镜没说完的尾巴
RULER_RATE = (3.8, 6.5)  # 成片语速的合理范围（字每秒）

# 人物镜头里商品拿在哪（按这是第几个人物镜头，收尾镜头和第 1 个一样）：
# 三个人物镜头拿法不同，画面才不像同一张图（小样里每条手写，这里取通用的说法）
HOLD_STEADY = (
    "一只手把商品稳稳拿在胸前，商品完整入镜、正面正对镜头、竖直不倾斜，"
    "占画面宽度的三分之一左右"
)
HOLDS = (
    "一只手把商品举在胸前、靠近镜头的位置，商品完整入镜、正面正对镜头、竖直不倾斜",
    "商品拿在腰前、离脸很远的高度，一只手托着、另一只手轻轻扶着，正面朝镜头，"
    "商品完整入镜",
    "一只手把商品举在肩膀旁边、脸的侧下方，商品正面朝镜头，不挡脸和嘴",
)

# 下单引导（建项目时的开关，默认关）
CTA_WORDS = re.compile(r"链接|购物车|小黄车|下单|拍下|直播间|点击|橱窗|领券|抢购|库存")
# 这些动作现在的视频模型做不好：写进动作里就退回
HARD = re.compile(
    r"开盖|拧开|打开盖|掀开|挤出|倒出|按压泵|翻面|翻过来|翻到背面|转一圈|转动|旋转|"
    r"换手|放下|放到桌上再拿|拉开拉链|拆开|撕开|戴上|戴到头上|背上身|穿上"
)
_ASCII = re.compile(r"[A-Za-z0-9]")
# 插入镜头里会让模型把镜头拉开、把人拍进来的动作
_PULL = re.compile(r"前送|送到|递到|举起|举到|举高|拿远|拿近|拉远|拉近|凑近")
# 稳定性 full 少碰商品（12-05 用户定）：动作里不摸、不捏、不撕、不掀、不转
_TOUCH = re.compile(r"摸|抚|摩挲|滑过|划过|捏|抠|撕|掀|转动|旋转")
# 稳定性 full 的主播镜头（第四轮）：商品放在桌上，主播不拿起、不碰
_LIFT = re.compile(r"拿|举|捧|握|托|端起|抓|提起|按|碰|点一下|点了点|轻点")
# 主播镜头的动作写了拿、碰、摸这类（12-06 dev 走查：写稿模型连写几遍「轻点」，
# 整篇被打回、10 分钟后写稿失败）：不打回，由代码改成下面两种之一，记一笔 usage
TALK_POINT = "在旁边用手指向桌上的商品"
TALK_GESTURE = "手势示意桌上的商品"
_POINTING = re.compile(r"指|点|碰|按|摸|抚|触")


# 品类组：卖点讲法和画面的对应、语气（12-03 打法手册第 5 节，按 50 条真实样本归纳）
WAY = {
    "细节": "不出脸的特写对准它，或主播把商品往镜头前送一下",
    "体验感受": "上手：摸、轻按、手指抹过",
    "使用场景": "不出脸的效果镜头（商品在用的位置），或主播比划着讲",
    "参数数字": "特写对准商品身上印着的字，商品上没有的就只讲",
    "颜色外观": "主播把商品往镜头前送一下，或特写",
}
GROUPS: dict[str, dict[str, Any]] = {
    "美妆个护": {
        "categories": (
            "面部护肤",
            "彩妆",
            "身体护理",
            "洗护发",
            "香水香氛",
            "个护电器",
        ),
        "tone": "像闺蜜聊天，分享自己的使用感受",
        "show_map": {
            "质地": "上手镜头：手指轻轻抹过商品表面（不开盖、不挤出）",
            "肤感": "主播用手摸一下手背",
            "香味": "主播讲闻到的感觉，画面不拍效果",
            "功效": "不拍前后对比，只讲自己的感受",
        },
        "forbid": "",
    },
    "服饰配饰": {
        "categories": (
            "女装",
            "男装",
            "鞋靴",
            "内衣家居服",
            "珠宝饰品",
            "箱包配饰",
            "运动户外",
        ),
        "tone": "像闺蜜聊天，或者认真测评",
        "show_map": {
            "面料": "上手镜头：手指捏起、摸一下",
            "细节": "特写镜头对准细节（扣子、走线、五金）",
            "搭配": "主播比划着讲（没有第二件衣服时不拍搭配）",
            "上身效果": "效果镜头：低头看挎在身上或拿在手里的样子",
        },
        "forbid": "",
    },
    "食品保健": {
        "categories": ("零食", "饮料冲调", "生鲜速食", "保健品"),
        "tone": "平静地讲自己每天在吃什么",
        "show_map": {
            "口感": "主播讲吃起来的感觉，画面不拍吃",
            "成分": "特写对准包装上的字（只讲包装上看得到的）",
        },
        "forbid": "保健品不说治疗、预防疾病之类的功效。",
    },
    "家居母婴宠物": {
        "categories": (
            "家纺",
            "厨具餐具",
            "家居日用收纳",
            "母婴用品",
            "清洁用品",
            "宠物",
        ),
        "tone": "像闺蜜聊天，讲在家里怎么用",
        "show_map": {
            "面料": "上手镜头：手按一下",
            "收纳": "效果镜头：低头看它放在用的位置",
            "清洁效果": "只拍手边用的样子，不拍编造的前后对比",
        },
        "forbid": "",
    },
    "家电数码": {
        "categories": ("3C数码", "手机配件", "厨房小家电", "清洁电器"),
        "tone": "认真测评，讲清楚用在什么场景",
        "show_map": {
            "功能": "上手镜头：指尖轻按一下按键（一步到位的动作）",
            "参数": "特写对准机身上的字",
            "大小": "主播拿在手里比给镜头看",
        },
        "forbid": "",
    },
}

SCENES: tuple[dict[str, Any], ...] = (
    {
        "key": "koubo_sofa",
        "name": "客厅沙发上",
        "prompt": "人坐在客厅沙发上对着手机镜头，身后是浅色墙面和沙发靠垫",
        "light": "白天窗边的自然光",
        "props": ["落地灯", "浅色靠垫", "窗边的绿植"],
    },
    {
        "key": "koubo_desk",
        "name": "书桌前",
        "prompt": "人坐在自己房间书桌前的椅子上对着手机镜头，身后是书架和床的一角",
        "light": "白天窗边的自然光",
        "props": ["书架", "台灯", "床上的抱枕"],
    },
    {
        "key": "koubo_bedside",
        "name": "卧室床边",
        "prompt": "人坐在卧室床边对着手机镜头，身后是衣柜门和床头的一角",
        "light": "晚上室内柔和的暖白色顶灯",
        "props": ["木质衣柜", "床头柜", "素色床品"],
    },
    {
        "key": "koubo_window",
        "name": "窗边",
        "prompt": "人站在家里窗边对着手机镜头，身后是白色纱帘和一小段墙面",
        "light": "白天透过纱帘的柔和自然光",
        "props": ["白色纱帘", "窗台上的小盆栽", "墙边的小边柜"],
    },
)


def plan_of(target: int) -> tuple[str, tuple[Beat, ...]]:
    """成片时长 → 镜头结构。28 是稳定性 full 的 4 镜版；30 秒以上（旧项目存的 30）
    按标准版，否则短版。"""
    if int(target or 0) == FULL_TARGET:
        return PLANS[FULL_TARGET]
    return PLANS[35] if int(target or 0) >= 30 else PLANS[18]


def is_full(data: dict[str, Any]) -> bool:
    """这条是稳定性 full 的 4 镜版（稿子上 ``plan``，写稿时看 ``target``）。"""
    return data.get("plan") == "full" or int(data.get("target") or 0) == FULL_TARGET


def on_desk(script: dict[str, Any]) -> bool:
    """第四轮（12-05 用户定）的稿子：商品摆在主播面前的桌上，主播不拿、不碰；
    插入镜头商品也放在桌上、手在旁边指，不开盖。"""
    return is_full(script) and bool(script.get("on_desk"))


def is_talk(script: dict[str, Any], index: int) -> bool:
    """这一镜是不是人物对镜头说话（否则是不出脸的插入镜头，画外音）。"""
    shots = script.get("shots") or []
    return index < len(shots) and shots[index].get("kind") == TALK


def speaking(script: dict[str, Any]) -> list[bool]:
    return [is_talk(script, index) for index in range(len(script.get("shots") or []))]


def _insert(script: dict[str, Any], index: int) -> str:
    """插入镜头是哪一种；旧稿子的插入镜头都是特写。"""
    scale = str((script.get("shots") or [{}])[index].get("scale") or "")
    return scale if scale in INSERTS else CLOSE_UP


def _gender(data: dict[str, Any]) -> str:
    return GENDERS.get(str(data.get("gender") or ""), GENDERS[DEFAULT_GENDER])


def _pronoun(data: dict[str, Any]) -> str:
    return "他" if str(data.get("gender") or "") == "male" else "她"


def _flag(value: Any, name: str) -> bool:
    """建项目表单里的开关：空串 = 关（默认），on / off。"""
    text = str(value or "").strip().lower()
    if text in ("", "off", "false", "0"):
        return False
    if text in ("on", "true", "1"):
        return True
    raise ValueError(f"{name}只能选开或关。")


def options(
    *, gender: str = "", cta: str = "", lip: str = "", **_ignored: Any
) -> dict[str, Any]:
    """建项目时这个功能多存的设置：出镜人物的性别（默认女；有人物照时以照片为准）、
    下单引导（默认关）、口型精修（默认关，成片前在项目页也能改）。"""
    value = gender.strip() or DEFAULT_GENDER
    if value not in GENDERS:
        raise ValueError("出镜人物只能选女或男。")
    return {
        "gender": value,
        "cta": _flag(cta, "下单引导"),
        "lip_refine": _flag(lip, "口型精修"),
    }


def context(settings_json: dict[str, Any]) -> dict[str, Any]:
    gender = str(settings_json.get("gender") or DEFAULT_GENDER)
    return {
        "gender": gender if gender in GENDERS else DEFAULT_GENDER,
        "cta": settings_json.get("cta") is True,
    }


def known(product: dict[str, Any]) -> dict[str, Any] | None:
    """重写时不再花看图调用：品类和人物、场景照上一次已经认过。"""
    if not product.get("category"):
        return None
    found: dict[str, Any] = {
        "category": product["category"],
        "dense_text": bool(product.get("dense_text")),
    }
    if isinstance(product.get("seen"), dict) and product["seen"]:
        found["seen"] = product["seen"]
    return found


def product_extras(script: dict[str, Any]) -> dict[str, Any]:
    return {"seen": script["seen"]} if script.get("seen") else {}


# ------------------------------------------------------------------ 取场景


def pick_scene(
    library: Library,
    category: str,
    taken: list[str],
    skip: int,
    found: dict[str, Any],
) -> dict[str, Any]:
    """一个适合人对着手机镜头讲的地方。全片只用这一个地方。

    用户上传了场景照就用它（不能换）。否则用内置的几个，轮换办法和别的功能一样：
    本工作区最近没用过的优先；``skip`` = 点了几次「换场景」。
    """
    del category  # 口播带货的取景不看品类
    uploaded = (found.get("seen") or {}).get(SCENE)
    if uploaded:
        return refs_kit.upload_scene(uploaded, pool="口播带货", source="koubo-upload")
    used = [ref.split("#")[0] for ref in taken if ref]
    order = sorted(
        range(len(SCENES)), key=lambda i: (used.count(str(SCENES[i]["key"])), i)
    )
    scene = SCENES[order[skip % len(order)]]
    return {
        "source": f"内置（口播带货）（{library.scene_pool.get('generated_at')}）",
        "ref": f"{scene['key']}#{used.count(str(scene['key']))}",
        "key": scene["key"],
        "name": scene["name"],
        "pool": "口播带货",
        "from": FEATURE,
        "thin": False,
        "category_low_sample": False,
        "scene": scene["prompt"],
        "surface": None,
        "props": list(scene["props"]),
        "variant": None,
        "light": scene["light"],
        "use_candidates": [],
        "choices": len(order),
    }


# ------------------------------------------------------------------ 写稿提示词


def group_of(category: str) -> dict[str, Any]:
    """品类 → 品类组（卖点讲法、语气）；认不出的按家居。"""
    for group in GROUPS.values():
        if category in group["categories"]:
            return group
    return GROUPS["家居母婴宠物"]


def _range(beats: tuple[Beat, ...]) -> tuple[int, int]:
    low = high = 0
    for beat in beats:
        a, b = beat_chars(beat)
        low, high = low + a + 1, high + b - 1
    return low, high


def beat_chars(beat: Beat) -> tuple[int, int]:
    """这一镜口播合计的字数范围（宽松的那一头；提示词里各收 1 字）。"""
    if beat.kind == TALK:
        return {3: TALK_TRIO, 2: TALK_PAIR}.get(beat.lines, TALK_LINE)
    return CLOSE_PAIR if beat.lines == 2 else CLOSE_LINE


def chars_range(target: int) -> tuple[int, int]:
    """全片口播字数。字数跟着镜头结构走（人物镜头的模型语速定了每镜装多少字）。"""
    return _range(plan_of(target)[1])


def _shot_rules(beats: tuple[Beat, ...]) -> str:
    rows = []
    for number, beat in enumerate(beats, 1):
        if beat.kind == TALK:
            low, high = beat_chars(beat)
            size = (
                f"{beat.lines} 句，每句 10–16 字，合计 {low + 1}–{high - 1} 字"
                if beat.lines > 1
                else "1 句，10–16 字"
            )
            rows.append(
                f"- 镜头 {number}：kind 写「{TALK}」，scale 写「{beat.scale}」。"
                f"主播对着镜头说，{size}。这一镜讲：{beat.role}。"
            )
            continue
        what = {
            CLOSE_UP: "镜头贴近拍商品的一个细节，画面就是这句话讲的那个细节",
            HANDS_ON: (
                "商品放在面前的桌面上（或手从底部托着），另一只手在旁边指着、比划这句"
                "讲到的地方，手指不碰商品表面，画面就是这句话讲的那个体验"
                if beats is FULL
                else "手对商品做一个一步到位的小动作（摸一下、轻按一下、手指沿着边缘"
                "抹过去），画面就是这句话讲的那个体验"
            ),
            IN_USE: "商品在用起来的位置或状态（放在手边桌上、挎在身侧、"
            "拿在手里正在用），画面就是这句话讲的那个场景",
        }[beat.scale]
        low, high = beat_chars(beat)
        size = (
            f"{beat.lines} 句，每句 {CLOSE_LINE[0] + 1}–{CLOSE_LINE[1] - 1} 字，"
            f"合计 {low + 1}–{high - 1} 字"
            if beat.lines > 1
            else f"1 句，{CLOSE_LINE[0] + 1}–{CLOSE_LINE[1] - 1} 字"
        )
        rows.append(
            f"- 镜头 {number}：kind 写「{CLOSE}」，scale 写「{beat.scale}」。"
            f"拿着商品的人自己低头看的视角，不出现人脸，口播是画外音，"
            f"{size}。{what}。"
            f"这一镜讲：{beat.role}。"
        )
    return "\n".join(rows)


def system_prompt(target: int, found: dict[str, Any]) -> str:
    beats = plan_of(target)[1]
    low, high = _range(beats)
    gender = _gender(found)
    group = group_of(str(found.get("category") or ""))
    show_map = "；".join(f"{a} → {b}" for a, b in {**WAY, **group["show_map"]}.items())
    real = refs_kit.has(found, PERSON)
    person = (
        "用户上传了人物照，画面里的人就是照片里的这个人。照用户消息里的看图结果写："
        "大概年龄、发型、发色；不写衣服（衣服照照片里的穿）。"
        "不要写名字，不要写成明星或网红。"
        if real
        else f"一位虚构的普通{gender}性，写清大概年龄（二十多岁到三十出头）、发型、"
        "穿什么（家常衣服，纯色，没有任何文字和标志，袖子的颜色款式写清楚）。"
        "长相普通自然，不化浓妆；不要写成明星、网红或任何真实人物的样子，不要写名字。"
    )
    scene = (
        "用户上传了场景照，地点就是照片里的这个地方：照用户消息里的看图结果写一句完整"
        "的画面描述（人站在或坐在哪、身后看得到什么），不换地方。"
        if refs_kit.has(found, SCENE)
        else "用户消息里的「主场景」，用你自己的话写成一句完整的画面描述：人在哪、"
        "身后看得到什么；用户消息里给的周围的东西保留两三件；不出现带可读文字的东西"
        "和别的人。"
    )
    cta = (
        "- 最后一句可以自然地带一句下单引导（例如「喜欢的可以去下单试试」），只放在"
        "最后一句；不说限时、最后几件、马上涨价这类催促的话。"
        if found.get("cta")
        else "- 不催单，不说链接、购物车、小黄车、下单、直播间。"
    )
    full = is_full({"target": target})
    # 第四轮（12-05 用户定）：口播不按品类放开，主播和插入镜头都不碰商品；
    # 拆开、倒出这类使用动作只留给桌拍
    hold_rule = (
        "两个人物镜头里，商品都摆在主播面前的桌面或茶几上（同一个位置），完整入镜、"
        "正面朝镜头，不被手挡住；主播坐在桌后对镜头讲，不拿起、不碰商品，最多用手"
        "在旁边示意或指向它。两个不出脸的镜头和人物镜头是同一个地方、同一张桌子，"
        "商品还放在桌上，手在旁边指着、比划；手不撕封口、不掀盖、不抽、"
        "不摸商品表面的图案和文字。"
        if full
        else "三个人物镜头里商品的拿法要不一样：第一个举在胸前，中景拿在腰前，"
        "后面的举在肩膀旁边（不挡脸和嘴）。"
    )
    send_rule = (
        f"人物口播镜头里商品放在桌上、主播不碰它，不写「{SEND}」和"
        f"「{lines_kit.HANDS_ON}」；主播用手指着桌上的商品讲到的地方，写"
        f"「{lines_kit.HOLDING}」（这一版就是指着桌上的商品给人看，不是拿起来）；"
        f"只是讲，写「{JUST_TALK}」。"
        if full
        else f"主播把商品往镜头前送一点让人看清讲到的地方，写「{SEND}」；"
        f"主播用手摸一下、轻按一下讲到的地方，写「{lines_kit.HANDS_ON}」；"
        f"只是拿着给镜头看，写「{lines_kit.HOLDING}」；只是拿着讲，写「{JUST_TALK}」。"
    )
    share = FULL_SHOW_SHARE if full else SHOW_SHARE
    hard_rule = (
        "这些动作一律不写（现在的视频模型做不好）：开盖、拧开、挤出、倒出、"
        "按压泵头、翻面、转动商品、换手、把商品放下再拿起、拆包装、拉拉链、戴上或穿上。"
    )
    insert_hand = (
        "商品放在桌上不动，手只在旁边指、比划，或轻点商品旁边的桌面，"
        "手指不碰商品表面的图案和文字；不写摸、抚、滑过、捏、按商品表面。"
        if full
        else "握着商品的那只手握法和位置不变，另一只手只做指、轻点、沿表面慢慢滑过、"
        "轻捏或轻按。"
    )
    talk_moves = (
        "用手在旁边示意或指向桌上的商品（手不碰商品，不拿起来）、点头"
        if full
        else "把商品轻轻晃一下、往镜头前送一点再收回、用另一只手的手指点一下或摸一下"
        "讲到的地方、点头"
    )
    map_note = (
        "。这一版商品一直放在桌上：参考里写「往镜头前送」「摸、轻按」的，改成不出脸"
        "镜头里手在商品旁边指，或主播指着桌上的商品讲"
        if full
        else ""
    )
    look = (
        "一个普通人坐在自己生活的地方，商品摆在面前的桌上，对着手机镜头讲"
        if full
        else "一个普通人在自己生活的地方，手里拿着商品对着手机镜头讲"
    )
    desk_rule = (
        "【最重要：人物口播镜头里不碰商品】商品一直摆在主播面前的桌上。人物口播镜头"
        "的 action 只能写「用手指向桌上的商品」「手势示意」「点头」这一类；"
        "不能出现拿、举、捧、握、托、碰、轻点、摸、往前送这些字。\n"
        '- 正确：{"text": "这个设计我是真的喜欢", "action": "用手指向桌上的商品", '
        f'"shows": "{lines_kit.HOLDING}"}}\n'
        "- 错误：action 写「轻点盖子」「拿起商品给镜头看」（主播碰了商品）\n"
        if full
        else ""
    )
    return f"""你在给一条「真人出镜带货」短视频写口播稿和分镜。这种视频的样子：{look}，像在跟朋友聊天；中间插几个不出脸的镜头，演示正在讲的那个卖点。像随手拍的，不是广告片。
【结构】恰好 {len(beats)} 个镜头，顺序和要求如下：
{_shot_rules(beats)}
- view 写这个镜头一开始的画面：人在哪、怎么坐或站、商品在画面里的位置和大小、周围看得到什么。不超过 40 字。{hold_rule}
【口播】
- 口播总字数（不算标点）{low}–{high} 字。不为凑时长加字。
- 口吻：{group["tone"]}。第一人称，有个人感受，口语，可以自然地带「真的」「就是」「而且」「你看」这类口头语（全片最多 3 个）。不要书面语、排比、广告腔，不要「它不仅…还…」。
- 开头方式、段落顺序、卖点讲法、结尾方式和语气，按用户消息里【这一条的写法】来。
- 不要打招呼，不要用「你是不是也…」这种痛点提问开头。第一句或第二句里说出品类词（例如「保温杯」「手提包」「耳机」）。
- 只讲用户给的卖点和商品图上看得见的东西。不编功效、不编数据、不编成分、不编别人的评价。用户没给价格就完全不提价格。{group["forbid"]}
{cta}
- 人物口播镜头的台词不出现英文字母和阿拉伯数字（主播念这些容易念错）；品牌、型号、数字放到不出脸镜头的画外音里讲（数字写成汉字也行）。句子顺口好念，一句话中间最多一个逗号。
- 一句话只讲一个卖点。看不见、拍不出来的卖点（材质成分、内部结构、看不到的参数）不单独写成一句，也不放进不出脸的镜头；把它并进人物口播镜头里一句有画面演示的话里顺带一提。
【每句都要写 point 和 shows】
- point：这句讲的是哪条卖点（照抄用户给的那一条卖点原文）；开头结论、收尾这类不讲具体卖点的句子写 null。
- shows：这句说的时候画面怎么配合它。
  - 不出脸镜头里的句子：特写镜头写「{lines_kit.INSERT}」，上手镜头写「{lines_kit.HANDS_ON}」，效果镜头写「{lines_kit.RESULT}」；画面必须真的在演示这句讲的东西。
  - 人物口播镜头里的句子：{send_rule}
  - 全片讲卖点的句子（point 不为 null）里，至少 {round(share * 100)}% 的 shows 不能是「{JUST_TALK}」或「{lines_kit.HOLDING}」。
- 讲「{FUNCTION_KIND}」类卖点（商品能做什么）的句子，shows 必须是「{lines_kit.HANDS_ON}」或「{lines_kit.RESULT}」。
- point_kinds：用户给的每条卖点标一个种类：{"、".join(POINT_KINDS)}。
- 卖点讲法和画面的对应参考：{show_map}{map_note}
{desk_rule}【动作】每句配一个动作（action，不超过 24 字），要和 shows 对得上：
- 人物口播镜头里，主播一直对镜头说话，动作只能是这些简单的：{talk_moves}。商品不要挡住嘴。动作里不用再写「对镜头说话」。
- 不出脸的镜头里只有手在动：一个一步到位的小动作，动作慢、幅度小；手和商品离镜头的远近不变（不写往前送、举起来、拿远、递到镜头前）。{insert_hand}
- {hard_rule}
- 商品正面始终朝向镜头，手指不挡住品牌字；盖子、提手、肩带等部件不离开商品本体。口播讲到商品图上看不见的部位时，画面不去展示它。
【人物和场景】
- person：{person}
- hand：手和袖口的描述（和人物一致，指甲干净无美甲）。
- scene：{scene}
- light：沿用主场景的光线，写具体（例如「白天窗边的自然光」）。
只输出一个 JSON 对象，不要解释：
{{"scene": "场景，一句话", "light": "光线", "person": "人物", "hand": "手", "product_word": "口播里用来称呼商品的那个词", "point_kinds": [{{"point": "卖点原文", "kind": "{"|".join(POINT_KINDS)}"}}], "shots": [{{"kind": "人物口播|手持特写", "scale": "按上面的顺序", "view": "镜头开始时的画面", "lines": [{{"text": "口播原句", "point": "卖点原文或 null", "shows": "{"|".join(lines_kit.SHOWS)}", "action": "画面动作"}}]}}]}}"""  # noqa: E501


def user_text(
    product: dict[str, Any],
    category: str,
    found: dict[str, Any],
    pick: dict[str, Any],
    brief: str,
    rows: list[dict[str, Any]],
) -> str:
    seen = found.get("seen") or {}
    if refs_kit.has(found, PERSON):
        look = str((seen.get(PERSON) or {}).get("person") or "")
        who = f"出镜人物：用户上传的人物照（{_gender(found)}性）。看图结果：{look}。"
    else:
        who = f"出镜人物：{_gender(found)}性，虚构的普通人。"
    if refs_kit.has(found, SCENE):
        who += "主场景来自用户上传的场景照（上面是看过照片后的描述），不要换地方。"
    who += "这一条{}下单引导。\n\n".format("可以带" if found.get("cta") else "不带")
    return scripts._user_text(product, category, False, pick, who + brief, rows)


# ------------------------------------------------------------------ 规格检查


def normalize(raw: dict[str, Any], beats: tuple[Beat, ...]) -> None:
    """镜头的用途和景别是固定的：按位置写回去，不靠模型抄对。插入镜头里句子的 shows
    由镜头定（``INSERT_SHOWS``）；shows 也写进 ``tag``（旧页面显示的那一格）。"""
    shots = raw.get("shots")
    if not isinstance(shots, list):
        return
    for beat, shot in zip(beats, shots, strict=False):
        if not isinstance(shot, dict):
            continue
        shot["kind"], shot["scale"], shot["where"] = beat.kind, beat.scale, "主场景"
        for line in shot.get("lines") or []:
            if not isinstance(line, dict):
                continue
            if beat.kind == CLOSE:
                line["shows"] = INSERT_SHOWS[beat.scale]
            line["tag"] = str(line.get("shows") or "")


def fix_talk_actions(raw: dict[str, Any], beats: tuple[Beat, ...]) -> int:
    """稳定性 full（商品摆在桌上）：人物口播镜头里动作写了拿、举、捧、握、托、碰、
    轻点、摸、往前送这类的，改成「指向桌上的商品」或「手势示意」；返回改了几句。
    插入镜头和别的检查不动。"""
    fixed = 0
    for beat, shot in zip(beats, raw.get("shots") or [], strict=False):
        if beat.kind != TALK or not isinstance(shot, dict):
            continue
        for line in shot.get("lines") or []:
            if not isinstance(line, dict):
                continue
            action = str(line.get("action") or "")
            if not (
                _LIFT.search(action) or _PULL.search(action) or _TOUCH.search(action)
            ):
                continue
            line["action"] = TALK_POINT if _POINTING.search(action) else TALK_GESTURE
            fixed += 1
    return fixed


def _lines(raw: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        line
        for shot in raw.get("shots") or []
        if isinstance(shot, dict)
        for line in shot.get("lines") or []
        if isinstance(line, dict)
    ]


def script_problems(
    raw: dict[str, Any], target: int, found: dict[str, Any]
) -> tuple[int, list[str]]:
    """(总字数, 不合规格的地方)。人物镜头的字数卡得紧：再长模型说不完。"""
    beats = plan_of(target)[1]
    full = is_full({"target": target})
    normalize(raw, beats)
    if full:
        fixed = fix_talk_actions(raw, beats)
        if fixed:
            raw["action_fixes"] = int(raw.get("action_fixes") or 0) + fixed
    problems: list[str] = []
    shots = raw.get("shots")
    if not isinstance(shots, list):
        return 0, ["没有 shots 数组"]
    if len(shots) != len(beats):
        problems.append(
            f"镜头数是 {len(shots)}，必须恰好 {len(beats)} 个，kind 依次是 "
            + "、".join(beat.kind for beat in beats)
        )
    total = 0
    for number, (beat, shot) in enumerate(zip(beats, shots, strict=False), 1):
        if not isinstance(shot, dict):
            problems.append(f"镜头 {number} 不是对象")
            continue
        lines = [line for line in shot.get("lines") or [] if isinstance(line, dict)]
        counts = [len(scripts.plain(line.get("text", ""))) for line in lines]
        count = sum(counts)
        total += count
        actions = "；".join(str(line.get("action") or "") for line in lines)
        if any(not value for value in counts):
            problems.append(f"镜头 {number} 有空的口播句")
        if len(lines) != beat.lines:
            problems.append(f"镜头 {number} 有 {len(lines)} 句，必须 {beat.lines} 句")
        low, high = beat_chars(beat)
        if beat.kind == TALK:
            if beat.lines > 1 and not low <= count <= high:
                problems.append(
                    f"镜头 {number} 是人物口播，口播 {count} 字，"
                    f"必须 {low + 1}–{high - 1} 字"
                )
            if any(not TALK_LINE[0] <= value <= TALK_LINE[1] for value in counts):
                problems.append(
                    f"镜头 {number} 是人物口播，每句必须 10–16 字，现在是 {counts}"
                )
            said = "".join(str(line.get("text") or "") for line in lines)
            if _ASCII.search(said):
                problems.append(
                    f"镜头 {number} 是人物口播，台词里不能有英文字母和数字，"
                    "换成中文说法，或挪到不出脸的镜头里讲"
                )
            allowed = FULL_TALK_SHOWS if full else TALK_SHOWS
            if any(line.get("shows") not in allowed for line in lines):
                problems.append(
                    f"镜头 {number} 是人物口播，shows 只能是 " + " / ".join(allowed)
                )
            lift = (_PULL.search(actions) or _LIFT.search(actions)) if full else None
            if lift:
                problems.append(
                    f"镜头 {number} 是人物口播，动作里有「{lift.group(0)}」：商品放在"
                    "桌上，主播不拿起、不碰，只用手在旁边示意或指向它"
                )
        else:
            each = "每句" if beat.lines > 1 else ""
            if any(not CLOSE_LINE[0] <= value <= CLOSE_LINE[1] for value in counts):
                problems.append(
                    f"镜头 {number} 是不出脸的镜头，{each}必须 "
                    f"{CLOSE_LINE[0] + 1}–{CLOSE_LINE[1] - 1} 字，现在是 {counts}"
                )
            if beat.lines > 1 and not low <= count <= high:
                problems.append(
                    f"镜头 {number} 是不出脸的镜头，合计必须 {low + 1}–{high - 1} 字，"
                    f"现在是 {count}"
                )
            regrip = scripts.regrip_problem(
                [str(line.get("action") or "") for line in lines]
            )
            if regrip:
                problems.append(
                    f"镜头 {number} 不出脸，{regrip}；整个镜头同一只手、"
                    "同一种握法、商品留在原位，另一只手"
                    + ("只在旁边指" if full else "只做指、轻点、沿表面滑过、轻捏")
                )
            elif _PULL.search(actions):
                problems.append(
                    f"镜头 {number} 不出脸，动作里不能把商品往前送、举起或"
                    "拿远拿近，只写手指的小动作"
                )
        touch = _TOUCH.search(actions) if full else None
        if touch:
            problems.append(
                f"镜头 {number} 的动作里有「{touch.group(0)}」：这一版手不碰商品"
                "表面，改成在旁边指"
            )
    every = _lines(raw)
    for line in every:
        hard = HARD.search(str(line.get("action") or ""))
        if hard:
            problems.append(
                f"动作「{line.get('action')}」里有做不好的动作（{hard.group(0)}），"
                "换成摸、轻按、点一下、往前送"
            )
    texts = [str(line.get("text") or "") for line in every]
    # 开了下单引导：只有最后一句可以带
    for text in texts[:-1] if found.get("cta") else texts:
        if CTA_WORDS.search(text):
            problems.append(f"「{text}」有下单引导，不要")
    word = str(raw.get("product_word") or "")
    if word and word not in "".join(texts[:2]):
        problems.append(f"前两句里要说出「{word}」")
    # point / shows 的共用检查（point 对得上的原地改成卖点原文）
    points = tuple(_points(found))
    rules = lines_kit.LineRules(
        points=points,
        shown_share=0,
        function_points=lines_kit.function_points(raw, points),
    )
    problems += lines_kit.check(raw, rules)
    share = shown_share(every)
    need = FULL_SHOW_SHARE if full else SHOW_SHARE
    if share is not None and share < need:
        problems.append(
            f"讲卖点的句子里画面有配合的只占 {share:.0%}，至少 "
            f"{round(need * 100)}%（{JUST_TALK}、{lines_kit.HOLDING}不算）"
        )
    low, high = _range(beats)
    if not low <= total <= high:
        problems.append(f"总字数 {total}，必须在 {low}–{high} 之间")
    for field in ("scene", "light", "person", "hand"):
        if not str(raw.get(field) or "").strip():
            problems.append(f"缺少 {field}")
    problems += scripts.opening_problems(raw)
    return total, problems


def _points(found: dict[str, Any]) -> list[str]:
    """用户写的卖点，一条一条（和写稿时给模型看的拆法一样）。"""
    return lines_kit.split_points((found.get("product") or {}).get("info"))


def shown_share(lines: list[dict[str, Any]]) -> float | None:
    """讲卖点的句子里，画面有配合（不是只讲、拿着展示）的占多少；没有讲卖点的句子
    返回 None。"""
    sell = [line for line in lines if line.get("point")]
    if not sell:
        return None
    return sum(line.get("shows") not in NOT_SHOWN for line in sell) / len(sell)


def extras(raw: dict[str, Any], found: dict[str, Any]) -> dict[str, Any]:
    """口播带货的稿子比手持讲解多存的字段（每句的 point / shows 由
    ``ecom_talk_lines.line_fields`` 存在句子上）。"""
    target = int(found.get("target") or SECONDS[0])
    plan, beats = plan_of(target)
    low, high = _range(beats)
    share = shown_share(_lines(raw))
    data: dict[str, Any] = {
        "feature": FEATURE,
        "plan": plan,
        "gender": str(found.get("gender") or DEFAULT_GENDER),
        "person": scripts._trim(raw.get("person")),
        "cta": bool(found.get("cta")),
        "shows_share": None if share is None else round(share, 2),
        "point_kinds": lines_kit.point_kinds(raw, tuple(_points(found))),
        "chars_min": low,
        "chars_max": high,
    }
    if plan == "full":
        # 第四轮（12-05 用户定）：商品摆在主播面前的桌上，出首帧、出视频、核对按它写。
        # 第三轮的稿子没有这一项（主播拿着商品，插入镜头按品类放开 ``use``），照旧
        data["on_desk"] = True
        if raw.get("action_fixes"):
            # 主播镜头的动作被代码改写过几句（``fix_talk_actions``），写稿后记进 usage
            data["action_fixes"] = int(raw["action_fixes"])
    # 用了人物 / 场景照：出首帧、出视频的提示词按它写；看图的结果存起来，重写时不再看
    data.update(refs_kit.script_fields(found))
    return data


# ------------------------------------------------------------------ 镜头秒数和配音


def clip_need(script: dict[str, Any], index: int, need: float) -> float:
    """这一镜的片段至少要多长（``need`` 是这一镜配音的时长）。"""
    if is_talk(script, index):
        return need * TALK_SLOWER + TALK_EXTRA
    return need + CLOSE_EXTRA


def voice_limit(script: dict[str, Any], index: int, room: float) -> float:
    """片段里留给配音的 ``room`` 秒，这一镜的配音最长能多长（``clip_need`` 反过来）。"""
    if is_talk(script, index):
        return max(1.0, (room - TALK_EXTRA) / TALK_SLOWER)
    return max(1.0, room - CLOSE_EXTRA)


def voice_target(script: dict[str, Any], target: float) -> float:
    """配音校语速时的目标总长：按字数算，不去凑成片时长（成片由人物镜头的语速定）。"""
    chars = int(script.get("chars") or 0)
    return chars / VOICE_RATE if chars else target


# ------------------------------------------------------------------ 首帧和视频提示词

STYLE = (
    "这是普通人在自己生活的地方用手机竖着随手拍的一帧真实画面，不是广告、不是棚拍，"
    "构图不必端正，画质是手机直出的样子，皮肤有正常的纹理和瑕疵，不磨皮。"
)
KEEP = (
    "画面里的商品必须就是商品图里的这一件：外形、比例、颜色、材质、"
    "品牌标识和包装上的每一个字都和商品图完全一样，不改写、不增删任何文字和图案。"
)
NOTXT = "除了商品自己身上的字，画面里不要出现任何别的文字、字幕、水印、贴纸、边框。"
FICT = "人物是虚构的普通人，长相普通自然，不像任何明星或公众人物。"
REAL = (
    "人物就是人物照里的这个人：脸、五官、发型、发色、肤色、身材和衣服都和人物照"
    "一致，不换成别人。"
)
# 插入镜头的视频里背景不能变（12-04 dev：特写中段换成了别的房间）
SAME_BACKDROP = "背景和环境保持不变，和第一帧一样，不换房间、不换陈设。"
# 插入镜头的首帧提示词里都有这一句；``frame_refs`` 看到它就不带人物照
# （带了容易把脸画进来）
NO_FACE = (
    "画面里没有人脸：不出现脸、下巴、嘴、头发和肩膀以上的任何部分，"
    "只有手、手臂、腿和一小段衣服。"
)
# 第 2 镜起（以及重出第 1 镜时）带上同一条片子里的人物镜头做参考，加在提示词最前面
FOLLOW = (
    "最后一张参考图是同一条视频里的另一个镜头，只用来对齐这几样：同一个人"
    "（脸、发型、衣服）、同一双手和同样的衣袖、同一件商品、同一个地方、同一种光线。"
    "现在是另一个镜头，机位和景别换了，不要画成和它一样的构图；"
    "这个镜头如果只拍手和商品，人物的脸和头就不在画面里。"
)
PROD = (
    "商品的外形、颜色和身上的文字图案从头到尾保持不变，不变形、不出现新的文字；"
    "商品始终保持正面朝向镜头，不转动、不翻到背面；盖子、提手、肩带等部件始终连在"
    "商品上。"
)
SAME_PERSON = "人物就是首帧里的这个人，脸、发型、衣服从头到尾不变，不换人。"
SAME_PLACE = "地点以首帧为准，不换地方。"
# 插入镜头：拿着商品的人自己低头看（镜头对面没有人，模型就不会在商品后面补一个人）
POV = {
    CLOSE_UP: "景别是特写，第一人称视角：镜头就在拿着商品的人自己眼睛的位置，"
    "低头往下拍{who}自己手里的商品，商品占满大半个画面，画面对准这句讲到的地方",
    HANDS_ON: "景别是近景，第一人称视角：镜头就在拿着商品的人自己眼睛的位置，"
    "低头看{who}自己的手正在摸、按商品，商品和手占满大半个画面",
    IN_USE: "第一人称视角：镜头就在{who}自己眼睛的位置，低头看商品用起来的样子"
    "（放在手边、挎在身侧、拿在手里正在用），画面里只看得到{who}自己的手、手臂、腿"
    "和衣服下摆，看不到自己的脸，商品是画面的主角、清楚可见",
}


# 稳定性 full 的插入镜头：同一个地方，商品放在面前的桌面或茶几上，手在旁边比划
# （12-05 用户定少碰商品：不撕盖、不摸浮雕、不转、不往前送）
FULL_INSERT = (
    "第一人称视角，镜头就在{who}自己眼睛的位置往下看：商品放在面前的桌面或茶几上"
    "（就是这个地方的桌面），{who}的手在商品旁边指着、比划，手指不碰商品表面，"
    "商品完整、清楚、正面朝上，占画面一半左右，看得到一点桌面和周围的陈设"
)
HANDS_OFF_CLIP = (
    "商品放在原处不动，手只在旁边指着、比划：手不去摸、抠商品表面的图案、浮雕和文字，"
    "不撕、不掀盖子，不转动商品，不把商品往镜头前送。"
)
HANDS_OFF_TALK = "另一只手只在旁边指，不摸商品表面的图案和文字。"
# 消耗品（12-05 第三轮按品类放开）的插入镜头：手在用它
FULL_INSERT_USE = (
    "第一人称视角，镜头就在{who}自己眼睛的位置往下看：商品放在面前的桌面或茶几上"
    "（就是这个地方的桌面），{who}的手正在用它（{actions}里的一步，照这句的动作画成"
    "已经做到一半的样子，例如盖子已掀开、小袋已撕开、手里拿着抽出的一张、手背上已挤好"
    "一点），商品正面朝上、清楚可见，占画面一半左右，看得到一点桌面和周围的陈设"
)
HANDS_OFF_CLIP_USE = (
    "商品本体放在原处，手只做这一句写的那个使用动作（一步、幅度小）；除此之外手不去摸、"
    "抠商品表面的图案、浮雕和文字，不转动商品，不把商品往镜头前送。"
)
STEADY = (
    "商品一直稳稳拿在胸前同一个位置，正面朝镜头，不往镜头前送、不转、不翻、不放下。"
)
# 第四轮：主播镜头商品摆在面前的桌上（12-05 第三轮口播 4/4 镜拿在手里的商品被画成
# 彩色卡通盖）；机位固定，景别变化只靠合成时裁切推近（``TALK_ZOOM``）
DESK_FRAME = (
    "{who}坐在桌后，这件商品摆在{who}面前的桌面上、画面的中下部（底边离画面下沿留出"
    "一段距离），正面朝镜头，完整入镜、占画面宽度的三分之一左右，商品正面的品牌字"
    "清晰可读；{who}的双手自然放在桌面上商品的两旁，不拿、不碰商品，手不挡住商品"
)
DESK_TALK = (
    "商品一直放在桌上原来的位置不动，正面朝镜头，{who}不拿起、不碰它，手只在旁边"
    "示意或指向它，手不挡住商品。"
)
FIXED = (
    "固定机位：手机架在桌前一动不动，整段不推近、不拉远、不平移，"
    "人物和商品在画面里的大小和位置从头到尾和第一帧一样。"
)
# 合成时主播镜头从第 2 句起裁成近景、插入镜头第 2 句推近一点（中心按画面比例）
# 中心放在画面正中：12-05 小样里 0.4 把胸前的商品裁掉了大半，近景只剩脸
TALK_ZOOM = (1.35, 0.5, 0.5)
INSERT_ZOOM = (1.3, 0.5, 0.55)
# 第四轮商品摆在桌上（``on_desk``）：商品在画面下沿（12-05 小样首帧约 77%–95% 高），
# 居中推 1.35 会把它裁掉一半。改成少推一点、贴着画面底边裁（中心 y=1，裁切框
# 不出边界就是贴底）：商品整个留在画面里，脸也还在（可见约 17%–100% 的高度）
DESK_TALK_ZOOM = (1.2, 0.5, 1.0)
# 桌上商品的上沿在主播镜头原画面里的高度（比例）：12-05/06 小样首帧约 77%–79%，
# 视频里 78%–80%，取 75% 留余量。字幕挪到它上方（``caption_clear``）
DESK_PRODUCT_TOP = 0.75


def cuts(script: dict[str, Any], index: int) -> list[tuple[int, float, float, float]]:
    """稳定性 full：合成时这一镜切成两个画面——主播镜头第 1 句中景、第 2 句起近景；
    插入镜头第 2 句推近一点。别的稿子不切。"""
    shots = script.get("shots") or []
    if not is_full(script) or index >= len(shots):
        return []
    lines = list(shots[index].get("lines") or [])
    if len(lines) < 2:
        return []
    if is_talk(script, index):
        zoom = DESK_TALK_ZOOM if on_desk(script) else TALK_ZOOM
    else:
        zoom = INSERT_ZOOM
    return [(int(lines[1]), *zoom)]


def caption_clear(script: dict[str, Any], index: int) -> float | None:
    """商品摆桌上的稿子（``on_desk``）的主播镜头：字幕不能压住桌上的商品（12-06
    总控定），返回商品上沿在原画面里的高度；别的镜头、别的稿子 None（字幕照常）。"""
    if on_desk(script) and is_talk(script, index):
        return DESK_PRODUCT_TOP
    return None


def _person(script: dict[str, Any]) -> str:
    return str(script.get("person") or f"一位普通{_gender(script)}性")


def _place(script: dict[str, Any]) -> str:
    place = str((script.get("scene") or {}).get("text") or "")
    if refs_kit.has(script, SCENE):
        return f"地点就是场景照里的这个地方：{place}。光线：{script['light']}。"
    return f"地点：{place}。光线：{script['light']}。"


def _hold(script: dict[str, Any], index: int) -> str:
    """人物镜头里商品拿在哪：按这是第几个人物镜头轮换；收尾镜头和第一个一样。"""
    if is_full(script):
        return HOLD_STEADY
    talks = [i for i in range(len(script.get("shots") or [])) if is_talk(script, i)]
    order = talks.index(index) if index in talks else 0
    if order and index == talks[-1] and len(script["shots"][index]["lines"]) == 1:
        order = 0
    return HOLDS[order % len(HOLDS)]


def frame_prompt(script: dict[str, Any], index: int) -> str:
    """一镜的首帧提示词。商品图是第一参考；``FOLLOW`` 在出图时按有没有带另一镜再加。"""
    spec = script["shots"][index]
    first = script["lines"][spec["lines"][0]]
    who = _pronoun(script)
    head = STYLE + _place(script)
    if is_talk(script, index):
        real = refs_kit.has(script, PERSON)
        if on_desk(script):
            return (
                f"{head}画面里是{_person(script)}，手机架在桌前拍，中景：人物腰部以上"
                "和面前的一段桌面入镜，面对镜头，眼睛看着镜头，嘴微微张开像正在说话。"
                f"画面：{spec['view']}。{DESK_FRAME.format(who=who)}。"
                f"{KEEP}{REAL if real else FICT}{NOTXT}"
            )
        framing = (
            "近景：人物胸口以上入镜"
            if spec.get("scale") == "近景"
            else "中景：镜头退后一点，人物腰部以上入镜，腰前的商品完整入镜"
        )
        return (
            f"{head}画面里是{_person(script)}，手机架在面前拍，{framing}，"
            f"面对镜头，眼睛看着镜头，嘴微微张开像正在说话。画面：{spec['view']}。"
            f"{who}{_hold(script, index)}；商品正面的品牌字清晰可读，"
            "手握在商品的侧面或下半部，手指不挡住品牌字和图案；"
            f"商品不挡住{who}的嘴和脸。{KEEP}{REAL if real else FICT}{NOTXT}"
        )
    kind = _insert(script, index)
    if is_full(script):
        use = use_kit.of_script(script)
        insert = (
            FULL_INSERT_USE.format(who=who, actions=use_kit.ACTIONS[use])
            if use
            else FULL_INSERT.format(who=who)
        )
        return (
            f"{head}{insert}：{first['text']}。"
            f"只拍{script['hand']}和这件商品，镜头对面没有人，"
            f"画面里没有任何人的身体躯干。{first['action']}。{NO_FACE}{KEEP}{NOTXT}"
        )
    return (
        f"{head}{POV[kind].format(who=who)}：{first['text']}。"
        f"只拍{script['hand']}和这件商品，镜头对面没有人，"
        f"画面里没有任何人的身体躯干。{first['action']}。{NO_FACE}{KEEP}{NOTXT}"
    )


def _even_beats(script: dict[str, Any], index: int, seconds: int) -> str:
    """人物镜头的动作按句数平分这一镜（说话的快慢由模型定，不照配音的时间）。"""
    lines = script["lines"]
    indexes = script["shots"][index]["lines"]
    cuts = [round(seconds * k / len(indexes)) for k in range(len(indexes) + 1)]
    return "；".join(
        f"{a}–{b} 秒：{lines[i]['action']}"
        for i, a, b in zip(indexes, cuts[:-1], cuts[1:], strict=True)
        if b > a
    )


def beat_prompt(script: dict[str, Any], index: int, seconds: int) -> str:
    """一镜的出视频提示词。只给首帧。

    人物镜头：让模型自己把台词说出来（口型是它的，声音成片时换成我们的配音）。
    插入镜头：没有人说话，画面里从头到尾不出现人脸。
    """
    spec = script["shots"][index]
    place = str((script.get("scene") or {}).get("text") or "")
    who = _pronoun(script)
    if is_talk(script, index):
        said = "".join(str(script["lines"][i]["text"]) for i in spec["lines"])
        pause = "，两句话之间自然停顿一下" if len(spec["lines"]) > 1 else ""
        if on_desk(script):
            return (
                "普通人用手机竖拍的真实口播视频，手机架在桌前，"
                f"{FIXED}{script['light']}。{place}。"
                f"画面里是{_person(script)}，坐在桌后，{spec['scale']}，面前的桌上"
                f"摆着这件商品，商品正面朝向镜头。{who}全程看着镜头，一开始就开口，"
                f"用普通话、自然随意的语气说：「{said}」每个字都照着念，吐字清楚，"
                f"语速中等{pause}；说完就停，闭上嘴看着镜头，"
                f"不要多说别的话。只有{who}一个人的说话声，没有背景音乐。"
                "同时按时间依次做这些动作，动作慢、幅度小："
                f"{_even_beats(script, index, seconds)}。"
                f"{DESK_TALK.format(who=who)}{SAME_PERSON}{SAME_PLACE}{PROD}不要字幕。"
            )
        return (
            "普通人用手机竖拍的真实口播视频，手机架在面前，固定机位，"
            f"只有很轻微的晃动，{script['light']}。{place}。"
            f"画面里是{_person(script)}，{spec['scale']}，手里拿着这件商品，"
            f"商品正面朝向镜头。{who}全程看着镜头，一开始就开口，"
            f"用普通话、自然随意的语气说：「{said}」每个字都照着念，吐字清楚，"
            f"语速中等{pause}；说完就停，闭上嘴看着镜头，"
            f"不要多说别的话。只有{who}一个人的说话声，没有背景音乐。"
            "同时按时间依次做这些动作，动作慢、幅度小："
            f"{_even_beats(script, index, seconds)}。商品不要挡住{who}的嘴。"
            f"镜头不推拉、不切换画面。{SAME_PERSON}{SAME_PLACE}"
            f"{STEADY + HANDS_OFF_TALK if is_full(script) else ''}{PROD}不要字幕。"
        )
    kind = _insert(script, index)
    view = {
        CLOSE_UP: "第一人称视角的特写：镜头在拿着商品的人自己眼睛的位置，"
        "低头拍自己手里的商品，固定机位，浅景深",
        HANDS_ON: "第一人称视角的近景：镜头在拿着商品的人自己眼睛的位置，"
        "低头看自己的手摸、按商品，固定机位",
        IN_USE: "第一人称视角：镜头在人自己眼睛的位置，低头看商品用起来的样子，"
        "固定机位",
    }[kind]
    if is_full(script):
        view = (
            "第一人称视角：镜头在人自己眼睛的位置，低头看放在面前桌面上的商品和自己的手，"
            "固定机位" + ("，不推近、不拉远" if on_desk(script) else "")
        )
    return (
        f"普通人用手机竖拍的真实生活视频，{view}，"
        f"只有很轻微的晃动，{script['light']}。"
        f"全程只有{script['hand']}和这件商品，镜头对面没有人。"
        "画面里从头到尾不出现人脸和人的上半身：没有脸、下巴、嘴、头发、肩膀、胸口，"
        "镜头不上移、不拉远、不抬头，手和商品离镜头的远近不变，人不探头进画面。"
        f"镜头不推拉、不切换画面。{SAME_BACKDROP}"
        f"{scripts.STAY if is_full(script) else scripts.HOLD}"
        "按时间依次做这些动作，动作慢、幅度小、连贯自然："
        f"{scripts.beats(script, index, seconds)}。"
        f"{scripts.KEEP_ON}{PROD}"
        + (
            (HANDS_OFF_CLIP_USE if use_kit.of_script(script) else HANDS_OFF_CLIP)
            if is_full(script)
            else ""
        )
        + "没有人说话，没有旁白，没有音乐，只有很轻的环境声和手接触物品的声音。"
        "不要字幕。"
    )


def frame_refs(
    prompt: str,
    products: list[Path],
    refs: dict[str, list[Path]],
    peer: Path | None,
) -> tuple[str, list[Path]]:
    """用了人物 / 场景照时首帧的参考图（``ecom_talk_refs.frame_refs``）：人物照里的
    衣服照搬（口播带货不换衣服）。插入镜头（提示词里有 ``NO_FACE``）不带人物照，
    带了容易把脸画进来；同一个人由另一个镜头的首帧对齐手和衣袖。"""
    if NO_FACE in prompt:
        refs = {role: files for role, files in refs.items() if role != PERSON}
    return refs_kit.frame_refs(
        prompt, products, refs, peer, follow=FOLLOW, person_clothes=True
    )


# ------------------------------------------------------------------ 首帧核对

SAME_SYSTEM = """你是电商商品图的核对员。你会看到：先是用户上传的商品图（1–2 张），{person}最后一张是我们生成的画面（{scene}）。只输出一个 JSON 对象，不要解释：
{{"color": "一致|轻微偏差|明显不同", "shape": "一致|轻微偏差|明显不同", "text": "一致|部分走样|明显走样|看不清|商品本身没有文字", "front": true或false, "size_ok": true或false, {field}"note": "一句话：具体哪里和参考图不一样；都一样就写「无」"}}
- color：商品主体和主要部件的颜色。光线造成的明暗差别算一致。
- shape：外形和各部分的比例（高矮胖瘦、盖子、提手、肩带、泵头、开孔的位置和数量）。
- text：包装上的品牌名和主要文字、图案是否和商品图一样（多字、少字、错字、位置不对都算走样）。
- front：商品是不是正面朝向镜头（看得到商品图上的那一面）。
- size_ok：商品在画面里够不够大，主要标识能不能看清。{note}"""  # noqa: E501
LOOKS = (
    "\n- looks：生成画面里的人和人物照比，只比发型、发色和衣服（款式和颜色）这三样"
    "对不对得上；不判断是不是同一个人，不比脸。"
)
CLOSE_SYSTEM = """你是电商商品图的核对员。你会看到：先是用户上传的商品图（1–2 张），最后一张是我们生成的画面，它应该只拍手和这件商品，不出现人脸。只输出一个 JSON 对象，不要解释：
{"face": true或false, "color": "一致|轻微偏差|明显不同", "shape": "一致|轻微偏差|明显不同", "text": "一致|部分走样|明显走样|看不清|商品本身没有文字", "note": "一句话：具体哪里不对；都没问题就写「无」"}
- face：画面里出现了人的脸（眼睛、鼻子、嘴、下巴任何一样入镜都算；只有手、手臂、腿、衣服不算）。
- color：商品主体和主要部件的颜色。光线造成的明暗差别算一致。
- shape：商品的外形和部件（盖子、提手、泵头、开孔）是不是商品图上的样子。部件换了款式、多了或少了部件算明显不同；只是拍的角度不同、只拍到一部分不算。
- text：看得到的品牌名和主要文字是否和商品图一样。"""  # noqa: E501


def same_product(answer: dict[str, Any]) -> bool:
    """人物镜头首帧和参考图比的结果算不算过。颜色允许光线造成的轻微偏差；
    有人物照时发型、发色、衣服要对得上（看图模型说不准的不拦）。"""
    return (
        answer.get("color") in ("一致", "轻微偏差")
        and answer.get("shape") == "一致"
        and answer.get("text") in ("一致", "商品本身没有文字")
        and answer.get("front") is True
        and answer.get("size_ok") is True
        and answer.get("looks", "一致") in ("一致", "无法判断")
    )


def close_product_off(answer: dict[str, Any]) -> bool:
    """插入镜头首帧里的商品是不是明显不是商品图上的那一件。

    插入镜头只拍到一部分、角度也不同，所以只拦明显的：部件换了款式、颜色不对、
    品牌字明显走样；轻微的偏差放过，不为它重出。
    """
    return (
        answer.get("color") == "明显不同"
        or answer.get("shape") == "明显不同"
        or answer.get("text") == "明显走样"
    )


def _person_photo(script: dict[str, Any], frame: Path) -> Path | None:
    """用户给的人物照（和首帧在同一个项目目录，``person-1.*``）。"""
    if not refs_kit.has(script, PERSON):
        return None
    return next(iter(sorted(frame.parent.glob("person-1.*"))), None)


def frame_check(
    settings: Settings,
    script: dict[str, Any],
    index: int,
    products: list[Path],
    frame: Path,
) -> str:
    """看一次刚出的首帧。有问题返回一句话（带进提示词重出），没问题返回空串。

    人物镜头：和商品原图比颜色、外形比例、文字标识、是否正面、够不够大；有人物照时
    再和人物照比发型、发色和衣服（只比看得见的外观，不判断身份）。插入镜头：看有没有
    人脸入镜，以及商品是不是明显换了样子。看图调用本身失败不拦出片（返回空串）。
    """
    try:
        if is_talk(script, index):
            photo = _person_photo(script, frame)
            system = SAME_SYSTEM.format(
                scene=(
                    "一个人坐在桌后，这件商品摆在面前的桌上"
                    if on_desk(script)
                    else "一个人手里拿着这件商品"
                ),
                person="然后是用户上传的人物照，" if photo else "",
                field='"looks": "一致|有出入|无法判断", ' if photo else "",
                note=LOOKS if photo else "",
            )
            answer = provider.parse_json(
                provider.chat(
                    settings,
                    system,
                    "前面是参考图，最后一张是生成的画面。请核对。",
                    [*products[:2], *([photo] if photo else []), frame],
                )
            )
            if same_product(answer):
                return ""
            note = str(answer.get("note") or "").strip()
            return note if note and note != "无" else "商品或人物和参考图不一致"
        answer = provider.parse_json(
            provider.chat(
                settings,
                CLOSE_SYSTEM,
                "前面是商品图，最后一张是生成的画面。请核对。"
                + use_kit.check_note(use_kit.of_script(script)),
                [*products[:2], frame],
            )
        )
        if answer.get("face") is True:
            return "画面里出现了人脸。这个镜头只拍手和商品，不能出现脸、下巴和头发"
        if close_product_off(answer):
            note = str(answer.get("note") or "").strip()
            return note if note and note != "无" else "商品和商品图不一致"
        return ""
    except EcomVideoError:
        return ""


# ------------------------------------------------------------------ 成片后的提示

MOUTH_NOTE = "这一镜口型可能没对上，可单独重做"
FRAME_NOTE = "商品和原图可能有出入，可重出画面"
MOUTH_OFF = 0.25  # 人物镜头里配音和原人声的起止差到这么多秒，就提示一句


def shot_note(spec: dict[str, Any], frame_unsure: bool) -> str:
    """成片页上这一镜要不要给一句提示。

    人物镜头：视频模型没把台词按原样说完（说得慢，配音说完就切走了）、说完以后
    又多说了字（那一段不对齐，镜头在它之前切走）、
    配音和原人声差得多、或片段里根本没量到人声，口型多半没对上（做过口型精修的
    镜头嘴型是按配音重画的，不提示）；首帧重出到头仍没过核对的，商品可能和原图有
    出入。两样都有就都说。
    """
    notes = []
    if spec.get("kind") == TALK and not spec.get("lip"):
        sync = spec.get("sync") or {}
        off = sync.get("worst_off")
        if (
            sync.get("cut_short")
            or sync.get("extra")
            or sync.get("problem")
            or (isinstance(off, int | float) and off > MOUTH_OFF)
        ):
            notes.append(MOUTH_NOTE)
    if frame_unsure:
        notes.append(FRAME_NOTE)
    return "；".join(notes)


# ------------------------------------------------------------------ 换声音


def dub(
    settings: Settings,
    directory: Path,
    script: dict[str, Any],
    clips: list[Path],
    voice: str,
) -> dubbing.Retimed:
    """合成前：人物镜头的配音照片段里实际的人声重排，插入镜头的画外音顺着接。

    ``voice`` 是配音通道认的音色。人物镜头里某一句需要的变速超出小范围时，按量到的
    时长把这一句重配一遍（语速档只在 0.9–1.15 之间；文件名带语速档，同一档只配一次；
    这几句不另收积分）。做过口型精修的片段，人声就是我们的配音，自然对得上。
    模拟通道的配音和片段都没有人声，全部按画外音排。
    """
    lines = script["lines"]
    base = float((script.get("voice_track") or {}).get("speed") or DEFAULT_SPEED)
    mock = bool(settings.ecom_video_mock)

    def measured(file: Path, speed: float) -> dubbing.Spoken:
        return dubbing.Spoken(
            file=file,
            seconds=media_seconds(settings, file),
            segments=dubbing.voiced(dubbing.envelope(settings, file)),
            speed=speed,
        )

    def respeak(index: int, speed: float) -> dubbing.Spoken | None:
        if mock:
            return None
        text = str(lines[index]["text"])
        mark = hashlib.sha1(f"{voice}\n{text}".encode()).hexdigest()[:8]
        target = directory / f"dub-{index:02d}-{mark}-s{round(speed * 100)}.mp3"
        if not target.is_file():
            try:
                _speak(settings, voice, speed, text, target, False)
            except EcomVideoError:
                logger.warning(
                    "ecom talk respeak failed dir=%s line=%s speed=%s",
                    directory.name,
                    index + 1,
                    speed,
                )
                return None
            # 真的又配了一句（不另收积分）：记日志和用量，核成本用
            usage.note(directory, "respeak", line=index, speed=speed)
            logger.warning(
                "ecom talk respeak dir=%s line=%s speed=%s",
                directory.name,
                index + 1,
                speed,
            )
        return measured(target, speed)

    return dubbing.retime(
        settings,
        directory=directory,
        clips=clips,
        speaking=speaking(script),
        shot_lines=[list(spec["lines"]) for spec in script["shots"]],
        chars=[len(scripts.plain(str(line["text"]))) for line in lines],
        spoken={
            index: measured(directory / str(line["audio"]), base)
            for index, line in enumerate(lines)
        },
        respeak=respeak,
        seconds_of=lambda file: dubbing.picture_seconds(settings, file),
    )


# ------------------------------------------------------------------ 口型精修

# 视频数字人（和视频创作的数字人口播同一家）按一条配音重画一段视频的嘴部。
# 12-03 小样：2 次都成功，每次 ¥0.6、63–90 秒，只改嘴部。按视频创作的定价办法
# （供应商成本 × 3 ÷ 每积分 ¥0.06）一个人物镜头 30 积分；失败的镜头不收。
LIP_CREDITS = 30
LIP_MINUTES = 10  # 页面上「多等约几分钟」（几个镜头同时提交，最慢的那个决定）
LIP_WAIT = 15 * 60.0  # 等结果最多这么久，过了就用原来的片段
LIP_POLL = 10.0
LIP_LEAD = 0.3  # 配音前后各留一点静音，嘴型开合有余地
LIP_TAIL = 0.4
LIP_RATE = 24000
LIP_HOST = "https://quanyu.sowa.chat/api/download/"
_LIP_DONE = {"completed", "success", "succeeded", "done"}
_LIP_FAILED = {"failed", "error", "cancelled", "canceled"}


def lip_shots(script: dict[str, Any]) -> list[int]:
    """要精修的镜头：人物对镜头说话的那几镜。"""
    return [index for index, talk in enumerate(speaking(script)) if talk]


def lip_quote(
    script: dict[str, Any], positions: list[int] | None = None
) -> dict[str, int]:
    """开口型精修多花多少积分、多等几分钟（页面上提交前写明）。``positions``：只算
    这几镜（要出新片段的）；None 是全部人物镜头。"""
    shots = lip_shots(script)
    count = len(shots if positions is None else set(shots) & set(positions))
    return {
        "credits": LIP_CREDITS * count,
        "shots": count,
        "minutes": LIP_MINUTES if count else 0,
    }


def _lip_audio(directory: Path, script: dict[str, Any], index: int) -> list[Path]:
    """这一镜配音的几个文件（按句的顺序）。"""
    lines = script["lines"]
    return [directory / str(lines[i]["audio"]) for i in script["shots"][index]["lines"]]


def _lip_mark(files: list[Path], clip: Path) -> str:
    """精修结果的记号：片段和配音文件都没变就用上一次的结果，不再花钱。"""
    parts = [
        f"{file.name}:{file.stat().st_size}:{file.stat().st_mtime_ns}"
        if file.is_file()
        else file.name
        for file in (clip, *files)
    ]
    return hashlib.sha1("\n".join(parts).encode()).hexdigest()[:10]


def lip_target(directory: Path, clip: Path, files: list[Path]) -> Path:
    return directory / f"lip-{clip.stem[:24]}-{_lip_mark(files, clip)}.mp4"


def lip_cached(
    directory: Path, script: dict[str, Any], clips: list[Path | None]
) -> list[int]:
    """哪几个人物镜头现在的片段已经精修过（结果还在，合成时直接用、不再收钱）。
    片段还没有的镜头不算。"""
    done = []
    for index in lip_shots(script):
        clip = clips[index] if index < len(clips) else None
        if clip is None or not clip.is_file():
            continue
        if lip_target(directory, clip, _lip_audio(directory, script, index)).is_file():
            done.append(index)
    return done


def _ffmpeg(settings: Settings, *args: str) -> None:
    subprocess.run(
        [settings.video_editing_ffmpeg, "-v", "error", "-nostdin", "-y", *args],
        check=True,
        capture_output=True,
        timeout=120,
    )


def _join_audio(settings: Settings, files: list[Path], target: Path) -> None:
    """这一镜的几句配音接成一条：前后留一点静音，句间留 ``dubbing.GAP``。"""
    inputs: list[str] = []
    chain: list[str] = []
    labels: list[str] = []
    form = f"aformat=sample_fmts=s16:sample_rates={LIP_RATE}:channel_layouts=mono"
    for number, file in enumerate(files):
        inputs += ["-i", str(file)]
        chain.append(f"[{number}:a]{form}[a{number}]")
    for number, seconds in enumerate(
        [LIP_LEAD, *([dubbing.GAP] * (len(files) - 1)), LIP_TAIL]
    ):
        chain.append(
            f"anullsrc=r={LIP_RATE}:cl=mono,atrim=0:{seconds:.3f},{form}[z{number}]"
        )
    for number in range(len(files)):
        labels += [f"[z{number}]", f"[a{number}]"]
    labels.append(f"[z{len(files)}]")
    chain.append(f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1[out]")
    _ffmpeg(
        settings,
        *inputs,
        "-filter_complex",
        ";".join(chain),
        "-map",
        "[out]",
        "-c:a",
        "pcm_s16le",
        str(target),
    )


@dataclass
class _LipJob:
    index: int
    target: Path
    model_id: int | None = None
    task_id: str | None = None
    made: list[Path] | None = None


def _lip_submit(
    vendor: Any,
    settings: Settings,
    directory: Path,
    clip: Path,
    job: _LipJob,
    files: list[Path],
) -> None:
    """登记视频形象（片段去掉声音）、提交这一镜的配音。出错照常抛。"""
    tag = uuid4().hex[:6]
    video = directory / f"liptmp-{tag}-model.mp4"
    audio = directory / f"liptmp-{tag}-audio.wav"
    job.made = [video, audio]
    _ffmpeg(settings, "-i", str(clip), "-an", "-c:v", "copy", str(video))
    _join_audio(settings, files, audio)
    video_url = vendor.upload(video, "video/mp4", "digital_human_model")
    audio_url = vendor.upload(audio, "audio/wav", "digital_human_audio")
    model = vendor.request(
        "quanyu",
        "POST",
        "/api/digital_human/models",
        json={
            "model_name": f"极光电商-{directory.name[:8]}-{job.index + 1}-{tag}",
            "video_url": video_url,
            "model_type": "video",
        },
    )
    model_id = (model.get("model") or {}).get("id")
    if not isinstance(model_id, int) or isinstance(model_id, bool):
        raise EcomVideoError("ECOM_TALK_LIP_FAILED", "口型精修的形象没有登记上。")
    job.model_id = model_id
    task = vendor.request(
        "quanyu",
        "POST",
        "/api/digital_human/submit",
        json={"model_id": model_id, "audio_url": audio_url},
    )
    task_id = str(task.get("task_id") or "")
    if not task_id:
        raise EcomVideoError("ECOM_TALK_LIP_FAILED", "口型精修没有提交上。")
    job.task_id = task_id


def refine(
    settings: Settings,
    directory: Path,
    script: dict[str, Any],
    clips: list[Path],
    *,
    vendor_of: Callable[[Settings], Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[list[Path | None], int]:
    """口型精修：每个人物镜头的片段交给视频数字人，按这一镜的配音重画嘴部。

    返回 (每镜换用的片段（不精修的镜头是 None）, 这次新做成的镜头数)。新做成的才
    计积分；片段和配音都没变的镜头直接用上一次的结果（不再花钱）。哪一镜失败或
    超时就用原来的片段（成片照常出，这一镜不收精修的积分）。几个镜头同时提交，
    做完删掉登记的形象。模拟通道不调供应商，复制一份原片段当结果。
    """
    result: list[Path | None] = [None] * len(clips)
    jobs: list[_LipJob] = []
    for index in lip_shots(script):
        if index >= len(clips):
            continue
        files = _lip_audio(directory, script, index)
        target = lip_target(directory, clips[index], files)
        if target.is_file():
            result[index] = target
            continue
        jobs.append(_LipJob(index=index, target=target))
    if not jobs:
        return result, 0
    if settings.ecom_video_mock:
        for job in jobs:
            shutil.copyfile(clips[job.index], job.target)
            result[job.index] = job.target
        return result, len(jobs)
    if vendor_of is None:
        from .video_providers import VideoProviders

        vendor_of = VideoProviders
    vendor = vendor_of(settings)
    live: list[_LipJob] = []
    for job in jobs:
        try:
            _lip_submit(
                vendor,
                settings,
                directory,
                clips[job.index],
                job,
                _lip_audio(directory, script, job.index),
            )
            live.append(job)
            usage.note(directory, "lip_submit", shot=job.index)
        except Exception as exc:
            logger.warning(
                "ecom talk lip submit failed dir=%s shot=%s reason=%s",
                directory.name,
                job.index + 1,
                getattr(exc, "message", type(exc).__name__),
            )
    made = 0
    deadline = time.monotonic() + LIP_WAIT
    while live and time.monotonic() < deadline:
        sleep(LIP_POLL)
        for job in list(live):
            try:
                answer = vendor.request(
                    "quanyu", "GET", "/api/status/" + str(job.task_id)
                )
            except Exception:
                continue  # 查一次没查到：下一轮再查
            status = str(answer.get("status") or "").lower()
            if status in _LIP_DONE:
                live.remove(job)
                try:
                    vendor.download(
                        LIP_HOST + str(job.task_id), job.target, vendor="quanyu"
                    )
                    result[job.index] = job.target
                    made += 1
                    usage.note(directory, "lip_done", shot=job.index)
                except Exception:
                    job.target.unlink(missing_ok=True)
                    logger.warning(
                        "ecom talk lip download failed dir=%s shot=%s",
                        directory.name,
                        job.index + 1,
                    )
            elif status in _LIP_FAILED:
                live.remove(job)
                usage.note(directory, "lip_failed", shot=job.index)
                logger.warning(
                    "ecom talk lip failed dir=%s shot=%s reason=%s",
                    directory.name,
                    job.index + 1,
                    answer.get("error"),
                )
    for job in live:
        logger.warning(
            "ecom talk lip timeout dir=%s shot=%s", directory.name, job.index + 1
        )
    for job in jobs:
        for file in job.made or []:
            file.unlink(missing_ok=True)
        if job.model_id is not None:
            try:
                vendor.request(
                    "quanyu", "DELETE", f"/api/digital_human/models/{job.model_id}"
                )
            except Exception:
                logger.warning(
                    "ecom talk lip model left dir=%s model=%s",
                    directory.name,
                    job.model_id,
                )
    return result, made
