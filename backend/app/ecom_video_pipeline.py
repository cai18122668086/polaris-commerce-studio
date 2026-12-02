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

from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import ecom_video_provider as provider
from .config import Settings
from .ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from .ecom_video_provider import EcomVideoError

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
    'JSON 结构：{"style":"整片统一的视觉风格（光线/色调/质感，一句话）",'
    '"notes":["缺什么素材或需要用户确认的事"],'
    '"shots":[{"role":"镜头作用","seconds":5,"reference_note":"",'
    '"image_prompt":"","video_prompt":"","caption":""}]}'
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
        answer = provider.chat(
            settings,
            PLAN_SYSTEM,
            text,
            product_images + [directory / s["frame"] for s in segments],
        )
        analysis["segments"] = segments
    else:
        count = int((project.settings or {}).get("shot_count") or 5)
        film = FILM_TYPES.get(
            str((project.settings or {}).get("film_type")),
            FILM_TYPES[DEFAULT_FILM_TYPE],
        )
        text = (
            f"{_product_text(project)}\n\n"
            f"附图是用户的商品图（图 1 定商品外观，其余补充结构和细节）。任务：为这件"
            f"商品策划一条共 {count} 个分镜、总长约 {count * length} 秒的「{film[0]}」"
            f"短视频，结构：{film[2]}\n{_segment_rule(length)}\n"
            f"{_pace_rule(str((project.settings or {}).get('pace') or ''), length)}\n"
            "按分镜数量合并或展开这个结构（长段时把结构里的几步放进同一段的节拍里），"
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
        default_model = (project.settings or {}).get("video_model") or (
            provider.VIDEO_MODELS[0].id
        )
        for row in session.scalars(
            select(EcomVideoShotRecord).where(
                EcomVideoShotRecord.project_id == project_id
            )
        ).all():
            session.delete(row)
        for position, raw in enumerate(plan["shots"]):
            session.add(
                EcomVideoShotRecord(
                    id=str(uuid4()),
                    project_id=project_id,
                    position=position,
                    **_clean_shot(raw, default_model),
                )
            )
        project.analysis = plan["analysis"]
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
}


def polish(settings: Settings, kind: str, text: str, context: str) -> str:
    prompt = f"用户原文：\n{text}"
    if context:
        prompt = f"背景（商品与整片风格）：\n{context}\n\n{prompt}"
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
    '只输出 JSON：{"image_prompt":"","video_prompt":""}'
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
        prompt = (
            f"{shot.image_prompt}\n"
            + (f"整片统一风格：{style}\n" if style else "")
            + "要求：商品与参考图是同一件，外形、颜色、材质、图案和标识完全一致，"
            "包装上原有的文字逐字保持、清晰可读，看不清的字不要编造；"
            f"{'竖屏 9:16' if aspect == '9:16' else '横屏 16:9'} 构图，写实摄影质感；"
            "除包装原有图文外，不额外添加任何文字、字幕、水印。"
        )
        references = [
            directory / name for name in (project.files or {}).get("product_images", [])
        ]
    # 出图期间不占数据库连接
    name: str | None = None
    hosted: str | None = None
    error: str | None = None
    try:
        raw, hosted = provider.storyboard_image(
            settings, prompt, references, aspect, model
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
        if error is not None or name is None:
            shot.image_status, shot.image_error = "failed", error
        else:
            shot.image_file, shot.image_status, shot.image_error = name, "ready", None
            shot.image_url = hosted
            # 首帧变了，旧镜头视频不再对应
            if shot.video_status != "running":
                shot.video_status, shot.video_file = "idle", None
        session.commit()


# ------------------------------------------------------------------ 成片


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


def _compose_args(
    settings: Settings, clips: list[Path], width: int, height: int, target: Path
) -> list[str]:
    """Concatenate clips to one size and frame rate, keeping each clip's sound.

    A clip without an audio track gets silence of its own length, so models with
    and without sound can be mixed in one film.
    """
    args = [settings.video_editing_ffmpeg, "-hide_banner", "-y"]
    filters: list[str] = []
    for index, clip in enumerate(clips):
        args += ["-i", str(clip)]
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
    # 合成期间不占数据库连接
    error: str | None = None
    try:
        if not clip_count:
            raise EcomVideoError("ECOM_VIDEO_NO_CLIPS", "还没有生成好的镜头。")
        args = _compose_args(settings, clips, width, height, directory / name)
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
        session.commit()
