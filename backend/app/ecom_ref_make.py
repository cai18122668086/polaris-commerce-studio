"""对标做同款的两条出片路线，产物都落到现有的电商视频项目/镜头表。

* 爆款复刻（replicate）：拆解 → 按所选模型的单段时长把对标镜头归段 → 看图模型
  逐段写「保留什么 / 换成我的商品怎么拍 / 改写后的台词」→ 写成我的分镜。之后出
  分镜图、出片走现有流程；合成时按改写后的台词和镜头时间烧字幕。
* 参考同款重拍（remake）：拆解 → 每个镜头取首帧 → 生图模型改首帧（把商品/人物/
  场景换成用户的图，其余保持）→ 视频模型以改好的首帧 + 该镜头的动作重拍 → 按原片
  镜头顺序和时长拼接。

项目 ``settings["ref"]`` 记录来源（kind = replicate | remake、analysis_id 等）；
``analysis["ref_map"]`` 是逐镜对照（与镜头 id 对应）。
"""

from __future__ import annotations

import logging
import math
import re
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import ecom_ref_analyze as analyze
from . import ecom_video_pipeline as pipeline
from . import ecom_video_provider as provider
from . import gen_project_billing as project_billing
from .config import Settings
from .ecom_ref_models import EcomRefAnalysisRecord
from .ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from .ecom_video_provider import EcomVideoError
from .video_replica_models import VIDEO_REPLICA_MODE

logger = logging.getLogger(__name__)

ANALYSIS_WAIT = 25 * 60  # 计划任务最多等拆解这么久
REMAKE_KINDS: dict[str, tuple[str, tuple[str, ...]]] = {
    "product": ("换产品", ("product",)),
    "person": ("换人物", ("person",)),
    "person_product": ("换人物＋产品", ("person", "product")),
    "person_product_scene": ("换人物＋产品＋场景", ("person", "product", "scene")),
}
SLOT_LABELS = {"person": "人物", "product": "商品", "scene": "场景"}
AUDIO_CHOICES = ("clips", "original_music", "mute")
# 12-13: ``voiceover`` (video_replica) speaks each segment's planned line with the
# site voice instead of keeping the clips' own invented sound.
VOICEOVER = "voiceover"
# A spoken line longer than its segment is sped up at most this much.
VOICE_MAX_TEMPO = 1.3


def _remake_slots(ref: dict[str, Any]) -> tuple[str, ...]:
    if ref.get("kind_id") == VIDEO_REPLICA_MODE:
        return tuple(slot for slot in SLOT_LABELS if slot in (ref.get("slots") or ()))
    return REMAKE_KINDS.get(str(ref.get("kind_id")), REMAKE_KINDS["product"])[1]


def shot_rows(session: Session, project_id: str) -> list[EcomVideoShotRecord]:
    return list(
        session.scalars(
            select(EcomVideoShotRecord)
            .where(EcomVideoShotRecord.project_id == project_id)
            .order_by(EcomVideoShotRecord.position, EcomVideoShotRecord.id)
        ).all()
    )


def model_seconds(model: str) -> tuple[int, ...]:
    spec = provider.VIDEO_MODEL_IDS.get(model)
    return tuple(sorted(spec.seconds)) if spec else (5,)


def generation_seconds(length: float, allowed: tuple[int, ...]) -> int:
    """The shortest allowed length that covers ``length`` (the clip is trimmed)."""
    for value in allowed:
        if value >= length - 0.05:
            return value
    return allowed[-1]


# ------------------------------------------------------------------ 归段


def group_shots(
    shots: list[dict[str, Any]],
    allowed: tuple[int, ...],
    *,
    merge_below: float = 1.5,
) -> list[dict[str, Any]]:
    """Reference shots → generation segments that fit the model's lengths.

    Short-clip models (≤ 10 s) keep one segment per reference shot (a shot
    shorter than the model's minimum is generated at the minimum and trimmed)
    and only fold shots under ``merge_below`` seconds into the next; long
    one-shot models (Muse 15/30/60 秒) pack consecutive shots up to their length.
    A shot longer than the maximum is split into equal parts. Each segment keeps
    its source shot indexes and the exact reference span it replaces.
    """
    low, high = allowed[0], allowed[-1]
    pack = low > 10  # 只有长段模型
    floor = low if pack else min(low, merge_below)
    segments: list[dict[str, Any]] = []
    current: list[dict[str, Any]] = []

    def flush() -> None:
        if current:
            segments.append(
                {
                    "sources": [s["index"] for s in current],
                    "start": current[0]["start"],
                    "end": current[-1]["end"],
                }
            )
            current.clear()

    for shot in shots:
        length = shot["end"] - shot["start"]
        if length > high + 0.05:
            flush()
            parts = math.ceil(length / high)
            for part in range(parts):
                segments.append(
                    {
                        "sources": [shot["index"]],
                        "start": round(shot["start"] + length * part / parts, 2),
                        "end": round(shot["start"] + length * (part + 1) / parts, 2),
                        "part": part + 1,
                        "parts": parts,
                    }
                )
            continue
        span = (current[-1]["end"] - current[0]["start"]) if current else 0.0
        if current and span + length > high + 0.05:
            flush()
        current.append(shot)
        span = current[-1]["end"] - current[0]["start"]
        if not pack and span >= floor - 0.05:
            flush()
    flush()
    # 末尾太短的一段：能并进前一段就并
    if len(segments) >= 2 and "part" not in segments[-1] and "part" not in segments[-2]:
        last, prev = segments[-1], segments[-2]
        if last["end"] - last["start"] < floor and last["end"] - prev["start"] <= high:
            prev["sources"] += last["sources"]
            prev["end"] = last["end"]
            segments.pop()
    for segment in segments:
        segment["length"] = round(segment["end"] - segment["start"], 2)
        segment["seconds"] = generation_seconds(segment["length"], allowed)
    return segments


def scale_segments(segments: list[dict[str, Any]], factor: float) -> None:
    """Fit the film to the length the user asked for: each segment's play time."""
    for segment in segments:
        segment["target"] = round(max(1.0, segment["length"] * factor), 2)


# ------------------------------------------------------------------ 等拆解


def wait_for_analysis(
    factory: sessionmaker[Session], settings: Settings, analysis_id: str
) -> dict[str, Any]:
    """The ready breakdown; runs it here if nobody has started it yet."""
    deadline = time.monotonic() + ANALYSIS_WAIT
    while True:
        with factory() as session:
            row = session.get(EcomRefAnalysisRecord, analysis_id)
            if row is None:
                raise EcomVideoError("ECOM_REF_NOT_FOUND", "对标视频已被删除。")
            status, result, error = row.status, dict(row.result or {}), row.error
        if status == "ready":
            return result
        if status == "failed":
            raise EcomVideoError(
                "ECOM_REF_ANALYSIS_FAILED", error or "对标视频拆解失败。"
            )
        if status == "queued":
            analyze.run_analysis(factory, settings, analysis_id)
            continue
        if time.monotonic() > deadline:
            raise EcomVideoError(
                "ECOM_REF_ANALYSIS_TIMEOUT", "对标视频拆解太久，请重试。"
            )
        time.sleep(3)


def _fail_plan(factory: sessionmaker[Session], project_id: str, message: str) -> None:
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is not None:
            project.plan_status, project.plan_error = "failed", message
            session.commit()


# 这些错误时少带图再问一次：模型拒图，或上游扛不住大请求（502 / 超时）
FEWER_PICTURES_ON = frozenset({"ECOM_VIDEO_LLM_REJECTED", "ECOM_VIDEO_LLM_UNAVAILABLE"})


def chat_with_fewer_pictures(
    settings: Settings, system: str, attempts: list[tuple[str, list[Path]]]
) -> str:
    """Ask with the first (text, pictures); when the model refuses the request,
    ask again with the next one, which carries fewer pictures (12-13).

    The provider's image check can refuse a harmless reference frame (prod 12-13:
    the same two frames refused in analysis and in both plan attempts). The
    shot listing already describes every segment in words, so a plan without the
    refused pictures is still a plan. An upstream that fails or times out on the
    large request (ooapi 502 / read timeout on 10+ pictures, dev 12-13) gets the
    same smaller request.
    """
    for position, (text, images) in enumerate(attempts):
        try:
            return provider.chat(settings, system, text, images)
        except EcomVideoError as exc:
            if exc.code not in FEWER_PICTURES_ON or position == len(attempts) - 1:
                raise
            logger.warning(
                "ecom ref plan %s with %s pictures; asking with %s",
                exc.code,
                len(images),
                len(attempts[position + 1][1]),
            )
    raise EcomVideoError("ECOM_VIDEO_LLM_REJECTED", "AI 没有接受这次请求。")


def _shot_note(shot: dict[str, Any]) -> str:
    bits = [
        f"{shot['start']:.1f}–{shot['end']:.1f} 秒",
        "·".join(x for x in (shot.get("scale"), shot.get("camera")) if x),
        f"{shot.get('subject') or ''}：{shot.get('action') or ''}".strip("："),
    ]
    return "｜".join(b for b in bits if b)[:300]


def _copy_ref_frames(
    settings: Settings,
    analysis_id: str,
    project_dir: Path,
    shots: list[dict[str, Any]],
    segments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Copy each segment's reference key frame next to the project's files."""
    source = analyze.ref_dir(settings, analysis_id)
    listing = []
    for position, segment in enumerate(segments):
        first = shots[segment["sources"][0]]
        name = f"ref-{position + 1:02d}.jpg"
        try:
            shutil.copyfile(source / first["frame"], project_dir / name)
        except OSError:
            name = ""
        listing.append(
            {"start": segment["start"], "end": segment["end"], "frame": name}
        )
    return listing


# ------------------------------------------------------------------ 爆款复刻

MAP_SYSTEM = (
    "你是电商短视频导演，把一条对标带货视频「换成用户的商品」重新拍。用户给你：商品"
    "图、对标视频按段归好的逐镜拆解（每段的关键帧按顺序附在商品图后面）、创作需求。"
    "逐段写映射，只输出一个 JSON 对象，不要解释。\n"
    "硬性要求：\n"
    "1. 商品必须是用户图片里的那一件：外形、颜色、材质、图案、文字标识都不改，不编造"
    "商品没有的功能、认证、数据、价格和促销。\n"
    "2. 保留对标的拍法：景别、运镜、节奏、镜头作用、动作触发点；把对标里的商品换成用户"
    "的商品，对标里的人物换成虚构的同类人物（只写身份，不写长相），不出现对标的品牌、"
    "Logo 和画面文字。对标里有而用户商品不适用的动作，换成同样作用的合理动作。\n"
    "3. keep：这一段保留对标的什么（20–40 字）；"
    "change：换成用户商品后怎么拍（20–60 字）。\n"
    "4. image_prompt：这一段的静态首帧，主体、场景、构图、景别、光线，60–140 字，写明"
    "「商品与参考图完全一致，包装原有图文保持原样」，不额外添加文字、字幕、水印。\n"
    "5. video_prompt：这一段怎么动，从首帧出发「起点 → 一个动作 → 相机运动与光线 → 结束"
    "停稳」，40–110 字；段落时长 10 秒及以上时按时间线写节拍"
    "（「0–4 秒：…；4–9 秒：…」）。\n"
    "6. line：这一段的台词，按对标这一段台词的作用和长度改写成用户商品的文案，不照抄"
    "原句，只用用户给的事实；对标这一段没有台词就留空。中文每秒不超过 4.5 个字。\n"
    "7. caption：可选花字，12 字以内，可以为空。\n"
    "8. 市场是中国大陆时用自然的简体中文口语。\n"
    'JSON：{"style":"整片统一的视觉风格（一句话）","notes":["需要用户补充或确认的事"],'
    '"shots":[{"role":"","keep":"","change":"","image_prompt":"","video_prompt":"",'
    '"line":"","caption":""}]}'
)


def _segment_listing(
    shots: list[dict[str, Any]], segments: list[dict[str, Any]]
) -> str:
    lines = []
    for position, segment in enumerate(segments):
        parts = []
        for index in segment["sources"]:
            shot = shots[index]
            parts.append(
                f"[{shot.get('role') or '镜头'}] {shot.get('scale', '')}·"
                f"{shot.get('camera', '')}｜{shot.get('subject', '')}："
                f"{shot.get('action', '')}｜{shot.get('scene', '')}"
                f"｜台词：{shot.get('speech') or '无'}"
                f"｜花字：{shot.get('onscreen_text') or '无'}"
            )
        split = (
            f"（原镜头第 {segment['part']}/{segment['parts']} 部分）"
            if "part" in segment
            else ""
        )
        lines.append(
            f"第{position + 1}段（播放 {segment['target']:.1f} 秒，生成 "
            f"{segment['seconds']} 秒）{split}：" + " ／ ".join(parts)
        )
    return "\n".join(lines)


def build_replicate(
    settings: Settings,
    project: EcomVideoProjectRecord,
    directory: Path,
    result: dict[str, Any],
) -> dict[str, Any]:
    options = project.settings or {}
    ref = options.get("ref") or {}
    shots = result.get("shots") or []
    if not shots:
        raise EcomVideoError("ECOM_REF_EMPTY", "对标视频没有拆出镜头。")
    allowed = model_seconds(str(options.get("video_model") or ""))
    segments = group_shots(shots, allowed)
    duration = float(result.get("duration") or segments[-1]["end"])
    wanted = float(ref.get("seconds") or 0) or duration
    scale_segments(segments, max(0.3, min(1.5, wanted / max(1.0, duration))))
    product = project.product or {}
    market = "中国大陆" if ref.get("market") == "cn" else "不限"
    text = (
        f"创作需求：{product.get('info') or '（未填）'}\n"
        f"目标市场：{market}；画幅：{options.get('aspect', '9:16')}；"
        f"成片约 {sum(s['target'] for s in segments):.0f} 秒，共 {len(segments)} 段。\n"
        f"对标整片结构：{result.get('summary') or '（无）'}；开头手法："
        f"{'；'.join(result.get('hooks') or []) or '（无）'}\n\n"
        f"{_segment_listing(shots, segments)}\n\n"
        f"shots 数组必须正好 {len(segments)} 项，与上面的段一一对应。"
    )
    product_images = [
        directory / name for name in (project.files or {}).get("product_images", [])
    ][:3]
    source = analyze.ref_dir(settings, str(ref.get("analysis_id")))
    frames = [source / shots[s["sources"][0]]["frame"] for s in segments][:12]
    answer = chat_with_fewer_pictures(
        settings,
        MAP_SYSTEM,
        [
            (text, product_images + frames),
            (
                text + "\n\n（这次只附商品图，对标各段看上面的文字拆解。）",
                product_images,
            ),
            (text + "\n\n（这次没有附图，按上面的文字拆解和创作需求写。）", []),
        ],
    )
    plan = provider.parse_json(answer)
    raw = [s for s in plan.get("shots") or [] if isinstance(s, dict)]
    if not raw:
        raise EcomVideoError("ECOM_VIDEO_LLM_INVALID", "AI 没有给出映射，请重试。")
    rows = []
    for position, segment in enumerate(segments):
        item = raw[position] if position < len(raw) else raw[-1]
        first = shots[segment["sources"][0]]
        rows.append(
            {
                "segment": segment,
                "role": str(item.get("role") or first.get("role") or "")[:40],
                "keep": str(item.get("keep") or "").strip()[:200],
                "change": str(item.get("change") or "").strip()[:300],
                "image_prompt": str(item.get("image_prompt") or "").strip()[:1500],
                "video_prompt": str(item.get("video_prompt") or "").strip()[:1500],
                "line": str(item.get("line") or "").strip()[:300],
                "caption": str(item.get("caption") or "").strip()[:60],
                "note": " ／ ".join(_shot_note(shots[i]) for i in segment["sources"]),
            }
        )
    notes = [
        str(n).strip()[:120]
        for n in (plan.get("notes") or [])[:3]
        if isinstance(n, (str, int, float)) and str(n).strip()
    ]
    return {"rows": rows, "style": str(plan.get("style") or "")[:300], "notes": notes}


def _write_plan(
    factory: sessionmaker[Session],
    settings: Settings,
    project_id: str,
    rows: list[dict[str, Any]],
    analysis_extra: dict[str, Any],
    shots: list[dict[str, Any]],
) -> None:
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            return
        directory = pipeline.project_dir(settings, project_id)
        options = project.settings or {}
        ref = options.get("ref") or {}
        model = str(options.get("video_model") or provider.default_video_model())
        for old in shot_rows(session, project_id):
            session.delete(old)
        mapping = []
        for position, row in enumerate(rows):
            shot_id = str(uuid4())
            segment = row["segment"]
            session.add(
                EcomVideoShotRecord(
                    id=shot_id,
                    project_id=project_id,
                    position=position,
                    role=row.get("role", "")[:40],
                    seconds=int(segment["seconds"]),
                    reference_note=row.get("note") or "对标镜头",
                    image_prompt=row.get("image_prompt", ""),
                    video_prompt=row.get("video_prompt", ""),
                    caption=row.get("caption", "")[:60],
                    video_model=model,
                )
            )
            mapping.append(
                {
                    "shot_id": shot_id,
                    "sources": segment["sources"],
                    "start": segment["start"],
                    "end": segment["end"],
                    "target": segment.get("target", segment["length"]),
                    "part": segment.get("part"),
                    "parts": segment.get("parts"),
                    "keep": row.get("keep", ""),
                    "change": row.get("change", ""),
                    "line": row.get("line", ""),
                    "first_frame": row.get("first_frame"),
                }
            )
        project.analysis = {
            **analysis_extra,
            "segments": _copy_ref_frames(
                settings,
                str(ref.get("analysis_id")),
                directory,
                shots,
                [r["segment"] for r in rows],
            ),
            "ref_map": mapping,
        }
        project.plan_status, project.plan_error = "planned", None
        project.final_status, project.final_file = "idle", None
        session.commit()


def run_replicate_plan(
    factory: sessionmaker[Session], settings: Settings, project_id: str
) -> None:
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            return
        analysis_id = str(
            ((project.settings or {}).get("ref") or {}).get("analysis_id")
        )
    try:
        result = wait_for_analysis(factory, settings, analysis_id)
        with factory() as session:
            project = session.get(EcomVideoProjectRecord, project_id)
            if project is None:
                return
            project.plan_started_at = analyze.now()  # 拆解等待不算进规划超时
            session.commit()
            session.expunge(project)
        plan = build_replicate(
            settings, project, pipeline.project_dir(settings, project_id), result
        )
    except EcomVideoError as exc:
        _fail_plan(factory, project_id, exc.message)
        return
    except Exception:
        logger.exception("ecom ref replicate plan failed project=%s", project_id)
        _fail_plan(factory, project_id, "映射失败，请重试。")
        return
    _write_plan(
        factory,
        settings,
        project_id,
        plan["rows"],
        {"style": plan["style"], "notes": plan["notes"]},
        result.get("shots") or [],
    )


# ------------------------------------------------------------------ 参考同款重拍

# 12-13: the video_replica planner. Its first version dropped the remake rules,
# so plans asked the image and video models to draw Chinese captions (garbled),
# packed several cuts into one clip (the model drifted back to the original
# product) and wrote no voice-over (the clips' own invented sound was used).
REPLICA_SYSTEM = (
    "你是极光的视频改编助手：把一条原片逐段换成用户的素材重拍，镜头作用、构图、节奏"
    "照旧。用户给你：每段的拆解（段落时长、景别、动作）、素材角色、改编要求和卖点、"
    "参考图片。按段落顺序逐段写三样东西，只输出一个 JSON 对象。\n"
    "edit：给生图模型的首帧改图说明（中文 40–150 字）。图1 是这一段的原画面，写清把"
    "图1 里的哪个东西换成哪张参考图，换完后的位置、大小、手的动作与原画面一致。原片"
    "里所有别的商品、包装盒、软管、瓶罐和品牌标识都要换成用户的商品或直接移除，画面里"
    "只能出现用户的那一件商品；原画面的字幕、花字、贴纸、水印、角标和提示文字全部去掉，"
    "不添加任何文字。\n"
    "motion：给视频模型的动作说明（中文 40–110 字）。从首帧出发只写一个连贯动作和"
    "运镜，结尾停在哪；不切换场景、不跳到别的画面，不写字幕、花字和任何文字，人物不说"
    "话、不对口型。\n"
    "line：这一段的口播台词，由配音念出并配字幕。按改编要求里的卖点写，只用用户给的"
    "事实，不编造功效、认证、数据和价格；口语、自然、连贯，整片像一个人在讲。配音要"
    "基本铺满这一段：字数约为「段落秒数 × 4.5」，不少于「段落秒数 × 4」，不超过"
    "「段落秒数 × 5」（例如 10 秒的段写 40–50 个字，2 秒的段写 8–10 个字）；段落"
    "不到 1 秒可以留空。\n"
    "不写人物长相，不出现原片的品牌名和商品名。\n"
    'JSON：{"summary":"给创作者的方案摘要（60 字内）",'
    '"shots":[{"edit":"","motion":"","line":""}]}，shots 与输入段落一一对应。'
)

REMAKE_SYSTEM = (
    "你在做「参考同款重拍」：把一条参考视频的每个镜头，换成用户提供的{targets}重新拍，"
    "场景、构图、动作和节奏照旧。用户给你：每段的拆解（首帧按顺序附在最后）、要换的"
    "内容、补充说明。逐段写两样东西，只输出一个 JSON 对象。\n"
    "edit：给生图模型的改图说明（中文 40–120 字）：图1 是这一段的原画面，具体说要把"
    "图1 里的哪个东西换成用户的哪张图（用「人物图」「商品图」「场景图」指代），换完"
    "后它的位置、大小、姿势、手的动作怎样与原画面一致；画面里原有的字幕、花字、贴纸、"
    "水印、Logo 全部去掉。这一段画面里没有要换的东西（比如空镜）就写怎么只去掉文字。\n"
    "motion：给视频模型的动作描述（中文 40–110 字），从首帧出发写这一段里主体做了什么、"
    "相机怎么动、结尾停在哪；不写台词，人物闭口或自然表情，不对口型。\n"
    "不要写人物长相、原品牌和原商品名。\n"
    'JSON：{{"shots":[{{"edit":"","motion":""}}]}}'
)


def build_remake(
    settings: Settings,
    project: EcomVideoProjectRecord,
    directory: Path,
    result: dict[str, Any],
) -> dict[str, Any]:
    options = project.settings or {}
    ref = options.get("ref") or {}
    slots = _remake_slots(ref)
    workbench = project.mode == VIDEO_REPLICA_MODE
    audio = replica_audio(ref)
    sentences = source_sentences(result)
    shots = result.get("shots") or []
    if not shots:
        raise EcomVideoError("ECOM_REF_EMPTY", "参考视频没有拆出镜头。")
    allowed = model_seconds(str(options.get("video_model") or ""))
    # 重拍按原片镜头一镜一段（短于模型最短时长的生成后裁掉），过长的拆段
    segments = group_shots(shots, allowed, merge_below=0.9)
    for segment in segments:
        segment["seconds"] = generation_seconds(segment["length"], allowed)
        segment["target"] = segment["length"]
    source = analyze.ref_dir(settings, str(ref.get("analysis_id")))
    video = source / str(ref.get("video_file"))
    firsts: list[Path] = []
    for position, segment in enumerate(segments):
        name = f"orig-{position + 1:02d}.jpg"
        first = shots[segment["sources"][0]]
        if segment.get("part", 1) == 1 and (source / first["first_frame"]).is_file():
            shutil.copyfile(source / first["first_frame"], directory / name)
        elif not analyze._frame(
            settings, video, segment["start"] + 0.05, directory / name, 1280
        ):
            raise EcomVideoError(
                "ECOM_REF_VIDEO_UNREADABLE", "参考视频的画面取不出来。"
            )
        segment["first_frame"] = name
        firsts.append(directory / name)
    listing = "\n".join(
        f"第{i + 1}段（{s['length']:.1f} 秒）："
        + " ／ ".join(
            f"{shots[k].get('scale', '')}·{shots[k].get('camera', '')}｜"
            f"{shots[k].get('subject', '')}：{shots[k].get('action', '')}｜"
            f"{shots[k].get('scene', '')}｜"
            f"花字：{shots[k].get('onscreen_text') or '无'}"
            for k in s["sources"]
        )
        for i, s in enumerate(segments)
    )
    targets = "、".join(SLOT_LABELS[s] for s in slots) or "按改编要求调整画面"
    text = (
        f"要换的内容：{targets}。\n"
        f"补充说明：{(project.product or {}).get('extra') or '无'}\n\n"
        f"{listing}\n\nshots 数组必须正好 {len(segments)} 项。"
    )
    system = REMAKE_SYSTEM.format(targets=targets)
    images = firsts[:12]
    materials: list[tuple[str, Path]] = []
    roles = ""
    if workbench:
        system = REPLICA_SYSTEM
        materials = [
            (slot, directory / project.files[f"{slot}_image"]) for slot in slots
        ]
        images = [path for _, path in materials] + firsts[: 12 - len(materials)]
        if materials:
            roles = "、".join(
                f"图片 {i} 是{SLOT_LABELS[slot]}参考"
                for i, (slot, _) in enumerate(materials, 1)
            )
            text += f"\n{roles}。之后的图片按时间顺序展示原片各段首帧。"
    frames_note = "之后的图片按时间顺序展示原片各段首帧。"
    attempts = [(text, images)]
    if materials:
        attempts.append(
            (
                text.replace(frames_note, "")
                + "\n（这次只附素材图，原片各段看上面的文字拆解。）",
                [path for _, path in materials],
            )
        )
    attempts.append(
        (
            text.replace(f"\n{roles}。{frames_note}", "")
            + "\n（这次没有附图，按上面的文字拆解和改编要求写。）",
            [],
        )
    )
    plan = provider.parse_json(chat_with_fewer_pictures(settings, system, attempts))
    raw = [s for s in plan.get("shots") or [] if isinstance(s, dict)]
    if not raw or (workbench and len(raw) != len(segments)):
        raise EcomVideoError("ECOM_VIDEO_LLM_INVALID", "AI 没有给出重拍说明，请重试。")
    rows = []
    for position, segment in enumerate(segments):
        item = raw[position] if position < len(raw) else raw[-1]
        first = shots[segment["sources"][0]]
        motion = str(item.get("motion") or "").strip() or (
            f"{first.get('action') or '主体保持动作'}，"
            f"{first.get('camera') or '固定机位'}。"
        )
        row = {
            "segment": segment,
            "role": str(first.get("role") or "")[:40],
            "image_prompt": str(item.get("edit") or "").strip()[:1500],
            "video_prompt": motion[:1500],
            "note": _shot_note(first),
            "first_frame": segment["first_frame"],
        }
        if workbench:
            if audio == SOURCE_AUDIO:
                row["line"] = segment_speech(
                    sentences, float(segment["start"]), float(segment["end"])
                )
            elif audio == CLIPS_AUDIO:
                row["line"] = ""
            else:
                row["line"] = voice_line(item.get("line"), segment["target"])
        rows.append(row)
    if workbench and audio not in {SOURCE_AUDIO, CLIPS_AUDIO}:
        fill_lines(settings, rows, text)
    return {"rows": rows, "summary": str(plan.get("summary") or "").strip()[:1000]}


# 配音口播一秒最多念几个字。提示词要每秒约 4.5 字；配音按 1.0 倍语速每秒约
# 念 5.3 字（12-13 dev 实测：1.2 倍时约 6.4 字/秒，每段结尾空 4–5 秒），
# 超出一点由配音小幅加快放进去。
LINE_CHARS_PER_SECOND = 5.2
# 复刻配音的语速档：比口播带货的默认 1.2 慢，让台词铺满原片的镜头时长
VOICE_SPEED = 1.0


LINE_FILL = 4.5  # 台词目标：每秒约几个字
LINE_SHORT = 0.8  # 不到目标字数的这个比例算偏短，单独扩写一次

LINE_FILL_SYSTEM = (
    "你是短视频口播改写助手。下面几段口播台词偏短，配音念完后画面会空着。按给定的字数"
    "范围逐段扩写：保留原意和语气，只用卖点资料里的事实补充，不编造功效、认证、数据"
    "和价格，不出现原片品牌名；口语、自然，和前后段连贯。"
    "按下面的格式输出一个 JSON 对象，不要输出别的文字："
    '{"lines":[{"index":段号,"line":"扩写后的台词"}]}'
)


def fill_lines(settings: Settings, rows: list[dict[str, Any]], brief: str) -> None:
    """Rewrite lines well short of their segment once, at a stated length.

    The planner writes about 3.5 characters a second when asked for 4.5 (dev
    12-13), leaving seconds of silence at each segment end. A failed rewrite
    keeps the planned lines.
    """
    wanted = []
    for index, row in enumerate(rows):
        seconds = float(row["segment"]["target"])
        line = str(row.get("line") or "")
        goal = math.floor(seconds * LINE_FILL)
        if seconds >= 2.5 and line and len(line) < goal * LINE_SHORT:
            top = math.floor(seconds * LINE_CHARS_PER_SECOND)
            wanted.append((index, line, max(len(line) + 1, goal - 3), top))
    if not wanted:
        return
    listing = "\n".join(
        f"第{index + 1}段：现在 {len(line)} 字，扩写到 {low}–{high} 字。原句：{line}"
        for index, line, low, high in wanted
    )
    whole = "\n".join(
        f"第{i + 1}段：{row.get('line') or '（空）'}" for i, row in enumerate(rows)
    )
    try:
        answer = provider.parse_json(
            provider.chat(
                settings,
                LINE_FILL_SYSTEM,
                f"卖点资料与改编要求：\n{brief[:3000]}\n\n整片台词：\n{whole}\n\n"
                f"要扩写的段：\n{listing}",
                timeout=120,
            )
        )
    except Exception as exc:  # noqa: BLE001 - keep the planned lines
        logger.warning(
            "ecom replica line fill skipped: %s",
            getattr(exc, "code", type(exc).__name__),
        )
        return
    for item in answer.get("lines") or []:
        if not isinstance(item, dict):
            continue
        try:
            index = int(item.get("index") or 0) - 1
        except (TypeError, ValueError):
            continue
        if not 0 <= index < len(rows):
            continue
        line = voice_line(item.get("line"), rows[index]["segment"]["target"])
        if len(line) > len(str(rows[index].get("line") or "")):
            rows[index]["line"] = line


# 12-16：复刻成片里听到的话、字幕和方案里的台词必须是同一套。「保留原片声音」
# 听到的是原片原话，字幕和台词也用原话（按原片时间）；「成片片段原声」是视频模型
# 自己出的声，没有可信的字，不配字幕；「AI 配音口播」念的就是台词。
SOURCE_AUDIO = "source"
CLIPS_AUDIO = "clips"


def replica_audio(ref: dict[str, Any]) -> str:
    """The sound a video_replica version was planned with (old drafts: voice-over)."""
    return str(ref.get("audio") or VOICEOVER)


def source_sentences(result: dict[str, Any] | None) -> list[tuple[float, float, str]]:
    """The original video's timed sentences, from its reference analysis."""
    rows: list[tuple[float, float, str]] = []
    for item in (result or {}).get("sentences") or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        try:
            start, end = float(item["start"]), float(item["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if text and end > start:
            rows.append((start, end, text))
    return rows


def segment_speech(
    sentences: list[tuple[float, float, str]], start: float, end: float
) -> str:
    """What the original says inside one segment (a sentence goes where its middle is)."""
    return "".join(
        text for a, b, text in sentences if start <= (a + b) / 2 < end
    )[:300]


def heard_lines(
    audio: str,
    lines: list[tuple[float, float, str]],
    sentences: list[tuple[float, float, str]],
    total: float,
) -> list[tuple[float, float, str]]:
    """The caption lines of a replica film: exactly the words that are heard."""
    if audio == SOURCE_AUDIO:
        # 原片声音从成片 0 秒铺起，字幕就按原片每句的时间
        return [(a, min(b, total), text) for a, b, text in sentences if a < total]
    if audio == CLIPS_AUDIO:
        return []
    return lines


def voice_line(raw: Any, seconds: float) -> str:
    """The planned voice-over line of one segment, cut to what fits its time.

    Too long a line is cut at the last clause mark that fits (else at the
    limit): the voice must end inside its segment or it runs into the next.
    """
    text = re.sub(r"\s+", "", str(raw or ""))
    limit = max(0, math.floor(seconds * LINE_CHARS_PER_SECOND))
    if limit < 2:
        return ""
    if len(text) <= limit:
        return text
    head = text[:limit]
    cut = max(head.rfind(mark) for mark in "，。！？；、,.!?;")
    return (head[:cut] if cut >= limit // 2 else head).rstrip("，、,;；")


def run_remake_plan(
    factory: sessionmaker[Session], settings: Settings, project_id: str
) -> None:
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            return
        analysis_id = str(
            ((project.settings or {}).get("ref") or {}).get("analysis_id")
        )
    try:
        result = wait_for_analysis(factory, settings, analysis_id)
        with factory() as session:
            project = session.get(EcomVideoProjectRecord, project_id)
            if project is None:
                return
            project.plan_started_at = analyze.now()
            session.commit()
            session.expunge(project)
        plan = build_remake(
            settings, project, pipeline.project_dir(settings, project_id), result
        )
    except EcomVideoError as exc:
        _fail_plan(factory, project_id, exc.message)
        return
    except Exception:
        logger.exception("ecom ref remake plan failed project=%s", project_id)
        _fail_plan(factory, project_id, "重拍规划失败，请重试。")
        return
    _write_plan(
        factory,
        settings,
        project_id,
        plan["rows"],
        {"summary": plan["summary"]},
        result.get("shots") or [],
    )
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        auto = bool(project and ((project.settings or {}).get("ref") or {}).get("auto"))
    if auto:
        run_remake_frames(factory, settings, project_id, start_videos=True)


def _remake_prompt(edit: str, slots: tuple[str, ...], with_anchor: bool) -> str:
    order = ["图1 是原视频画面"]
    for number, slot in enumerate(slots, start=2):
        order.append(f"图{number} 是用户的{SLOT_LABELS[slot]}图")
    if with_anchor:
        order.append(
            f"图{len(slots) + 2} 是同一条视频里已经改好的第一个镜头，"
            "人物和商品以它为准保持一致"
        )
    return (
        "；".join(order)
        + f"。\n{edit}\n"
        + "要求：除了被替换的内容，构图、景别、机位、姿势、手部动作、光线、"
        "背景都与图1 保持一致；替换进来的商品外形、颜色、材质、图案和包装文字与用户的"
        "商品图完全一致；人物与用户的人物图是同一个人；去掉原画面上的字幕、花字、贴纸、"
        "水印和 Logo，不额外添加任何文字；写实摄影质感。"
    )


def _replicate_prompt(
    shot: EcomVideoShotRecord, style: str, aspect: str, products: int, with_anchor: bool
) -> str:
    order = [
        f"前 {products} 张是用户的商品图" if products > 1 else "图1 是用户的商品图"
    ]
    if with_anchor:
        order.append(
            f"图{products + 1} 是同一条视频第一个镜头的分镜图，只用来保持出镜人物一致"
            "（同一个人：脸型、五官、发型、肤色、体型、服装都相同），"
            "构图、景别、场景按本镜描述来，不要照搬它的画面"
        )
    return (
        "；".join(order)
        + f"。\n{shot.image_prompt}\n"
        + (f"整片统一风格：{style}\n" if style else "")
        + "要求：商品与商品图是同一件，外形、颜色、材质、图案和标识完全一致，"
        "包装上原有的文字逐字保持、清晰可读，看不清的字不要编造；"
        f"{'竖屏 9:16' if aspect == '9:16' else '横屏 16:9'} 构图，写实摄影质感；"
        "除包装原有图文外，不额外添加任何文字、字幕、水印。"
    )


def remake_frame(
    factory: sessionmaker[Session],
    settings: Settings,
    shot_id: str,
    *,
    start_video: bool = False,
) -> bool:
    """One shot's first frame, anchored on the project's first shot.

    Remake: edit the original frame with the user's images. Replicate: draw the
    storyboard image from the product images. In both, later shots also see the
    first shot's finished frame so the same person carries across shots.
    """
    with factory() as session:
        shot = session.get(EcomVideoShotRecord, shot_id)
        if shot is None or shot.image_status != "running":
            return False
        project = session.get(EcomVideoProjectRecord, shot.project_id)
        assert project is not None
        directory = pipeline.project_dir(settings, project.id)
        options = project.settings or {}
        ref = options.get("ref") or {}
        replicate = ref.get("kind") == "replicate"
        slots = _remake_slots(ref)
        workbench = project.mode == VIDEO_REPLICA_MODE
        files = project.files or {}
        aspect = options.get("aspect", "9:16")
        model = options.get("image_model") or provider.IMAGE_MODELS[0][0]
        anchor = None
        if (replicate or "person" in slots) and shot.position > 0:
            rows = shot_rows(session, project.id)
            first = rows[0] if rows else None
            if first is not None and first.image_status == "ready" and first.image_file:
                anchor = directory / first.image_file
        if replicate:
            original = None
            products = [directory / name for name in files.get("product_images", [])]
            references = products + ([anchor] if anchor is not None else [])
            style = (project.analysis or {}).get("style") or ""
            prompt = _replicate_prompt(
                shot, style, aspect, len(products), anchor is not None
            )
            prefix = "shot"
        else:
            mapping = {
                m["shot_id"]: m for m in (project.analysis or {}).get("ref_map") or []
            }
            original = directory / str(
                (mapping.get(shot_id) or {}).get("first_frame") or ""
            )
            references = [original] + [
                directory / files[f"{slot}_image"] for slot in slots
            ]
            if anchor is not None:
                references.append(anchor)
            prompt = _remake_prompt(shot.image_prompt, slots, anchor is not None)
            if workbench:
                roles = "；".join(
                    f"图{index} 是{SLOT_LABELS[slot]}参考"
                    for index, slot in enumerate(slots, 2)
                )
                prompt = (
                    f"图1是原片首帧。{roles}。{shot.image_prompt}"
                    "按本镜要求改动，保留要求中指定的构图、人物动作和镜头关系。"
                    + FRAME_RULES
                )
                if anchor is not None:
                    prompt += "最后一张图用于保持改编后人物的一致性。"
            prefix = "swap"
    name: str | None = None
    hosted: str | None = None
    error: str | None = None
    try:
        if original is not None and not original.is_file():
            raise EcomVideoError(
                "ECOM_REF_FRAME_MISSING", "原镜头画面丢失，请重新拆解。"
            )
        raw, hosted = provider.storyboard_image(
            settings, prompt, references, aspect, model
        )
        name = f"{prefix}-{shot_id[:8]}-{uuid4().hex[:6]}.jpg"
        pipeline.fit_frame(raw, aspect).save(directory / name, "JPEG", quality=92)
        if workbench and original is not None:
            product = (
                directory / files["product_image"]
                if "product" in slots and files.get("product_image")
                else None
            )
            problem = frame_problem(settings, directory / name, product)
            if problem:
                logger.warning(
                    "ecom replica frame redo shot=%s problem=%s", shot_id, problem
                )
                try:
                    again, again_hosted = provider.storyboard_image(
                        settings,
                        prompt + f"\n上一版的问题：{problem}。这次必须改掉。",
                        references,
                        aspect,
                        model,
                    )
                except EcomVideoError as exc:  # 重画没成：留第一版，不让这一镜失败
                    logger.warning("ecom replica frame redo failed: %s", exc.code)
                else:
                    (directory / name).unlink(missing_ok=True)
                    name = f"{prefix}-{shot_id[:8]}-{uuid4().hex[:6]}.jpg"
                    pipeline.fit_frame(again, aspect).save(
                        directory / name, "JPEG", quality=92
                    )
                    hosted = again_hosted
    except EcomVideoError as exc:
        error = exc.message
    except Exception:
        logger.exception("ecom ref frame failed shot=%s", shot_id)
        error = "出图失败，请重试。" if prefix == "shot" else "改帧失败，请重试。"
    with factory() as session:
        shot = session.get(EcomVideoShotRecord, shot_id)
        if shot is None:
            return False
        if error is not None or name is None:
            shot.image_status, shot.image_error = "failed", error
            if workbench:
                project_billing.after_change(
                    session, settings, shot.project_id, [shot.id]
                )
            session.commit()
            return False
        shot.image_file, shot.image_status, shot.image_error = name, "ready", None
        shot.image_url = hosted
        waiting = False
        if shot.video_status != "running":
            shot.video_status, shot.video_file = "idle", None
            if start_video and shot.video_prompt.strip():
                owner = session.get(EcomVideoProjectRecord, shot.project_id)
                if (
                    workbench
                    and owner is not None
                    and shot.id in pipeline.chained(owner)
                ):
                    # 接上一段：等上一段出片，由 release_chain 取它的尾帧再排队
                    shot.video_status, shot.video_error = "waiting", None
                    waiting = True
                else:
                    shot.video_status, shot.video_error = "running", None
                    shot.video_started_at = analyze.now()
                shot.video_task_id, shot.video_lease_until = None, None
        if workbench:
            project_billing.after_change(session, settings, shot.project_id, [shot.id])
        project_id = shot.project_id
        session.commit()
    if waiting:  # 上一段可能已经出好了
        pipeline.release_chain(factory, settings, project_id)
    return True


FRAME_RULES = (
    "画面里只能出现用户的那一件商品：原片里其他的商品、包装盒、软管、瓶罐和品牌标识"
    "全部换成用户的商品或直接移除。去掉原画面上的字幕、花字、贴纸、水印、角标和提示"
    "文字，不添加任何文字。写实摄影质感。"
)

FRAME_CHECK_SYSTEM = (
    "你检查一张改好的视频首帧。图1 是改好的首帧；有图2 时，图2 是用户的商品。只看两"
    "件事：1. 图1 里除了图2 这件商品（同款出现几支都算它），还有没有别的商品：别的护"
    "肤品、化妆品、包装盒、瓶罐、软管，或者带品牌字样的东西（没有图2 时跳过这一项）。"
    "花瓶、杂志、画、餐具、家具、绿植这类摆设不算商品；"
    "人物身上穿戴的衣服、鞋、帽子、首饰、发饰、包不算商品，"
    "除非它和用户商品是同一类（比如用户卖马甲，画面里另有一件别的马甲）。"
    "2. 图1 上有没有后期叠加的字幕、"
    "花字、水印或标签贴纸（商品包装本身印的字、杂志上印的画面不算）。"
    "按下面的格式输出一个 JSON 对象，不要输出别的文字："
    '{"other_products":false,"overlay_text":false,"what":"有问题时用一句话说清是什么、在哪"}'
)


def frame_problem(settings: Settings, frame: Path, product: Path | None) -> str:
    """What is wrong with an edited frame, or "" (also when the check fails).

    A check that cannot run never blocks the frame: the frame was already paid
    for, and the user can still redo it by hand.
    """
    try:
        answer = provider.parse_json(
            provider.chat(
                settings,
                FRAME_CHECK_SYSTEM,
                "检查这张首帧。",
                [frame] + ([product] if product is not None else []),
                timeout=120,
            )
        )
    except Exception as exc:  # noqa: BLE001 - a check never blocks the frame
        logger.warning(
            "ecom replica frame check skipped: %s",
            getattr(exc, "code", type(exc).__name__),
        )
        return ""
    bad = []
    if product is not None and answer.get("other_products") is True:
        bad.append("画面里还有别的商品或包装")
    if answer.get("overlay_text") is True:
        bad.append("画面上有字幕或叠加文字")
    if not bad:
        return ""
    what = str(answer.get("what") or "").strip()[:120]
    return "；".join(bad) + (f"（{what}）" if what else "")


CLIP_CHECK_SYSTEM = (
    "你检查一段商品视频里抽出的几帧。最后一张是用户的商品，前面几张是视频画面。只看两"
    "件事：1. 视频画面里除了这件商品（同款出现几支都算它），有没有别的商品：别的护肤"
    "品、化妆品、包装盒、瓶罐、软管，或者带别的品牌字样的东西。花瓶、杂志、画、餐具、"
    "家具、绿植这类摆设不算商品；"
    "人物身上穿戴的衣服、鞋、帽子、首饰、发饰、包不算商品，"
    "除非它和用户商品是同一类（比如用户卖马甲，画面里另有一件别的马甲）。"
    "2. 画面上有没有后期叠加的字幕、花字、水印（商品包装"
    "本身印的字、杂志上印的画面不算）。"
    "按下面的格式输出一个 JSON 对象，不要输出别的文字："
    '{"other_products":false,"overlay_text":false,"what":"有问题时用一句话说清是什么、在第几张"}'
)


def noref_mark(directory: Path, shot_id: str) -> Path:
    """A replica shot whose clip brought the original back (12-13 dev: the
    original tube and magazine from frame 0, though the first frame showed the
    user's product): its redo leaves out the original clip as reference video.
    The file holds the reason."""
    return directory / f"replica-noref-{shot_id[:8]}.txt"


def replica_clip_problem(
    settings: Settings,
    project: EcomVideoProjectRecord,
    shot_id: str,
    clip: Path,
) -> str:
    """What is wrong with a replica clip, or "" (also when the check fails).

    Looks at the head, middle and end of the part the film uses. Only projects
    with a product picture are checked; a check that cannot run passes.
    """
    if settings.ecom_video_mock:
        return ""
    ref = (project.settings or {}).get("ref") or {}
    files = project.files or {}
    directory = pipeline.project_dir(settings, project.id)
    if "product" not in _remake_slots(ref) or not files.get("product_image"):
        return ""
    product = directory / files["product_image"]
    if not product.is_file():
        return ""
    mapping: dict[str, Any] = next(
        (
            item
            for item in (project.analysis or {}).get("ref_map", [])
            if item.get("shot_id") == shot_id
        ),
        {},
    )
    seconds = float(mapping.get("target") or 0) or 5.0
    from . import ecom_talk_flow  # noqa: PLC0415 - talk flow imports the pipeline

    with tempfile.TemporaryDirectory(prefix="replica-clip-") as folder:
        frames = ecom_talk_flow.clip_frames(settings, clip, seconds, Path(folder))
        if not frames:
            return ""
        try:
            answer = provider.parse_json(
                provider.chat(
                    settings,
                    CLIP_CHECK_SYSTEM,
                    "检查这段视频的画面。",
                    [*frames, product],
                    timeout=120,
                )
            )
        except Exception as exc:  # noqa: BLE001 - a check never blocks the clip
            logger.warning(
                "ecom replica clip check skipped: %s",
                getattr(exc, "code", type(exc).__name__),
            )
            return ""
    bad = []
    if answer.get("other_products") is True:
        bad.append("视频里出现了别的商品或包装")
    if answer.get("overlay_text") is True:
        bad.append("视频画面上有字幕或叠加文字")
    if not bad:
        return ""
    what = str(answer.get("what") or "").strip()[:120]
    return "；".join(bad) + (f"（{what}）" if what else "")


def run_remake_frames(
    factory: sessionmaker[Session],
    settings: Settings,
    project_id: str,
    *,
    start_videos: bool = False,
    shot_ids: list[str] | None = None,
) -> None:
    """Edit first frames: the first shot alone, then the rest in parallel.

    The first finished frame becomes an extra reference for the others (when a
    person is swapped, and always for replicate), so the same person carries
    across shots.
    """
    with factory() as session:
        rows = shot_rows(session, project_id)
        wanted = [
            r
            for r in rows
            if (shot_ids is None or r.id in shot_ids) and r.image_status != "ready"
        ]
        for row in wanted:
            row.image_status, row.image_error = "running", None
            row.image_started_at = analyze.now()
        session.commit()
        ids = [r.id for r in wanted]
        first_id = rows[0].id if rows else None
    if not ids:
        return
    if first_id in ids:
        remake_frame(factory, settings, first_id, start_video=start_videos)
        ids.remove(first_id)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(
            pool.map(
                lambda shot_id: remake_frame(
                    factory, settings, shot_id, start_video=start_videos
                ),
                ids,
            )
        )


# ------------------------------------------------------------------ 字幕与合成

FONT_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc",
)


@lru_cache(maxsize=1)
def caption_font() -> str | None:
    for path in FONT_CANDIDATES:
        if Path(path).is_file():
            return path
    try:
        found = (
            subprocess.run(
                ["fc-list", ":lang=zh", "file"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            .stdout.split(":")[0]
            .strip()
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return found or None


_BREAK = re.compile(r"(?<=[，,。！？!?；;、：:])")
_STRIP = "，,。！？!?；;、：: "


def caption_pages(line: str, limit: int = 14) -> list[str]:
    """Split one line into on-screen pages: at punctuation first, then by length."""
    pages: list[str] = []
    for clause in _BREAK.split(line.strip()):
        clause = clause.strip()
        while len(clause) > limit:
            pages.append(clause[:limit])
            clause = clause[limit:]
        if clause:
            if (
                pages
                and len(pages[-1]) + len(clause) <= limit
                and pages[-1][-1:] in "、"
            ):
                pages[-1] += clause
            else:
                pages.append(clause)
    return [p.strip(_STRIP) or p for p in pages if p.strip(_STRIP)]


def caption_timeline(
    lines: list[tuple[float, float, str]], limit: int = 14
) -> list[tuple[float, float, str]]:
    """``(start, end, line)`` per shot → ``(start, end, page)``, timed by characters.

    The rewritten line of each shot is shown inside that shot; pages share its
    time by their length, with a short lead-in and lead-out so a page never
    crosses a cut.
    """
    timeline: list[tuple[float, float, str]] = []
    for start, end, line in lines:
        pages = caption_pages(line, limit)
        if not pages or end - start < 0.4:
            continue
        a, b = (
            start + min(0.15, (end - start) * 0.1),
            end - min(0.1, (end - start) * 0.05),
        )
        total = sum(len(p) for p in pages)
        cursor = a
        for page in pages:
            share = (b - a) * len(page) / total
            timeline.append((round(cursor, 3), round(cursor + share, 3), page))
            cursor += share
    return timeline


def render_caption(text: str, width: int, target: Path) -> tuple[int, int]:
    """One caption page as a transparent PNG; returns its size."""
    font_path = caption_font()
    size = max(24, round(width * 0.06))
    font = (
        ImageFont.truetype(font_path, size)
        if font_path
        else ImageFont.load_default(size=size)
    )
    stroke = max(2, size // 9)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    left, top, right, bottom = (
        int(v) for v in probe.textbbox((0, 0), text, font=font, stroke_width=stroke)
    )
    w, h = right - left + 8, bottom - top + 8
    image = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(image).text(
        (4 - left, 4 - top),
        text,
        font=font,
        fill=(255, 255, 255, 255),
        stroke_width=stroke,
        stroke_fill=(20, 20, 20, 230),
    )
    image.save(target, "PNG")
    return w, h


# 合成时 ffmpeg 的线程上限（见 compose_args）
COMPOSE_CLIP_THREADS = 2
COMPOSE_FILTER_THREADS = 2
COMPOSE_ENCODE_THREADS = 4


def compose_args(
    settings: Settings,
    clips: list[tuple[Path, float, bool]],
    size: tuple[int, int],
    captions: list[tuple[float, float, Path, int, int]],
    target: Path,
    *,
    audio: str = "clips",
    music: Path | None = None,
    voices: list[tuple[float, Path]] | None = None,
) -> list[str]:
    """Trim each clip to its play time, concatenate, burn captions, set the sound.

    ``clips`` = ``(file, seconds, has_audio)``. ``audio``: ``clips`` keeps each
    clip's own sound, ``original_music`` lays the reference's audio under the
    film (only offered when the reference has no speech), ``mute`` is silent.
    """
    width, height = size
    # 线程数要设上限：正式站 video-api 容器最多 256 个进程/线程，ffmpeg 默认给每个
    # 输入按 CPU 数开解码线程，配音口播一条片有几十张字幕图，12-13 正式站合成就
    # 因此失败（Resource temporarily unavailable）。
    args = [
        settings.video_editing_ffmpeg,
        "-hide_banner",
        "-y",
        "-filter_complex_threads",
        str(COMPOSE_FILTER_THREADS),
    ]
    filters: list[str] = []
    for index, (clip, seconds, has_audio) in enumerate(clips):
        args += ["-threads", str(COMPOSE_CLIP_THREADS), "-i", str(clip)]
        filters.append(
            f"[{index}:v]trim=0:{seconds:.3f},setpts=PTS-STARTPTS,"
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,fps=30,format=yuv420p[v{index}]"
        )
        if audio != "clips":
            continue
        if has_audio:
            filters.append(
                f"[{index}:a]atrim=0:{seconds:.3f},asetpts=PTS-STARTPTS,"
                "aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"apad=whole_dur={seconds:.3f}[a{index}]"
            )
        else:
            filters.append(
                "anullsrc=r=44100:cl=stereo,"
                f"atrim=duration={seconds:.3f},aformat=sample_fmts=fltp[a{index}]"
            )
    count = len(clips)
    total = sum(seconds for _clip, seconds, _a in clips)
    if audio == "clips":
        filters.append(
            "".join(f"[v{i}][a{i}]" for i in range(count))
            + f"concat=n={count}:v=1:a=1[base][abase]"
        )
    else:  # 声音另配：画面单独拼
        filters.append(
            "".join(f"[v{i}]" for i in range(count)) + f"concat=n={count}:v=1:a=0[base]"
        )
    last = "base"
    for number, (start, end, image, w, h) in enumerate(captions):
        args += ["-threads", "1", "-i", str(image)]
        x = f"({width}-{w})/2"
        y = f"{round(height * 0.80)}-{h}/2"
        filters.append(
            f"[{last}][{count + number}:v]overlay={x}:{y}:"
            f"enable='between(t,{start:.3f},{end:.3f})'[c{number}]"
        )
        last = f"c{number}"
    audio_label = "abase"
    if audio in {"original_music", "source"} and music is not None:
        args += ["-threads", "1", "-i", str(music)]
        index = count + len(captions)
        filters.append(
            f"[{index}:a]atrim=0:{total:.3f},asetpts=PTS-STARTPTS,aresample=44100,"
            "aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"apad=whole_dur={total:.3f}[amusic]"
        )
        audio_label = "amusic"
    elif audio == VOICEOVER and voices:
        first = count + len(captions)
        for number, (start, file) in enumerate(voices):
            args += ["-threads", "1", "-i", str(file)]
            delay = max(0, round(start * 1000))
            filters.append(
                f"[{first + number}:a]aresample=44100,"
                "aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"adelay={delay}|{delay}[vo{number}]"
            )
        filters.append(
            "".join(f"[vo{i}]" for i in range(len(voices)))
            + f"amix=inputs={len(voices)}:normalize=0,"
            f"apad=whole_dur={total:.3f},atrim=0:{total:.3f}[avoice]"
        )
        audio_label = "avoice"
    elif audio != "clips":
        filters.append(
            f"anullsrc=r=44100:cl=stereo,atrim=duration={total:.3f},"
            "aformat=sample_fmts=fltp[asilent]"
        )
        audio_label = "asilent"
    return [
        *args,
        "-filter_complex",
        ";".join(filters),
        "-map",
        f"[{last}]",
        "-map",
        f"[{audio_label}]",
        "-t",
        f"{total:.3f}",
        "-c:v",
        "libx264",
        "-threads",
        str(COMPOSE_ENCODE_THREADS),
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


def replica_voice(
    factory: sessionmaker[Session],
    settings: Settings,
    project_id: str,
    ref: dict[str, Any],
) -> str:
    """The voice the speech channel knows for the chosen site voice (default:
    the talk default). A site voice key is not a channel voice id."""
    from . import ecom_talk_voices as talk_voices
    from .ecom_talk_flow import default_voice
    from .errors import ApiError

    key = str(ref.get("voice") or default_voice())
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            raise EcomVideoError("ECOM_VIDEO_NOT_FOUND", "项目不存在。")
        try:
            return talk_voices.channel(
                settings, session, project.workspace_id, project.owner_user_id, key
            )
        except ApiError as exc:
            raise EcomVideoError("ECOM_REPLICA_VOICE_FAILED", exc.message) from None


def speak_segments(
    settings: Settings,
    directory: Path,
    lines: list[tuple[float, float, str]],
    voice: str,
) -> tuple[list[tuple[float, Path]], list[tuple[float, float, str]]]:
    """Speak each segment's line; ``(start, file)`` per line and the caption
    lines timed to the voice.

    A line longer than its segment is sped up (at most ``VOICE_MAX_TEMPO``) and
    then cut at the segment end. Files are named by voice and text, so a
    recompose does not pay again.
    """
    import hashlib

    from . import gen_voice

    speed = VOICE_SPEED
    mock = bool(settings.ecom_video_mock)
    folder = directory / "voiceover"
    folder.mkdir(parents=True, exist_ok=True)
    voices: list[tuple[float, Path]] = []
    timed: list[tuple[float, float, str]] = []
    for start, end, text in lines:
        mark = hashlib.sha1(f"{voice}\n{speed}\n{text}".encode()).hexdigest()[:10]
        spoken = folder / f"vo-{mark}.{'wav' if mock else 'mp3'}"
        if not spoken.is_file():
            gen_voice._speak(settings, voice, speed, text, spoken, mock)
        length = gen_voice.media_seconds(settings, spoken)
        room = max(0.3, end - start - 0.1)
        if length > room:
            factor = min(VOICE_MAX_TEMPO, length / room)
            quick = spoken.with_name(
                f"{spoken.stem}-t{round(factor * 100)}{spoken.suffix}"
            )
            if not quick.is_file():
                gen_voice._tempo(settings, spoken, quick, factor, mock)
            spoken, length = quick, gen_voice.media_seconds(settings, quick)
        voices.append((start, spoken))
        timed.append((start, min(end, start + length + 0.2), text))
    return voices, timed


def run_ref_compose(
    factory: sessionmaker[Session], settings: Settings, project_id: str
) -> None:
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            return
        directory = pipeline.project_dir(settings, project_id)
        options = project.settings or {}
        ref = dict(options.get("ref") or {})
        mapping = {
            m["shot_id"]: m for m in (project.analysis or {}).get("ref_map") or []
        }
        ready = [
            (shot.id, shot.video_file, shot.seconds)
            for shot in shot_rows(session, project_id)
            if shot.video_status == "ready" and shot.video_file
        ]
        size = provider.ASPECTS.get(options.get("aspect", "9:16"), (720, 1280))
        analysis_id = str(ref.get("analysis_id") or "")
        video_file = str(ref.get("video_file") or "")
        replica = project.mode == VIDEO_REPLICA_MODE
        sentences: list[tuple[float, float, str]] = []
        if replica and replica_audio(ref) == SOURCE_AUDIO:
            record = session.get(EcomRefAnalysisRecord, analysis_id)
            sentences = source_sentences(record.result if record else None)
    name = f"final-{uuid4().hex[:8]}.mp4"
    error: str | None = None
    work = directory / f"captions-{uuid4().hex[:6]}"
    try:
        if not ready:
            raise EcomVideoError("ECOM_VIDEO_NO_CLIPS", "还没有生成好的镜头。")
        clips: list[tuple[Path, float, bool]] = []
        lines: list[tuple[float, float, str]] = []
        cursor = 0.0
        for shot_id, file, seconds in ready:
            path = directory / str(file)
            actual = analyze.probe(settings, path)
            item = mapping.get(shot_id) or {}
            play = min(float(item.get("target") or seconds), actual["duration"])
            clips.append((path, play, bool(actual["has_audio"])))
            if item.get("line"):
                lines.append((cursor, cursor + play, str(item["line"])))
            cursor += play
        if replica:
            lines = heard_lines(replica_audio(ref), lines, sentences, cursor)
        voices: list[tuple[float, Path]] = []
        if str(ref.get("audio") or "") == VOICEOVER and lines:
            voice = replica_voice(factory, settings, project_id, ref)
            voices, lines = speak_segments(settings, directory, lines, voice)
        captions: list[tuple[float, float, Path, int, int]] = []
        if ref.get("subtitles", True) and lines:
            work.mkdir(exist_ok=True)
            for number, (a, b, page) in enumerate(caption_timeline(lines)):
                image = work / f"cap-{number:03d}.png"
                w, h = render_caption(page, size[0], image)
                captions.append((a, b, image, w, h))
        music = (
            analyze.ref_dir(settings, analysis_id) / video_file if video_file else None
        )
        audio = str(ref.get("audio") or "clips")
        if audio in {"original_music", "source"} and (
            music is None
            or not music.is_file()
            or not analyze.probe(settings, music)["has_audio"]
        ):
            audio = "mute"
        if audio == VOICEOVER and not voices:
            audio = "mute"  # 没有台词可念：不留生成片段自带的杂音
        args = compose_args(
            settings,
            clips,
            size,
            captions,
            directory / name,
            audio=audio,
            music=music,
            voices=voices,
        )
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=1200, check=False
        )
        if result.returncode != 0 or not (directory / name).is_file():
            logger.error("ecom ref compose: %s", result.stderr[-1200:])
            raise EcomVideoError("ECOM_VIDEO_COMPOSE_FAILED", "成片合成失败，请重试。")
    except EcomVideoError as exc:
        error = exc.message
    except Exception:
        logger.exception("ecom ref compose failed project=%s", project_id)
        error = "成片合成失败，请重试。"
    finally:
        shutil.rmtree(work, ignore_errors=True)
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            return
        if error is not None:
            project.final_status, project.final_error = "failed", error
        else:
            old = project.final_file
            project.final_file, project.final_status = name, "ready"
            project.final_error = None
            if project.mode == VIDEO_REPLICA_MODE:
                project_billing.register_final(session, settings, project.id)
            if old and old != name:
                (directory / old).unlink(missing_ok=True)
        session.commit()
