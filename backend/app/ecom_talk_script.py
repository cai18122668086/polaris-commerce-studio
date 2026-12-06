"""手持讲解：写口播稿（第一期，设计 2.2、2.3、第 6 节）。

写稿流程（``write_script`` / ``run_script``）是各功能共用的；本文件里的提示词和
规格检查是手持讲解那一套规则。别的功能（穿搭上身）的规则在各自的文件里，由
``ecom_talk_features`` 按功能 id 取。

``run_script`` is the background job behind 「写口播稿 / 重写一版 / 换场景」:
认品类 → 取场景 → 选话术组合 → 取范例 → 写稿 → 规格检查 → 相似度检查 → 写回
``project.analysis["script"]`` 和 4 行镜头。The prompts and rules are moved from the
second-round pilot (``ruler/pilot.py``, ``rules >= 3``) with the five changes of
规划第 13 节：全片不转动、满版文字包装、场景保留杂物、片头不静止（提示词部分）、
话术多样（四个接入点：``choose_combo`` / ``ecom_library.pick_examples`` /
``similarity`` / ``write_script`` 里的重写循环）。

Only text / vision model calls happen here; nothing is charged to the user.
"""

from __future__ import annotations

import json
import logging
import math
import random
import re
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import ecom_library as library_data
from . import ecom_talk_canon as canon_kit
from . import ecom_talk_lines as lines_kit
from . import ecom_talk_refs as refs_kit
from . import ecom_talk_usage as usage
from . import ecom_video_provider as provider
from . import gen_project_billing as project_billing
from .config import Settings
from .ecom_library import Library
from .ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from .ecom_video_provider import EcomVideoError

logger = logging.getLogger(__name__)

FEATURE = "handheld"
FEATURE_TITLE = "手持讲解"
SHOTS = 4
GAP = 0.12  # 句间空隙（秒），和小样、配音一致
TAIL = 0.4  # 最后一句后面留的收尾
CHARS_PER_SECOND = 5.4  # 估镜头时长用；小样 6 条实测 5.32–5.57
LINE_MAX = 24
SHOT_CHARS = (30, 46)
SPEC_TRIES = 3  # 规格不合格带着问题重写，最多几次
SIMILAR_ROUNDS = 3  # 首次 + 太像时换组合重写 2 次
SIMILAR = 0.4  # E5 基线：真实爆款两两最大 0.35，改稿前的小样最小 0.48
RECENT = 5
MAX_REWRITES = 10  # 同一项目「重写一版 / 换场景」合计上限（合同第 1 节第 8 条）
SCALES = ("近景", "特写", "中景")
# 不配音的片子：每镜提交的秒数、成片里每镜用多少秒（留一点给裁片头静止）
SILENT_CLIP = 6
SILENT_NEED = 5.5

TAGS = (
    "亮相|指点包装上的卖点|开盖或拆封|挤出、按压或倒出|质地或材质特写|上手试用|"
    "效果或成品展示|配件或包装展示|摆进生活场景|回正定格"
)


def plain(text: str) -> str:
    """口播字数的口径：不算标点和空白。"""
    return re.sub(r"[\s，。、！？；：,.!?;:“”\"'（）()…—-]", "", str(text or ""))


def chars_range(target: int) -> tuple[int, int]:
    return int(target * 5.2), int(target * 5.7)


def estimate_seconds(chars: int, lines: int) -> float:
    """这一镜的配音大概多长（点「生成」时就要定档位、一次预扣）。"""
    return chars / CHARS_PER_SECOND + GAP * lines + 0.5


# ------------------------------------------------------------------ 提示词


def system_prompt(target: int) -> str:
    low, high = chars_range(target)
    return f"""你在给一条「手持讲解」带货短视频写口播稿和分镜。这种视频的样子：不露脸，一只手（或两只手）拿着商品边展示边讲，全程有人声讲解，像普通人在自己家里用手机随手拍的，不是广告片。
下面的规格来自 186 条真实高互动种草视频的统计，必须遵守。
【口播】
- 成片 {target} 秒。口播总字数（不算标点）{low}–{high} 字，从第一秒讲到最后一秒，不留空。
- 每句 10–{LINE_MAX} 字，一句一个意思。共 9–10 句。
- 开头方式、段落顺序、卖点讲法、结尾方式和语气，按用户消息里【这一条的写法】来。真实爆款的开头和结尾很分散，不要每条都写成「今天分享…」开头、「可以去试一下」结尾。
- 不要打招呼，不要用「你是不是也…」这种痛点提问开头。
- 第一句里就说出商品名或品类词。
- 只讲用户给的卖点和商品图上看得见的东西。不编功效、不编数据、不编成分、不编别人的评价。用户没给价格就完全不提价格。
- 不催单，不说点链接、点购物车、下单。
- 口语、第一人称、有个人感受，像真人随口说的。不要书面语、排比、广告腔，不要「它不仅…还…」。
【分镜】真实样本里近景占 73%、特写 22%，约 27% 的句子会换机位，还有把商品摆进使用场景的镜头。照这个来：
- 恰好 {SHOTS} 个镜头。每个镜头 2–3 句，每个镜头的口播（不算标点）{SHOT_CHARS[0]}–{SHOT_CHARS[1]} 字。
- 相邻两个镜头的景别必须明显不同（近景、特写、中景三种里换着来），不能连续两个镜头是差不多的画面。
- 镜头 1：近景，在主场景里手持商品亮相（kind 写「手持展示」）。
- 必须有一个特写镜头（kind 写「细节特写」）：镜头贴得很近，只拍商品的一个局部，或质地、上手的细节。
- 必须有一个使用场景镜头（kind 写「使用场景」，where 写「使用场景」）：商品放到它真实会被用到的地方（见 use_scene），镜头退后一些拍成中景，看得到周围环境。商品稳稳放在承托面上，整个镜头都不离开原位；手从画面一侧伸进来轻轻碰它、指它、扶它，或在它旁边做使用的动作。这个镜头里不要写拿起、提起、拎起、举起、端起、挪开、放回这类让商品离开原位的动作：商品在画面里比较小，一动视频模型就会把它重画走样。
- 近景和中景镜头里，商品离镜头的远近保持不变：不要写「拿近、移近、靠近镜头、举到镜头前」这类动作，否则镜头末尾会变得和下一个特写一样。要看细节就交给特写镜头；特写镜头里也不要把商品拉远。
- 特写镜头里整件商品放不下，只有被拍的那个局部在画面里。
- 最后一个镜头的最后一句：手和商品都留在原来的位置、保持原来的朝向，动作写成指尖轻点一下或手停稳；不要写把商品摆正、举起、挪到画面中央。
- 一条片子里始终是同一双手、同一件商品、同一个家、同一种光线；换的是机位、景别和商品所在的位置。
- view 写这个镜头一开始的画面：机位在哪、商品在画面里多大、周围看得到什么。
【动作】每句话配一个动作：
- 动作是这句话期间手和商品看得见的动作，要「说到哪、演示到哪」。
- 同一个镜头里的两三个动作要能在原地连续做完，从上一句自然接到下一句，不要让手突然换位置。
- 动作要简单、慢、幅度小，AI 视频模型才做得稳。不要写需要精细手指操作或液体飞溅的动作。不出现人脸。
- 手拿着商品的镜头里，从第一句到最后一句都是同一只手、同一种握法、握在同一个位置，商品留在原位、朝向不变。另一只手的动作只从这四类里选：指（指尖指向某个部位）、轻点、沿表面慢慢滑过、轻捏或轻按。
- 手拿着商品的镜头里不要写举起、举高、抬起、放下、放下再拿起、换手、松开重新抓、中途改成双手扶、摆正、回正这类动作：视频模型一遇到这类动作就会把商品重画走样，而且多发生在镜头最后两秒。
- 全片不转动、不翻面、不倾斜商品：视频模型只见过商品图上的那一面，一转就会自己编没见过的那一面。手只做平移、指点、扶、托、轻拍、沿边缘抚过这类不改变商品朝向的动作；要看细节交给特写镜头，特写也只拍商品图上看得见的部位。
- 动作里禁用这些会引导转动的写法：转一圈、转过来、翻过来、换个角度、换一面、侧过来、侧面朝镜头、背面、底部朝上、倒过来、立起来、放倒。商品在整条片子里都是商品图上的那个朝向。
- 口播讲到商品图上看不见的部位（背面的接口、底部、内侧）时，画面不要去指它、不要去展示它：动作写成扶稳商品，或指点图上看得见的部位。动作里不要出现图上看不见的部位的名字。
- 商品要始终保持完整：泵头、盖子、配件不能离开商品本体。需要「挤出、倒出」时，只写成「按一下泵头，手背上出现一小团乳液」这种一步到位的动作。
- 包装上字很多的商品：不要写「指着某一行小字」的动作，特写不要对着密密麻麻的小字。讲成分和数字时，画面给整件商品或使用场景；特写留给字少的部位（材质、封口、提手、边角）或质地。包装正面始终正对镜头；使用场景镜头里包装也不要太小，至少占画面高度的一半。
- tag 从这些里选：{TAGS}
【场景】
- 用户消息里的「主场景」来自同品类真实视频。scene 字段用你自己的话写成一句完整的画面描述：保留承托面的类型、材质、颜色和周围环境的类型；用户消息里给的周围的东西要保留，至少写进两三件，可以有点乱，不用摆整齐；只去掉带可读文字的东西和人物。
- use_scene：这件商品真实会被用到或放着的地方，和主场景在同一个家里但不是同一处（用户消息里给了候选就从里面挑）。一句话，写清承托面和周围看得到的两三件东西。
- light：沿用主场景的光线，写具体（例如「白天窗边的自然光」「晚上室内的暖色顶灯」）。
参考样本（如果有）是同品类的真实视频（自动转写，有错字）。只学它们的结构、节奏和语气；样本里的句子一句都不能照抄，也不要只改几个字。
只输出一个 JSON 对象，不要解释：
{{"scene": "主场景，一句话", "use_scene_key": "使用场景取自哪个候选的 key，没有候选或自拟就写「自拟」", "use_scene": "使用场景，一句话", "light": "光线", "hand": "手的描述（例如：年轻女性的右手，指甲干净无美甲）", "product_word": "口播里用来称呼商品的那个词", "shots": [{{"scale": "近景|特写|中景", "kind": "手持展示|细节特写|使用场景", "where": "主场景|使用场景", "view": "镜头开始时的画面，不超过 40 字", "lines": [{{"text": "口播原句", "action": "画面动作，不超过 25 字", "tag": "动作标签"}}]}}]}}"""  # noqa: E501


IDENTIFY_SYSTEM = """你在给电商商品归品类。看商品名、卖点和商品图，只输出一个 JSON 对象，不要解释：
{"category": "从给出的品类里选最接近的一个，都不合适就写「其他」", "dense_text": true 或 false}
dense_text：商品或包装的正面是不是印满了字（成分表、多行宣传语、密集小字，像猫粮袋、零食袋、药盒那样）。只有品牌名和一两行字的算 false。"""  # noqa: E501


# 各类话术怎么写：只对这里列出的类别抽组合。没列的（打招呼、痛点提问、身份背书、
# 多款逐个讲、开箱顺序、下单引导、别人的反馈、和别家比……）不适合「单件商品、不催单、
# 不编造」的手持讲解，或者没有统一写法（E5 的「其他」），一律跳过。
NEEDS_PRICE = "price"
OPENING_GUIDE = {
    "result_first": "第一句直接说结论或用下来的效果，同时带出商品",
    "introduce": "第一句直接说这是什么、今天讲的是哪件东西",
    "suspense": "第一句先说一个反差或没想到的地方（只能来自用户给的卖点，不夸大），同时带出商品",  # noqa: E501
    "price": "第一句从价格说起（只用用户给的价格），同时带出商品",
    "question": "第一句用一个和这件商品有关的具体问题开头（不是「你是不是也…」），第二句自己接着答",  # noqa: E501
    "scene": "第一句先说一个会用到它的具体时刻或场合，同时带出商品",
}
STRUCTURE_GUIDE = {
    "show_then_points": "先亮出商品，再一条一条讲卖点，最后收尾",
    "pain_then_product": "前一两句先讲自己之前的一个小麻烦（只能和用户给的卖点对应，不编细节），再讲这件商品怎么解决，后面补其他卖点",  # noqa: E501
    "price_then_worth": "先报价格，再逐条讲它值在哪",
    "try_then_talk": "先讲上手用起来什么样（特写或使用场景镜头靠前），再回头补其他卖点",
    "steps": "按实际使用的先后顺序讲：拿出来、怎么用、用完什么样",
}
SELLING_GUIDE = {
    "detail": "讲具体的细节或参数（只用用户给的）",
    "effect": "讲用了之后看得见的效果或变化",
    "feeling": "讲自己用下来的感受",
    "usage_scene": "讲在什么场合、怎么用",
    "value": "讲为什么划算（只用用户给的价格）",
}
ENDING_GUIDE = {
    "urge_try": "最后一句口语地劝试，用自己的说法，不要写成「可以去试一下」",
    "sum_up": "最后一句说自己用下来的总体感受，不劝买",
    "stop_after_point": "讲完最后一个卖点就结束，不另加收尾的话",
    "who_for": "最后一句说它适合什么样的人或什么场合",
    "price": "最后一句落在价格上（只用用户给的价格）",
    "repurchase": "最后一句说自己还会再买或一直在用",
}
PERSONA_GUIDE = {
    "other": "普通人随口分享，不设人设",
    "bestie": "像跟好朋友聊天，亲近随意；不要用「姐妹们」「家人们」这类称呼",
    "bargain": "精打细算的口吻，在意值不值（只用用户给的价格）",
    "reviewer": "偏测评的口吻，讲得具体、克制，不吹",
}
GUIDES: dict[str, dict[str, str]] = {
    "opening": OPENING_GUIDE,
    "structure": STRUCTURE_GUIDE,
    "selling": SELLING_GUIDE,
    "ending": ENDING_GUIDE,
    "persona": PERSONA_GUIDE,
}
PRICE_ONLY = {
    "opening": {"price"},
    "structure": {"price_then_worth"},
    "selling": {"value"},
    "ending": {"price"},
    "persona": {"bargain"},
}

# 手持讲解不露脸、在家里拍：这些场景类型不当主场景 / 使用场景（小样第二轮）
NO_MAIN = {
    "face_room",
    "studio",
    "outdoor",
    "store",
    "none",
    "hang",
    "stand_bedroom",
    "stand_door",
    "stand_mirror",
    "stand_curtain",
}
NO_USE = {
    "face_room",
    "studio",
    "none",
    "store",
    "stand_bedroom",
    "stand_mirror",
    "stand_curtain",
}

STYLE = (
    "这是普通人在自己家里用手机竖着随手拍的一帧真实画面，不是广告、不是棚拍，"
    "构图不必端正，东西不必摆整齐。"
)
PROPS = (
    "周围有：{props}。这些东西像平时用着那样随手放着，可以有点乱，不用全部入画；"
    "上面不要有能看清的文字。"
)
KEEP = (
    "商品必须就是参考图里的这一件：外形、比例、颜色、材质、品牌标识和包装上的每一个字"
    "都和参考图完全一样，不改写、不增删任何文字和图案。"
)
NOTXT = (
    "画面里不要出现任何额外的文字、字幕、水印、贴纸、边框。不出现人脸，只出现手和前臂。"
)
SCALE_TEXT = {
    "近景": "景别是近景：手和整件商品占画面一半左右，周围看得到承托面和一部分环境。",
    "特写": (
        "景别是特写：镜头贴得很近，整件商品放不下、有一部分在画面外，"
        "被拍的这个局部占满大半个画面，只在边缘露出一点虚化的环境。"
    ),
    "中景": (
        "景别是中景：镜头退后一些，整件商品放在环境里，正面朝镜头，"
        "占画面高度的一半左右，周围的环境看得清楚。"
    ),
}
DENSE_MID = (
    "景别是中景：镜头退后，整件商品放在环境里，正面正对镜头，占画面高度的一半左右，"
    "周围的环境看得清楚。"
)
# 环境光不改商品的颜色（暖光把白色染黄、窗影在商品上打出条纹，出视频时更容易走样）
EVEN_LIGHT = (
    "光线柔和均匀地落在商品上：商品上没有强烈的光斑、条纹状的影子和有色的光，"
    "商品的颜色深浅和参考图一样。"
)
# 第 2 镜起带上第 1 镜的首帧做参考时，加在提示词最前面
FOLLOW = (
    "最后一张参考图是同一条视频的第一个镜头，只用来对齐这几样：同一双手、同一件商品、"
    "同一个家、同一种光线。现在是另一个镜头，机位和景别换了，不要画成和它一样的构图。"
)
# 出视频时商品走样的三种情况（12-03 逐镜诊断）：中景里商品小、被拿起来、手换握法。
# SAME 每镜都说；STAY 给使用场景镜头（商品放着不动）；HOLD 给手拿着商品的镜头。
SAME = (
    "视频里每一帧的商品都和第一帧是同一件：颜色深浅、形状比例、表面纹理、"
    "部件的数量和位置、文字标识都不变；不多出第一帧里没有的按键、接口、盖子、锁扣、"
    "带子和文字，也不少掉任何部件。周围环境保持第一帧的样子，背景里的东西不换、不增减。"
)
STAY = (
    "商品一直放在第一帧里的位置上：不被拿起、不离开承托面、不挪动；"
    "手只在它上面或旁边轻轻碰、指、扶。"
)
HOLD = (
    "握着商品的手从第一帧到最后一帧保持同一个握持姿势、握在同一个位置，"
    "商品保持同一个朝向和同一个高度：不换手、不松开重新抓、不改成另一种握法，"
    "商品不举高、不放低、不拉近拉远、不重新摆正。最后一两秒也一样："
    "不要在结尾把商品举起来、放下去或转向镜头展示。"
)
# 手拿着商品的镜头的收尾：只有另一只手的指尖在动，握着商品的手和商品不动
KEEP_ON = (
    "另一只手的小动作一直持续到最后一秒（做完以后指尖在原处继续很轻地点或滑），"
    "握着商品的手和商品本身不动，画面不要静止。"
)
REST = "结束时手停在原来的位置，商品不动。"
# 不转动的硬规则：放在出视频提示词的最前面（场景之后、动作之前），结尾再说一次
FACING = (
    "最重要的一条：商品从第一帧到最后一帧都保持第一帧里的朝向，正面始终朝镜头，"
    "不转动、不翻面、不倾斜、不侧过来，不露出第一帧里看不到的侧面、背面和底部；"
    "讲到哪个部位都不把商品转过去给镜头看。"
)
CAMERA = {
    "近景": "近景，手机手持拍摄，只有很轻微的晃动",
    "特写": "特写，镜头贴近商品局部，浅景深，只有很轻微的晃动",
    "中景": "中景，手机在稍远处手持拍摄，只有很轻微的晃动",
}


def _place(script: dict[str, Any], spec: dict[str, Any]) -> tuple[str, list[str]]:
    props = script.get("props") or {}
    if spec.get("where") == "使用场景":
        return str(script.get("use_scene") or ""), list(props.get("use") or [])
    return str((script.get("scene") or {}).get("text") or ""), list(
        props.get("main") or []
    )


def frame_prompt(script: dict[str, Any], index: int) -> str:
    """One shot's first-frame prompt (小样 ``step_frames3`` + 场景保留杂物)。

    The scene pool's own ``props`` go in verbatim (「周围有：…」) for 近景 and 中景;
    a 特写 only shows a blurred edge of the room, so it gets none. ``FOLLOW`` is
    added at generation time when the first shot's frame is used as a reference.
    """
    spec = script["shots"][index]
    first = script["lines"][spec["lines"][0]]
    place, props = _place(script, spec)
    scale = spec["scale"]
    scale_text = (
        DENSE_MID if script.get("dense_text") and scale == "中景" else SCALE_TEXT[scale]
    )
    around = PROPS.format(props="、".join(props)) if props and scale != "特写" else ""
    return (
        f"{STYLE}地点：{place}。{around}光线：{script['light']}。{EVEN_LIGHT}{scale_text}"
        f"画面：{spec['view']}。{script['hand']}，{first['action']}。{KEEP}{NOTXT}"
    )


def beats(script: dict[str, Any], index: int, seconds: int) -> str:
    """「0–3 秒：…；3–6 秒：…」：这一镜每句话的动作，按配音时间排。

    各功能的出视频提示词共用。秒数取自配音，加起来不超过提交的 ``seconds``
    （超了通道直接拒）；最后一镜停在配音结束处。
    """
    specs = script["shots"]
    spec = specs[index]
    lines = script["lines"]
    last = index == len(specs) - 1
    start = float(lines[spec["lines"][0]]["start"])
    need = float(spec.get("need") or seconds)
    ends = [
        min(seconds, round(float(lines[i]["end"]) - start + GAP)) for i in spec["lines"]
    ]
    ends[-1] = min(seconds, math.ceil(need)) if last else seconds
    starts = [0, *ends[:-1]]
    return "；".join(
        f"{a}–{b} 秒：{lines[i]['action']}"
        for i, a, b in zip(spec["lines"], starts, ends, strict=True)
        if b > a
    )


def beat_prompt(script: dict[str, Any], index: int, seconds: int) -> str:
    """One shot's video prompt, timed to its voice-over (小样 ``beat_prompt3``)。

    Call after the lines have ``start`` / ``end``: the beats (「0–3 秒：…」) come from
    the voice timing and must not add up to more than the submitted ``seconds``
    (the channel rejects that). 规划第 13 节：所有商品都不转动；第 1 镜第 0 秒就在动。
    """
    specs = script["shots"]
    spec = specs[index]
    last = index == len(specs) - 1
    timed = beats(script, index, seconds)
    place, _props = _place(script, spec)
    scale = spec["scale"]
    held = spec.get("kind") != "使用场景"
    return (
        f"普通人在家里用手机竖拍的真实生活视频，{CAMERA[scale]}，{script['light']}。"
        f"{place}。全程只有{script['hand']}和这件商品，不出现人脸。"
        f"{FACING}{SAME}{HOLD if held else STAY}"
        f"整个镜头保持{scale}，商品在画面里的大小从头到尾基本不变，镜头不推拉、不切换画面。"
        + ("第 0 秒手就已经在动，不要先停着不动。" if index == 0 else "")
        + f"按时间依次做这些动作，动作慢、幅度小、连贯自然：{timed}。"
        + (
            REST
            if last
            else KEEP_ON
            if held
            else "动作一直持续到最后一秒，手不要提前停住不动，画面不要静止。"
        )
        + "再强调一次：商品从头到尾不转动、不倾斜、不翻面，"
        "始终是第一帧里朝向镜头的那一面，不露出侧面和背面；手只做平移、指点、扶、托。"
        + (
            "包装正面从头到尾正对镜头，包装上的每一个字保持原样。"
            if script.get("dense_text")
            else ""
        )
        + "商品的外形、颜色和包装上的文字图案从头到尾保持不变，不变形、不出现新的文字；"
        "泵头、盖子等部件始终连在商品上。没有人说话，没有音乐，"
        "只有很轻的环境声和手接触物品的声音。不要字幕。"
    )


# ------------------------------------------------------------------ 认品类


def identify(
    settings: Settings, library: Library, product: dict[str, Any], images: list[Path]
) -> dict[str, Any]:
    """品类（场景池认识的那些之一）和「包装正面是不是满版文字」。一次看图调用。"""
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
    return {
        "category": library_data.known_category(
            library, str(raw.get("category") or "")
        ),
        "dense_text": raw.get("dense_text") is True,
    }


# ------------------------------------------------------------------ 取场景


def _builtin_library() -> Library:
    return library_data._load("")


def _main_candidates(
    library: Library, category: str
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    entry, scenes = library_data.scenes_of(library, category)
    recommended = [
        item
        for item in entry["recommended"]
        if item["key"] in scenes and item["key"] not in NO_MAIN
    ]
    if not recommended:
        # 这个品类推荐的都是露脸、站立一类：从同一个池里借适合手持讲解的
        recommended = [
            {"key": key, "from": "pool", "count": scene.get("count", 0)}
            for key, scene in scenes.items()
            if key not in NO_MAIN and not scene.get("thin")
        ]
    return entry, scenes, recommended


def pick_scene(
    library: Library, category: str, taken: list[str], skip: int = 0
) -> dict[str, Any]:
    """主场景和使用场景候选（小样 ``scene_from_pool``）。

    按 ``recommended`` 的顺序取第一个本工作区最近没用过的场景类型（都用过就取用得
    最少的）；同一类型再次用到时换下一个 ``variants``。``skip`` = 用户点了几次
    「换场景」。``taken`` 是最近几个项目的 ``scene_pick.ref``（``key#第几次``）。
    """
    entry, scenes, recommended = _main_candidates(library, category)
    source = "数据目录的场景池"
    if not recommended:
        library = _builtin_library()
        entry, scenes, recommended = _main_candidates(library, category)
        source = "内置小表"
    elif library.sources.get("scene_pool.json") != "dir":
        source = "内置小表"
    used = [ref.split("#")[0] for ref in taken if ref]
    order = sorted(
        range(len(recommended)), key=lambda i: (used.count(recommended[i]["key"]), i)
    )
    chosen = recommended[order[skip % len(order)]]
    scene = scenes[chosen["key"]]
    nth = used.count(chosen["key"])
    variants = list(scene.get("variants") or [])
    others = [
        {
            "key": item["key"],
            "name": scenes[item["key"]]["name"],
            "prompt": scenes[item["key"]]["prompt"],
            "props": list(scenes[item["key"]].get("props") or []),
        }
        for item in entry["recommended"]
        if item["key"] in scenes
        and item["key"] != chosen["key"]
        and item["key"] not in NO_USE
    ]
    return {
        "source": f"{source}（{library.scene_pool.get('generated_at')}）",
        "ref": f"{chosen['key']}#{nth}",
        "key": chosen["key"],
        "name": scene["name"],
        "pool": entry["pool"],
        "from": chosen.get("from"),
        "thin": bool(scene.get("thin")),
        "category_low_sample": bool(entry.get("low_sample")),
        "scene": scene["prompt"],
        "surface": scene.get("surface"),
        "props": list(scene.get("props") or []),
        "variant": variants[(nth + skip) % len(variants)] if variants else None,
        "light": scene.get("light"),
        "use_candidates": others,
        "choices": len(order),
    }


# ------------------------------------------------------------------ 接入点 ①：选组合


def _allowed(
    dim: str,
    item: dict[str, Any],
    has_price: bool,
    guides: dict[str, dict[str, str]] | None = None,
) -> bool:
    key = str(item.get("key"))
    if key not in (guides or GUIDES)[dim] or item.get("thin"):
        return False
    return has_price or key not in PRICE_ONLY[dim]


def _weights(
    library: Library,
    dim: str,
    category: str,
    has_price: bool,
    recent_keys: list[str],
    *,
    general: bool = False,
    guides: dict[str, dict[str, str]] | None = None,
) -> dict[str, float]:
    """占比 × 是否适合这个品类 × 最近用过就降权。

    ``general``：这个功能在话术库里的样本太少，不看品类和品类组，只按全体占比。
    ``guides``：这个功能认哪些类别（默认手持讲解的 ``GUIDES``）。
    """
    group = library_data.group_of(category)
    in_group = {} if general else library_data.group_counts(library, dim, group)
    weights: dict[str, float] = {}
    for item in library_data.pattern_items(library, dim):
        if not _allowed(dim, item, has_price, guides):
            continue
        key = str(item["key"])
        fit = 1.0
        if general:
            pass
        elif category in (item.get("categories") or []):
            fit = 2.0
        elif in_group:
            fit = 1.3 if in_group.get(key) else 0.6
        weight = max(float(item.get("share") or 0), 0.02) * fit
        weights[key] = weight * (0.35 ** recent_keys.count(key))
    return weights


def _draw(rng: random.Random, weights: dict[str, float], banned: set[str]) -> str:
    pool = {key: w for key, w in weights.items() if key not in banned} or weights
    keys = sorted(pool)
    return rng.choices(keys, weights=[pool[key] for key in keys], k=1)[0]


def choose_combo(
    category: str,
    product: dict[str, Any],
    recent: list[dict[str, Any]],
    *,
    library: Library,
    seed: str,
    avoid: list[dict[str, Any]] | None = None,
    general: bool = False,
    guides: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """这条稿子的话术组合：``{opening, structure, selling, ending, persona}``。

    四个单选维度各按「占比 × 适不适合这个品类」加权抽一个，最近 ``recent`` 条稿子
    用过的降权，开头方式不和上一条相同；``selling`` 抽两种（真实稿子一条里会混用
    两三种讲法）。``avoid`` 是这一轮已经写过、因为太像被否掉的组合：开头和结尾都
    换掉。``seed`` 相同结果相同。
    """
    rng = random.Random(seed)
    has_price = bool(str(product.get("price") or "").strip())
    past = [dict(item.get("combo") or {}) for item in recent]
    tried = list(avoid or [])
    combo: dict[str, Any] = {}
    for dim in ("opening", "structure", "ending", "persona"):
        used = [str(item.get(dim)) for item in past if item.get(dim)]
        weights = _weights(
            library, dim, category, has_price, used, general=general, guides=guides
        )
        if not weights:
            combo[dim] = None
            continue
        banned = {str(item.get(dim)) for item in tried if dim in ("opening", "ending")}
        if dim == "opening" and used:
            banned.add(used[0])  # 不和上一条同一种开头
        combo[dim] = _draw(rng, weights, banned)
    selling = _weights(
        library, "selling", category, has_price, [], general=general, guides=guides
    )
    picked: list[str] = []
    while selling and len(picked) < 2:
        key = _draw(rng, selling, set())
        picked.append(key)
        selling.pop(key)
    combo["selling"] = picked
    return combo


def _pattern(library: Library, dim: str, key: str | None) -> dict[str, Any]:
    for item in library_data.pattern_items(library, dim):
        if item.get("key") == key:
            return item
    return {}


def combo_brief(
    library: Library,
    combo: dict[str, Any],
    recent: list[dict[str, Any]],
    guides: dict[str, dict[str, str]] | None = None,
) -> tuple[str, list[str]]:
    """【这一条的写法】一段，和里面引用的例句（查「照抄」时要用）。"""
    guides = guides or GUIDES
    quoted: list[str] = []
    rows: list[str] = []
    labels = {"opening": "开头", "structure": "段落顺序", "ending": "结尾"}
    for dim, label in labels.items():
        key = combo.get(dim)
        if not key:
            continue
        item = _pattern(library, dim, key)
        row = f"- {label}：{item.get('name') or key}。{guides[dim][key]}。"
        examples = [str(x) for x in (item.get("examples") or [])][:3]
        if examples and dim != "structure":
            quoted += examples
            row += (
                "真实视频里这类"
                + label
                + "的例子（是别人的原话，只看它是怎么起头/收尾的，一个字都不要照抄）："
                + " / ".join(f"「{x}」" for x in examples)
            )
        rows.append(row)
    selling = [key for key in combo.get("selling") or [] if key in guides["selling"]]
    if selling:
        rows.append(
            "- 卖点讲法：这一条主要用这两种——"
            + "；".join(guides["selling"][key] for key in selling)
            + "。"
        )
    persona = combo.get("persona")
    if persona:
        rows.append(f"- 语气：{guides['persona'][persona]}。")
    firsts = [
        str(item["lines"][0].get("text"))
        for item in recent
        if item.get("lines") and item["lines"][0].get("text")
    ]
    lasts = [
        str(item["lines"][-1].get("text"))
        for item in recent
        if item.get("lines") and item["lines"][-1].get("text")
    ]
    if firsts:
        rows.append(
            "- 最近几条稿子的第一句是："
            + " / ".join(f"「{x}」" for x in firsts[:RECENT])
            + "。这一条的第一句不要和它们同一个句式、同样的起头。"
        )
    if lasts:
        rows.append(
            "- 最近几条稿子的最后一句是："
            + " / ".join(f"「{x}」" for x in lasts[:RECENT])
            + "。这一条的最后一句换一种收法。"
        )
    return "【这一条的写法】\n" + "\n".join(rows), quoted


# ------------------------------------------------------------------ 规格检查

_NEAR = re.compile(r"拿近|移近|靠近|凑近|贴近|拉近|推近|镜头前")
_ROTATE = re.compile(
    r"转|翻|侧倾|倾斜|倾倒|侧过|侧向|侧面朝|侧身|换(?:个|一个|了个|成)?(?:角度|方向|朝向)"
    r"|换(?:个|一|另一)面|另一面|背面|反面|底部朝|底朝|倒过来|倒置|掉(?:个)?头|立起|放倒|横过来"
)
# 商品部件名里带「转 / 翻」的不算转动（翻盖包的翻盖、旋钮……）
_PART_WORDS = ("翻盖", "翻领", "翻毛", "转轴", "转盘", "转接", "旋转按钮", "转换")


# 使用场景镜头里让商品离开原位的写法（中景里商品小，一动就被重画）
_LIFT = re.compile(
    r"拿起|提起|拎起|举起|抬起|端起|抱起|捧起|抓起|拿走|拿开|挪|移开|移到|放回|落回|放下"
)
# 手拿着商品的镜头里会让视频模型把商品重画的动作：举起、放下再拿起、换手换握法、
# 重新摆正（12-03 二轮逐帧看：耳机第 4 镜 5.5 秒起、保温杯第 2 镜 5 秒起走样，
# 都是从「换成双手扶稳、停在画面中央」这类收尾动作开始的，在配音结束之前）
_REGRIP = re.compile(
    r"拿起|提起|拎起|举起|举高|举到|抬起|抬高|端起|捧起|抓起|放下|放回|放低|落回"
    r"|换手|换(?:一)?只手|换(?:个|种)?握|改(?:用|为|成)(?:双手|单手|左手|右手)"
    r"|松开|松手|重新(?:握|抓|拿|摆|托)|摆正|回正|挪"
    r"|停在(?:画面)?(?:中央|中间|正中)|(?:画面)?(?:中央|正中)(?:停|定格)"
)


def regrip_problem(actions: list[str]) -> str:
    """手拿着商品的镜头：动作里有没有举起、放下、换手、换握法、重新摆正。

    没有返回空串。中途才出现「双手」也算（前面是单手握，后面改成双手扶）。
    """
    found = _REGRIP.search("；".join(actions))
    if found:
        return f"动作里有「{found.group(0)}」"
    if actions and "双手" not in actions[0] and any("双手" in a for a in actions[1:]):
        return "中途从单手换成了双手"
    return ""


# 开头：写稿规则「不要打招呼，不要用『你是不是也…』这种痛点提问开头」
_GREETING = re.compile(
    r"^(?:大家好|哈喽|哈啰|嗨|嘿|hello|hi|hey|姐妹们?|家人们|宝子们?|宝宝们|宝贝们|"
    r"朋友们|同学们|集美们?)",
    re.IGNORECASE,
)
# 对着观众问：不管问什么都算
_ASK_YOU = re.compile(
    r"你们?(?:是不是|有没有|会不会|是否|也)|是不是也|有没有(?:人|姐妹|朋友|宝子|发现|觉得)"
    r"|谁懂|谁还没|还在(?:为|用|忍)|有谁"
)
_QUESTION = re.compile(r"[？?]|吗|呢[，。！]?$|怎么办|怎么挑|怎么选|咋办|咋选")
# 痛点的说法：老出问题、烦、怕
_PAIN = re.compile(
    r"总(?![结体共的之算])|老是|每次|动不动|经常|烦|愁|头疼|头痛|困扰|麻烦|受不了|崩溃|"
    r"难受|尴尬|踩雷|踩坑|担心|害怕|(?<!不)怕|不好用|不够用"
)


def opening_problems(raw: dict[str, Any]) -> list[str]:
    """第一句是不是规则禁止的开头：打招呼、对着观众问、拿痛点提问。

    「一个和商品有关的具体问题」是允许的开头（OPENING_GUIDE 的 question），
    所以只拦两种问法：对着观众问（你是不是也…、有没有人…），和带痛点的提问
    （「手机壳拿着总打滑，到底该怎么挑啊？」）。
    """
    shots = raw.get("shots")
    first_shot = shots[0] if isinstance(shots, list) and shots else None
    lines = first_shot.get("lines") if isinstance(first_shot, dict) else None
    first = lines[0] if isinstance(lines, list) and lines else None
    text = str(first.get("text") or "").strip() if isinstance(first, dict) else ""
    if not text:
        return []
    if _GREETING.search(text):
        return ["第 1 句是打招呼开头，不要打招呼，直接从商品说起"]
    if _ASK_YOU.search(text) or (_QUESTION.search(text) and _PAIN.search(text)):
        return [
            "第 1 句是痛点提问式开头（先说一个麻烦再反问，或对着观众问"
            "「你是不是也…」），规则不允许；换成直接说商品、说结论或说一个具体场合的开头"
        ]
    return []


def _rotates(action: str) -> bool:
    for word in _PART_WORDS:
        action = action.replace(word, "")
    return bool(_ROTATE.search(action))


def script_problems(raw: dict[str, Any], target: int) -> tuple[int, list[str]]:
    """(总字数, 不合规格的地方)。小样的同名函数；转动对所有商品都查。"""
    problems: list[str] = []
    shots = raw.get("shots")
    if not isinstance(shots, list):
        return 0, ["没有 shots 数组"]
    if len(shots) != SHOTS:
        problems.append(f"镜头数是 {len(shots)}，必须恰好 {SHOTS} 个")
    total = 0
    for number, shot in enumerate(shots, 1):
        if not isinstance(shot, dict):
            problems.append(f"镜头 {number} 不是对象")
            continue
        lines = [line for line in shot.get("lines") or [] if isinstance(line, dict)]
        count = sum(len(plain(line.get("text", ""))) for line in lines)
        total += count
        actions = "；".join(str(line.get("action") or "") for line in lines)
        if not 2 <= len(lines) <= 3:
            problems.append(f"镜头 {number} 有 {len(lines)} 句，必须 2–3 句")
        if any(not plain(line.get("text", "")) for line in lines):
            problems.append(f"镜头 {number} 有空的口播句")
        if not SHOT_CHARS[0] - 2 <= count <= SHOT_CHARS[1] + 1:
            problems.append(
                f"镜头 {number} 口播 {count} 字，"
                f"必须 {SHOT_CHARS[0]}–{SHOT_CHARS[1]} 字"
            )
        scale = shot.get("scale")
        if scale not in SCALES:
            problems.append(f"镜头 {number} 的景别必须是 近景/特写/中景")
        if scale in ("近景", "中景") and _NEAR.search(actions):
            problems.append(
                f"镜头 {number} 是{scale}，动作里不能有拿近、移近、靠近镜头"
            )
        if _rotates(actions):
            problems.append(
                f"镜头 {number} 的动作里有转动、翻面或倾斜；全片不能转动商品，"
                "只做平移、指点、扶、托"
            )
        regrip = (
            regrip_problem([str(line.get("action") or "") for line in lines])
            if shot.get("kind") != "使用场景"
            else ""
        )
        if regrip:
            problems.append(
                f"镜头 {number} 是手拿着商品的镜头，{regrip}；整个镜头同一只手、"
                "同一种握法、商品留在原位，另一只手只做指、轻点、沿表面滑过、轻捏"
            )
        if shot.get("kind") == "使用场景" and _LIFT.search(actions):
            problems.append(
                f"镜头 {number} 是使用场景镜头，动作里不能把商品拿起、提起或挪开；"
                "商品放在原位不动，手只碰、指、扶，或在旁边做使用的动作"
            )
        previous = shots[number - 2] if number > 1 else None
        if isinstance(previous, dict) and scale == previous.get("scale"):
            problems.append(
                f"镜头 {number - 1} 和镜头 {number} 景别相同，相邻镜头必须不同"
            )
    if not any(isinstance(s, dict) and s.get("scale") == "特写" for s in shots):
        problems.append("缺少特写镜头")
    if not any(isinstance(s, dict) and s.get("kind") == "使用场景" for s in shots):
        problems.append("缺少使用场景镜头")
    low, high = chars_range(target)
    if not target * 5.15 <= total <= target * 5.75:
        problems.append(f"总字数 {total}，必须在 {low}–{high} 之间")
    for field in ("scene", "use_scene", "light", "hand"):
        if not str(raw.get(field) or "").strip():
            problems.append(f"缺少 {field}")
    problems += opening_problems(raw)
    return total, problems


def _norm(text: str, words: tuple[str, ...] = ()) -> str:
    for word in sorted(words, key=len, reverse=True):
        if word:
            text = text.replace(word, "〇")
    return re.sub(r"[\s，,、。！？!?：:\"“”…~～\-；;（）()]+", "", text)


COPY_RUN = 8  # 连续这么多字和样本原话一样就算照抄


def copied_lines(raw: dict[str, Any], sources: list[str]) -> list[str]:
    """规划 5.5：成片不能出现样本原话。和范例、例句连续 8 个字相同的句子要重写。"""
    grams: set[str] = set()
    for source in sources:
        text = _norm(source)
        grams.update(text[i : i + COPY_RUN] for i in range(len(text) - COPY_RUN + 1))
    problems: list[str] = []
    number = 0
    for shot in raw.get("shots") or []:
        for line in (shot.get("lines") or []) if isinstance(shot, dict) else []:
            number += 1
            text = _norm(str(line.get("text") or ""))
            hit = next(
                (
                    text[i : i + COPY_RUN]
                    for i in range(len(text) - COPY_RUN + 1)
                    if text[i : i + COPY_RUN] in grams
                ),
                None,
            )
            if hit:
                problems.append(
                    f"第 {number} 句和参考样本的原话重合（「{hit}」），换成自己的说法"
                )
    return problems


# ------------------------------------------------------------------ 接入点 ③：相似度

_KINDS = [
    ("提问", r"[?？]|吗$|有没有|谁懂|是不是|怎么"),
    ("价格", r"\d+\s*(块|元|多)|价格|便宜|划算|性价比|到手|才卖"),
    ("劝试", r"试一下|试试|可以去|去看看|冲|入手|闭眼|赶紧|别错过|推荐给|安排"),
    ("对比", r"比起|相比|以前|之前用|别家|不像|其他的|同价位"),
    ("场景", r"的时候|出门|上班|通勤|睡前|洗完|平时|每天|夏天|冬天|在家|宿舍"),
    ("感受", r"我觉得|我挺|我真的|我就|喜欢|爱了|绝了|舒服|好用|满意|惊喜"),
    ("引出", r"今天|分享|给大家|这个就是|这款|这只|这瓶|这副|这袋"),
]


def sentence_kind(sentence: str) -> str:
    """一句话的粗分类（关键词规则，可解释），只用来比顺序。"""
    return next((kind for kind, rule in _KINDS if re.search(rule, sentence)), "讲述")


def _grams(text: str, size: int = 3) -> set[str]:
    return {text[i : i + size] for i in range(max(len(text) - size + 1, 1))}


def _common_prefix(a: str, b: str) -> int:
    count = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        count += 1
    return count


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _features(texts: list[str], words: tuple[str, ...]) -> dict[str, Any]:
    cleaned = [s for s in (_norm(text, words) for text in texts) if s]
    return {
        "n": cleaned,
        "kinds": [sentence_kind(s) for s in cleaned],
        "starts": [s[:2] for s in cleaned],
        "all": "".join(cleaned),
    }


def similarity(
    script: list[str],
    others: list[list[str]],
    product_words: tuple[str, ...] = (),
    threshold: float = SIMILAR,
) -> dict[str, Any]:
    """一条新稿子和若干条旧稿子有多像（E5 ``script_similarity`` 搬进来，不调模型）。

    稿子都是句子列表；``product_words`` 是各稿子里称呼商品的词，比较前抹掉。每条旧
    稿子五项 0–1 分数：开头（首句开头连续相同的字数 ÷ 4，或首句粗分类相同 0.4 +
    三字片段重合 × 0.6，取大）、段落顺序（逐句粗分类序列的相似度）、句式（每句开头
    两个字的重合率）、字面（全文三字片段重合率）、结尾（末句结尾连续相同的字数
    ÷ 5，或末句三字片段重合率，取大）；``overall`` = 0.25 开头 + 0.25 顺序 +
    0.2 句式 + 0.15 字面 + 0.15 结尾。返回最像的那一条的分数：
    ``{score, opening_same, order_overlap, text_overlap, ending_same, too_similar,
    most_similar, threshold, pairs}``。
    """
    words = tuple(word for word in product_words if word)
    new = _features(script, words)
    pairs: list[dict[str, Any]] = []
    for index, other in enumerate(others):
        old = _features(other, words)
        if not new["n"] or not old["n"]:
            continue
        opening = max(
            min(_common_prefix(new["n"][0], old["n"][0]) / 4, 1.0),
            0.4 * (new["kinds"][0] == old["kinds"][0])
            + 0.6 * _jaccard(_grams(new["n"][0]), _grams(old["n"][0])),
        )
        order = SequenceMatcher(None, new["kinds"], old["kinds"]).ratio()
        ours, theirs = Counter(new["starts"]), Counter(old["starts"])
        starts = sum((ours & theirs).values()) / max(sum((ours | theirs).values()), 1)
        literal = _jaccard(_grams(new["all"]), _grams(old["all"]))
        ending = max(
            min(_common_prefix(new["n"][-1][::-1], old["n"][-1][::-1]) / 5, 1.0),
            _jaccard(_grams(new["n"][-1]), _grams(old["n"][-1])),
        )
        overall = (
            0.25 * opening
            + 0.25 * order
            + 0.2 * starts
            + 0.15 * literal
            + 0.15 * ending
        )
        pairs.append(
            {
                "index": index,
                "opening": round(opening, 2),
                "structure": round(order, 2),
                "starts": round(starts, 2),
                "literal": round(literal, 2),
                "ending": round(ending, 2),
                "overall": round(overall, 2),
            }
        )
    top = max(pairs, key=lambda pair: pair["overall"]) if pairs else None
    return {
        "score": top["overall"] if top else 0.0,
        "opening_same": bool(top and top["opening"] >= 1.0),
        "order_overlap": top["structure"] if top else 0.0,
        "text_overlap": top["literal"] if top else 0.0,
        "ending_same": bool(top and top["ending"] >= 1.0),
        "too_similar": bool(top and top["overall"] >= threshold),
        "most_similar": top["index"] if top else None,
        "threshold": threshold,
        "pairs": pairs,
    }


# ------------------------------------------------------------------ 写稿


def _trim(value: Any) -> str:
    # 这些字段要拼进提示词，去掉句尾标点免得出现「。。」
    return re.sub(r"[。.；;，,\s]+$", "", str(value or "").strip())


def _texts(script: dict[str, Any]) -> list[str]:
    return [str(line.get("text") or "") for line in script.get("lines") or []]


def _sample_block(number: int, row: dict[str, Any]) -> str:
    lines = "\n".join(
        f"  [{line.get('scale')}｜{line.get('tag')}] {line.get('text')}"
        f"（画面：{line.get('action')}）"
        for line in row["lines"][:16]
    )
    duration = float(row.get("duration") or 0)
    return (
        f"【样本 {number}】{row.get('category')} · {row.get('product')} · "
        f"{duration:.0f} 秒 · 点赞 {row.get('like')}。{row.get('camera')}。\n{lines}"
    )


def _scene_text(pick: dict[str, Any]) -> str:
    text = f"主场景（{pick['name']}）：{pick['scene']}。"
    if pick.get("surface"):
        text += f"承托面：{pick['surface']}。"
    props = "、".join(pick.get("props") or [])
    text += (
        f"周围的东西（照着写进 scene，至少两三件，可以有点乱）：{props}。"
        if props
        else "周围的东西：没有给，按这个品类的人家里会有的补两三件。"
    )
    if pick.get("variant"):
        text += f"这次用的具体样子：{pick['variant']}。"
    text += f"光线：{pick.get('light') or '看不出，自己定一个具体的'}。"
    if pick.get("use_candidates"):
        text += (
            "\n使用场景的候选（同品类真实样本里出现过的其他场景，从里面挑一个最像这件"
            "商品真实会被用到或放着的地方，把它的 key 填进 use_scene_key，再据此写 "
            "use_scene；都不合适才自己写，use_scene_key 填「自拟」）：\n"
            + "\n".join(
                f"  - {item['key']}｜{item['name']}：{item['prompt']}"
                + (
                    f"（周围常有：{'、'.join(item['props'])}）"
                    if item.get("props")
                    else ""
                )
                for item in pick["use_candidates"]
            )
        )
    return text


def _user_text(
    product: dict[str, Any],
    category: str,
    dense: bool,
    pick: dict[str, Any],
    brief: str,
    examples: list[dict[str, Any]],
) -> str:
    points = lines_kit.split_points(product.get("info"))
    price = str(product.get("price") or "").strip()
    text = (
        f"商品名：{product.get('name')}\n品类：{category}\n卖点：\n"
        + "\n".join("- " + point for point in points)
        + f"\n价格：{price or '（用户没给，不要提价格）'}\n{_scene_text(pick)}\n"
    )
    if dense:
        text += "这件商品的包装上字很多，按「包装上字很多的商品」那条规则写。\n"
    text += f"\n{brief}\n\n商品图见附图。"
    if examples:
        text += "\n\n" + "\n\n".join(
            _sample_block(number, row) for number, row in enumerate(examples, 1)
        )
    return text


def _assemble(
    raw: dict[str, Any],
    chars: int,
    *,
    target: int,
    category: str,
    dense: bool,
    pick: dict[str, Any],
) -> dict[str, Any]:
    """模型的 JSON → 存在 ``analysis["script"]`` 里的形状（设计 3.2、3.3）。"""
    lines: list[dict[str, Any]] = []
    shots: list[dict[str, Any]] = []
    for position, shot in enumerate(raw["shots"]):
        indexes: list[int] = []
        for line in shot["lines"]:
            indexes.append(len(lines))
            lines.append(
                {
                    "index": len(lines),
                    "shot": position,
                    "text": str(line.get("text") or "").strip(),
                    "action": _trim(line.get("action")),
                    "tag": str(line.get("tag") or ""),
                    # 共用的逐句字段（point / shows / op；有才带）
                    **lines_kit.line_fields(line, shot),
                }
            )
        shots.append(
            {
                "shot_id": None,
                "scale": shot["scale"],
                "kind": str(shot.get("kind") or "手持展示"),
                "where": "使用场景" if shot.get("where") == "使用场景" else "主场景",
                "view": _trim(shot.get("view")),
                "lines": indexes,
                # 共用的逐镜字段（state / stage / op / role；有才带）
                **lines_kit.shot_fields(shot),
            }
        )
    use_key = str(raw.get("use_scene_key") or "")
    use_props = next(
        (
            list(item.get("props") or [])
            for item in pick.get("use_candidates") or []
            if item["key"] == use_key
        ),
        [],
    )
    low, high = chars_range(target)
    return {
        "category": category,
        "dense_text": dense,
        "target_seconds": target,
        "chars": chars,
        "chars_min": low,
        "chars_max": high,
        "scene": {
            "key": pick["key"],
            "name": pick["name"],
            "text": _trim(raw.get("scene")),
            "can_change": int(pick.get("choices") or 1) > 1,
        },
        "use_scene": _trim(raw.get("use_scene")),
        "use_scene_key": use_key,
        "light": _trim(raw.get("light")),
        "hand": _trim(raw.get("hand")),
        "product_word": str(raw.get("product_word") or "").strip(),
        "props": {"main": list(pick.get("props") or []), "use": use_props},
        "lines": lines,
        "shots": shots,
    }


def signature(script: dict[str, Any], combo: dict[str, Any]) -> dict[str, Any]:
    texts = _texts(script)
    return {
        "opening": combo.get("opening"),
        "structure": combo.get("structure"),
        "ending": combo.get("ending"),
        "persona": combo.get("persona"),
        "first_words": plain(texts[0])[:4] if texts else "",
        "tags": [str(line.get("tag") or "") for line in script.get("lines") or []],
    }


def write_script(
    settings: Settings,
    library: Library,
    *,
    project_id: str,
    product: dict[str, Any],
    images: list[Path],
    target: int,
    recent: list[dict[str, Any]],
    run: int = 0,
    scene_skip: int = 0,
    known: dict[str, Any] | None = None,
    feature: str | None = None,
    options: dict[str, Any] | None = None,
    refs: dict[str, list[Path]] | None = None,
) -> dict[str, Any]:
    """Write one script. Raises ``EcomVideoError`` with a Chinese reason on failure.

    ``recent``: the workspace's latest scripts (stored form), newest first.
    ``run``: how many times this project has been written before (changes the
    combo seed). ``known``: category / dense_text from an earlier run, so a
    rewrite does not pay for another vision call. ``feature``: 功能 id，决定用哪
    套规则（``ecom_talk_features``；默认手持讲解）。``options``: 项目的设置，
    规则从里面取自己要的（穿搭上身的模特性别）。``refs``：用户另外给的参考图
    （穿搭上身的模特照、场景照，``ecom_talk_features.refs_of``），规则的 ``look``
    先看一遍再写。
    """
    from . import ecom_talk_features as features  # 延迟导入：规则表依赖本模块

    rules = features.rules_for(feature, features.stable_level(options))
    found = dict(known or rules.identify(settings, library, product, images))
    found = {
        **found,
        **rules.context(dict(options or {})),
        "product": product,
        "target": target,
    }
    if rules.look is not None and refs:
        found.update(rules.look(settings, found, refs))
    category, dense = str(found["category"]), bool(found["dense_text"])
    guides = rules.guides()
    general = rules.general_combo(library)
    taken = [
        str(
            (item.get("scene_pick") or {}).get("ref")
            or (item.get("scene") or {}).get("key")
            or ""
        )
        for item in recent
    ]
    pick = rules.pick_scene(library, category, taken, scene_skip, found)
    used_examples = [str(x) for item in recent for x in item.get("exemplars") or []]
    past_texts = [_texts(item) for item in recent if item.get("lines")]
    words = tuple(
        str(item.get("product_word") or "")
        for item in recent
        if item.get("product_word")
    )
    system = rules.system_prompt(target, found)
    candidates: list[dict[str, Any]] = []
    tried: list[dict[str, Any]] = []
    last_problems: list[str] = []
    for round_number in range(SIMILAR_ROUNDS):
        seed = f"{project_id}:{run}:{round_number}"
        if rules.choose_combo is not None:  # 功能自己的话术表（桌拍带货）
            combo = rules.choose_combo(library, category, product, recent, seed, tried)
        else:
            combo = choose_combo(
                category,
                product,
                recent,
                library=library,
                seed=seed,
                avoid=tried,
                general=general,
                guides=guides,
            )
        tried.append(combo)
        examples = rules.examples(library, category, combo, used_examples)
        if rules.combo_brief is not None:
            brief, quoted = rules.combo_brief(library, combo, recent)
        else:
            brief, quoted = combo_brief(library, combo, recent, guides)
        sources = quoted + [
            str(line.get("text") or "") for row in examples for line in row["lines"]
        ]
        text = rules.user_text(product, category, found, pick, brief, examples)
        best: tuple[int, dict[str, Any], list[str]] | None = None
        feedback = ""
        for _attempt in range(SPEC_TRIES):
            raw = provider.parse_json(
                provider.chat(settings, system, text + feedback, images[:3])
            )
            chars, problems = rules.problems(raw, target, found)
            if not problems:
                problems = copied_lines(raw, sources)
            if best is None or len(problems) < len(best[2]):
                best = (chars, raw, problems)
            if not problems:
                break
            feedback = (
                "\n\n上一版有这些问题，请改正后整份重写：\n"
                + "\n".join("- " + problem for problem in problems)
                + "\n上一版："
                + json.dumps(raw, ensure_ascii=False)
            )
        assert best is not None
        chars, raw, problems = best
        if problems:
            last_problems = problems
            if candidates:
                break  # 前面已经有一版合格的：不再为相似度多写
            continue
        script = _assemble(
            raw, chars, target=target, category=category, dense=dense, pick=pick
        )
        script.update(rules.extras(raw, found))
        own_word = script["product_word"]
        score = similarity(_texts(script), past_texts, (*words, own_word))
        script.update(
            scene_pick={k: v for k, v in pick.items() if k != "use_candidates"},
            combo=combo,
            signature=signature(script, combo),
            exemplars=[str(row["id"]) for row in examples],
            patterns_version=library.patterns_version,
            similarity={k: v for k, v in score.items() if k != "pairs"},
        )
        candidates.append(script)
        if not score["too_similar"]:
            break
    if not candidates:
        logger.warning(
            "ecom talk script out of spec project=%s problems=%s",
            project_id,
            last_problems,
        )
        raise EcomVideoError(
            "ECOM_TALK_SCRIPT_SPEC",
            "这次写出来的口播稿不合规格，请重试；多次不行可以把卖点写得更具体一些。",
        )
    # 都太像时取最不像的一版
    chosen = min(candidates, key=lambda item: item["similarity"]["score"])
    chosen["similarity"]["rounds"] = len(tried)
    return chosen


# ------------------------------------------------------------------ 提醒与改稿


def warnings(script: dict[str, Any]) -> list[str]:
    """改稿后的提醒：只提醒，不拦（设计 2.2 末尾）。"""
    notes: list[str] = []
    if script.get("fit_note"):
        notes.append(str(script["fit_note"]))  # 这件商品不太适合这个功能（只提醒）
    lines = script.get("lines") or []
    if script.get("silent"):
        # 不配音：没有口播，只看画面说明有没有空的
        return notes + [
            f"第 {line['shot'] + 1} 个镜头有一条画面说明是空的"
            for line in lines
            if not str(line.get("action") or "").strip()
        ]
    for line in lines:
        count = len(plain(line.get("text", "")))
        if count > LINE_MAX:
            notes.append(
                f"第 {line['index'] + 1} 句有 {count} 个字，建议不超过 {LINE_MAX} 个字"
            )
        elif count == 0:
            notes.append(f"第 {line['index'] + 1} 句是空的")
    for number, spec in enumerate(script.get("shots") or [], 1):
        count = sum(len(plain(lines[i].get("text", ""))) for i in spec["lines"])
        if count > SHOT_CHARS[1]:
            notes.append(
                f"第 {number} 个镜头的口播有 {count} 个字，建议不超过 "
                f"{SHOT_CHARS[1]} 个字，太长这一镜放不下"
            )
    total = int(script.get("chars") or 0)
    low, high = int(script.get("chars_min") or 0), int(script.get("chars_max") or 0)
    if low and not low - 2 <= total <= high + 2:
        notes.append(
            f"全稿 {total} 个字，建议 {low}–{high} 个字（约 "
            f"{script.get('target_seconds')} 秒）"
        )
    return notes


def edit_line(script: dict[str, Any], index: int, text: str) -> dict[str, Any]:
    """改一句口播：只改 ``text``，不改动作和镜头归属；字数重新算。"""
    lines = [dict(line) for line in script.get("lines") or []]
    if not 0 <= index < len(lines):
        raise IndexError(index)
    lines[index]["text"] = text.strip()
    updated = {**script, "lines": lines}
    updated["chars"] = sum(len(plain(line["text"])) for line in lines)
    if updated.get("signature"):
        updated["signature"] = {
            **updated["signature"],
            "first_words": plain(lines[0]["text"])[:4],
        }
    return updated


ACTION_MAX = 40


def edit_action(script: dict[str, Any], index: int, action: str) -> dict[str, Any]:
    """改一条画面说明（不配音的片子在确认页改的就是它）：只改 ``action``。"""
    lines = [dict(line) for line in script.get("lines") or []]
    if not 0 <= index < len(lines):
        raise IndexError(index)
    lines[index]["action"] = action.strip()
    return {**script, "lines": lines}


# 穿搭上身：品类是看图认的，认不出这件衣服给男还是给女穿；页面上按所选模特显示
_WEAR_CATEGORY_BY_GENDER = {"male": ("女装", "男装"), "female": ("男装", "女装")}


def shown_category(script: dict[str, Any]) -> str:
    """The category the page shows. Only the label: the stored one (which the
    scene pool and the script rules were picked by) is left as it is."""
    category = str(script.get("category") or "")
    if script.get("feature") == "wear":
        wrong, right = _WEAR_CATEGORY_BY_GENDER.get(
            str(script.get("gender") or ""), ("", "")
        )
        if category == wrong:
            return right
    return category


def public(script: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
    """What the page gets (设计 3.2)。组合、范例、相似度这些内部记录不返回。"""
    scene = script.get("scene") or {}
    return {
        "category": shown_category(script),
        "dense_text": bool(script.get("dense_text")),
        "target_seconds": int(script.get("target_seconds") or 0),
        # 最近一次合成出来的成片实际时长（还没合成过是 None）
        "final_seconds": (
            float(script["final_seconds"]) if script.get("final_seconds") else None
        ),
        "chars": int(script.get("chars") or 0),
        "chars_min": int(script.get("chars_min") or 0),
        "chars_max": int(script.get("chars_max") or 0),
        "scene": {
            "key": str(scene.get("key") or ""),
            "name": str(scene.get("name") or ""),
            "text": str(scene.get("text") or ""),
            "can_change": bool(scene.get("can_change")),
        },
        "use_scene": str(script.get("use_scene") or ""),
        "light": str(script.get("light") or ""),
        "hand": str(script.get("hand") or ""),
        "product_word": str(script.get("product_word") or ""),
        "voice": str(options.get("voice") or ""),
        "subtitles": options.get("subtitles") is not False and not script.get("silent"),
        "silent": bool(script.get("silent")),
        "warnings": warnings(script),
        # 桌拍带货：降级成短版时哪几条卖点只能讲、无法演示；顶部标题条
        "mode": str(script.get("mode") or ""),
        "speak_only": [str(item) for item in script.get("speak_only") or []],
        "title": [str(item) for item in script.get("title") or []],
        "title_bar": bool(script.get("title"))
        and options.get("title_bar") is not False,
        # 成片后个别镜头上的一句提示（按镜头顺序；没有就是空串）
        "shot_notes": [
            str(spec.get("note") or "") for spec in script.get("shots") or []
        ],
        "lines": [
            {
                "index": int(line["index"]),
                "shot": int(line["shot"]),
                "text": str(line.get("text") or ""),
                "action": str(line.get("action") or ""),
                "tag": str(line.get("tag") or ""),
                "start": line.get("start"),
                "end": line.get("end"),
                # 共用的逐句字段（旧稿子没有：point 为空、shows 和 op 是空串）
                "point": line.get("point") or None,
                "shows": str(line.get("shows") or ""),
                "op": str(line.get("op") or ""),
            }
            for line in script.get("lines") or []
        ],
    }


# ------------------------------------------------------------------ 后台任务


def recent_scripts(
    session: Session,
    workspace_id: str,
    exclude_id: str,
    limit: int = RECENT,
    feature: str = FEATURE,
) -> list[dict[str, Any]]:
    """同一工作区、同一个功能最近几个项目的稿子（新的在前），用来轮换场景和话术。"""
    rows = session.scalars(
        select(EcomVideoProjectRecord)
        .where(
            EcomVideoProjectRecord.workspace_id == workspace_id,
            EcomVideoProjectRecord.mode == "talk",
            EcomVideoProjectRecord.id != exclude_id,
        )
        .order_by(EcomVideoProjectRecord.updated_at.desc())
        .limit(limit * 6)
    ).all()
    scripts = [
        dict((row.analysis or {}).get("script") or {})
        for row in rows
        if (row.analysis or {}).get("script")
        and str((row.settings or {}).get("feature") or FEATURE) == feature
    ]
    return scripts[:limit]


def run_script(
    factory: sessionmaker[Session],
    settings: Settings,
    project_id: str,
    *,
    change: str | None = None,
) -> None:
    """Background job: write (or rewrite) the script and the four shot rows.

    ``change``: None = first script, ``rewrite`` = 重写一版（换一个话术组合），
    ``scene`` = 换场景（跳到下一个推荐场景）。Follows ``pipeline.run_plan``: no
    database connection is held while the model works. When a rewrite fails and
    the project already has a script, the old one stays and the project goes back
    to ``planned`` with the reason in ``plan_error``.
    """
    from . import ecom_talk_features as features  # 延迟导入：规则表依赖本模块
    from . import ecom_talk_flow as flow  # 延迟导入：flow 依赖本模块的提示词
    from . import ecom_video_pipeline as pipeline

    directory = pipeline.project_dir(settings, project_id)
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None or project.mode != "talk":
            return
        product = dict(project.product or {})
        options = dict(project.settings or {})
        analysis = dict(project.analysis or {})
        images = [
            directory / str(name)
            for name in (project.files or {}).get("product_images", [])
        ]
        rules = features.of(options)
        refs = features.refs_of(project.files, directory)
        recent = recent_scripts(
            session, project.workspace_id, project_id, feature=rules.id
        )
        level = features.stable_level(options)
        image_model = str(options.get("image_model") or provider.IMAGE_MODELS[0][0])
        names = [str(name) for name in (project.files or {}).get("product_images", [])]
    runs = dict(analysis.get("script_runs") or {})
    writes = int(runs.get("writes") or 0)
    scene_skip = int(runs.get("scene_skip") or 0) + (1 if change == "scene" else 0)
    known = rules.known(product)
    error: str | None = None
    script: dict[str, Any] = {}
    canon: dict[str, Any] | None = None
    try:
        if level and canon_kit.canon_of(product) is None:
            # 稳定性开关（12-05）：写稿前先定妆，挑出或合成标准图（ecom_talk_canon）
            canon = (
                canon_kit.stand_in(names)
                if settings.ecom_video_mock
                else canon_kit.prepare(settings, directory, names, model=image_model)
            )
            product = {**product, "canon": canon}
        images = canon_kit.write_images(product, directory) or images
        if not canon_kit.unbox_allowed(product):
            # 软包装（包装就是商品）：不排开箱头，包装照不当包装用
            refs = {k: v for k, v in refs.items() if k != refs_kit.PACKAGE}
        script = write_script(
            settings,
            library_data.load(settings),
            project_id=project_id,
            product=product,
            images=images,
            target=int(options.get("target_seconds") or 30),
            recent=recent,
            run=writes,
            scene_skip=scene_skip,
            known=known,
            feature=rules.id,
            options=options,
            refs=refs,
        )
        if rules.merge is not None:
            # 稳定性 full：同一个状态的相邻镜头并成一个生成镜头（桌拍）
            script = rules.merge(script)
        if script.get("action_fixes"):
            # 口播主播镜头的动作被代码改写过（koubo.fix_talk_actions）
            usage.note(directory, "action_fix", lines=int(script["action_fixes"]))
    except EcomVideoError as exc:
        error = exc.message
    except Exception:
        logger.exception("ecom talk script failed project=%s", project_id)
        error = "口播稿没有写成功，请重试。"
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            return
        if canon is not None:
            # 定妆的结果先存下（写稿失败重试时不再看图、不再合成）
            project.product = {**(project.product or {}), "canon": canon}
        analysis = dict(project.analysis or {})
        if error is not None:
            if analysis.get("script"):
                project.plan_status = "planned"  # 上一版还在，可以继续用
                project.plan_error = f"这次没有写成功，仍是上一版：{error}"
            else:
                project.plan_status, project.plan_error = "failed", error
            session.commit()
            return
        old = list(
            session.scalars(
                select(EcomVideoShotRecord).where(
                    EcomVideoShotRecord.project_id == project_id
                )
            ).all()
        )
        project_billing.settle_ready_videos(session, old)  # 被标记、没跳过的片段照收
        project_billing.release_shots(session, [row.id for row in old])
        for row in old:
            session.delete(row)
        model = flow.pick_model()
        lines = script["lines"]
        for position, spec in enumerate(script["shots"]):
            shot_id = str(uuid4())
            spec["shot_id"] = shot_id
            chars = sum(len(plain(lines[i]["text"])) for i in spec["lines"])
            estimate = (
                float(SILENT_CLIP)
                if script.get("silent")
                else estimate_seconds(chars, len(spec["lines"]))
            )
            seconds = (
                provider.seconds_at_least(model, estimate) if model else None
            ) or 10
            session.add(
                EcomVideoShotRecord(
                    id=shot_id,
                    project_id=project_id,
                    position=position,
                    role=str(spec["kind"])[:40],
                    seconds=seconds,
                    image_prompt=rules.frame_prompt(script, position),
                    video_prompt="",
                    caption="",
                    video_model=model,
                )
            )
        analysis["script"] = script
        analysis.pop("ruler", None)
        analysis["script_runs"] = {
            "writes": writes + 1,
            "scene_skip": scene_skip,
            "rewrites": int(runs.get("rewrites") or 0),
        }
        project.analysis = analysis
        project.product = {
            **(project.product or {}),
            "category": script["category"],
            "dense_text": script["dense_text"],
            **rules.product_extras(script),
        }
        project.settings = {
            **(project.settings or {}),
            "video_model": model,
            "chain": [],
            "produce": flow.idle_produce(),
        }
        project.plan_status, project.plan_error = "planned", None
        project.final_status, project.final_file = "idle", None
        project.final_error = None
        session.commit()
