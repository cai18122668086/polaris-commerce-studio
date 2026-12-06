"""电商视频的用户参考图：出镜人物照、场景照（都可选），各功能共用。

穿搭上身先用；口播带货等「画面里有人」的功能要收同样的图时，直接用这里的东西，
再在 ``ecom_talk_features`` 里给自己的规则登记 ``look`` / ``frame_refs`` 两项：

- 存储：项目 ``files`` 里的 ``person_images`` / ``scene_images``（各最多 1 张，
  ``REF_FILES``）；商品图仍在 ``product_images``。旧项目没有这两个键，一切照旧。
  项目接口原样返回这两个列表。
- 建项目：``POST .../talk/projects`` 多一个表单字段 ``roles``（逗号分隔，和
  ``images`` 一一对应：``product`` / ``person`` / ``scene``）。只有登记了
  ``frame_refs`` 的功能收；别的功能忽略它，全按商品图。
- 自动判断：``POST .../talk/image-roles``（``classify_images``）看一眼每张图是
  商品、人物还是场景，不扣积分、不落库；创建页显示结果，用户可以改。
- 写稿前看图：``look`` 一次看图调用，描述人物（性别、样子）和场景（名字、画面、
  地面、光线、看得到的东西），结果放进认品类结果的 ``seen``；功能把它存进稿子和
  商品（重写时不再看）。``upload_scene`` 把看过的场景照变成写稿用的「主场景」
  （只有这一个，不能换）。
- 出首帧：``frame_refs`` 排参考图（商品图 + 人物照 + 场景照 + 另一个镜头的首帧，
  最多 4 张），并在提示词最前面写清每张图是什么。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import ecom_video_provider as provider
from .config import Settings
from .ecom_video_provider import EcomVideoError

PRODUCT, PERSON, SCENE = "product", "person", "scene"
# 包装照：桌拍带货收（用户上传了包装实拍照才从开箱开始），见 ``ecom_talk_desk``
PACKAGE = "package"
ROLES = (PRODUCT, PERSON, SCENE, PACKAGE)
# 用户另外给的参考图存在项目 ``files`` 的这些键里
REF_FILES = {PERSON: "person_images", SCENE: "scene_images", PACKAGE: "package_images"}
MAX_REFS = 4  # 生图一次最多带 4 张参考图（``provider.storyboard_image``）
GENDERS = ("female", "male")

UPLOAD_SCENE = "upload"
UPLOAD_SCENE_NAME = "你上传的场景"

CLASSIFY_SYSTEM = """你在帮电商卖家整理上传的图片。图片按顺序编号，判断每一张是哪一种，只输出一个 JSON 对象，不要解释：
{"roles": ["product|person|scene|package", ...], "sure": [0.9, ...]}（roles 一张图一个，顺序和图片一致；sure 是每张判断得有多确定，0–1）
- product：要卖的商品本身：平铺图、白底图、挂拍图、细节图、电商主图（包括印着商品的包装正面白底图）；也包括商品详情页那种模特穿着或拿着展示商品、重点在商品的图（脸被裁掉或很小）。
- package：还没拆开的包装盒、包装袋的实拍照（放在桌上、拿在手里，看得出是拍的实物外包装，不是电商主图），用来拍开箱。
- person：一个人的照片，重点是这个人（全身照、半身照、生活照），用来当视频里出镜的人。
- scene：一个地方的照片（房间、店面、街道、门口等），画面里没有人或人不是主体，用来当拍摄地点。
人物照、场景照、包装照各只用得上一张：好几张都像时照实写，用 sure 分出哪张最像（包装实拍里最完整、最像没拆的那张最高）。
拿不准时写 product。"""  # noqa: E501
SINGLE_ROLES = (PERSON, SCENE, PACKAGE)  # 各只用得上一张

LOOK_SYSTEM = """你在帮拍短视频的人看用户上传的参考照片：人物照用来确定视频里出镜的人，场景照用来确定拍摄地点。只描述看得见的东西，不猜身份，不写名字，不评价长相。只输出一个 JSON 对象，不要解释：
{"person": {"gender": "female|male", "person": "这个人的样子：大概年龄、发型和发色、脸型和五官的明显特点、肤色、身材，40–70 字；不写衣服"}, "scene": {"name": "这个地方叫什么，不超过 8 个字，例如：咖啡店门口", "scene": "一句话写这个地方：人站在哪、身后看得到什么（墙面、门窗、陈设、招牌的位置），不超过 60 字", "surface": "脚下的地面或台面", "light": "照片里的光线，写具体", "props": ["照片里看得到的东西，2–4 件"]}}
用户只给了其中一种照片时，另一种写 null。"""  # noqa: E501

_NAMES = {PERSON: "人物照", SCENE: "场景照"}


def refs_of(files: dict[str, Any] | None, directory: Path) -> dict[str, list[Path]]:
    """项目里用户给的参考图：{"person": [...], "scene": [...]}，没给的不出现。"""
    found: dict[str, list[Path]] = {}
    for role, key in REF_FILES.items():
        names = [str(name) for name in (files or {}).get(key) or []]
        if names:
            found[role] = [directory / name for name in names]
    return found


def classify_images(settings: Settings, images: list[Path]) -> list[str]:
    """每张图是商品（product）、人物（person）、场景（scene）还是包装实拍
    （package）。一次看图调用；认不出来、服务不可用都按 product。功能不收的
    角色由页面按商品图处理（桌拍只收包装，穿搭和口播只收人物、场景）。"""
    if not images:
        return []
    text = f"一共 {len(images)} 张图，按附图顺序判断。"
    try:
        raw = provider.parse_json(
            provider.chat(settings, CLASSIFY_SYSTEM, text, images)
        )
    except EcomVideoError:
        raw = {}
    answer = raw.get("roles") if isinstance(raw.get("roles"), list) else []
    roles = [str(item).strip().lower() for item in (answer or [])[: len(images)]]
    roles += [PRODUCT] * (len(images) - len(roles))
    sure = raw.get("sure") if isinstance(raw.get("sure"), list) else []
    return keep_one([role if role in ROLES else PRODUCT for role in roles], sure)


def _sure(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def keep_one(roles: list[str], sure: list[Any] | None = None) -> list[str]:
    """人物照、场景照、包装照各只留一张（12-06 dev 走查：整箱和两包并排都被认成
    包装照，页面提示「包装照只能放一张」、按钮变灰，用户卡住）：认出好几张同一种时
    留 ``sure`` 最高的那张（一样高或没写留前面的），其余改成商品图。"""
    scores = [_sure(item) for item in (sure or [])[: len(roles)]]
    scores += [0.0] * (len(roles) - len(scores))
    kept = list(roles)
    for role in SINGLE_ROLES:
        spots = [index for index, item in enumerate(kept) if item == role]
        if len(spots) < 2:
            continue
        best = max(spots, key=lambda index: (scores[index], -index))
        for index in spots:
            if index != best:
                kept[index] = PRODUCT
    return kept


def _trim(value: Any, limit: int) -> str:
    # 要拼进提示词：去掉句尾标点，截断
    return re.sub(r"[。.；;，,\s]+$", "", str(value or "").strip())[:limit]


def _seen_person(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    gender = str(data.get("gender") or "").strip().lower()
    return {
        "gender": gender if gender in GENDERS else "",
        "person": _trim(data.get("person"), 120),
    }


def _seen_scene(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    props = data.get("props") if isinstance(data.get("props"), list) else []
    return {
        "name": _trim(data.get("name"), 12) or UPLOAD_SCENE_NAME,
        "scene": _trim(data.get("scene"), 120) or "用户上传的场景照里的这个地方",
        "surface": _trim(data.get("surface"), 30),
        "light": _trim(data.get("light"), 40),
        "props": [_trim(item, 20) for item in (props or [])[:4] if _trim(item, 20)],
    }


def look(
    settings: Settings, found: dict[str, Any], refs: dict[str, list[Path]]
) -> dict[str, Any]:
    """看用户给的人物照、场景照（一次看图调用），返回 ``{"seen": ..., "gender": ...}``
    并进认品类的结果。

    ``found`` 里已经有上一次看过的 ``seen``（重写时从商品上取回）就不再花钱看。
    人物照认出的性别放在 ``gender``（有人物照时创建页不让选性别）。看图服务不可用
    照常抛出（这次写稿失败，可以重试）；回答读不出来按没看清处理。
    """
    seen = {k: v for k, v in dict(found.get("seen") or {}).items() if refs.get(k)}
    todo = [role for role in (PERSON, SCENE) if refs.get(role) and role not in seen]
    if todo:
        text = "附图按顺序：" + "、".join(
            f"第 {number} 张是{_NAMES[role]}" for number, role in enumerate(todo, 1)
        )
        text += "。" + "".join(
            f"没有{_NAMES[role]}，{role} 写 null。"
            for role in (PERSON, SCENE)
            if role not in todo
        )
        answer = provider.chat(
            settings, LOOK_SYSTEM, text, [refs[role][0] for role in todo]
        )
        try:
            raw = provider.parse_json(answer)
        except EcomVideoError:
            raw = {}
        for role in todo:
            seen[role] = (_seen_person if role == PERSON else _seen_scene)(
                raw.get(role)
            )
    result: dict[str, Any] = {"seen": seen}
    gender = str((seen.get(PERSON) or {}).get("gender") or "")
    if gender in GENDERS:
        result["gender"] = gender
    return result


def has(data: dict[str, Any], role: str) -> bool:
    """这条片子用了用户给的人物 / 场景照（写稿时看 ``seen``，稿子上看 ``refs``）。"""
    if role in (data.get("seen") or {}):
        return True
    return bool((data.get("refs") or {}).get(role))


def script_fields(found: dict[str, Any]) -> dict[str, Any]:
    """稿子上要多存的：用了哪些参考图（``refs``）、看图的结果（``seen``）。没用就空。"""
    seen = dict(found.get("seen") or {})
    if not seen:
        return {}
    return {"refs": {PERSON: PERSON in seen, SCENE: SCENE in seen}, "seen": seen}


def upload_scene(seen: dict[str, Any], *, pool: str, source: str) -> dict[str, Any]:
    """看过的场景照 → 写稿用的「主场景」（和各功能 ``pick_scene`` 返回的一样形状）。
    只有这一个（``choices`` = 1），页面上不出「换场景」。"""
    return {
        "source": "用户上传的场景照",
        "ref": f"{UPLOAD_SCENE}#0",
        "key": UPLOAD_SCENE,
        "name": str(seen.get("name") or UPLOAD_SCENE_NAME),
        "pool": pool,
        "from": source,
        "thin": False,
        "category_low_sample": False,
        "scene": str(seen.get("scene") or ""),
        "surface": seen.get("surface") or None,
        "props": list(seen.get("props") or []),
        "variant": None,
        "light": seen.get("light") or None,
        "use_candidates": [],
        "choices": 1,
    }


# 出首帧时提示词最前面那段「每张参考图是什么」。重出时先去掉旧的再按这一次带的图重写
REFS_HEAD, REFS_TAIL = "【参考图】", "【画面】"
_REFS_BLOCK = re.compile(re.escape(REFS_HEAD) + ".*?" + re.escape(REFS_TAIL), re.S)


def _numbers(start: int, count: int) -> str:
    return f"第 {start} 张" if count == 1 else f"第 {start}–{start + count - 1} 张"


def frame_refs(
    prompt: str,
    products: list[Path],
    refs: dict[str, list[Path]],
    peer: Path | None,
    *,
    follow: str = "",
    person_clothes: bool = False,
) -> tuple[str, list[Path]]:
    """一镜首帧带哪些参考图、提示词前面怎么说明每张图是什么。

    人物照、场景照每一镜都带（各 1 张）；``peer`` 是同一条片子里另一个镜头的首帧
    （第 2 镜起是第 1 镜的，保持镜头之间一致），放在最后；剩下的位置给商品图，
    至少 1 张。一共最多 ``MAX_REFS`` 张。``follow``：这个功能原来带另一个镜头时加
    在最前面的话（有就先去掉，避免重出时叠两遍）。``person_clothes``：人物照里的
    衣服也照搬（口播带货这类不换衣服的功能）；穿搭上身要换上商品，不照搬。
    """
    body = _REFS_BLOCK.sub("", prompt, count=1)
    if follow:
        body = body.removeprefix(follow)
    person, scene = refs.get(PERSON, [])[:1], refs.get(SCENE, [])[:1]
    tail = [peer] if peer is not None else []
    room = max(1, MAX_REFS - len(person) - len(scene) - len(tail))
    goods = products[:room]
    parts: list[str] = []
    number = 1
    if goods:
        parts.append(
            f"{_numbers(number, len(goods))}是商品图：只用来看这件商品的外观、"
            "颜色和细节，不照搬商品图的背景和摆法"
        )
        number += len(goods)
    if person:
        clothes = (
            "衣服也照照片里的穿，不照搬姿势和背景"
            if person_clothes
            else "只取这个人，不照搬照片里的衣服、姿势和背景"
        )
        parts.append(
            f"第 {number} 张是人物照：画面里的人必须就是照片里的这个人，"
            f"脸、五官、发型、发色、肤色和身材都和照片一样，不换成别人；{clothes}"
        )
        number += 1
    if scene:
        parts.append(
            f"第 {number} 张是拍摄地点的照片：画面里的地方必须就是这里，"
            "建筑、墙面、地面、门窗、陈设和招牌的样子和位置都和照片一致，不搬到别处；"
            "机位可以换，照片里如果有别的人不要画进来"
        )
        number += 1
    if tail:
        parts.append(
            f"第 {number} 张是同一条视频里的另一个镜头：只用来对齐同一个人、"
            "同一身打扮、同一件商品、同一个地方、同一种光线；现在是另一个镜头，"
            "机位和景别换了，不要画成和它一样的构图"
        )
    references = [*goods, *person, *scene, *tail]
    head = (
        f"{REFS_HEAD}参考图一共 {len(references)} 张，各有用处："
        + "；".join(parts)
        + f"。{REFS_TAIL}"
    )
    return head + body, references
