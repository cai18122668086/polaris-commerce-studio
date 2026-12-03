"""口播带货的功能规则（电商视频的第三个功能）。

流程和手持讲解、穿搭上身是同一条，这里只放「换掉的那套规则」和这个功能特有的三步：

- 人物镜头由视频模型自己说台词（口型自然），成片时去掉它的原声换成我们的配音，
  并把配音在时间上对到它的人声上（``ecom_talk_dub``）；
- 手持特写镜头不出脸，只放配音；
- 首帧出图后看一次：人物镜头和商品原图比（颜色、外形比例、文字标识），特写镜头
  看有没有脸，不过就带着问题重出。

做法来自小样 ``ruler/koubo.py``（12-03，保温杯、手机壳、身体乳三条）。
``ecom_talk_features`` 把这里的函数登记成 ``koubo`` 的规则；编排、扣费、接口不在这里。
"""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from typing import Any

from . import ecom_talk_dub as dubbing
from . import ecom_talk_script as scripts
from . import ecom_talk_usage as usage
from . import ecom_video_provider as provider
from .config import Settings
from .ecom_library import Library
from .ecom_video_provider import EcomVideoError
from .gen_voice import DEFAULT_SPEED, _speak, media_seconds

logger = logging.getLogger(__name__)

FEATURE = "koubo"
FEATURE_TITLE = "口播带货"
SUMMARY = "人出镜，拿着商品对镜头讲，中间插手持特写。"

GENDERS = {"female": "女", "male": "男"}
DEFAULT_GENDER = "female"

TALK = "人物口播"
CLOSE = "手持特写"
KINDS = (TALK, CLOSE, TALK, CLOSE)
SCALES = ("近景", "特写", "中景", "特写")

TALK_LINES = 2  # 人物镜头恰好两句
TALK_LINE = (9, 17)  # 每句字数（提示词里写 10–16，这里各放宽 1）
TALK_CHARS = (24, 32)  # 人物镜头两句合计：再长，模型在 8 秒里说不完
CLOSE_CHARS = (27, 37)  # 特写镜头的画外音：再长就要多一档片段
# 成片约 25 秒：4 个镜头、人物镜头 8 秒档装不下更多字，实测成片 25–27 秒
# （12-03 总控定：接受这个时长，不放开 10 秒档）。尺子的时长项按它量
SECONDS = (25,)
# 全片口播字数。人物镜头照视频模型自己的语速走（连停顿约每秒 4.4 字），比配音慢，
# 所以总字数比手持讲解少。字数跟着镜头结构走，不随目标时长变
CHARS = (103, 136)
# 配音校语速时按每秒几个字算目标总长：取配音允许范围里偏慢的一头，
# 画外音的语速和人物镜头里（照模型的语速重配的）更接近
VOICE_RATE = 5.3
# 人物镜头的片段要比配音长：模型说话比配音慢，两句之间还会停一下、开口前也有一点空
TALK_SLOWER = 1.22
TALK_EXTRA = 0.5
CLOSE_EXTRA = 0.4  # 特写镜头多留一点，接上一镜没说完的尾巴
RULER_RATE = (3.8, 6.5)  # 成片语速的合理范围（字每秒）

TAGS = "亮相|人物对镜头讲|指点包装上的卖点|质地或材质特写|上手试用|回正定格"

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

_ASCII = re.compile(r"[A-Za-z0-9]")
_ROTATE = re.compile(
    r"转一圈|转过来|翻过来|换个角度|换一面|侧过来|背面|倒过来|开盖|打开盖|拧开|拆开"
)
# 特写镜头里会让模型把镜头拉开、把人拍进来的动作
_PULL = re.compile(r"前送|送到|递到|举起|举到|举高|拿远|拿近|拉远|拉近|凑近")


def is_talk(script: dict[str, Any], index: int) -> bool:
    """这一镜是不是人物对镜头说话（否则是手持特写，画外音）。"""
    shots = script.get("shots") or []
    return index < len(shots) and shots[index].get("kind") == TALK


def speaking(script: dict[str, Any]) -> list[bool]:
    return [is_talk(script, index) for index in range(len(script.get("shots") or []))]


def _gender(data: dict[str, Any]) -> str:
    return GENDERS.get(str(data.get("gender") or ""), GENDERS[DEFAULT_GENDER])


def _pronoun(data: dict[str, Any]) -> str:
    return "他" if str(data.get("gender") or "") == "male" else "她"


def options(*, gender: str = "", **_ignored: Any) -> dict[str, Any]:
    """建项目时这个功能多存的设置。只多一个：出镜人物的性别（默认女）。"""
    value = gender.strip() or DEFAULT_GENDER
    if value not in GENDERS:
        raise ValueError("出镜人物只能选女或男。")
    return {"gender": value}


def context(settings_json: dict[str, Any]) -> dict[str, Any]:
    gender = str(settings_json.get("gender") or DEFAULT_GENDER)
    return {"gender": gender if gender in GENDERS else DEFAULT_GENDER}


# ------------------------------------------------------------------ 取场景


def pick_scene(
    library: Library,
    category: str,
    taken: list[str],
    skip: int,
    found: dict[str, Any],
) -> dict[str, Any]:
    """一个适合人对着手机镜头讲的地方。全片只用这一个地方。

    轮换办法和别的功能一样：本工作区最近没用过的优先；``skip`` = 点了几次「换场景」。
    """
    del category, found  # 口播带货的取景不看品类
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


def chars_range(target: int) -> tuple[int, int]:
    del target  # 旧项目存的是 30，字数范围一样
    return CHARS


def system_prompt(target: int, found: dict[str, Any]) -> str:
    low, high = chars_range(target)
    gender = _gender(found)
    who = _pronoun(found)
    return f"""你在给一条「口播带货」短视频写口播稿和分镜。这种视频的样子：一个普通人在自己家里用手机自拍，手里拿着商品对着镜头讲，中间插手拿商品的特写。像随手拍的，不是广告片。
【镜头】恰好 {len(KINDS)} 个镜头，kind 和 scale 是固定的，按顺序照抄：
- 镜头 1：kind「{TALK}」，scale「近景」。人物胸口以上入镜，面对镜头，一只手把商品举在胸前靠近镜头的位置，商品正面朝镜头。
- 镜头 2：kind「{CLOSE}」，scale「特写」。拿着商品的人自己低头看的视角：不出现人脸和身体，只有同一个人的手和商品，镜头贴近拍商品正面或一个局部。
- 镜头 3：kind「{TALK}」，scale「中景」。和镜头 1 是同一个人、同一个地方，镜头退后一点，腰部以上入镜，商品仍拿在手里、正面朝镜头。
- 镜头 4：kind「{CLOSE}」，scale「特写」。同样是自己低头看的视角，不出现人脸和身体，手把商品正面托稳，最后停住。
- view 写这个镜头一开始的画面：人在哪、怎么坐或站、商品在画面里多大、周围看得到什么。不超过 40 字。
【口播】
- 成片约 {target} 秒。口播总字数（不算标点）{low}–{high} 字，从第一秒讲到最后一秒。
- 人物口播镜头：{who}对着镜头把这个镜头的话说出来。恰好 {TALK_LINES} 句，每句 10–16 字，两句合计 {TALK_CHARS[0] + 1}–{TALK_CHARS[1] - 1} 字。句子要顺口好念：不出现英文字母和阿拉伯数字（品牌的英文名、型号、容量这类留给手持特写镜头讲），不用生僻词和绕口的词，一句话中间最多一个逗号。
- 手持特写镜头：口播是画外音。2–3 句，每句 10–{scripts.LINE_MAX} 字，合计 {CLOSE_CHARS[0] + 1}–{CLOSE_CHARS[1] - 1} 字。品牌名、型号、数字这类信息放在这里讲。
- 开头方式、段落顺序、卖点讲法、结尾方式和语气，按用户消息里【这一条的写法】来。
- 不要打招呼，不要用「你是不是也…」这种痛点提问开头。
- 第一句里就说出品类词（例如「保温杯」「手机壳」「身体乳」）。
- 只讲用户给的卖点和商品图上看得见的东西。不编功效、不编数据、不编成分、不编别人的评价。用户没给价格就完全不提价格。
- 不催单，不说点链接、点购物车、下单。
- 口语、第一人称、有个人感受，像真人随口说的。不要书面语、排比、广告腔，不要「它不仅…还…」。
【动作】每句话配一个动作（action，不超过 25 字）：
- 人物口播镜头里，人一直在对镜头说话，动作只能是这些简单的：把商品轻轻晃一下、用另一只手的手指点一下商品、点头、把商品稍微往前送一点再收回。商品不要挡住嘴。动作里不用再写「对镜头说话」。
- 手持特写镜头里只有手指在动：可以有一个一步到位的上手动作（例如「拇指在杯身上慢慢抹一下」「指尖轻按一下按键」），动作慢、幅度小。手和商品离镜头的远近不变：不要写把商品往前送、举起来、拿远、递到镜头前这类动作（镜头一拉开就会把人拍进来）。握着商品的那只手从第一句到最后一句握法和位置都不变，商品留在原位、朝向不变；另一只手的动作只从指、轻点、沿表面慢慢滑过、轻捏或轻按里选，不要写放下、换手、松开重新抓、摆正这类动作（视频模型一遇到就会把商品重画走样）。
- 全片不转动、不翻面、不开盖：商品正面始终朝向镜头，手指不要挡住品牌字；泵头、盖子等部件不离开商品本体。口播讲到商品图上看不见的部位时，画面不去展示它。
- tag 从这些里选：{TAGS}
【人物和场景】
- person：一位虚构的普通{gender}性，写清大概年龄（二十多岁到三十出头）、发型、穿什么（家常衣服，纯色，没有任何文字和标志，袖子的颜色款式写清楚）。长相普通自然，不化浓妆；不要写成明星、网红或任何真实人物的样子，不要写名字。
- hand：手和袖口的描述（和人物一致，指甲干净无美甲）。
- scene：用户消息里的「主场景」，用你自己的话写成一句完整的画面描述：人在哪、身后看得到什么；用户消息里给的周围的东西保留两三件；不出现带可读文字的东西和别的人。
- light：沿用主场景的光线，写具体（例如「白天窗边的自然光」）。
参考样本（如果有）是同品类的真实视频（自动转写，有错字）。只学它们的节奏和语气；样本里的句子一句都不能照抄。
只输出一个 JSON 对象，不要解释：
{{"scene": "场景，一句话", "light": "光线", "person": "人物", "hand": "手", "product_word": "口播里用来称呼商品的那个词", "shots": [{{"kind": "按上面的顺序", "scale": "按上面的顺序", "view": "镜头开始时的画面", "lines": [{{"text": "口播原句", "action": "画面动作", "tag": "动作标签"}}]}}]}}"""  # noqa: E501


def user_text(
    product: dict[str, Any],
    category: str,
    found: dict[str, Any],
    pick: dict[str, Any],
    brief: str,
    rows: list[dict[str, Any]],
) -> str:
    extra = f"出镜人物：{_gender(found)}性。\n\n"
    return scripts._user_text(product, category, False, pick, extra + brief, rows)


# ------------------------------------------------------------------ 规格检查


def normalize(raw: dict[str, Any]) -> None:
    """镜头的用途和景别是固定的：按位置写回去，不靠模型抄对。"""
    shots = raw.get("shots")
    if not isinstance(shots, list):
        return
    for position, shot in enumerate(shots[: len(KINDS)]):
        if isinstance(shot, dict):
            shot["kind"], shot["scale"] = KINDS[position], SCALES[position]
            shot["where"] = "主场景"


def script_problems(
    raw: dict[str, Any], target: int, found: dict[str, Any]
) -> tuple[int, list[str]]:
    """(总字数, 不合规格的地方)。人物镜头的字数卡得紧：再长模型说不完。"""
    del found
    normalize(raw)
    problems: list[str] = []
    shots = raw.get("shots")
    if not isinstance(shots, list):
        return 0, ["没有 shots 数组"]
    if len(shots) != len(KINDS):
        problems.append(f"镜头数是 {len(shots)}，必须恰好 {len(KINDS)} 个")
    total = 0
    for number, shot in enumerate(shots[: len(KINDS)], 1):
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
        if shot["kind"] == TALK:
            if len(lines) != TALK_LINES:
                problems.append(
                    f"镜头 {number} 是人物口播，有 {len(lines)} 句，要 {TALK_LINES} 句"
                )
            if not TALK_CHARS[0] <= count <= TALK_CHARS[1]:
                problems.append(
                    f"镜头 {number} 是人物口播，口播 {count} 字，"
                    f"必须 {TALK_CHARS[0] + 1}–{TALK_CHARS[1] - 1} 字"
                )
            if any(not TALK_LINE[0] <= value <= TALK_LINE[1] for value in counts):
                problems.append(
                    f"镜头 {number} 是人物口播，每句必须 10–16 字，现在是 {counts}"
                )
            said = "".join(str(line.get("text") or "") for line in lines)
            if _ASCII.search(said):
                problems.append(
                    f"镜头 {number} 是人物口播，台词里不能有英文字母和数字，"
                    "换成中文说法，或挪到手持特写镜头里讲"
                )
        else:
            if not 2 <= len(lines) <= 3:
                problems.append(f"镜头 {number} 有 {len(lines)} 句，必须 2–3 句")
            if not CLOSE_CHARS[0] <= count <= CLOSE_CHARS[1]:
                problems.append(
                    f"镜头 {number} 是手持特写，口播 {count} 字，"
                    f"必须 {CLOSE_CHARS[0] + 1}–{CLOSE_CHARS[1] - 1} 字"
                )
            regrip = scripts.regrip_problem(
                [str(line.get("action") or "") for line in lines]
            )
            if regrip:
                problems.append(
                    f"镜头 {number} 是手持特写，{regrip}；整个镜头同一只手、"
                    "同一种握法、商品留在原位，另一只手只做指、轻点、沿表面滑过、轻捏"
                )
            elif _PULL.search(actions):
                problems.append(
                    f"镜头 {number} 是手持特写，动作里不能把商品往前送、举起或"
                    "拿远拿近，只写手指的小动作"
                )
        if _ROTATE.search(actions):
            problems.append(
                f"镜头 {number} 的动作里有转动、翻面或开盖；商品正面始终朝镜头"
            )
    low, high = chars_range(target)
    if not low <= total <= high:
        problems.append(f"总字数 {total}，必须在 {low}–{high} 之间")
    for field in ("scene", "light", "person", "hand"):
        if not str(raw.get(field) or "").strip():
            problems.append(f"缺少 {field}")
    return total, problems


def extras(raw: dict[str, Any], found: dict[str, Any]) -> dict[str, Any]:
    """口播带货的稿子比手持讲解多存的字段。"""
    low, high = chars_range(int(found.get("target") or 30))
    return {
        "feature": FEATURE,
        "gender": str(found.get("gender") or DEFAULT_GENDER),
        "person": scripts._trim(raw.get("person")),
        "chars_min": low,
        "chars_max": high,
    }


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
    "这是普通人在自己家里用手机竖着随手拍的一帧真实画面，不是广告、不是棚拍，"
    "构图不必端正，画质是手机直出的样子，皮肤有正常的纹理和瑕疵，不磨皮。"
)
KEEP = (
    "第一张参考图是商品图。画面里的商品必须就是它：外形、比例、颜色、材质、"
    "品牌标识和包装上的每一个字都和商品图完全一样，不改写、不增删任何文字和图案。"
)
NOTXT = "除了商品自己包装上的字，画面里不要出现任何别的文字、字幕、水印、贴纸、边框。"
FICT = "人物是虚构的普通人，长相普通自然，不像任何明星或公众人物。"
NO_FACE = (
    "画面里没有人脸：不出现脸、下巴、嘴、头发和肩膀以上的任何部分，"
    "只有手、手腕和一小段衣袖。"
)
# 第 2 镜起（以及重出第 1 镜时）带上同一条片子里的人物镜头做参考，加在提示词最前面
FOLLOW = (
    "最后一张参考图是同一条视频里的另一个镜头，只用来对齐这几样：同一个人"
    "（脸、发型、衣服）、同一双手和同样的衣袖、同一件商品、同一个地方、同一种光线。"
    "现在是另一个镜头，机位和景别换了，不要画成和它一样的构图；"
    "这个镜头如果只拍手和商品，人物的脸和头就不在画面里。"
)
PROD = (
    "商品的外形、颜色和包装上的文字图案从头到尾保持不变，不变形、不出现新的文字；"
    "商品始终保持正面朝向镜头，不转动、不翻到背面；泵头、盖子等部件始终连在商品上。"
)


def _person(script: dict[str, Any]) -> str:
    return str(script.get("person") or f"一位普通{_gender(script)}性")


def frame_prompt(script: dict[str, Any], index: int) -> str:
    """一镜的首帧提示词。商品图是第一参考；``FOLLOW`` 在出图时按有没有带另一镜再加。"""
    spec = script["shots"][index]
    first = script["lines"][spec["lines"][0]]
    place = str((script.get("scene") or {}).get("text") or "")
    head = f"{STYLE}地点：{place}。光线：{script['light']}。"
    who = _pronoun(script)
    if is_talk(script, index):
        framing = (
            "近景：人物胸口以上入镜"
            if spec.get("scale") == "近景"
            else "中景：镜头退后一点，人物腰部以上入镜"
        )
        return (
            f"{head}画面里是{_person(script)}，用手机前置镜头自拍，{framing}，"
            f"面对镜头，眼睛看着镜头，嘴微微张开像正在说话。画面：{spec['view']}。"
            f"{who}一只手把商品举在胸前、靠近镜头的位置，商品完整入镜、正面正对镜头、"
            "竖直不倾斜，高度至少占画面高度的三分之一，正面的品牌字清晰可读；"
            "手握在商品的侧面或下半部，手指不挡住品牌字和图案；"
            f"商品不挡住{who}的嘴。{KEEP}{FICT}{NOTXT}"
        )
    # 特写用拿着商品的人自己低头看的视角：镜头对面没有人，出视频时模型就不会在
    # 商品后面补一个人出来（小样里平视的特写 7 次有 2 次把人拍进来了）
    return (
        f"{head}景别是特写，第一人称视角：镜头就在拿着商品的人自己眼睛的位置，"
        f"低头往下拍{who}自己手里的商品。只拍{script['hand']}和这件商品，"
        "商品正面对着镜头，占满大半个画面；商品后面和画面边缘是"
        f"{who}自己的腿和坐着的地方（虚化），镜头对面没有人，"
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
    手持特写：没有人说话，画面里从头到尾不出现人脸。
    """
    spec = script["shots"][index]
    place = str((script.get("scene") or {}).get("text") or "")
    who = _pronoun(script)
    if is_talk(script, index):
        said = "".join(str(script["lines"][i]["text"]) for i in spec["lines"])
        return (
            "普通人在自己家里用手机前置镜头竖拍的真实口播视频，固定机位，"
            f"只有很轻微的晃动，{script['light']}。{place}。"
            f"画面里是{_person(script)}，{spec['scale']}，手里拿着这件商品，"
            f"商品正面朝向镜头。{who}全程看着镜头，一开始就开口，"
            f"用普通话、自然随意的语气说：「{said}」每个字都照着念，吐字清楚，"
            "语速中等，两句话之间自然停顿一下；说完就停，闭上嘴看着镜头，"
            f"不要多说别的话。只有{who}一个人的说话声，没有背景音乐。"
            "同时按时间依次做这些动作，动作慢、幅度小："
            f"{_even_beats(script, index, seconds)}。商品不要挡住{who}的嘴。"
            "镜头不推拉、不切换画面。人物的脸、发型、衣服从头到尾是同一个人，不变脸。"
            f"{PROD}不要字幕。"
        )
    return (
        "普通人在家里用手机竖拍的真实生活视频，第一人称视角的特写：镜头在拿着商品的"
        "人自己眼睛的位置，低头拍自己手里的商品，固定机位，浅景深，"
        f"只有很轻微的晃动，{script['light']}。"
        f"全程只有{script['hand']}和这件商品，镜头对面没有人。"
        "画面里从头到尾不出现人脸和人的上半身：没有脸、下巴、嘴、头发、肩膀、胸口，"
        "镜头不上移、不拉远、不抬头，手和商品离镜头的远近不变，人不探头进画面。"
        f"整个镜头保持特写，镜头不推拉、不切换画面。{scripts.HOLD}"
        "按时间依次做这些动作，动作慢、幅度小、连贯自然："
        f"{scripts.beats(script, index, seconds)}。"
        f"{scripts.KEEP_ON}{PROD}"
        "没有人说话，没有旁白，没有音乐，只有很轻的环境声和手接触物品的声音。不要字幕。"
    )


# ------------------------------------------------------------------ 首帧核对

SAME_SYSTEM = """你是电商商品图的核对员。你会看到：先是用户上传的商品图（1–2 张），最后一张是我们生成的画面（一个人手里拿着这件商品）。只比商品本身，不评价人和背景。只输出一个 JSON 对象，不要解释：
{"color": "一致|轻微偏差|明显不同", "shape": "一致|轻微偏差|明显不同", "text": "一致|部分走样|明显走样|看不清|商品本身没有文字", "front": true或false, "size_ok": true或false, "note": "一句话：具体哪里和商品图不一样；都一样就写「无」"}
- color：商品主体和主要部件的颜色。光线造成的明暗差别算一致。
- shape：外形和各部分的比例（高矮胖瘦、盖子或泵头、开孔的位置和数量）。
- text：包装上的品牌名和主要文字、图案是否和商品图一样（多字、少字、错字、位置不对都算走样）。
- front：商品是不是正面朝向镜头（看得到商品图上的那一面）。
- size_ok：商品在画面里够不够大，主要标识能不能看清。"""  # noqa: E501
CLOSE_SYSTEM = """你是电商商品图的核对员。你会看到：先是用户上传的商品图（1–2 张），最后一张是我们生成的特写画面，它应该只拍手和这件商品。只输出一个 JSON 对象，不要解释：
{"face": true或false, "color": "一致|轻微偏差|明显不同", "shape": "一致|轻微偏差|明显不同", "text": "一致|部分走样|明显走样|看不清|商品本身没有文字", "note": "一句话：具体哪里不对；都没问题就写「无」"}
- face：画面里出现了人的脸（眼睛、鼻子、嘴、下巴任何一样入镜都算；只有手、手臂、腿、衣服不算）。
- color：商品主体和主要部件的颜色。光线造成的明暗差别算一致。
- shape：商品的外形和部件（盖子、提手、泵头、开孔）是不是商品图上的样子。部件换了款式、多了或少了部件算明显不同；只是拍的角度不同、只拍到一部分不算。
- text：看得到的品牌名和主要文字是否和商品图一样。"""  # noqa: E501


def same_product(answer: dict[str, Any]) -> bool:
    """人物镜头首帧和商品原图比的结果算不算过。颜色允许光线造成的轻微偏差。"""
    return (
        answer.get("color") in ("一致", "轻微偏差")
        and answer.get("shape") == "一致"
        and answer.get("text") in ("一致", "商品本身没有文字")
        and answer.get("front") is True
        and answer.get("size_ok") is True
    )


def close_product_off(answer: dict[str, Any]) -> bool:
    """特写首帧里的商品是不是明显不是商品图上的那一件。

    特写只拍到一部分、角度也不同，所以只拦明显的：部件换了款式、颜色不对、
    品牌字明显走样；轻微的偏差放过，不为它重出。
    """
    return (
        answer.get("color") == "明显不同"
        or answer.get("shape") == "明显不同"
        or answer.get("text") == "明显走样"
    )


def frame_check(
    settings: Settings,
    script: dict[str, Any],
    index: int,
    products: list[Path],
    frame: Path,
) -> str:
    """看一次刚出的首帧。有问题返回一句话（带进提示词重出），没问题返回空串。

    人物镜头：和商品原图比颜色、外形比例、文字标识、是否正面、够不够大。
    手持特写：看有没有人脸入镜，以及商品是不是明显换了样子（部件换了款式、
    颜色不对、品牌字明显走样）。看图调用本身失败不拦出片（返回空串）。
    """
    try:
        if is_talk(script, index):
            answer = provider.parse_json(
                provider.chat(
                    settings,
                    SAME_SYSTEM,
                    "前面是商品图，最后一张是生成的画面。请核对。",
                    [*products[:2], frame],
                )
            )
            if same_product(answer):
                return ""
            note = str(answer.get("note") or "").strip()
            return note if note and note != "无" else "商品和商品图不一致"
        answer = provider.parse_json(
            provider.chat(
                settings,
                CLOSE_SYSTEM,
                "前面是商品图，最后一张是生成的特写画面。请核对。",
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
    配音和原人声差得多、或片段里根本没量到人声，口型多半没对上；首帧重出到头
    仍没过核对的，商品可能和原图有出入。两样都有就都说。
    """
    notes = []
    if spec.get("kind") == TALK:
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
    """合成前：人物镜头的配音照片段里实际的人声重排，特写镜头的画外音顺着接。

    ``voice`` 是配音通道认的音色。人物镜头里某一句需要的变速超出小范围时，按量到的
    时长把这一句重配一遍（文件名带语速档，同一档只配一次；这几句不另收积分）。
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
