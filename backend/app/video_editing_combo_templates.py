"""Combination templates: a fixed set of verified native groups per template.

Each combination template chooses a few picture groups (material carriers,
turn/emphasis devices) and a few subtitle groups from the installed original
library. The planner selects among these members only, following the editorial
method (sentence groups, viewing task, no padding). Every member already runs in
the cohesive knowledge/product pipelines, so the slots are reused verbatim.

Fonts: a combination template renders with exactly four open fonts (OFL). The
unified groups and the main caption already use Noto Sans SC Bold and Source Han
Serif Bold; subtitle and hypit groups have their bundled font paths mapped to
the nearest of the four before compilation.
"""

from __future__ import annotations

import re
from typing import Any

from .video_editing_first_groups import (
    COMBO_GANHUO_TEMPLATE_ID,
    COMBO_GOODS_TEMPLATE_ID,
    COMBO_TEMPLATE_IDS,
)

COMBO_POLICY_VERSION = "tengli.combo-template/1"
# Main caption: one line without clause punctuation. At the standard caption
# size (72 px at 1080x1920, not lifted) twelve full-width characters fit the 84%
# caption width; clause punctuation counted by the pager is hidden on screen.
COMBO_CAPTION_CHARS = 12

_SANS = "pkg://assets/fonts/Noto_Sans_SC_Bold--d1961be1161e.otf"
_SERIF = "pkg://assets/fonts/思源宋体_Bold--706b8c0de2de.otf"
_HEAVY = "pkg://assets/fonts/思源黑体_CN_Heavy--88c749b0a54a.otf"
_DISPLAY = "pkg://assets/fonts/得意黑_斜体--b447d7e781f0.ttf"
COMBO_FONTS = (_SANS, _SERIF, _HEAVY, _DISPLAY)

# Bundled original font -> one of the four combination fonts (closest role).
_FONT_MAP = {
    "pkg://assets/fonts/Noto_Sans_SC--a2b93e6c2db0.otf": _SANS,
    "pkg://assets/fonts/Noto_Sans_SC_Bold--d1961be1161e.otf": _SANS,
    "pkg://assets/fonts/Noto_Sans_SC_Medium--9c62ceb174d7.otf": _SANS,
    "pkg://assets/fonts/Noto_Sans_SC_Thin--a3041811a78c.ttf": _SANS,
    "pkg://assets/fonts/思源黑体_CN_Bold--62383707c086.otf": _SANS,
    "pkg://assets/fonts/Noto_Sans_SC_Black--f6a468a9a727.ttf": _HEAVY,
    "pkg://assets/fonts/思源黑体_CN_Heavy--88c749b0a54a.otf": _HEAVY,
    "pkg://assets/fonts/Noto_Serif_SC--e8f396decc1f.otf": _SERIF,
    "pkg://assets/fonts/Noto_Serif_SC_Bold--24693d48bdb9.otf": _SERIF,
    "pkg://assets/fonts/思源宋体_Bold--706b8c0de2de.otf": _SERIF,
    "pkg://assets/fonts/Source_Han_Serif_SC_Heavy--152bc1c4535b.ttf": _SERIF,
    "pkg://assets/fonts/荆南麦圆体-Regular--94ea78c51086.ttf": _DISPLAY,
    "pkg://assets/fonts/Ma_Shan_Zheng_Regular--dc5c09e97580.ttf": _DISPLAY,
    "pkg://assets/fonts/Zhi_Mang_Xing_Regular--644e0cae9b40.ttf": _DISPLAY,
    "pkg://assets/fonts/抖音美好体_Bold--fbecfacdfac3.ttf": _DISPLAY,
    "pkg://assets/fonts/得意黑_斜体--b447d7e781f0.ttf": _DISPLAY,
}

# name, signature groups, member groups (picture groups first, then subtitles)
COMBO_DEFINITIONS: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {
    COMBO_GOODS_TEMPLATE_ID: (
        "好物种草",
        # 招牌组 = 蒙版、抠像类：每条片子至少用一处（风格校验强制）。
        ("Z-M17", "Z-M02", "Z-M04", "Z-M03", "Z-M16", "W-R07", "Z-M14"),
        (
            # 放素材
            "Z-M06",
            "W-R10",
            "W-R08",
            # 蒙版、抠像
            "Z-M17",
            "W-R07",
            "Z-M02",
            "Z-M03",
            "Z-M16",
            "Z-M04",
            "Z-M14",
            # 转折、强调
            "Z-M01",
            "Z-M09",
            "W-R03",
            # 字幕动效
            "AHG-S02",
            "SG-S03",
            "AH-S05",
            "BG-S06",
            "SG-S09",
        ),
    ),
    # 干货拆解：讲方法 + 摆证据（对标片 N1/N2）。
    COMBO_GANHUO_TEMPLATE_ID: (
        "干货拆解",
        # 招牌组 = 文字接管与资料放大：每条片子至少用一处。
        ("Z-M01", "Z-M03", "Z-M16", "Z-M10", "Z-M13", "Z-M02"),
        (
            # 摆证据
            "Z-M06",
            "W-R10",
            "W-R08",
            "W-R03",
            "Z-M13",
            # 讲框架
            "Z-M01",
            "Z-M10",
            "Z-M03",
            "Z-M16",
            # 判断、收束
            "Z-M02",
            "Z-M04",
            "Z-M09",
            # 字幕动效
            "AHG-S02",
            "JJ-S03",
            "BG-S06",
            "SG-S06",
            "AH-S09",
        ),
    ),
}
if set(COMBO_DEFINITIONS) != COMBO_TEMPLATE_IDS:
    raise RuntimeError("Combination template ids and definitions differ")

# Condensed from the bundle's「AI剪辑秘籍｜通用方法」sections 1, 3, 5 and 6.
COMBO_EDITORIAL_PROMPT = (
    "\n组合模板剪辑方法/1：先通读完整口播，写清观众每一段需要理解、判断或感受什么，再决定是否加画面。"
    "按完整句群组织，不按单句或关键词机械触发；一个句群可以跨多句。"
    "每个句群先判断关系：并列分类、对照比较、步骤、因果解释、纠错、条件否定转折、定义、归纳结论、情绪态度。"
    "再在四条路线里选：人物主导（态度、自我介绍、情绪、承接句留给同期人物，用 Z-M00）、"
    "画面主导（要看商品、证据、场景时用放素材的组，且必须有语义相符的本期素材）、"
    "文字主导（定义、重点判断、数字规格用字幕动效或文字组）、图文协作。"
    "并列只在原话真有两到三项同级事项时用；对照与纠偏只在原话真有前后反差时用；"
    "结论接力放在一段论述的收束处。保留否定、条件、数字和单位。"
    "同一动效组全片最多用两次，不为凑多样性硬用；动效之间留同期人物喘息，"
    "相邻两段不用同一种轮廓的机制。开场三秒内用第一句实际信息做钩子，结尾回收已讲信息，不新增事实。"
    "本模板的项目素材是商家为这条视频选定的商品图、使用情境图或配图，职责是情境展示，"
    "不是性能或参数的证据：画面与该句说的对象或场景相符，就可以用放素材的组展示，"
    "不必证明商品性能；只有画面与原话明显不符时才跳过。"
    "字幕动效（AHG-S02、SG-S03、AH-S05、BG-S06、SG-S09）只需要原话里的完整短语、不需要素材，"
    "适合卖点句、体验句、优惠和数字规格，是本模板最常用的手段。"
    "按片长安排密度：大约每四到六秒一处动效，"
    "15 秒约三处，30 秒约五到六处，60 秒约八到十处，"
    "其余时间留同期人物和主字幕。"
    "放素材的组按原组段数使用，relation 写 sequence（并列事项可写 parallel），"
    "relation_items 逐段依次绑定该段实录短句、素材 ID 和对应原媒体槽，"
    "每段字幕 1 到 22 字："
    "Z-M06 三段依次为同期原片、一张本期图片、同期原片；"
    "W-R10 三段为同期原片和两张不同的本期图片；W-R08 三段为三张不同的本期图片；"
    "W-R03 从同期原片闪亮交接到一张本期图片。图片不够时不用这些组。"
    "本模板优先用蒙版和抠像类画面承担重点句：Z-M17 抠像描边分身强调两个短语，"
    "W-R07 用数字镂空显示前后两个同单位数值，Z-M02 暗角收束一段判断，"
    "Z-M03 矩形人物窗配三个并列要点，Z-M16 虚化问句后圆窗呈现三项回答，"
    "Z-M04 圆窗结论接力，Z-M14 圆窗四周三个状态词；"
    "每条片子至少要用一处蒙版或抠像类画面"
    "（Z-M17、Z-M02、Z-M04、Z-M03、Z-M16、W-R07、Z-M14 之一），"
    "否则不合格；Z-M17 只需两个一至八字的实录短语，"
    "Z-M02 只需一段三个短句的判断，几乎每条口播都能用上。"
    "Z-M04 全片最多用一次。纯字幕动效作为补充，相邻两段不要用同一种。"
    "画面上同一时间只出一行字：各组自带的短字幕（captions 文字槽）每段不超过 11 个字。"
    "说到具体物品就给观众看它："
    "material_sentence_alignment 里 status 为 candidate 的图片，"
    "必须在它对应的那句话里用放素材的组展示出来（Z-M06、W-R10、W-R08、W-R03），"
    "只有放素材组的图片槽（native_media）才会把图放上画面，"
    "把图片 ID 写进 Z-M00 或其他组的 asset_ids 不算展示。"
    "商品名出现在最后一句时，用 W-R03 从同期人物闪亮交接到商品图"
    "（Z-M06 需要后面还有一句切回人物）。"
    "说到商品名时优先用商家上传的商品图；AI 配图和图库图只作情境示意，"
    "不能当作商品本身或性能证据。"
    "Z-M17 的 ghost 绑定第一短语前的实录词，phrase0、phrase1 各取一至八字，"
    "原生短字幕取后续原话，英文槽不填写，人物取同一时刻的同期原片。"
)


# 干货拆解：方法部分与好物种草逐字相同；好物种草的提示词原文不动，旧编排的来源指纹不变。
COMBO_GANHUO_PROMPT = (
    "\n组合模板剪辑方法/1：先通读完整口播，写清观众每一段需要理解、判断或感受什么，再决定是否加画面。"
    "按完整句群组织，不按单句或关键词机械触发；一个句群可以跨多句。"
    "每个句群先判断关系：并列分类、对照比较、步骤、因果解释、纠错、条件否定转折、定义、归纳结论、情绪态度。"
    "再在四条路线里选：人物主导（态度、自我介绍、情绪、承接句留给同期人物，用 Z-M00）、"
    "画面主导（要看商品、证据、场景时用放素材的组，且必须有语义相符的本期素材）、"
    "文字主导（定义、重点判断、数字规格用字幕动效或文字组）、图文协作。"
    "并列只在原话真有两到三项同级事项时用；对照与纠偏只在原话真有前后反差时用；"
    "结论接力放在一段论述的收束处。保留否定、条件、数字和单位。"
    "同一动效组全片最多用两次，不为凑多样性硬用；动效之间留同期人物喘息，"
    "相邻两段不用同一种轮廓的机制。开场三秒内用第一句实际信息做钩子，结尾回收已讲信息，不新增事实。"
    "本模板讲的是方法、框架和案例：项目素材是聊天记录、账号主页、评论区、数据截图这类证据，"
    "职责是让观众亲眼看到原话说的那件事；截图里读得到的内容要和该句相符，对不上就不用。"
    "先分清每一段是在讲框架还是在举例子：讲框架用文字接管，举例子用证据画面，"
    "承接、态度和号召留给同期人物（Z-M00）。"
    "讲框架：原话点出两个重点用 Z-M01 分层推出；说了第几点、第几步用 Z-M10 数字章节卡；"
    "连着说三个并列要点用 Z-M03 矩形人物窗；先抛问题再给三项回答用 Z-M16；"
    "原话真有前后反差或误区时用 Z-M09；一段判断说完用 Z-M02 暗角收束，"
    "全片结论用 Z-M04，各最多一次。"
    "每条片子至少要用一处文字接管或资料放大"
    "（Z-M01、Z-M03、Z-M16、Z-M10、Z-M13、Z-M02 之一），否则不合格。"
    "文字接管的每个文字槽都有字数上限，超了整段作废，取词时宁短勿长、放不下就换一段原话或换组："
    "Z-M01、Z-M04 的两个短语各一到九字；"
    "Z-M10 的 number 只取原话里那一个数字字（如“二”），"
    "action 一到六字，body 一到十三字；"
    "Z-M03 的 title 一到十二字，三个 labels 各一到五字，summary 一到七字；"
    "Z-M09 的前项和后项各一到十二字。每个文字槽只取同一书面行里的连续原话，不跨行。"
    "摆证据：Z-M13 在同期原景上方放大本期资料的四行原话；"
    "放素材的组按原组段数使用，relation 写 sequence（并列事项可写 parallel），"
    "relation_items 逐段依次绑定该段实录短句、素材 ID 和对应原媒体槽，"
    "每段字幕 1 到 22 字："
    "Z-M06 三段依次为同期原片、一张本期图片、同期原片；"
    "W-R10 三段为同期原片和两张不同的本期图片；W-R08 三段为三张不同的本期图片；"
    "W-R03 从同期原片闪亮交接到一张本期图片。图片不够时不用这些组。"
    "字幕动效（AHG-S02、JJ-S03、BG-S06、SG-S06、AH-S09）只需要原话里的完整短语，"
    "用来点出方法名、关键判断和行动提示，相邻两段不要用同一种。"
    "按片长安排密度：片长每满八秒至少安排一处动效，60 秒不少于七处、80 秒不少于十处，"
    "少于这个数不合格；并且要铺满全片，任何连续十二秒里都至少有一处，"
    "不要前半段密、后半段只剩人物。没有本期素材时，用文字接管和字幕动效补足："
    "每个说到具体做法、判断、数字、对象名称或行动提示的句群都值得一处字幕动效。"
    "文字接管和证据画面可以停留得久一些，让观众读完；其余时间留同期人物和主字幕。"
    "画面上同一时间只出一行字：各组自带的短字幕（captions 文字槽）每段不超过 11 个字。"
    "本模板的图片只能通过动效库的放素材组上屏，没有别的出图方式："
    "material_sentence_alignment 里 status 为 candidate 的每一张图片，"
    "都要在它对应的那句话里用放素材的组展示出来（Z-M06、W-R10、W-R08、W-R03），"
    "把图片 ID 写进该组的图片槽（native_media）；没放进图片槽的图不会出现在成片里，"
    "一张都不放则整份编排不合格。"
    "只有一张图对得上这句话时用 Z-M06 或 W-R03（各放一张）；"
    "相邻两句各有一张图时用 W-R10；连着三句各有一张图时用 W-R08。"
    "放素材的组不受“同一动效组最多用两次”的限制，每组最多用三次；同一张图全片只放一次。"
    "AI 配图和图库图只作情境示意，不能当作聊天记录、数据或成交的证据。"
)

COMBO_EDITORIAL_PROMPTS = {
    COMBO_GOODS_TEMPLATE_ID: COMBO_EDITORIAL_PROMPT,
    COMBO_GANHUO_TEMPLATE_ID: COMBO_GANHUO_PROMPT,
}
if set(COMBO_EDITORIAL_PROMPTS) != COMBO_TEMPLATE_IDS:
    raise RuntimeError("Combination template ids and prompts differ")


def combo_editorial_prompt(template_id: str | None) -> str:
    return COMBO_EDITORIAL_PROMPTS.get(template_id or "", "")


_CUT_RELATIONS = frozenset({"sequence", "parallel", "contrast"})
# Shot counts of the material cut groups (live shots + project pictures).
_CUT_ITEMS = {"Z-M06": 3, "W-R08": 3, "W-R10": 3}


def normalize_combo_cut_relations(
    raw: dict[str, Any], template: dict | None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """A material cut lists its shots in order: relabel it as a sequence.

    The cut compiler accepts only sequence/parallel/contrast. When a
    combination-template response gives a cut beat the right number of ordered
    relation items but labels it explanation (or another relation), the beat is
    relabelled ``sequence``. Nothing else changes; the repair is recorded.
    """
    if not template or template.get("id") not in COMBO_TEMPLATE_IDS:
        return raw, []
    beats = raw.get("beats") if isinstance(raw, dict) else None
    if not isinstance(beats, list):
        return raw, []
    repairs: list[dict[str, Any]] = []
    changed = None
    for index, beat in enumerate(beats):
        if not isinstance(beat, dict):
            continue
        group = beat.get("group_id")
        items = beat.get("relation_items")
        if (
            group in _CUT_ITEMS
            and beat.get("relation") not in _CUT_RELATIONS
            and isinstance(items, list)
            and len(items) == _CUT_ITEMS[group]
        ):
            if changed is None:
                changed = {**raw, "beats": list(beats)}
            changed["beats"][index] = {**beat, "relation": "sequence"}
            repairs.append(
                {
                    "kind": "combo_cut_relation_sequence",
                    "beat_id": beat.get("id"),
                    "group_id": group,
                    "from": beat.get("relation"),
                }
            )
    return (changed or raw), repairs


_SUBTITLE_LAYER = re.compile(r"^(?:AHG|AH|SG|BG|JJ)-S\d+$")
_PRESENTER = "/media/presenter/path"


def trim_combo_subtitle_leads(
    raw: dict[str, Any], template: dict | None, token_ids: list[str]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """A subtitle effect starts on the first word it shows.

    A transparent subtitle layer is visible from its beat's first frame. When a
    combination-template response starts such a beat earlier than its first
    bound word (e.g. the question before a product name), the leading words
    become their own plain presenter beat and the effect starts on time.
    """
    if not template or template.get("id") not in COMBO_TEMPLATE_IDS:
        return raw, []
    beats = raw.get("beats") if isinstance(raw, dict) else None
    if not isinstance(beats, list):
        return raw, []
    positions = {token: i for i, token in enumerate(token_ids)}
    presenter = next(
        (
            media.get("asset_id")
            for beat in beats
            if isinstance(beat, dict)
            for media in beat.get("native_media") or []
            if isinstance(media, dict) and media.get("path") == _PRESENTER
        ),
        None,
    )
    if presenter is None:
        return raw, []
    output: list[Any] = []
    repairs: list[dict[str, Any]] = []
    for beat in beats:
        if not (
            isinstance(beat, dict)
            and _SUBTITLE_LAYER.match(str(beat.get("group_id", "")))
            and beat.get("first_token_id") in positions
        ):
            output.append(beat)
            continue
        anchors = [
            positions[row[key]]
            for field, key in (
                ("native_text", "first_token_id"),
                ("native_events", "token_id"),
            )
            for row in beat.get(field) or []
            if isinstance(row, dict) and row.get(key) in positions
        ]
        first = positions[beat["first_token_id"]]
        if not anchors or min(anchors) <= first:
            output.append(beat)
            continue
        start = min(anchors)
        lead_last = token_ids[start - 1]
        lead = {
            **beat,
            "id": f"{beat.get('id', 'beat')}-lead",
            "group_id": "Z-M00",
            "last_token_id": lead_last,
            "emphasis_token_ids": [],
            "relation": "explanation",
            "asset_ids": [presenter],
            "native_text": [
                {
                    "path": "/content/captions/0/text",
                    "first_token_id": beat["first_token_id"],
                    "last_token_id": lead_last,
                    "punctuation": "preserve",
                }
            ],
            "native_events": [
                {
                    "path": "/content/captions/0/start",
                    "token_id": beat["first_token_id"],
                    "edge": "start",
                },
                {
                    "path": "/content/captions/0/end",
                    "token_id": lead_last,
                    "edge": "end",
                },
            ],
            "native_media": [{"path": _PRESENTER, "asset_id": presenter}],
            "relation_items": [],
        }
        for key in ("question_gloss", "translation_gloss"):
            lead.pop(key, None)
        effect = {
            **beat,
            "first_token_id": token_ids[start],
            "emphasis_token_ids": [
                t
                for t in beat.get("emphasis_token_ids") or []
                if t in positions and positions[t] >= start
            ],
        }
        output.extend([lead, effect])
        repairs.append(
            {
                "kind": "combo_subtitle_lead_to_presenter",
                "beat_id": beat.get("id"),
                "group_id": beat.get("group_id"),
                "moved_tokens": start - first,
            }
        )
    if not repairs:
        return raw, []
    return {**raw, "beats": output}, repairs


def hide_captions_under_native_text(episode: dict[str, Any]) -> list[dict[str, Any]]:
    """While a scene shows its own short caption, the main caption steps aside.

    Combination templates show one line of text at a time: during each scene's
    native caption window (first native caption start to last end) and during
    each subtitle effect, the main caption rows are cut out, exactly like the
    LYO duplicate-caption removal.
    """
    windows = []
    for shot in episode.get("shots", []):
        if shot.get("layer") == "subtitle":
            # A subtitle effect shows the spoken phrase itself.
            if shot["end_seconds"] > shot["start_seconds"]:
                windows.append(
                    (shot["start_seconds"], shot["end_seconds"], shot["group_id"])
                )
            continue
        rows = shot.get("config", {}).get("content", {}).get("captions")
        if not isinstance(rows, list):
            continue
        rows = [
            row
            for row in rows
            if isinstance(row, dict)
            and str(row.get("text", "")).strip()
            and isinstance(row.get("start"), int | float)
            and isinstance(row.get("end"), int | float)
        ]
        if not rows:
            continue
        start = shot["start_seconds"] + min(row["start"] for row in rows)
        end = min(
            shot["end_seconds"], shot["start_seconds"] + max(row["end"] for row in rows)
        )
        if end > start:
            windows.append((start, end, shot["group_id"]))
    removed: list[dict[str, Any]] = []
    captions = episode.get("captions", [])
    for start, end, group in windows:
        kept = []
        for row in captions:
            if row["start_seconds"] < end and start < row["end_seconds"]:
                if row["start_seconds"] < start - 0.05:
                    kept.append({**row, "end_seconds": start})
                if end + 0.05 < row["end_seconds"]:
                    kept.append({**row, "start_seconds": end})
                removed.append(
                    {
                        "group_id": group,
                        "text": row["text"],
                        "start_seconds": max(start, row["start_seconds"]),
                        "end_seconds": min(end, row["end_seconds"]),
                    }
                )
            else:
                kept.append(row)
        captions = kept
    episode["captions"] = captions
    return removed


COMBO_NATIVE_LINE_CHARS = 11
_NATIVE_CAPTION = re.compile(r"^/content/captions/\d+/text$")
_CLAUSE_MARKS = re.compile(r"[，,。！!？?；;：:、“”\"‘’'「」『』（）()…—～~·\s]")


def combo_material_requirements(
    transcript: Any, cards: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Images clearly tied to one sentence: that sentence must show them."""
    from .video_editing_material_alignment import alignment_input

    alignment = alignment_input(transcript, cards)
    # The same picture imported twice (two sentences matched one stock photo)
    # is one material: only its first sentence asks for it.
    digest = {str(card.get("id")): card.get("sha256") for card in cards}
    seen: set[str] = set()
    rows = []
    for row in alignment["materials"]:
        sha = digest.get(str(row.get("material_id")))
        if sha and sha in seen:
            continue
        if sha:
            seen.add(sha)
        rows.append(row)
    return [
        {
            "material_id": row["material_id"],
            "name": row["name"],
            "first_token_id": row["candidates"][0]["first_token_id"],
            "last_token_id": row["candidates"][0]["last_token_id"],
            "text": row["candidates"][0]["text"],
            "terms": list(
                row["candidates"][0].get("name_matched_terms")
                or row["candidates"][0].get("matched_terms")
                or []
            ),
        }
        for row in rows
        if row["kind"] == "image" and row["status"] == "candidate" and row["candidates"]
    ]


def _material_shown(
    plan: Any, positions: dict, need: dict, first: int, last: int
) -> bool:
    # Only a picture slot of a scene shows the image: listing it in a
    # plain presenter beat's asset_ids puts nothing on screen.
    return any(
        beat.group_id != "Z-M00"
        and any(a.asset_id == need["material_id"] for a in beat.native_media)
        and positions.get(beat.first_token_id, -1) <= last
        and first <= positions.get(beat.last_token_id, -1)
        for beat in plan.beats
    )


INSERT_MIN_SECONDS = 1.4
INSERT_MAX_SECONDS = 3.5


def picture_inserts(
    plan: Any, transcript: Any, cards: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Images the plan did not put on screen, inserted where the thing is said.

    The window starts on the first word of the sentence that names the
    material (its matched terms), and ends with the sentence, kept between
    INSERT_MIN_SECONDS and INSERT_MAX_SECONDS.
    """
    tokens = transcript.tokens
    positions = {token.id: i for i, token in enumerate(tokens)}
    inserts = []
    for need in combo_material_requirements(transcript, cards):
        first, last = (
            positions[need["first_token_id"]],
            positions[need["last_token_id"]],
        )
        if _material_shown(plan, positions, need, first, last):
            continue
        text, offsets = "", []
        for i in range(first, last + 1):
            offsets.append(len(text))
            text += tokens[i].text
        hits = [text.find(term) for term in need["terms"] if term and term in text]
        start_char = min(hits) if hits else 0
        anchor = first + max(
            i for i, offset in enumerate(offsets) if offset <= start_char
        )
        start = max(0.0, tokens[anchor].start_ms / 1000 - 0.1)
        end = tokens[last].end_ms / 1000 + 0.25
        duration_end = transcript.duration_ms / 1000
        end = min(max(end, start + INSERT_MIN_SECONDS), start + INSERT_MAX_SECONDS)
        end = min(end, duration_end)
        if end - start < 0.5:
            continue
        inserts.append(
            {
                "material_id": need["material_id"],
                "start_seconds": round(start, 3),
                "end_seconds": round(end, 3),
                "anchor_token_id": tokens[anchor].id,
                "sentence": need["text"],
            }
        )
    return inserts


COMBO_PICTURE_INSERTS = "combo-picture-inserts.json"
# Templates whose pictures must come on screen through the library's own
# picture motion groups (no plain composited insert).
LIBRARY_ONLY_PICTURES = frozenset({COMBO_GANHUO_TEMPLATE_ID})
PICTURE_GROUPS = ("Z-M06", "W-R10", "W-R08", "W-R03")


def write_picture_inserts(
    root: Any,
    episode: dict[str, Any],
    plan: Any,
    transcript: Any,
    asset_files: dict[str, dict[str, Any]],
    template_id: str | None = None,
) -> list[dict[str, Any]]:
    """Record the pictures the website composites where the thing is said."""
    import json
    from pathlib import Path

    cards = [{**row, "id": asset_id} for asset_id, row in asset_files.items()]
    if template_id in LIBRARY_ONLY_PICTURES:
        # B-roll of this template is shown by the library's picture groups
        # only; a picture the plan left out stays off screen.
        cards = []
    scenes = [
        (shot["start_seconds"], shot["end_seconds"])
        for shot in episode.get("shots", [])
        if shot.get("layer") == "scene"
    ]
    rows = []
    for insert in picture_inserts(plan, transcript, cards):
        asset = asset_files[insert["material_id"]]
        start, end = insert["start_seconds"], insert["end_seconds"]
        # Prefer the free presenter time after an overlapping native scene.
        for a, b in scenes:
            if a < end and start < b and end - b >= 1.0:
                start = max(start, b)
        rows.append(
            {
                **insert,
                "start_seconds": round(start, 3),
                "path": str(Path(asset["path"]).resolve()),
                "sha256": asset["sha256"],
            }
        )
    path = Path(root) / COMBO_PICTURE_INSERTS
    path.write_text(
        json.dumps(
            {"version": COMBO_POLICY_VERSION, "inserts": rows},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        "utf-8",
    )
    return rows


def validate_combo_materials(
    plan: Any, transcript: Any, cards: list[dict[str, Any]]
) -> None:
    positions = {token.id: i for i, token in enumerate(transcript.tokens)}
    missing = []
    for need in combo_material_requirements(transcript, cards):
        first, last = (
            positions[need["first_token_id"]],
            positions[need["last_token_id"]],
        )
        if not _material_shown(plan, positions, need, first, last):
            missing.append(f"「{need['text'][:16]}」配图 {need['material_id']}")
    if missing:
        raise ValueError(
            "组合模板要求说到哪样东西就出它的图，以下句子没有展示对应图片："
            + "；".join(missing[:4])
            + "。请在这些句子上用 Z-M06、W-R10、W-R08 或 W-R03 展示对应素材。"
        )


def owner_image_blocker(snapshot: dict[str, Any]) -> str | None:
    """好物种草 needs at least one merchant photo: products are shown, not imagined."""
    style = (snapshot.get("planning_runtime") or {}).get("template_style") or {}
    template_id = style.get("template_id") or snapshot.get("template_id")
    if template_id != COMBO_GOODS_TEMPLATE_ID:
        return None
    for card in snapshot.get("asset_cards") or []:
        scope = str(card.get("scope", ""))
        if card.get("kind") in {"image", "video"} and (
            card.get("kind") == "image"
            and "generated" not in scope
            and "stock" not in scope
            and card.get("sha256") != snapshot.get("source_sha256")
        ):
            return None
    return (
        "好物种草需要至少 1 张你上传的商品图：口播说到商品时要切到商品画面。"
        "请在补充素材里上传商品图后重新准备；图库图和 AI 配图只能做场景示意。"
    )


def validate_combo_plan(
    plan: Any,
    transcript: Any,
    template_id: str | None,
    cards: list[dict[str, Any]] | None = None,
) -> None:
    """Combination templates show one line of text: native short captions too.

    A scene's own short caption (``/content/captions/i/text``) longer than one
    line wraps to two lines in the original renderer. Raise so the planner's
    feedback retry asks for a shorter spoken phrase.
    """
    if template_id not in COMBO_TEMPLATE_IDS:
        return
    positions = {token.id: i for i, token in enumerate(transcript.tokens)}
    for beat in plan.beats:
        if beat.group_id == "Z-M00":
            # Plain presenter beats carry the whole sentence for the main
            # caption; they are not rendered as a separate native text line.
            continue
        for anchor in beat.native_text:
            if not _NATIVE_CAPTION.match(anchor.path):
                continue
            first = positions.get(anchor.first_token_id)
            last = positions.get(anchor.last_token_id)
            if first is None or last is None:
                continue
            text = "".join(t.text for t in transcript.tokens[first : last + 1])
            if len(_CLAUSE_MARKS.sub("", text)) > COMBO_NATIVE_LINE_CHARS:
                raise ValueError(
                    f"组合模板的场景短字幕必须单行：{beat.group_id} 的 {anchor.path} "
                    f"有 {len(_CLAUSE_MARKS.sub('', text))} 字，"
                    f"请改选不超过 {COMBO_NATIVE_LINE_CHARS} 字的完整实录短语。"
                )
    # 「说到就出图」不在规划阶段硬性拒绝：没放上屏的图由出片阶段 picture_inserts
    # 自动插入，避免原生放图组的结构限制让整条规划失败。
    if template_id not in LIBRARY_ONLY_PICTURES or not cards:
        return
    needs = combo_material_requirements(transcript, cards)
    if not needs:
        return
    wanted = {need["material_id"] for need in needs}
    shown = {
        anchor.asset_id
        for beat in plan.beats
        if beat.group_id in PICTURE_GROUPS
        for anchor in beat.native_media
        if anchor.asset_id in wanted
    }
    if not shown:
        raise ValueError(
            "本模板的素材必须用动效库的放素材组上屏，这份编排一张图都没有放："
            + "；".join(
                f"「{n['text'][:14]}」配图 {n['material_id']}" for n in needs[:4]
            )
            + "。单张图用 Z-M06（同期原片、这张图、同期原片）"
            "或 W-R03（同期原片闪亮交接到这张图），"
            "两张图用 W-R10，三张图用 W-R08；"
            "把图片 ID 写进该组的图片槽（native_media）。"
        )


PLACED_PICTURE_GROUP = "Z-M06"
PLACED_PICTURE_MIN_MS = 1000
_CLAUSE_END = "，,。！!？?；;：:、…\n"


def _clause_spans(tokens: list[Any], first: int, last: int) -> list[tuple[int, int]]:
    spans, start = [], first
    for i in range(first, last + 1):
        text = tokens[i].text
        if i == last or (text and text[-1] in _CLAUSE_END):
            spans.append((start, i))
            start = i + 1
    return spans


def _caption_last(tokens: list[Any], spans: list[tuple[int, int]]) -> int | None:
    """Last token of the longest run of whole clauses that fits one line."""
    last = None
    for _, end in spans:
        text = "".join(t.text for t in tokens[spans[0][0] : end + 1])
        if len(_CLAUSE_MARKS.sub("", text)) > COMBO_NATIVE_LINE_CHARS:
            break
        last = end
    return last


def _presenter_row(
    row: dict[str, Any], row_id: str, first: str, last: str, presenter: str
) -> dict[str, Any]:
    plain = {
        **row,
        "id": row_id,
        "group_id": "Z-M00",
        "first_token_id": first,
        "last_token_id": last,
        "emphasis_token_ids": [],
        "asset_ids": [presenter],
        "native_text": [
            {
                "path": "/content/captions/0/text",
                "first_token_id": first,
                "last_token_id": last,
                "punctuation": "preserve",
            }
        ],
        "native_events": [
            {"path": "/content/captions/0/start", "token_id": first, "edge": "start"},
            {"path": "/content/captions/0/end", "token_id": last, "edge": "end"},
        ],
        "native_media": [{"path": _PRESENTER, "asset_id": presenter}],
        "relation_items": [],
    }
    for key in ("question_gloss", "translation_gloss"):
        plain.pop(key, None)
    return plain


def place_library_pictures(
    raw: dict[str, Any],
    transcript: Any,
    template: dict | None,
    cards: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Every picture tied to a sentence goes on screen through the library.

    The response decides the motions; whether a matched picture is shown is not
    left to it. For each picture the plan did not put into a picture group, the
    sentence that names it becomes the library's live-material relay (Z-M06):
    presenter, this picture, presenter. The three shots are whole spoken
    clauses: the clause before the sentence, the sentence, the clause after it
    (taken from the same beat, from a neighbouring plain presenter beat, or,
    failing that, the sentence's own first / last clause). Only plain presenter
    beats and subtitle effects give way; a scene keeps its words. A picture
    whose sentence leaves no room stays off screen and is recorded.
    """
    if not template or template.get("id") not in LIBRARY_ONLY_PICTURES:
        return raw, []
    beats = raw.get("beats") if isinstance(raw, dict) else None
    if not isinstance(beats, list) or not all(isinstance(b, dict) for b in beats):
        return raw, []
    tokens = transcript.tokens
    positions = {token.id: i for i, token in enumerate(tokens)}
    live = [
        card["id"]
        for card in cards
        if card.get("kind") == "original_video"
        and card.get("sha256") == transcript.source_sha256
    ]
    if len(live) != 1:
        return raw, []
    source = live[0]
    try:
        needs = combo_material_requirements(transcript, cards)
    except Exception:  # noqa: BLE001 - no alignment, nothing to place
        return raw, []
    rows = list(beats)
    repairs: list[dict[str, Any]] = []

    def span(row: dict[str, Any]) -> tuple[int, int] | None:
        first = positions.get(row.get("first_token_id"))
        last = positions.get(row.get("last_token_id"))
        return None if first is None or last is None else (first, last)

    def bounds(row: dict[str, Any]) -> tuple[int, int]:
        found = span(row)
        if found is None:
            raise ValueError("beat tokens are not in the transcript")
        return found

    def covers(row: dict[str, Any], first: int, last: int) -> bool:
        found = span(row)
        return found is not None and found[0] <= first and last <= found[1]

    def plain(row: dict[str, Any]) -> bool:
        return row.get("group_id") == "Z-M00" and span(row) is not None

    def skipped(need: dict[str, Any], reason: str) -> None:
        repairs.append(
            {
                "kind": "library_picture_not_placed",
                "material_id": need["material_id"],
                "reason": reason,
            }
        )

    for need in sorted(needs, key=lambda n: positions[n["first_token_id"]]):
        material = need["material_id"]
        if any(
            row.get("group_id") in PICTURE_GROUPS
            and any(
                isinstance(m, dict) and m.get("asset_id") == material
                for m in row.get("native_media") or []
            )
            for row in rows
        ):
            continue
        first, last = (
            positions[need["first_token_id"]],
            positions[need["last_token_id"]],
        )
        index = next(
            (i for i, row in enumerate(rows) if covers(row, first, last)),
            None,
        )
        if index is None:
            skipped(need, "sentence_spans_beats")
            continue
        beat = rows[index]
        group = str(beat.get("group_id", ""))
        if not (group == "Z-M00" or _SUBTITLE_LAYER.match(group)):
            skipped(need, f"scene_keeps_its_words:{group}")
            continue
        begin, end = bounds(beat)
        lead = _clause_spans(tokens, begin, first - 1) if first > begin else []
        middle = _clause_spans(tokens, first, last)
        tail = _clause_spans(tokens, last + 1, end) if last < end else []
        before = rows[index - 1] if index > 0 and plain(rows[index - 1]) else None
        after = (
            rows[index + 1]
            if index + 1 < len(rows) and plain(rows[index + 1])
            else None
        )
        before_rest = after_rest = None
        if lead:
            opening, lead = lead[-1], lead[:-1]
            before = None
        elif before is not None:
            parts = _clause_spans(tokens, *bounds(before))
            opening, before_rest = parts[-1], parts[:-1]
        elif len(middle) >= 2:
            opening, middle = middle[0], middle[1:]
        else:
            skipped(need, "no_clause_before")
            continue
        if tail:
            closing, tail = tail[0], tail[1:]
            after = None
        elif after is not None:
            parts = _clause_spans(tokens, *bounds(after))
            closing, after_rest = parts[0], parts[1:]
        elif len(middle) >= 2:
            closing, middle = middle[-1], middle[:-1]
        else:
            skipped(need, "no_clause_after")
            continue
        shots = [[opening], middle, [closing]]
        ends = [_caption_last(tokens, part) for part in shots]
        if any(e is None for e in ends):
            skipped(need, "clause_longer_than_one_line")
            continue
        if (
            tokens[closing[0]].start_ms - tokens[middle[0][0]].start_ms
            < PLACED_PICTURE_MIN_MS
        ):
            skipped(need, "picture_time_too_short")
            continue
        beat_id = str(beat.get("id", "beat"))
        ident = lambda i: tokens[i].id  # noqa: E731
        text, events, media, items = [], [], [], []
        for n, (part, caption_end) in enumerate(zip(shots, ends, strict=True)):
            start_id, end_id = ident(part[0][0]), ident(caption_end)
            asset = material if n == 1 else source
            text.append(
                {
                    "path": f"/content/captions/{n}/text",
                    "first_token_id": start_id,
                    "last_token_id": end_id,
                    "punctuation": "omit_sentence_punctuation",
                }
            )
            events.extend(
                [
                    {
                        "path": f"/content/captions/{n}/start",
                        "token_id": start_id,
                        "edge": "start",
                    },
                    {
                        "path": f"/content/captions/{n}/end",
                        "token_id": end_id,
                        "edge": "end",
                    },
                ]
            )
            media.append({"path": f"/media/shots/{n}/path", "asset_id": asset})
            items.append(
                {
                    "id": ("before", "picture", "after")[n],
                    "first_token_id": start_id,
                    "last_token_id": ident(part[-1][1]),
                    "asset_ids": [asset],
                    "native_text_paths": [f"/content/captions/{n}/text"],
                    "native_media_paths": [f"/media/shots/{n}/path"],
                }
            )
        events.extend(
            {
                "path": f"/timing/events/cuts/{n}",
                "token_id": ident(part[0][0]),
                "edge": "start",
            }
            for n, part in enumerate(shots)
        )
        picture = {
            **beat,
            "id": f"{beat_id}-picture",
            "group_id": PLACED_PICTURE_GROUP,
            "first_token_id": ident(opening[0]),
            "last_token_id": ident(closing[1]),
            "emphasis_token_ids": [],
            "relation": "sequence",
            "asset_ids": [source, material],
            "reason": f"说到「{need['text'][:24]}」时，用实拍接力把对应素材放上屏。",
            "native_text": text,
            "native_events": events,
            "native_media": media,
            "relation_items": items,
        }
        for key in ("question_gloss", "translation_gloss"):
            picture.pop(key, None)
        output = rows[: index - 1] if before is not None else rows[:index]
        if before is not None and before_rest:
            output.append(
                _presenter_row(
                    before,
                    str(before.get("id", "beat")),
                    ident(before_rest[0][0]),
                    ident(before_rest[-1][1]),
                    source,
                )
            )
        if lead:
            output.append(
                _presenter_row(
                    beat,
                    f"{beat_id}-lead",
                    ident(lead[0][0]),
                    ident(lead[-1][1]),
                    source,
                )
            )
        output.append(picture)
        if tail:
            output.append(
                _presenter_row(
                    beat,
                    f"{beat_id}-tail",
                    ident(tail[0][0]),
                    ident(tail[-1][1]),
                    source,
                )
            )
        if after is not None and after_rest:
            output.append(
                _presenter_row(
                    after,
                    str(after.get("id", "beat")),
                    ident(after_rest[0][0]),
                    ident(after_rest[-1][1]),
                    source,
                )
            )
        output.extend(rows[index + 2 :] if after is not None else rows[index + 1 :])
        rows = output
        repairs.append(
            {
                "kind": "library_picture_placed",
                "beat_id": picture["id"],
                "group_id": PLACED_PICTURE_GROUP,
                "material_id": material,
                "from_group": group,
            }
        )
    if not any(r["kind"] == "library_picture_placed" for r in repairs):
        return raw, repairs
    return {**raw, "beats": rows}, repairs


def trusted_material(asset: dict[str, Any]) -> bool:
    """素材匹配规则 v1：商家上传的图，或看图核对过的图库图 / AI 配图。"""
    return not asset.get("origin") or bool(asset.get("vision_seen"))


def combo_definition(
    template_id: str | None,
) -> tuple[str, tuple[str, ...], tuple[str, ...]] | None:
    return COMBO_DEFINITIONS.get(template_id or "")


def combo_font_path(path: str) -> str:
    """Map a bundled original font path to the combination font for its role."""
    if path in COMBO_FONTS:
        return path
    mapped = _FONT_MAP.get(path)
    if mapped is None:
        raise ValueError(f"组合模板不支持该字体：{path}")
    return mapped


def apply_combo_fonts(
    template_id: str | None, config: dict[str, Any]
) -> dict[str, str]:
    """Rewrite bundled font paths in a native job config to the four fonts.

    Returns {config pointer: new path} for the recipe's parameter decisions.
    Paths that reference registered external fonts (input://) are refused: the
    combination members are chosen so that none of them needs one.
    """
    if template_id not in COMBO_TEMPLATE_IDS:
        return {}
    changed: dict[str, str] = {}
    fonts = config.get("fonts")
    if not isinstance(fonts, dict):
        return changed
    for role, value in fonts.items():
        if isinstance(value, dict) and isinstance(value.get("path"), str):
            pointer, current = f"/fonts/{role}/path", value["path"]
        elif isinstance(value, str):
            pointer, current = f"/fonts/{role}", value
        else:
            continue
        if current.startswith("input://"):
            raise ValueError(f"组合模板成员不能使用外部字体：{pointer}")
        mapped = combo_font_path(current)
        if mapped != current:
            if isinstance(value, dict):
                value["path"] = mapped
            else:
                fonts[role] = mapped
            changed[pointer] = mapped
    return changed
