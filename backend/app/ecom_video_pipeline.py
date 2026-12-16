"""电商视频生成的后台步骤：拆对标视频、规划分镜、出分镜图、出镜头、拼成片。

Every job opens its own session, writes its outcome onto the row and never
raises: a failed step leaves a Chinese message the page shows next to a retry.
"""

from __future__ import annotations

import io
import json
import logging
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from PIL import Image, ImageFilter, ImageOps, ImageStat
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session, sessionmaker

from . import ecom_video_provider as provider
from . import ecom_video_scenarios as scenarios
from . import gen_project_billing as project_billing
from .config import Settings
from .ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from .ecom_video_provider import EcomVideoError
from .video_replica_models import VIDEO_REPLICA_MODE

logger = logging.getLogger(__name__)

MAX_SHOTS = 10
ROLES = (
    "开场钩子",
    "产品亮相",
    "卖点特写",
    "使用场景",
    "细节质感",
    "信任证明",
    "行动号召",
)
# 片型：AI 全自动模式按哪种结构排镜（整理自电商视频模板调研 T31–T33 等）。
# 已并入场景目录（ecom_video_scenarios.json 的 legacy 字段）；这里只为旧项目和
# 旧接口参数保留名字，规划时按 scenarios.resolve 换成对应场景。
FILM_TYPES: dict[str, tuple[str, str, str]] = {
    "douyin_demo": (
        "抖音演示带货",
        "先给结果或痛点，再用一个动作证明，最后定妆收口",
        "开场 2–3 秒先露出可见的结果或一个具体的使用麻烦，随即商品入画 → "
        "中段用固定中近景呈现一个真实使用动作，在动作触发点补一个结构细节镜 → "
        "结尾看结果一拍，接商品正面定妆并在画面下部留出字幕区。",
    ),
    "xhs_daily": (
        "小红书日常种草",
        "从具体生活场景切入，看一次使用，再说适合谁",
        "开场用手机视角交代一个具体生活场景 → 自然拿出商品，角度与商品图一致 → "
        "只看一次使用动作，并插入一个手部或细节近景 → 回到实际使用状态收尾，"
        "画面留出后配字幕的位置。整体是生活化自然光，不要影棚感。",
    ),
    "detail_page": (
        "详情页功能展示",
        "先看全貌和比例，再看买家最关心的一处，最后停稳",
        "第 1 镜交代商品完整样貌与比例 → 中间镜头从能看清的位置展示买家最关心"
        "的一个功能或结构 → 最后让结果和结构停稳，回到商品正面。统一灯光和色款。",
    ),
    "premium_look": (
        "新品质感展示",
        "揭幕、微距扫光、多角度定妆，不出现人物",
        "暗场剪影揭幕（后侧柔光勾边，正面光由弱到强）→ 材质或工艺的微距扫光 → "
        "正面到侧前方的小角度定妆 → 正面稳定落版并留出片名位置。全程商品静止，"
        "只动相机和光，不出现人物和手。",
    ),
}
DEFAULT_FILM_TYPE = "douyin_demo"
_TEMPLATES_FILE = Path(__file__).parent / "data" / "ecom_video_shot_templates.json"


def shot_templates() -> list[dict[str, str]]:
    """镜头模板（每条一个低复杂度镜头的写法，方括号是待替换的素材位）。"""
    return list(json.loads(_TEMPLATES_FILE.read_text("utf-8")))


def project_dir(settings: Settings, project_id: str) -> Path:
    return Path(settings.video_media_dir) / "ecom-video" / project_id


def now() -> datetime:
    return datetime.now(UTC)


# ------------------------------------------------------------------ 对标视频


def _run(args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, capture_output=True, text=True, timeout=timeout, check=False
    )


def probe_duration(settings: Settings, video: Path) -> float:
    result = _run(
        [
            settings.video_editing_ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(video),
        ],
        60,
    )
    try:
        duration = float(result.stdout.strip())
    except ValueError:
        duration = 0.0
    if duration <= 0.5:
        raise EcomVideoError(
            "ECOM_VIDEO_REFERENCE_UNREADABLE", "对标视频读不出来，换一条试试。"
        )
    return duration


def scene_cuts(settings: Settings, video: Path, duration: float) -> list[float]:
    """Real cut points of the reference (ffmpeg scene score), merged to ≤ MAX_SHOTS."""
    result = _run(
        [
            settings.video_editing_ffmpeg,
            "-hide_banner",
            "-i",
            str(video),
            "-vf",
            "scale=320:-2,select='gt(scene,0.32)',showinfo",
            "-an",
            "-f",
            "null",
            "-",
        ],
        300,
    )
    times = [float(m) for m in re.findall(r"pts_time:([0-9.]+)", result.stderr)]
    cuts: list[float] = [0.0]
    for value in sorted(times):
        if value - cuts[-1] >= 1.0 and duration - value >= 1.0:
            cuts.append(value)
    if len(cuts) < 3:  # 一镜到底或切点识别不出：按时长均分
        count = max(3, min(6, round(duration / 5)))
        cuts = [duration * i / count for i in range(count)]
    while len(cuts) > MAX_SHOTS:  # 合并最短的一段
        lengths = [
            (cuts[i + 1] if i + 1 < len(cuts) else duration) - cuts[i]
            for i in range(len(cuts))
        ]
        shortest = min(range(len(cuts)), key=lambda i: lengths[i])
        cuts.pop(shortest if shortest > 0 else 1)
    return cuts


def extract_frames(
    settings: Settings, video: Path, directory: Path
) -> list[dict[str, Any]]:
    duration = probe_duration(settings, video)
    cuts = scene_cuts(settings, video, duration)
    segments: list[dict[str, Any]] = []
    for index, start in enumerate(cuts):
        end = cuts[index + 1] if index + 1 < len(cuts) else duration
        name = f"ref-{index + 1:02d}.jpg"
        _run(
            [
                settings.video_editing_ffmpeg,
                "-hide_banner",
                "-y",
                "-ss",
                f"{start + (end - start) / 2:.2f}",
                "-i",
                str(video),
                "-frames:v",
                "1",
                "-vf",
                "scale='min(540,iw)':-2",
                "-q:v",
                "4",
                str(directory / name),
            ],
            120,
        )
        if (directory / name).exists():
            segments.append(
                {"start": round(start, 2), "end": round(end, 2), "frame": name}
            )
    if not segments:
        raise EcomVideoError(
            "ECOM_VIDEO_REFERENCE_UNREADABLE", "对标视频读不出来，换一条试试。"
        )
    return segments


# ------------------------------------------------------------------ 规划

PLAN_SYSTEM = (
    "你是电商短视频导演，为国内电商平台（抖音、淘宝、小红书）的商品写可直接交给"
    "AI 生图、AI 生视频模型执行的分镜。只输出一个 JSON 对象，不要解释。\n"
    "硬性要求：\n"
    "1. 商品必须是用户图片里的那一件：外形、颜色、材质、图案、文字标识都不改，"
    "不编造商品没有的功能、认证、数据、价格和促销。\n"
    "2. image_prompt 写这一镜的静态首帧：主体、场景、构图、景别、光线、色调，"
    "中文 60–140 字，并明确「商品与参考图完全一致」。商品包装上原有的图文保持"
    "原样、清晰可见，不要虚化或遮挡；除此之外不额外添加任何文字、字幕、水印、"
    "贴纸、边框和画中画。\n"
    "3. video_prompt 写这一段怎么动，写法由用户消息里的「单段时长」决定：\n"
    "   · 短镜头（单段 9 秒及以下）：按「起点 → 一个动作 → 相机运动与光线 → 结束"
    "停稳」写，中文 40–110 字，从首帧出发只完成一个连贯动作，不切镜，结尾停稳一拍。"
    "开盒、手持、穿戴、倒液等有接触的动作各占一镜。\n"
    "   · 长段（单段 10 秒及以上）：这一段是模型一次生成的连续视频，按时间线写"
    "节拍，格式「0–4 秒：…；4–9 秒：…；9–15 秒：…」，节拍首尾相接、加起来正好"
    "等于单段时长；每个节拍的长短按用户消息里的「节奏」要求，只写一个画面动作（景别、主体动作、相机运动），"
    "节拍之间写明是同一机位延续还是切镜；第一个节拍从首帧出发，最后一个节拍停稳"
    "收住。中文 120–320 字。有接触的动作各占一个节拍。\n"
    "4. 只设计商品图能证明的角度和结构：只有正面图时用轻推、轻移和光线变化，"
    "转角不超过素材能看到的范围；看不到的背面、内部、配件不要编。需要补什么素材"
    "才能拍得更好，写进 notes（每条一句，最多 3 条，没有就留空数组）。\n"
    "5. 价格、促销、精确文案、Logo 落版都是后期叠加的：画面里不生成这些，只在"
    "需要时为它们留出干净的区域。\n"
    "6. caption 是这一镜可选的字幕文案，12 字以内，只用用户给的事实，可以为空。\n"
    "7. seconds 填用户消息指定的单段时长（整数秒）。\n"
    "8. voiceover 只在用户消息要求口播时填写，否则留空字符串。功效、数据、价格"
    "只用用户给的原话。\n"
    'JSON 结构：{"style":"整片统一的视觉风格（光线/色调/质感，一句话）",'
    '"notes":["缺什么素材或需要用户确认的事"],'
    '"shots":[{"role":"镜头作用","seconds":5,"reference_note":"",'
    '"image_prompt":"","video_prompt":"","caption":"","voiceover":""}]}'
)


def _product_text(project: EcomVideoProjectRecord) -> str:
    product = project.product or {}
    lines = [f"商品名称：{product.get('name') or '（未填，以图片为准）'}"]
    if product.get("info"):
        lines.append(f"商品信息与卖点：{product['info']}")
    if product.get("extra"):
        lines.append(f"用户的额外要求：{product['extra']}")
    aspect = (project.settings or {}).get("aspect", "9:16")
    lines.append(f"画幅：{aspect}（{'竖屏' if aspect == '9:16' else '横屏'}）")
    return "\n".join(lines)


def _segment_rule(length: int) -> str:
    if length >= 10:
        return (
            f"单段时长：{length} 秒（长段）。每个分镜就是一段 {length} 秒的连续视频，"
            f"seconds 都填 {length}，video_prompt 按时间线写节拍，image_prompt 写这一段"
            "的首帧。视频模型只凭首帧认商品：每一段的首帧都必须让商品正面完整、清晰地"
            "出现在画面里（哪怕这一段从别的动作开始，商品也要先在画面一侧）。"
        )
    return (
        f"单段时长：{length} 秒（短镜头）。每个分镜是一个 {length} 秒左右的单镜头，"
        f"seconds 填 {length}（可上下浮动 1–2 秒）。"
    )


def _pace_rule(pace: str, length: int) -> str:
    if length < 10:
        return ""
    if pace == "fast":
        return (
            "节奏：快节奏带货。每个节拍 1.5–3 秒，节拍之间用硬切换景别或换角度（全景、"
            "近景、特写、手部特写交替），不要长时间停在同一个画面；前 2 秒必须是钩子"
            "（可见的结果或一个具体的使用麻烦），商品在 3 秒内入画；每个节拍只做一个"
            "干脆的动作；最后 2–3 秒商品正面定妆停稳，留出字幕区。"
        )
    return "节奏：平稳。每个节拍 3–6 秒，以同一机位延续为主，必要时才切镜。"


def project_scenario(project: EcomVideoProjectRecord) -> scenarios.Scenario:
    options = project.settings or {}
    return scenarios.resolve(options.get("scenario"), options.get("film_type"))


def segment_length(project: EcomVideoProjectRecord) -> int:
    """How long one planned segment is: what the chosen model generates in one go."""
    options = project.settings or {}
    spec = provider.VIDEO_MODEL_IDS.get(str(options.get("video_model") or ""))
    allowed = spec.seconds if spec else (5,)
    try:
        wanted = int(options.get("shot_seconds") or 0)
    except (TypeError, ValueError):
        wanted = 0
    if wanted <= 0:
        wanted = 5 if 5 in allowed else allowed[0]
    return min(allowed, key=lambda value: abs(value - wanted))


def build_plan(
    settings: Settings, project: EcomVideoProjectRecord, directory: Path
) -> dict[str, Any]:
    files = project.files or {}
    product_images = [directory / name for name in files.get("product_images", [])][:3]
    analysis: dict[str, Any] = {}
    length = segment_length(project)
    if project.mode == "benchmark":
        segments = extract_frames(
            settings, directory / files["reference_video"], directory
        )
        listing = "\n".join(
            f"镜头{i + 1}：{s['start']}–{s['end']} 秒" for i, s in enumerate(segments)
        )
        text = (
            f"{_product_text(project)}\n\n"
            f"前 {len(product_images)} 张图是用户的商品图；后面 {len(segments)} 张"
            "是对标视频按真实切点截出的每个镜头的中间帧，顺序与下面的镜头表一致：\n"
            f"{listing}\n\n"
            "任务：逐镜反推对标视频的拍法（景别、构图、场景、光线、运镜、节奏、"
            "动作在哪一刻触发、结尾停留多久），"
            "只看实拍画面本身，忽略后期加上去的字幕、贴纸、画中画、圆形小窗、"
            "边框、网格等包装元素（这些不要写进提示词）；"
            "写进 reference_note（中文 20–60 字，只描述对标镜头本身）；然后把同样的"
            "拍法套到用户的商品上，写出 image_prompt 和 video_prompt。"
            + (
                f"{_segment_rule(length)}把对标的镜头按顺序每约 {length} 秒归成一段，"
                f"共 {max(1, min(MAX_SHOTS, round(segments[-1]['end'] / length)))} 段；"
                "每段的 reference_note 概括这一段里对标的几个镜头，video_prompt 的节拍"
                "对应这些镜头的顺序和节奏。"
                if length >= 10
                else "镜头数量、顺序与镜头表一致，seconds 贴近原镜头时长（限 3–9）。"
            )
            + "不要照搬对标视频里的"
            "商品、人物长相、品牌和文字；对标里有而用户商品不适用的镜头，改成同样"
            "作用的合理镜头。"
        )
        chosen = scenarios.get((project.settings or {}).get("scenario"))
        if chosen is not None:  # 从场景页带了参考视频：拍法跟对标，文案口吻跟场景
            text += (
                f"\n\n这条视频属于「{chosen.title}」场景，字幕文案口吻：{chosen.tone}"
                f"\n人物：{chosen.people}"
            )
            if chosen.voiceover:
                text += "\n" + scenarios.VOICEOVER_RULE
        answer = provider.chat(
            settings,
            PLAN_SYSTEM,
            text,
            product_images + [directory / s["frame"] for s in segments],
        )
        analysis["segments"] = segments
    else:
        count = int((project.settings or {}).get("shot_count") or 5)
        scenario = project_scenario(project)
        text = (
            f"{_product_text(project)}\n\n"
            f"附图是用户的商品图（图 1 定商品外观，其余补充结构和细节）。任务：为这件"
            f"商品策划一条共 {count} 个分镜、总长约 {count * length} 秒的「"
            f"{scenario.title}」短视频，必须遵守下面的场景规则：\n"
            f"{scenarios.plan_brief(scenario)}\n\n{_segment_rule(length)}\n"
            f"{_pace_rule(str((project.settings or {}).get('pace') or ''), length)}\n"
            f"分镜数量必须正好是 {count} 个：结构步数多于分镜数时把相邻几步合进同一段"
            "（长段时放进同一段的节拍里），少于分镜数时把最重要的一步展开成几个镜头；"
            "role 用简短中文写这一段的作用。"
            "reference_note 留空。卖点只用用户给的信息和图片里看得见的特征。"
            "各镜头的场景和光线保持同一套风格。"
        )
        answer = provider.chat(settings, PLAN_SYSTEM, text, product_images)
    plan = provider.parse_json(answer)
    shots = [s for s in plan.get("shots", []) if isinstance(s, dict)][:MAX_SHOTS]
    if not shots:
        # 模型看图发现对不上（如商品名与图片不是同一件）时会把原因写在 style 里
        reason = str(plan.get("style") or "").strip()[:200]
        raise EcomVideoError(
            "ECOM_VIDEO_LLM_INVALID", reason or "AI 没有给出分镜，请重试。"
        )
    analysis["style"] = str(plan.get("style") or "")[:300]
    analysis["notes"] = [
        str(note).strip()[:120]
        for note in (plan.get("notes") or [])[:3]
        if isinstance(note, (str, int, float)) and str(note).strip()
    ]
    return {"analysis": analysis, "shots": shots}


def clean_voiceover(raw: dict[str, Any]) -> str:
    value = raw.get("voiceover")
    return value.strip()[:300] if isinstance(value, str) else ""


def _clean_shot(raw: dict[str, Any], default_model: str) -> dict[str, Any]:
    try:
        seconds = int(float(raw.get("seconds") or 5))
    except (TypeError, ValueError):
        seconds = 5
    return {
        "role": str(raw.get("role") or "")[:40],
        "seconds": max(3, min(60, seconds)),
        "reference_note": str(raw.get("reference_note") or "")[:600],
        "image_prompt": str(raw.get("image_prompt") or "")[:1500],
        "video_prompt": str(raw.get("video_prompt") or "")[:1500],
        "caption": str(raw.get("caption") or "")[:60],
        "video_model": default_model,
    }


def run_plan(
    factory: sessionmaker[Session], settings: Settings, project_id: str
) -> None:
    directory = project_dir(settings, project_id)
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            return
        session.expunge(project)  # 规划期间不占数据库连接
    error: str | None = None
    plan: dict[str, Any] = {}
    try:
        plan = build_plan(settings, project, directory)
    except EcomVideoError as exc:
        error = exc.message
    except Exception:
        logger.exception("ecom video plan failed project=%s", project_id)
        error = "分镜规划失败，请重试。"
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            return
        if error is not None:
            project.plan_status, project.plan_error = "failed", error
            session.commit()
            return
        default_model = (project.settings or {}).get(
            "video_model"
        ) or provider.default_video_model()
        for row in session.scalars(
            select(EcomVideoShotRecord).where(
                EcomVideoShotRecord.project_id == project_id
            )
        ).all():
            session.delete(row)
        voiceover: dict[str, str] = {}
        for position, raw in enumerate(plan["shots"]):
            shot_id = str(uuid4())
            session.add(
                EcomVideoShotRecord(
                    id=shot_id,
                    project_id=project_id,
                    position=position,
                    **_clean_shot(raw, default_model),
                )
            )
            if line := clean_voiceover(raw):
                voiceover[shot_id] = line
        # 口播文案和「接上一镜」按镜头 id 存在项目上（镜头表没有对应的列）
        project.analysis = {**plan["analysis"], "voiceover": voiceover}
        project.settings = {**(project.settings or {}), "chain": []}
        project.plan_status, project.plan_error = "planned", None
        project.final_status, project.final_file = "idle", None
        session.commit()


# ------------------------------------------------------------------ 润色

POLISH_SYSTEM = {
    "image": (
        "你把用户写的电商视频分镜画面描述润色成可直接交给 AI 生图模型的中文提示词："
        "补全主体、场景、构图、景别、光线、色调，60–140 字；保留用户的原意和所有"
        "具体要求；写明「商品与参考图完全一致，包装原有图文保持原样」；不额外添加"
        "文字、字幕、水印；"
        "不编造商品功能和数据。只输出润色后的提示词本身。"
    ),
    "video": (
        "你把用户写的镜头运动描述润色成可直接交给 AI 生视频模型的中文提示词："
        "短镜头按「起点 → 一个动作 → 相机运动与光线 → 结束停稳」写，40–110 字，只写"
        "一个连贯动作，不切镜；原文如果是按时间线分节拍的长段（如「0–4 秒：…」），"
        "保留时间线结构和各节拍的起止秒数，只把每个节拍写清楚；保留"
        "用户的原意；不编造商品功能。只输出润色后的提示词本身。"
    ),
    "brief": (
        "你把用户写的商品信息整理成电商短视频策划用的要点：商品是什么、核心卖点"
        "（最多 4 条）、适合人群和使用场景、想要的视频风格。只用用户给出的事实，"
        "不补充用户没说的功能、数据、认证。150 字以内，分行。只输出整理后的文字。"
    ),
    # 自由创作是通用的视频能力（剧情、人物、风景、动画……），不往电商方向带
    "free": (
        "你把用户的需求润色成一条可以直接交给 AI 生视频模型的中文提示词：写清主体是谁、"
        "在做什么、动作怎么发展、相机怎么动、光线和氛围。保留用户的原意、题材、风格和"
        "所有具体要求，不改变题材，不添加用户没提的人物、物品、品牌或文字。原文如果是"
        "按时间线分节拍写的（如「0-5s：…」），保留时间线结构和各节拍的起止秒数，只把"
        "每个节拍写清楚。只输出润色后的提示词本身。"
    ),
}


def polish(settings: Settings, kind: str, text: str, context: str) -> str:
    prompt = f"用户原文：\n{text}"
    if context:
        head = "背景" if kind == "free" else "背景（商品与整片风格）"
        prompt = f"{head}：\n{context}\n\n{prompt}"
    answer = provider.chat(settings, POLISH_SYSTEM[kind], prompt, timeout=120)
    return answer.strip().strip('「」"')[:1500]


TEMPLATE_SYSTEM = (
    "你是电商短视频导演。把一条「镜头模板」套到用户的商品上，写出这一镜可直接交给"
    "AI 生图、AI 生视频模型的中文提示词。模板里的方括号是素材位：[主图][细节图]"
    "[佩戴图] 指用户上传的商品图，[商品][结构][场景][动作][演示物][卖点][台词]"
    "[证据][收口] 用用户的商品事实和图片里看得见的内容替换；用户没给、图片里也"
    "看不出的，换成不需要它的稳妥写法，不要编造。保留模板的景别、运镜和节奏。\n"
    "image_prompt 写静态首帧（主体、场景、构图、景别、光线），60–140 字，写明"
    "「商品与参考图完全一致，包装原有图文保持原样」，不额外添加文字、字幕、水印。\n"
    "video_prompt 按「起点 → 一个动作 → 相机运动与光线 → 结束停稳」写，40–110 字。\n"
    "按下面的格式输出一个 JSON 对象，不要输出别的文字："
    '{"image_prompt":"","video_prompt":""}'
)


def apply_template(
    settings: Settings,
    project: EcomVideoProjectRecord,
    directory: Path,
    template: dict[str, str],
) -> dict[str, str]:
    style = (project.analysis or {}).get("style") or ""
    text = (
        f"{_product_text(project)}\n"
        + (f"整片风格：{style}\n" if style else "")
        + f"\n镜头模板「{template['title']}」：\n{template['prompt']}\n"
        f"使用要点：{template['tip']}"
    )
    images = [
        directory / name for name in (project.files or {}).get("product_images", [])
    ][:3]
    result = provider.parse_json(provider.chat(settings, TEMPLATE_SYSTEM, text, images))
    image_prompt = str(result.get("image_prompt") or "").strip()[:1500]
    video_prompt = str(result.get("video_prompt") or "").strip()[:1500]
    if not image_prompt or not video_prompt:
        raise EcomVideoError("ECOM_VIDEO_LLM_INVALID", "模板没有套用成功，请重试。")
    return {"image_prompt": image_prompt, "video_prompt": video_prompt}


# ------------------------------------------------------------------ 分镜图


def fit_frame(raw: bytes, aspect: str) -> Image.Image:
    size = provider.ASPECTS.get(aspect, provider.ASPECTS["9:16"])
    image = Image.open(io.BytesIO(raw)).convert("RGB")
    return ImageOps.fit(image, size, Image.Resampling.LANCZOS)


def pad_frame(image: Image.Image, aspect: str) -> Image.Image:
    """Whole picture at the target size; the margin is the same picture, blurred.

    Used for an uploaded photo taken as the first frame: cropping a square
    product shot to 9:16 would cut the product, plain bars look like a frame.
    """
    size = provider.ASPECTS.get(aspect, provider.ASPECTS["9:16"])
    image = ImageOps.exif_transpose(image).convert("RGB")
    background = ImageOps.fit(image, size, Image.Resampling.BILINEAR).filter(
        ImageFilter.GaussianBlur(28)
    )
    background = Image.blend(background, Image.new("RGB", size, (245, 244, 241)), 0.35)
    inner = ImageOps.contain(image, size, Image.Resampling.LANCZOS)
    background.paste(
        inner, ((size[0] - inner.width) // 2, (size[1] - inner.height) // 2)
    )
    return background


# ------------------------------------------------------------------ 宫格分镜图
# 一次生图出一张 2×2 的四格分镜（同一人物、服装、场景、商品四格一致），再裁成
# 各镜头的首帧；镜头多于 4 个时分几张出，后面的宫格把第一张当参考图。

GRID_CELLS = 4


def grid_groups(count: int) -> list[int]:
    """Split ``count`` shots into grids of at most four, as even as possible."""
    if count <= 0:
        return []
    grids = -(-count // GRID_CELLS)
    base, extra = divmod(count, grids)
    return [base + (1 if index < extra else 0) for index in range(grids)]


def grid_prompt(
    prompts: list[str], aspect: str, style: str, *, follow_reference: bool
) -> str:
    shape = "9:16 竖构图" if aspect == "9:16" else "16:9 横构图"
    cells = list(prompts[:GRID_CELLS])
    while len(cells) < GRID_CELLS:  # 不足四格：补同场景的商品特写（不使用）
        cells.append("同一场景里商品的正面特写，背景虚化。")
    listing = "；".join(
        f"第{i + 1}格：{text.strip().rstrip('。；')}" for i, text in enumerate(cells)
    )
    return (
        "生成一张 2×2 四宫格分镜图，四格等大、之间用细白线分隔，每格都是"
        f"{shape}的真实摄影画面。四格是同一条短视频的连续镜头：出现的人物长相、"
        "发型、服装，场景、道具、光线和色调四格完全一致。商品是参考图里的那一件，"
        "外形、颜色、材质、图案和标识与参考图一致，包装上原有的文字逐字保持。"
        + (f"整片风格：{style}。" if style else "")
        + (
            "最后一张参考图是这条视频前面几镜的分镜，人物、服装、场景和光线与它"
            "保持一致。"
            if follow_reference
            else ""
        )
        + f"{listing}。每格的主体放在画面中部，四周留出余量，不要贴边。"
        "不要添加任何额外文字、字幕、编号、边框或水印。"
    )


def _separator(image: Image.Image, axis: str) -> tuple[int, int]:
    """Start and end of the white (or dark) divider near the middle, if any."""
    gray = image.convert("L")
    length = gray.width if axis == "x" else gray.height
    middle = length // 2
    hits: list[int] = []
    for offset in range(-max(8, length // 25), max(8, length // 25) + 1):
        position = middle + offset
        box = (
            (position, 0, position + 1, gray.height)
            if axis == "x"
            else (0, position, gray.width, position + 1)
        )
        stat = ImageStat.Stat(gray.crop(box))
        if stat.stddev[0] < 14 and (stat.mean[0] > 228 or stat.mean[0] < 24):
            hits.append(position)
    if not hits:
        return middle, middle
    return min(hits), max(hits) + 1


def split_grid(raw: bytes, aspect: str, count: int) -> list[Image.Image]:
    """The first ``count`` cells of a 2×2 grid, each a first frame for ``aspect``.

    Cells come out at 2:3 (or 3:2); they are trimmed of the divider, center-cropped
    to the target aspect (the prompt keeps subjects off the edges) and enlarged
    to the clip size (at least 720 wide).
    """
    image = Image.open(io.BytesIO(raw)).convert("RGB")
    left_end, right_start = _separator(image, "x")
    top_end, bottom_start = _separator(image, "y")
    inset = max(2, image.width // 256)  # 分隔线边缘的抗锯齿
    boxes = [
        (inset, inset, left_end - inset, top_end - inset),
        (right_start + inset, inset, image.width - inset, top_end - inset),
        (inset, bottom_start + inset, left_end - inset, image.height - inset),
        (
            right_start + inset,
            bottom_start + inset,
            image.width - inset,
            image.height - inset,
        ),
    ]
    size = provider.ASPECTS.get(aspect, provider.ASPECTS["9:16"])
    return [
        ImageOps.fit(image.crop(box), size, Image.Resampling.LANCZOS)
        for box in boxes[:count]
    ]


def run_grid(
    factory: sessionmaker[Session],
    settings: Settings,
    project_id: str,
    shot_ids: list[str],
) -> None:
    """Storyboard images for ``shot_ids`` (in order) from as few grids as possible."""
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            return
        directory = project_dir(settings, project_id)
        aspect = (project.settings or {}).get("aspect", "9:16")
        style = str((project.analysis or {}).get("style") or "")
        model = (project.settings or {}).get("image_model") or provider.IMAGE_MODELS[0][
            0
        ]
        references = [
            directory / name for name in (project.files or {}).get("product_images", [])
        ][:3]
        prompts: dict[str, str] = {}
        for shot_id in shot_ids:
            shot = session.get(EcomVideoShotRecord, shot_id)
            if shot is not None and shot.image_status == "running":
                prompts[shot_id] = shot.image_prompt
    order = [shot_id for shot_id in shot_ids if shot_id in prompts]
    first_grid: Path | None = None
    start = 0
    for size in grid_groups(len(order)):
        group = order[start : start + size]
        start += size
        error: str | None = None
        names: list[str] = []
        grid_name = f"grid-{uuid4().hex[:10]}.jpg"
        try:
            raw, _hosted = provider.storyboard_image(
                settings,
                grid_prompt(
                    [prompts[shot_id] for shot_id in group],
                    aspect,
                    style,
                    follow_reference=first_grid is not None,
                ),
                references + ([first_grid] if first_grid else []),
                aspect,
                model,
            )
            Image.open(io.BytesIO(raw)).convert("RGB").save(
                directory / grid_name, "JPEG", quality=90
            )
            for shot_id, cell in zip(
                group, split_grid(raw, aspect, len(group)), strict=True
            ):
                name = f"shot-{shot_id[:8]}-{uuid4().hex[:6]}.jpg"
                cell.save(directory / name, "JPEG", quality=92)
                names.append(name)
            first_grid = first_grid or directory / grid_name
        except EcomVideoError as exc:
            error = exc.message
        except Exception:
            logger.exception("ecom video grid failed project=%s", project_id)
            error = "分镜图生成失败，请重试。"
        with factory() as session:
            project = session.get(EcomVideoProjectRecord, project_id)
            if project is None:
                return
            if error is None:
                files = dict(project.files or {})
                files["grids"] = [*files.get("grids", []), grid_name][-12:]
                project.files = files
            for index, shot_id in enumerate(group):
                shot = session.get(EcomVideoShotRecord, shot_id)
                if shot is None or shot.image_status != "running":
                    continue
                if error is not None:
                    shot.image_status, shot.image_error = "failed", error
                    continue
                shot.image_file, shot.image_status = names[index], "ready"
                shot.image_error, shot.image_url = None, None
                if shot.video_status != "running":
                    shot.video_status, shot.video_file = "idle", None
            session.flush()
            project_billing.after_change(session, settings, project_id, group)
            session.commit()


# ------------------------------------------------------------------ 接上一镜
# 打开「接上一镜」的镜头用上一镜视频的最后一帧作首帧：上一镜出片前它在
# video_status = waiting 里等（调度只取 running），出片后取尾帧再排队。


# 连续接尾帧会让商品越接越走样（只剩一张侧着的尾帧作参考），商品特写/细节镜头也
# 必须用自己的分镜图：这两类即使开关存着，也不算接镜（见 effective_chain）。
CLOSEUP_ROLE = re.compile(r"特写|细节|微距|局部|标签|包装|质感|logo", re.IGNORECASE)
CLOSEUP_PROMPT = re.compile(r"特写|微距")

CHAIN_NOTE = (
    "沿用上一镜的结尾画面，动作更连贯；商品特写镜头不建议开，包装细节可能走样。"
)
CHAIN_FIRST = "第一个镜头前面没有可以接的镜头。"
CHAIN_UNSUPPORTED = (
    "当前视频模型只收在线图片地址，用不了上一镜的尾帧；换一个能直接传图的模型再打开。"
)
CHAIN_CLOSEUP = "商品特写、细节镜头要用自己的分镜图，接上一镜容易让包装和标签走样。"
CHAIN_AFTER_CHAIN = "上一镜已经接了它的上一镜，不能连续两镜都接，否则商品会越接越走样。"
CHAIN_BEFORE_CHAIN = "下一镜已经接了这一镜，不能连续两镜都接。"
CHAIN_GUARD = (
    "首帧来自上一镜的结尾画面，动作顺势接续；商品包装、标签和 Logo 保持与首帧一致，"
    "不重绘文字、不出现新的图文；镜头不推近到商品标签特写。"
)


REPLICA_CHAIN_GUARD = (
    "首帧是上一段的结尾画面：人物长相、发型、服装和商品与首帧完全一致，"
    "动作从首帧顺势接着做，不重新开始。"
)


def closeup(shot: EcomVideoShotRecord) -> bool:
    """A product close-up / detail shot (judged from its role and image prompt)."""
    return bool(
        CLOSEUP_ROLE.search(shot.role or "")
        or CLOSEUP_PROMPT.search(shot.image_prompt or "")
    )


def effective_chain(shots: list[EcomVideoShotRecord], wanted: set[str]) -> set[str]:
    """The switched-on shots that really chain: never the first, never a close-up,
    never right after another chained shot (shots in position order)."""
    kept: set[str] = set()
    previous_kept = False
    for index, shot in enumerate(shots):
        keep = (
            index > 0 and shot.id in wanted and not previous_kept and not closeup(shot)
        )
        if keep:
            kept.add(shot.id)
        previous_kept = keep
    return kept


def _ordered_shots(session: Session, project_id: str) -> list[EcomVideoShotRecord]:
    return list(
        session.scalars(
            select(EcomVideoShotRecord)
            .where(EcomVideoShotRecord.project_id == project_id)
            .order_by(EcomVideoShotRecord.position, EcomVideoShotRecord.id)
        ).all()
    )


def replica_chain(project: EcomVideoProjectRecord) -> set[str]:
    """视频复刻：一个原镜头拆成几段时，后面每段都接上一段的尾帧（12-16 用户要求）.

    Parts of one original shot are consecutive in ``ref_map``; a new original shot
    (a real cut) keeps its own edited first frame.
    """
    return {
        str(item["shot_id"])
        for item in (project.analysis or {}).get("ref_map") or []
        if isinstance(item, dict)
        and item.get("shot_id")
        and int(item.get("part") or 1) > 1
    }


def replica_tail_at(project: EcomVideoProjectRecord, shot_id: str) -> float | None:
    """Where the film cuts a replica clip: its tail is the next part's first frame."""
    for item in (project.analysis or {}).get("ref_map") or []:
        if isinstance(item, dict) and item.get("shot_id") == shot_id:
            try:
                return max(0.0, float(item["target"]) - 0.05)
            except (KeyError, TypeError, ValueError):
                return None
    return None


def chained(project: EcomVideoProjectRecord) -> set[str]:
    """Shots that take the previous clip's tail as first frame (rules applied)."""
    if project.mode == VIDEO_REPLICA_MODE:
        return replica_chain(project)
    wanted = {str(item) for item in (project.settings or {}).get("chain") or []}
    session = object_session(project)
    if not wanted or session is None:
        return wanted
    return effective_chain(_ordered_shots(session, project.id), wanted)


def chain_block(
    shots: list[EcomVideoShotRecord], index: int, chain: set[str], *, local: bool
) -> str | None:
    """Why the switch of ``shots[index]`` cannot be turned on (None: it can).

    ``chain`` is the effective set; a shot already in it can always be switched off.
    """
    shot = shots[index]
    if shot.id in chain:
        return None
    if index == 0:
        return CHAIN_FIRST
    if not local:
        return CHAIN_UNSUPPORTED
    if closeup(shot):
        return CHAIN_CLOSEUP
    if shots[index - 1].id in chain:
        return CHAIN_AFTER_CHAIN
    if index + 1 < len(shots) and shots[index + 1].id in chain:
        return CHAIN_BEFORE_CHAIN
    return None


def tail_frame(
    settings: Settings, clip: Path, target: Path, aspect: str, at: float | None = None
) -> None:
    """The clip's last frame (or the frame at ``at`` seconds, where the film cuts
    it) as a JPEG at the project's clip size."""
    raw = target.with_suffix(".png")
    seeks = ([["-ss", f"{at:.3f}"]] if at is not None else []) + [["-sseof", "-0.25"]]
    for seek in seeks:  # 指定时刻取不到（片段比预期短）就退回取最后一帧
        _run(
            [
                settings.video_editing_ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                *seek,
                "-i",
                str(clip),
                "-update",
                "1",
                "-frames:v",
                "1",
                str(raw),
            ],
            120,
        )
        if raw.is_file() and raw.stat().st_size > 0:
            break
    if not raw.is_file():
        raise EcomVideoError(
            "ECOM_VIDEO_TAIL_FRAME_FAILED", "没取到上一镜的最后一帧，请重新生成上一镜。"
        )
    try:
        fit_frame(raw.read_bytes(), aspect).save(target, "JPEG", quality=92)
    finally:
        raw.unlink(missing_ok=True)


def release_chain(
    factory: sessionmaker[Session], settings: Settings, project_id: str
) -> None:
    """Start every waiting shot whose previous shot is done; fail it if that failed.

    The engine submits ``shot.image_file`` as the first frame, so a chained shot
    borrows that field for the previous clip's tail while its clip runs. The
    original storyboard is kept in ``settings["frames"]`` and put back as soon
    as the clip is finished (ready or failed), so turning the switch off later
    still finds the storyboard the user made.
    """
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            return
        directory = project_dir(settings, project_id)
        aspect = (project.settings or {}).get("aspect", "9:16")
        frames: dict[str, dict[str, str | None]] = dict(
            (project.settings or {}).get("frames") or {}
        )
        shots = list(
            session.scalars(
                select(EcomVideoShotRecord)
                .where(EcomVideoShotRecord.project_id == project_id)
                .order_by(EcomVideoShotRecord.position, EcomVideoShotRecord.id)
            ).all()
        )
        for shot in shots:
            _restore_storyboard(shot, frames)
        for index, shot in enumerate(shots):
            if shot.video_status != "waiting":
                continue
            previous = shots[index - 1] if index > 0 else None
            if previous is None or shot.id not in chained(project):
                # 开关被关掉或镜头被挪到了第一位：按普通镜头处理
                if shot.image_status == "ready" and shot.image_file:
                    start_clip(shot)
                else:
                    shot.video_status = "failed"
                    shot.video_error = "请先生成这一镜的分镜图。"
                continue
            if previous.video_status in {"failed", "idle"}:
                shot.video_status = "failed"
                shot.video_error = CHAIN_BROKEN
                continue
            if previous.video_status != "ready" or not previous.video_file:
                continue  # 上一镜还在生成或排队
            name = f"tail-{shot.id[:8]}-{uuid4().hex[:6]}.jpg"
            try:
                tail_frame(
                    settings,
                    directory / previous.video_file,
                    directory / name,
                    aspect,
                    replica_tail_at(project, previous.id)
                    if project.mode == VIDEO_REPLICA_MODE
                    else None,
                )
            except EcomVideoError as exc:
                shot.video_status, shot.video_error = "failed", exc.message
                continue
            frames[shot.id] = {"storyboard": _storyboard_of(shot, frames), "tail": name}
            shot.image_file, shot.image_status = name, "ready"
            shot.image_error, shot.image_url = None, None
            start_clip(shot)
        if frames != (project.settings or {}).get("frames"):
            project.settings = {**(project.settings or {}), "frames": frames}
        session.flush()
        project_billing.after_change(
            session, settings, project_id, [shot.id for shot in shots]
        )
        session.commit()


# 接上一镜的镜头因为上一镜失败而失败；上一镜重新出片时会自动带回来
CHAIN_BROKEN = "上一镜没有生成成功，接不上；先重试上一镜。"


def _storyboard_of(
    shot: EcomVideoShotRecord, frames: dict[str, dict[str, str | None]]
) -> str | None:
    """The shot's own storyboard file (not a tail it borrowed earlier)."""
    entry = frames.get(shot.id) or {}
    if shot.image_file and shot.image_file == entry.get("tail"):
        return entry.get("storyboard")
    return shot.image_file


def _restore_storyboard(
    shot: EcomVideoShotRecord, frames: dict[str, dict[str, str | None]]
) -> None:
    """Clip finished: give the shot its storyboard back in place of the tail."""
    entry = frames.get(shot.id)
    if not entry or shot.video_status in {"running", "waiting"}:
        return
    if shot.image_file != entry.get("tail"):
        return  # 用户之后重出过分镜图，以新图为准
    storyboard = entry.get("storyboard")
    shot.image_file = storyboard
    shot.image_status = "ready" if storyboard else "idle"
    shot.image_error, shot.image_url = None, None


def strip_audio(settings: Settings, clip: Path) -> None:
    """Drop the clip's sound track in place (用户选了静音、后期自己配乐)."""
    silent = clip.with_name(f"silent-{clip.name}")
    result = _run(
        [
            settings.video_editing_ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(clip),
            "-map",
            "0:v",
            "-c",
            "copy",
            "-an",
            str(silent),
        ],
        300,
    )
    if result.returncode == 0 and silent.is_file() and silent.stat().st_size > 0:
        silent.replace(clip)
    else:  # 去不掉就保留原声，不让整段失败
        silent.unlink(missing_ok=True)
        logger.warning("ecom video strip audio failed: %s", result.stderr[-300:])


def clip_prompt(project: EcomVideoProjectRecord, shot: EcomVideoShotRecord) -> str:
    """What the video model is told for one clip: the shot, the look, the guards."""
    if project.mode == "talk":
        # 手持讲解的提示词按配音时间写好了，自带风格和保持一致的话，原样提交
        return shot.video_prompt
    if project.mode == "single":
        return free_clip_prompt(project, shot)
    if project.mode == VIDEO_REPLICA_MODE:
        audio = str(((project.settings or {}).get("ref") or {}).get("audio") or "")
        # 12-13: 视频模型画的中文字是乱码；口播由配音念，画面里的人不说话。
        # 12-16: 保留原片声音时成片放的是原话，人物口型跟着参考视频走
        talk = (
            "人物的口型和说话节奏跟随参考视频；"
            if audio == "source"
            else "人物不说话、不对口型；"
        )
        return (
            f"{shot.video_prompt}\n从给定首帧开始，根据本镜的动作和运镜说明延续画面。"
            "保持已确认的人物、物体和场景细节。"
            "画面里不出现任何字幕、花字或文字，"
            + talk
            + "只出现首帧里的这件商品，不出现别的商品或包装。"
            + (REPLICA_CHAIN_GUARD if shot.id in replica_chain(project) else "")
        )
    style = str((project.analysis or {}).get("style") or "")
    scenario = (
        scenarios.get((project.settings or {}).get("scenario"))
        if project.mode != "single"
        else None
    )
    return (
        shot.video_prompt
        + (f"。整体风格：{style}" if style else "")
        # 没有首帧的镜头（只按文字出片的型号）不提「与首帧一致」
        + (
            "。商品外观和包装图文保持与首帧一致，不变形，不新增文字。"
            if shot.image_file or project.mode != "single"
            else "。画面里不要出现文字。"
        )
        + (CHAIN_GUARD if shot.id in chained(project) else "")
        + scenarios.video_suffix(scenario)
    )


def references_named(project: EcomVideoProjectRecord) -> bool:
    return bool((project.files or {}).get("product_images"))


def free_inputs(project: EcomVideoProjectRecord) -> str:
    """自由创作怎么用图（建项目时定的）：text / refs / frame；老项目按首帧算。"""
    free = (project.settings or {}).get("free") or {}
    return str(free.get("inputs") or "frame")


def free_reference_names(project: EcomVideoProjectRecord) -> list[str]:
    """refs 模式下交给视频模型的参考图（上传的全部图片，按上传顺序）。"""
    if project.mode != "single" or free_inputs(project) != "refs":
        return []
    return [str(name) for name in (project.files or {}).get("product_images", [])]


def free_clip_prompt(project: EcomVideoProjectRecord, shot: EcomVideoShotRecord) -> str:
    """自由创作交给视频模型的提示词：用户的描述原样在前，只补技术性说明。

    不加内容倾向（不写商品、包装、卖点，也不替用户禁止文字）：自由创作是通用的
    视频能力。参考图按上传顺序叫「图片1、图片2…」（主通道 Seedance 的指代方式）。
    """
    refs = free_reference_names(project)
    if refs:
        names = "、".join(f"图片{index + 1}" for index in range(len(refs)))
        return (
            f"{shot.video_prompt}\n（{names} 是参考图：画面里出现参考图中的人物"
            "或物体时，长相、五官、发型、肤色和衣着与对应的参考图保持一致，不要换成别人。）"
        )
    if shot.image_file:
        return (
            f"{shot.video_prompt}\n（视频从首帧画面开始，画面中的人物长相、衣着和物体"
            "与首帧保持一致。）"
        )
    return shot.video_prompt


FREE_FRAME_RULE = (
    "参考图里的人物、物体和场景按参考图保持原样：人物的五官、脸型、发型、肤色和衣着"
    "与参考图里是同一个人；有几个人就保持几个人、各自对应，不合并成一个人、不换脸、"
    "不美化改样。"
)


def start_clip(shot: EcomVideoShotRecord) -> None:
    """Queue a clip: the engine submits shots that are running without a task."""
    shot.video_status, shot.video_error = "running", None
    shot.video_task_id = None
    shot.video_lease_until = None
    shot.video_started_at = now()


def run_image(factory: sessionmaker[Session], settings: Settings, shot_id: str) -> None:
    with factory() as session:
        shot = session.get(EcomVideoShotRecord, shot_id)
        if shot is None or shot.image_status != "running":
            return
        project = session.get(EcomVideoProjectRecord, shot.project_id)
        assert project is not None
        directory = project_dir(settings, project.id)
        aspect = (project.settings or {}).get("aspect", "9:16")
        style = (project.analysis or {}).get("style") or ""
        model = (project.settings or {}).get("image_model") or (
            provider.IMAGE_MODELS[0][0]
        )
        free = project.mode == "single"
        if free:
            # 自由创作：通用的生图，不按商品处理；全部参考图都用上
            prompt = (
                f"{shot.image_prompt}\n"
                + (FREE_FRAME_RULE + "\n" if references_named(project) else "")
                + f"{'竖屏 9:16' if aspect == '9:16' else '横屏 16:9'} 构图。"
            )
        else:
            prompt = (
                f"{shot.image_prompt}\n"
                + (f"整片统一风格：{style}\n" if style else "")
                + "要求：商品与参考图是同一件，外形、颜色、材质、图案和标识完全一致，"
                "包装上原有的文字逐字保持、清晰可读，看不清的字不要编造；"
                + ("竖屏 9:16" if aspect == "9:16" else "横屏 16:9")
                + " 构图，写实摄影质感；"
                "除包装原有图文外，不额外添加任何文字、字幕、水印。"
            )
        references = [
            directory / name for name in (project.files or {}).get("product_images", [])
        ]
        video_model = str(
            shot.video_model or (project.settings or {}).get("video_model") or ""
        )
    # 出图期间不占数据库连接
    name: str | None = None
    hosted: str | None = None
    error: str | None = None
    try:
        try:
            raw, hosted = provider.storyboard_image(
                settings,
                prompt,
                references,
                aspect,
                model,
                limit=len(references) if free else provider.EDIT_REFERENCES,
                fail_fast=provider.fallback_possible(settings, video_model),
            )
        except EcomVideoError as exc:
            # 主通道出不了：开了备用线路、且这一镜的视频型号收 data URI 时改走备用
            # （备用出的图没有公网地址，只收地址的型号照原样失败）
            if not (
                provider.fallback_ready(settings, exc)
                and provider.takes_data_frame(video_model)
            ):
                raise
            raw, hosted = (
                provider.fallback_image(settings, prompt, references, aspect),
                None,
            )
            logger.warning(
                "ecom video image fallback used shot=%s main_code=%s", shot_id, exc.code
            )
        name = f"shot-{shot_id[:8]}-{uuid4().hex[:6]}.jpg"
        fit_frame(raw, aspect).save(directory / name, "JPEG", quality=92)
    except EcomVideoError as exc:
        error = exc.message
    except Exception:
        logger.exception("ecom video image failed shot=%s", shot_id)
        error = "分镜图生成失败，请重试。"
    with factory() as session:
        shot = session.get(EcomVideoShotRecord, shot_id)
        if shot is None:
            return
        project = session.get(EcomVideoProjectRecord, shot.project_id)
        auto = project is not None and _take_auto_video(project, shot.id)
        if error is not None or name is None:
            shot.image_status, shot.image_error = "failed", error
        else:
            shot.image_file, shot.image_status, shot.image_error = name, "ready", None
            shot.image_url = hosted
            # 首帧变了，旧镜头视频不再对应
            if shot.video_status != "running":
                shot.video_status, shot.video_file = "idle", None
                if auto:
                    # 自由创作：首帧出好就直接出视频，只自动一次
                    start_clip(shot)
        session.flush()
        project_billing.after_change(session, settings, shot.project_id, [shot.id])
        session.commit()


def _take_auto_video(project: EcomVideoProjectRecord, shot_id: str) -> bool:
    """Whether this shot's clip starts by itself once its frame is drawn; the
    flag is used up either way (only the first frame after creation counts).

    ``auto_video_shots`` lists the shots (自由创作每段一个); ``auto_video`` is the
    older one-shot flag that projects created before it still carry.
    """
    options = dict(project.settings or {})
    listed = [str(item) for item in options.get("auto_video_shots") or []]
    if shot_id in listed:
        listed.remove(shot_id)
        project.settings = {**options, "auto_video_shots": listed}
        return True
    if options.get("auto_video"):
        project.settings = {**options, "auto_video": False}
        return True
    return False


# ------------------------------------------------------------------ 成片


def free_compose_due(factory: sessionmaker[Session], project_id: str) -> bool:
    """自由创作分了段、每段都出好了、还没拼：标记合成中并返回 True（调用方发起合成）。

    合成失败的不自动再拼（页面上有「重新合成」）；某段重做后成片回到 idle，
    重做的那段出好时会再拼一次。
    """
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None or project.mode != "single":
            return False
        shots = _ordered_shots(session, project_id)
        if len(shots) < 2 or any(shot.video_status != "ready" for shot in shots):
            return False
        if project.final_status in {"running", "ready", "failed"}:
            return False
        project.final_status, project.final_error = "running", None
        project.final_started_at = now()
        session.commit()
        return True


def _has_audio(settings: Settings, clip: Path) -> bool:
    result = _run(
        [
            settings.video_editing_ffprobe,
            "-v",
            "error",
            "-select_streams",
            "a",
            "-show_entries",
            "stream=index",
            "-of",
            "csv=p=0",
            str(clip),
        ],
        60,
    )
    return bool(result.stdout.strip())


def _video_info(settings: Settings, clip: Path) -> tuple[str, float]:
    """A clip's video frame rate (``"24/1"``) and video-stream length in seconds.

    Falls back to 30 fps and the container length when ffprobe can't say.
    """
    try:
        result = _run(
            [
                settings.video_editing_ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=r_frame_rate,duration",
                "-of",
                "csv=p=0",
                str(clip),
            ],
            60,
        )
    except OSError:
        return "30", probe_duration(settings, clip)
    rate, _, length = result.stdout.strip().partition(",")
    rate = rate.strip()
    try:
        seconds = float(length)
    except ValueError:
        seconds = probe_duration(settings, clip)
    return (rate if rate and not rate.startswith("0/") else "30"), seconds


def _seamless_filters(
    settings: Settings, clips: list[Path], width: int, height: int
) -> list[str]:
    """自由创作分段拼接：保持原帧率、每段画面和声音按画面长度对齐，拼接处不丢帧。

    旧做法统一转 30fps：24fps 的段被插帧（画面一顿一顿），每个拼接处还会丢一帧，
    声音比画面略长，越往后越错位——这就是用户看到的「跳帧」。
    几段帧率一致时沿用原帧率（有的型号出 24fps）；不一致才统一到 30fps。
    """
    infos = [_video_info(settings, clip) for clip in clips]
    rates = {rate for rate, _ in infos}
    fps = rates.pop() if len(rates) == 1 else "30"
    filters: list[str] = []
    for index, clip in enumerate(clips):
        length = f"{infos[index][1]:.3f}"
        filters.append(
            f"[{index}:v]setpts=PTS-STARTPTS,"
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,fps={fps},format=yuv420p,"
            f"trim=duration={length},setpts=PTS-STARTPTS[v{index}]"
        )
        if _has_audio(settings, clip):
            filters.append(
                f"[{index}:a]asetpts=PTS-STARTPTS,aresample=44100,"
                "aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"apad,atrim=duration={length},asetpts=PTS-STARTPTS[a{index}]"
            )
        else:
            filters.append(
                "anullsrc=r=44100:cl=stereo,"
                f"atrim=duration={length},aformat=sample_fmts=fltp[a{index}]"
            )
    return filters


def _compose_args(
    settings: Settings,
    clips: list[Path],
    width: int,
    height: int,
    target: Path,
    *,
    seamless: bool = False,
) -> list[str]:
    """Concatenate clips to one size and frame rate, keeping each clip's sound.

    A clip without an audio track gets silence of its own length, so models with
    and without sound can be mixed in one film. ``seamless`` (free creation's
    segments of one continuous video) keeps the clips' own frame rate and cuts
    each clip's sound to its picture, so the joins don't drop or repeat frames.
    """
    args = [settings.video_editing_ffmpeg, "-hide_banner", "-y"]
    for clip in clips:
        args += ["-i", str(clip)]
    filters: list[str] = (
        _seamless_filters(settings, clips, width, height) if seamless else []
    )
    for index, clip in enumerate([] if seamless else clips):
        filters.append(
            f"[{index}:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,fps=30,format=yuv420p[v{index}]"
        )
        if _has_audio(settings, clip):
            filters.append(
                f"[{index}:a]aresample=44100,"
                f"aformat=sample_fmts=fltp:channel_layouts=stereo[a{index}]"
            )
        else:
            length = probe_duration(settings, clip)
            filters.append(
                "anullsrc=r=44100:cl=stereo,"
                f"atrim=duration={length:.3f},aformat=sample_fmts=fltp[a{index}]"
            )
    filters.append(
        "".join(f"[v{i}][a{i}]" for i in range(len(clips)))
        + f"concat=n={len(clips)}:v=1:a=1[out][aout]"
    )
    return [
        *args,
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[out]",
        "-map",
        "[aout]",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        str(target),
    ]


def run_compose(
    factory: sessionmaker[Session], settings: Settings, project_id: str
) -> None:
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            return
        directory = project_dir(settings, project_id)
        shots = session.scalars(
            select(EcomVideoShotRecord)
            .where(
                EcomVideoShotRecord.project_id == project_id,
                EcomVideoShotRecord.video_status == "ready",
            )
            .order_by(EcomVideoShotRecord.position)
        ).all()
        width, height = provider.ASPECTS.get(
            (project.settings or {}).get("aspect", "9:16"), (720, 1280)
        )
        name = f"final-{uuid4().hex[:8]}.mp4"
        clips = [directory / str(shot.video_file) for shot in shots]
        clip_count = len(shots)
        seamless = project.mode == "single"  # 自由创作：一条视频拆的几段
    # 合成期间不占数据库连接
    error: str | None = None
    try:
        if not clip_count:
            raise EcomVideoError("ECOM_VIDEO_NO_CLIPS", "还没有生成好的镜头。")
        args = _compose_args(
            settings, clips, width, height, directory / name, seamless=seamless
        )
        result = _run(args, 900)
        if result.returncode != 0 or not (directory / name).exists():
            logger.error("ecom video compose: %s", result.stderr[-800:])
            raise EcomVideoError("ECOM_VIDEO_COMPOSE_FAILED", "成片合成失败，请重试。")
    except EcomVideoError as exc:
        error = exc.message
    except Exception:
        logger.exception("ecom video compose failed project=%s", project_id)
        error = "成片合成失败，请重试。"
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            return
        if error is not None:
            project.final_status, project.final_error = "failed", error
        else:
            project.final_file, project.final_status = name, "ready"
            project.final_error = None
            session.flush()
            project_billing.register_final(session, settings, project_id)
        session.commit()
