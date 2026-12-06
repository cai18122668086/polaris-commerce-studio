"""手持讲解：一键生成的编排（第一期，设计 2.1、2.4–2.9；合同 v2 第 3 节）。

After the user confirms the script, ``start`` reserves everything in one
transaction (配音 + 每镜首帧 + 每镜视频) and the rest runs unattended:

    配音（run_voice）和第 1 镜首帧同时开始 → 第 1 镜首帧好了出其余首帧（run_frame）
    → 配音和这一镜的首帧都好了，出这一镜的视频（现有引擎）
    → 合成配音和字幕（run_talk_compose）→ 过尺子（measure）

``advance(factory, settings, project_id)`` looks only at the database and starts
whatever is due; it never raises and may be called any number of times, from any
process. Callers: every background step here when it ends, the clip engine after
a shot gets a result, and ``sweep`` about once a minute (process restarts).
Every start is a conditional UPDATE, so two callers never start the same step.

E1's pieces (``gen_voice.speak_lines``, ``gen_compose.compose_talk``,
``gen_project_billing.hold_voice / settle_voice / release_voice``,
``gen_catalog.pick_for``) are imported lazily; until they are merged the
stand-ins at the bottom of this file are used (silent audio in the mock
channel, plain concatenation, the same hold bookkeeping).
"""

from __future__ import annotations

import contextlib
import fcntl
import importlib
import io
import logging
import re
import subprocess
import tempfile
import threading
import time
import wave
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from PIL import Image
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from . import ecom_talk_canon as canon_kit
from . import ecom_talk_features as features_table
from . import ecom_talk_script as scripts
from . import ecom_talk_usage as usage
from . import ecom_talk_use as use_kit
from . import ecom_talk_voices as talk_voices
from . import ecom_video_cleanup as cleanup
from . import ecom_video_pipeline as pipeline
from . import ecom_video_provider as provider
from . import gen_billing as billing
from . import gen_catalog
from . import gen_project_billing as project_billing
from .config import Settings
from .ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from .ecom_video_provider import EcomVideoError
from .errors import ApiError
from .video_voice_catalog import VOICES, preview_path
from .video_voice_names import minimax_display

logger = logging.getLogger(__name__)

# 进程重启后没人接手的步骤，过了这么久由 advance 重新发起（正常耗时见设计 2.1）
VOICE_LEASE = timedelta(minutes=6)
FRAME_LEASE = timedelta(minutes=10)
COMPOSE_LEASE = timedelta(minutes=5)
SWEEP_WINDOW = timedelta(hours=24)
IN_PROGRESS = {"voice", "frames", "videos", "compose"}
MOCK_FAIL = "[mock:fail]"  # 模拟通道：首帧提示词或口播里带它，这一步就失败（联调用）
SECONDS = (
    30,
)  # 第一期只开 30 秒（合同第 1 节第 2 条）；功能可以另定（规则表 seconds）
MAX_IMAGES = 5
STEPS_NEEDED = (6, 8, 10)
# 镜头至少比这一镜的配音长出这么多（秒）：片段正好是整秒，合成要一点富余才不用放慢
CLIP_MARGIN = 0.1
FRAME_REDOS = 2  # 首帧没过功能自己的核对时最多重出几次
FRAME_FIX = "上一张图的问题，这一张必须改正："
# 生图被通道拒绝（提到审核的 4xx）或服务不可用：隔这么久原样再发 1 次，提示词不改
FRAME_RETRY_WAIT = 6.0
FRAME_RETRY_CODES = {"ECOM_VIDEO_IMAGE_UNAVAILABLE", "ECOM_VIDEO_IMAGE_INVALID"}
# 换音色：新配音放不进现有片段时，最多加快到这么多倍去贴合（再多听得出来）
REVOICE_TEMPO = 1.12
# 配音通道失败、合成失败：各自动再做 1 次（同一笔预扣，不另收积分），仍不行才失败
VOICE_TRIES = 2
COMPOSE_TRIES = 2
STEP_RETRY_WAIT = 5.0

# 原来固定的 4 个音色（第一个是默认）；现在能选的是整个系统音色库和自己的克隆音色，
# 见 ecom_talk_voices
VOICE_IDS = talk_voices.VOICE_IDS
# 用户点了「跳过这一镜，直接合成」的镜头（稳定性开关，``skip_shot``）：首帧 / 片段的
# 状态都记成它，合成时这一镜和它的句子一起去掉
SKIPPED = "skipped"
CUT_EDGE = 0.8  # 一镜里切画面的位置离这一镜的头尾至少这么多秒，太近就不切
# 视频抽帧核对（稳定性 full）重出 1 次后商品还是变了样：片段照用，这一镜标一句，
# 页面上给「跳过这一镜，直接合成」
DRIFT_NOTE = "视频里商品可能变了样（已自动重出过一次），可以跳过这一镜或重做视频"
# 抽哪几帧：开头（0.2 秒，避开第 0 帧就是首帧图本身）、正中、结尾前 0.25 秒
CLIP_HEAD, CLIP_TAIL = 0.2, 0.25


def _open(rules: features_table.FeatureRules) -> dict[str, Any]:
    """规则表里登记了的功能就是可用的。"""
    return {
        "id": rules.id,
        "title": rules.title,
        "summary": rules.summary,
        "enabled": True,
    }


# 左栏「电商视频」的功能，顺序固定。手持讲解、功能演示、开箱三个入口 12-04 合成了
# 桌拍带货；手持讲解留在列表最后、标成 legacy：旧项目照常打开、续做（页面要它的
# 标题和时长），左栏不显示（接口仍收，留给旧客户端）
FEATURES: tuple[dict[str, Any], ...] = (
    _open(features_table.DESK),
    _open(features_table.KOUBO),
    _open(features_table.WEAR),
    {**_open(features_table.HANDHELD), "legacy": True},
)


def seconds_of(feature: str) -> tuple[int, ...]:
    """这个功能可选的成片时长；没登记规则的（还没上线）按默认。"""
    rules = features_table.RULES.get(feature)
    return rules.seconds if rules else SECONDS


def features(level: str = "") -> list[dict[str, Any]]:
    """左栏的功能和各自的时长。``level``：稳定性开关（``Settings.ecom_talk_stability``）
    开着时桌拍 / 口播按新建项目会用的规则给时长（口播 full 标准版「约 28 秒」）。"""
    result = []
    for item in FEATURES:
        rules = features_table.RULES.get(str(item["id"]))
        if rules is not None and level:
            rules = features_table.rules_for(rules.id, level)
        lengths = rules.seconds if rules is not None else seconds_of(str(item["id"]))
        result.append(
            {
                **item,
                "seconds": list(lengths),
                "default_seconds": lengths[0],
                "about_seconds": bool(rules and rules.about),
                "max_images": MAX_IMAGES,
                "legacy": bool(item.get("legacy")),
            }
        )
    return result


def voices(settings: Settings, workspace_id: str) -> list[dict[str, Any]]:
    """原来固定的 3–4 个音色（第一个是默认音色）；试听用音色目录里现成的文件。

    选择器列的是口播那边的 ``/voices``（系统音色库 + 我的克隆音色），这一份只用来
    定默认音色，以及音色库读不到时兜底。
    """
    root = f"/api/v1/video-studio/workspaces/{workspace_id}"
    result = []
    for key in VOICE_IDS:
        voice = VOICES.get(key)
        if voice is None:
            continue
        shown = minimax_display(voice)
        result.append(
            {
                "id": key,
                "name": shown["name"] if shown else str(voice["name"]),
                "gender": shown["gender"] if shown else "未知",
                "preview_url": root + f"/voices/{key}/preview"
                if preview_path(settings, key).is_file()
                else None,
            }
        )
    return result


def default_voice() -> str:
    return next((key for key in VOICE_IDS if key in VOICES), VOICE_IDS[0])


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _parse(value: Any) -> datetime | None:
    try:
        return _aware(datetime.fromisoformat(str(value))) if value else None
    except ValueError:
        return None


# ------------------------------------------------------------------ 状态


def idle_produce() -> dict[str, Any]:
    return {"active": False, "stage": "idle", "error": None, "started_at": None}


def produce_of(project: EcomVideoProjectRecord) -> dict[str, Any]:
    stored = (project.settings or {}).get("produce")
    return {**idle_produce(), **(stored if isinstance(stored, dict) else {})}


def _set_produce(project: EcomVideoProjectRecord, produce: dict[str, Any]) -> None:
    # 存一份拷贝：settings 是不跟踪原地修改的 JSON 列，SQLAlchemy 拿新值和上次
    # 写库时的值按内容比。存的若是调用方手里那个字典，写过一次（flush / commit）
    # 之后再原地改它，「上次写库的值」也跟着变，两边一比相同，后面的改动就不写库
    # （advance 中途记了排队，同一轮里阶段、失败、active 的更新全丢）
    project.settings = {**(project.settings or {}), "produce": dict(produce)}


def script_of(project: EcomVideoProjectRecord) -> dict[str, Any]:
    script = (project.analysis or {}).get("script")
    return dict(script) if isinstance(script, dict) else {}


def _set_script(project: EcomVideoProjectRecord, script: dict[str, Any]) -> None:
    project.analysis = {**(project.analysis or {}), "script": script}


def _ordered(session: Session, project_id: str) -> list[EcomVideoShotRecord]:
    return list(
        session.scalars(
            select(EcomVideoShotRecord)
            .where(EcomVideoShotRecord.project_id == project_id)
            .order_by(EcomVideoShotRecord.position, EcomVideoShotRecord.id)
        ).all()
    )


def stage_of(
    project: EcomVideoProjectRecord, shots: list[EcomVideoShotRecord]
) -> tuple[str, str | None]:
    """(stage, error) from what the rows say right now.

    idle | voice | frames | videos | compose | ready | failed. ``frames`` while
    any first frame is still coming (clips of finished frames already run).
    """
    produce = produce_of(project)
    if produce["stage"] == "idle":
        return "idle", None
    if produce.get("voice") == "running":
        return "voice", None
    if not script_of(project).get("voice_track"):
        return "failed", produce.get("error") or "配音没有成功，请重新生成。"
    if any(shot.image_status == "running" for shot in shots):
        return "frames", None
    if any(shot.video_status in {"running", "waiting"} for shot in shots):
        return "videos", None
    if shots and _all_done(shots):
        if project.final_status == "ready":
            return "ready", produce.get("error")  # 换音色没成功时这里带着原因
        if project.final_status == "failed":
            return "failed", project.final_error or "成片合成失败，可以重新合成。"
        return "compose", None
    if produce.get("error"):
        return "failed", str(produce["error"])
    for shot in shots:
        number = shot.position + 1
        if (shot.image_status == "failed" and _quota(shot.image_error)) or (
            shot.video_status == "failed" and _quota(shot.video_error)
        ):
            return "failed", (
                f"生成服务暂时不可用，第 {number} 个镜头没有生成成功，"
                "这一镜的积分已退回，请稍后再试。"
            )
        if shot.image_status == "failed":
            return "failed", (
                f"第 {number} 个镜头的首帧图没有生成成功，这一镜的积分已退回，"
                "可以单独重试这个镜头。"
            )
        if shot.video_status == "failed":
            return "failed", (
                f"第 {number} 个镜头的视频没有生成成功，这一镜的积分已退回，"
                "可以单独重试这个镜头。"
            )
    if produce.get("active") and produce.get("queued"):
        # 首帧已经有了、片段还没开始，又排在别的项目后面：是在排队，不是中断
        return "videos", None
    return "failed", "生成中断了，可以重新生成。"


def _all_done(shots: list[EcomVideoShotRecord]) -> bool:
    """镜头都好了（用户跳过的不算），而且至少有一镜有片段，可以合成。"""
    return (
        bool(shots)
        and all(shot.video_status in ("ready", SKIPPED) for shot in shots)
        and any(shot.video_status == "ready" for shot in shots)
    )


def without_shots(script: dict[str, Any], skipped: set[int]) -> dict[str, Any]:
    """去掉跳过的镜头：这几镜和它们的句子不要了，后面的句子在时间线上往前挪
    （挪掉的是跳过的镜头各自的 ``need``），句子序号重排（并过的镜头 ``parts`` 里的
    序号一起改）。没有跳过的原样返回。"""
    if not skipped:
        return script
    lines = list(script.get("lines") or [])
    kept_lines: list[dict[str, Any]] = []
    shots: list[dict[str, Any]] = []
    removed = 0.0
    for position, spec in enumerate(script.get("shots") or []):
        if position in skipped:
            removed += float(spec.get("need") or 0)
            continue
        mapping: dict[int, int] = {}
        for index in spec.get("lines") or []:
            line = dict(lines[index])
            for key in ("start", "end"):
                if key in line:
                    line[key] = round(float(line[key]) - removed, 3)
            line["shot"] = len(shots)
            line["index"] = len(kept_lines)
            mapping[int(index)] = len(kept_lines)
            kept_lines.append(line)
        fresh = {**spec, "lines": [mapping[int(i)] for i in spec.get("lines") or []]}
        if spec.get("parts"):
            fresh["parts"] = [
                {**part, "lines": [mapping[int(i)] for i in part.get("lines") or []]}
                for part in spec["parts"]
            ]
        shots.append(fresh)
    return {**script, "shots": shots, "lines": kept_lines, "skipped": sorted(skipped)}


def with_cuts(
    rules: features_table.FeatureRules,
    script: dict[str, Any],
    clips: list[Any],
    clip_type: Callable[..., Any],
) -> list[Any]:
    """稳定性 full：一镜按句切成几个画面（``rules.cuts``）。切点 = 那一句在成片里的
    开始时间 - 这一镜的开始时间；离头尾不到 ``CUT_EDGE`` 秒的切点挪到开头或不切。
    同时记下这一镜字幕不能压住的高度（``rules.caption_clear``）。"""
    if rules.cuts is None and rules.caption_clear is None:
        return clips
    lines = list(script.get("lines") or [])
    result: list[Any] = []
    start = 0.0
    for index, clip in enumerate(clips):
        found: list[tuple[float, float, float, float]] = []
        clear = rules.caption_clear(script, index) if rules.caption_clear else None
        for line_index, zoom, cx, cy in rules.cuts(script, index) if rules.cuts else []:
            if not 0 <= line_index < len(lines) or "start" not in lines[line_index]:
                continue
            at = float(lines[line_index]["start"]) - start
            if at < CUT_EDGE:
                at = 0.0
            elif at > clip.need - CUT_EDGE:
                continue
            found.append((round(at, 3), float(zoom), float(cx), float(cy)))
        extra = {"clear_from": clear} if clear is not None else {}
        result.append(
            clip_type(file=clip.file, need=clip.need, cuts=tuple(found), **extra)
            if found or extra
            else clip
        )
        start += float(clip.need)
    return result


def skip_shot(
    session: Session,
    settings: Settings,
    project: EcomVideoProjectRecord,
    shots: list[EcomVideoShotRecord],
    shot_id: str,
) -> None:
    """「跳过这一镜，直接合成」（稳定性开关；用户点了才跳，自动重试后仍失败的
    镜头不自动跳）。这一镜的首帧和片段记成 ``SKIPPED``、还扣着的预扣退回（被视频核对
    标记的镜头，视频预扣在用户决定前一直扣着没结算，见
    ``gen_project_billing.drift_held``，跳过就退回；首帧图出好时已结算，不退）；其余镜头都好了
    就用它们合成（口播里这一镜的句子一起去掉）。第 1 镜是母版，不能跳。调用方提交
    后 ``advance``。"""
    shot = next((item for item in shots if item.id == shot_id), None)
    if shot is None:
        raise ApiError(404, "ECOM_VIDEO_SHOT_NOT_FOUND", "没有这个镜头。")
    if shot.position == 0:
        raise ApiError(
            422, "ECOM_TALK_SKIP_FIRST", "第 1 个镜头是整条片子的基准，不能跳过。"
        )
    failed = shot.image_status == "failed" or shot.video_status == "failed"
    if not failed and not drifted(project, shot):
        raise ApiError(
            409,
            "ECOM_TALK_SKIP_NOT_FAILED",
            "只有没生成成功、或视频里商品变了样的镜头可以跳过。",
        )
    if shot.image_status != "ready":
        shot.image_status = SKIPPED
    shot.video_status, shot.video_error, shot.video_task_id = SKIPPED, None, None
    script = dict(script_of(project))
    script["skipped"] = sorted({*script.get("skipped", []), shot.position})
    _set_script(project, script)
    produce = produce_of(project)
    if produce.get("stage") in ("failed", "ready", "idle"):
        produce.update(active=True, stage="videos", error=None)
        _set_produce(project, produce)
    if project.final_status in ("failed", "ready"):
        project.final_status, project.final_error = "idle", None
        project.final_started_at = None
    session.flush()
    project_billing.after_change(session, settings, project.id, [shot.id])


def drift_of(project: EcomVideoProjectRecord, shot: EcomVideoShotRecord) -> str | None:
    """这一镜现在的片段被视频抽帧核对标记过（合成时写在稿子上）：那句问题；
    没标记、或标记的是换下来的旧片段，返回 None。"""
    if shot.video_status != "ready" or not shot.video_file:
        return None
    specs = script_of(project).get("shots") or []
    spec = specs[shot.position] if shot.position < len(specs) else {}
    if spec.get("drift") and spec.get("drift_clip") == shot.video_file:
        return str(spec["drift"])
    return None


def drifted(project: EcomVideoProjectRecord, shot: EcomVideoShotRecord) -> bool:
    return drift_of(project, shot) is not None


def can_skip(project: EcomVideoProjectRecord, shot: EcomVideoShotRecord) -> bool:
    """页面上这一镜给不给「跳过这一镜，直接合成」：稳定性项目、不是第 1 镜、没生成
    成功或被视频核对标记了。"""
    if not features_table.stable_level(project.settings) or shot.position == 0:
        return False
    if shot.video_status == SKIPPED:
        return False
    failed = shot.image_status == "failed" or shot.video_status == "failed"
    return failed or drifted(project, shot)


def drift_mark(clip: Path) -> Path:
    """视频抽帧核对重出到头仍有问题的片段留的记号（内容是那句问题）。"""
    return clip.with_name(clip.name + ".drift")


def clip_frames(
    settings: Settings, clip: Path, seconds: float, folder: Path
) -> list[Path]:
    """片段的开头、正中、结尾三帧（JPEG）；取不到的那一帧不要。"""
    spots: list[tuple[str, list[str]]] = [
        ("head", ["-ss", f"{CLIP_HEAD:.2f}"]),
        ("mid", ["-ss", f"{max(CLIP_HEAD, seconds / 2):.2f}"]),
        ("tail", ["-sseof", f"-{CLIP_TAIL:.2f}"]),
    ]
    found: list[Path] = []
    for name, seek in spots:
        out = folder / f"{name}.jpg"
        try:
            subprocess.run(
                [
                    settings.video_editing_ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    *seek,
                    "-i",
                    str(clip),
                    "-frames:v",
                    "1",
                    "-q:v",
                    "3",
                    str(out),
                ],
                check=True,
                capture_output=True,
                timeout=60,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if out.is_file() and out.stat().st_size:
            found.append(out)
    return found


def clip_problem(
    factory: sessionmaker[Session],
    settings: Settings,
    project_id: str,
    shot_id: str,
    clip: Path,
    seconds: float,
) -> str:
    """出好的片段抽首 / 中 / 末三帧和标准图比（稳定性 full，``rules.check_clip``）：
    商品大变返回一句话；小变（浮雕图案、小字、光影、部件角度）算过，只在用量里记一笔
    （``clip_minor``）；没问题、不用核对、核对不了都返回空串。引擎在把片段记成 ready
    之前调用；大变由引擎重提 1 次（同一笔预扣，受 ``redo_room`` 的上限管）。"""
    if settings.ecom_video_mock:
        return ""
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None or project.mode != "talk":
            return ""
        if not features_table.of(project.settings).check_clip:
            return ""
        directory = pipeline.project_dir(settings, project_id)
        standards = canon_kit.frame_products(project.product, directory)
        # 消耗品（第三轮按品类放开）：拆开以后的样子不算变样
        note = use_kit.check_note(use_kit.of_script(script_of(project)))
    if not standards or not all(path.is_file() for path in standards):
        return ""
    with tempfile.TemporaryDirectory(prefix="clipcheck-") as folder:
        frames = clip_frames(settings, clip, seconds, Path(folder))
        if len(frames) < 2:
            logger.warning("ecom talk clip check skipped shot=%s (no frames)", shot_id)
            return ""
        verdict = canon_kit.clip_check(settings, standards, frames, note)
    usage.note(
        directory,
        "clip_check",
        shot=shot_id,
        passed=not verdict.big,
        big=verdict.big,
        small=verdict.small,
    )
    if verdict.small and not verdict.big:
        usage.note(directory, "clip_minor", shot=shot_id, note=verdict.small)
    logger.warning(
        "ecom talk clip check shot=%s big=%s small=%s",
        shot_id[:8],
        verdict.big or "-",
        verdict.small or "-",
    )
    return verdict.big


# 重出上限（12-05 第三轮用户定）：一条片自动重出的视频秒数合计不超过这条片原计划视频
# 秒数的一半；超了不再重出，直接标记。首帧重出不在此限。
REDO_SHARE = 0.5


def redo_cap(shots: list[EcomVideoShotRecord]) -> int:
    """这条片自动重出视频秒数的上限：各镜计划秒数合计（跳过的也算，按原计划）×
    ``REDO_SHARE``。"""
    return int(sum(int(shot.seconds or 0) for shot in shots) * REDO_SHARE)


def redo_room(
    factory: sessionmaker[Session],
    settings: Settings,
    project_id: str,
    seconds: int,
) -> bool:
    """视频核对大变、要自动重出 ``seconds`` 秒时：这条片的重出上限里还放不放得下。
    放不下记一笔 ``clip_redo_capped``（已用、上限），由引擎直接标记这一镜。"""
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            return False
        shots = _ordered(session, project_id)
        cap = redo_cap(shots)
        directory = pipeline.project_dir(settings, project_id)
    used = usage.totals(directory)["clip_redo_seconds"]
    if used + int(seconds) <= cap:
        return True
    usage.note(directory, "clip_redo_capped", seconds=int(seconds), used=used, cap=cap)
    logger.warning(
        "ecom talk clip redo capped project=%s used=%s want=%s cap=%s",
        project_id[:8],
        used,
        seconds,
        cap,
    )
    return False


def picture_scales(
    specs: list[dict[str, Any]], details: list[dict[str, Any]]
) -> list[str]:
    """成片里一个个画面的景别（稳定性 full 一镜按句切成几个画面，尺子按切开后的
    画面算）。并过的镜头（桌拍 ``parts``）切出几段就用那几段原来的景别；别的镜头
    放大过的那段算紧一档（中景 → 近景 → 特写 → 大特写）；口播插入镜头的「景别」
    记的是插入的种类（上手、效果），放大过的那段记成「上手·推近」，也算另一种。"""
    tighter = {"中景": "近景", "近景": "特写", "特写": "大特写"}
    scales: list[str] = []
    for index, spec in enumerate(specs):
        base = str(spec.get("scale"))
        detail = details[index] if index < len(details) else {}
        cuts = [list(cut) for cut in detail.get("cuts") or []]
        labels = [base]
        for cut in cuts:
            zoomed = tighter.get(base, f"{base}·推近")
            label = zoomed if float(cut[1]) > 1.0 else base
            if float(cut[0]) <= 0:
                labels[-1] = label
            else:
                labels.append(label)
        parts = [part for part in spec.get("parts") or [] if part.get("lines")]
        if len(parts) > 1 and len(parts) == len(labels):
            labels = [str(part.get("scale") or base) for part in parts]
        scales += labels
    return scales


def _quota(error: str | None) -> bool:
    """这一步是因为通道额度用完失败的（见 ``provider.ChannelQuota``）。"""
    return error == provider.QUOTA_MESSAGE


def queued_of(project: EcomVideoProjectRecord, stage: str) -> bool:
    """这个项目是不是排在同一用户别的项目后面、还没轮到（``advance`` 每轮更新）。"""
    return stage in IN_PROGRESS and bool(produce_of(project).get("queued"))


def model_times(model: str) -> tuple[int | None, int | None]:
    spec = gen_catalog.for_upstream("video", model) if model else None
    return (spec.typical_seconds, spec.slow_seconds) if spec else (None, None)


def produce_view(
    project: EcomVideoProjectRecord, shots: list[EcomVideoShotRecord]
) -> dict[str, Any]:
    """The ``produce`` block of the project response (设计 3.2)。"""
    produce = produce_of(project)
    stage, error = stage_of(project, shots)
    typical, slow = model_times(str((project.settings or {}).get("video_model") or ""))
    failed_stage: str | None = None
    if stage == "failed":
        if not script_of(project).get("voice_track"):
            failed_stage = "voice"
        elif project.final_status == "failed":
            failed_stage = "compose"
        elif any(shot.image_status == "failed" for shot in shots):
            failed_stage = "frames"
        else:
            failed_stage = "videos"
    return {
        "stage": stage,
        "error": error,
        "failed_stage": failed_stage,
        "started_at": produce.get("started_at"),
        "queued": queued_of(project, stage),
        "typical_seconds": typical,
        "slow_seconds": slow,
        "usage": usage_of(project),
    }


def usage_of(project: EcomVideoProjectRecord) -> dict[str, int] | None:
    """这条片子实际出了几张图、重配了几句（最近一次合成时的合计）；没合成过是 None。"""
    stored = (project.analysis or {}).get("usage")
    if not isinstance(stored, dict):
        return None
    return {key: int(stored.get(key) or 0) for key in usage.KEYS}


def shot_extras(project: EcomVideoProjectRecord) -> dict[str, dict[str, Any]]:
    """``scale / kind / lines`` per shot id, for the response."""
    return {
        str(spec.get("shot_id")): {
            "scale": spec.get("scale"),
            "kind": spec.get("kind"),
            "lines": list(spec.get("lines") or []),
        }
        for spec in script_of(project).get("shots") or []
    }


# ------------------------------------------------------------------ 后台线程

# 配音、出首帧都是在等通道回话，几条片子同时做时 4 个线程会让首帧互相排队
_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ecom-talk")
_HEAVY = threading.BoundedSemaphore(1)  # 合成和尺子同一时间只跑一个（合同第 1 节）
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()
_RUNNING: set[str] = (
    set()
)  # 这个进程正在做的步骤：voice:<项目> / frame:<镜头> / final:<项目>


def _guard(job: Callable[..., None], *args: Any) -> None:
    try:
        job(*args)
    except Exception:
        logger.exception("ecom talk job crashed")


def _job_key(job: Callable[..., None], args: tuple[Any, ...]) -> str | None:
    prefix = {"run_voice": "voice", "run_frame": "frame", "run_talk_compose": "final"}
    name = prefix.get(getattr(job, "__name__", ""))
    return f"{name}:{args[-1]}" if name and args else None


def _pool_submit(job: Callable[..., None], *args: Any) -> None:
    # 交给线程池的那一刻就记成「这个进程在做」：几条片子同时做时任务会在池里
    # 排队，排过了租约也不能被当成没人管、再发起一遍（会多出一张图、多配一遍音）
    key = _job_key(job, args)
    if key:
        _RUNNING.add(key)
    try:
        _POOL.submit(_guard, job, *args)
    except Exception:
        if key:
            _RUNNING.discard(key)
        raise


@contextlib.contextmanager
def _heavy(settings: Settings, project_id: str) -> Iterator[None]:
    """合成和尺子同一时间只跑一个：进程内的信号量，加数据目录里的文件锁
    （几个 API 进程共用一个数据目录时也只跑一个）。排队等了多久记进日志。"""
    asked = time.monotonic()
    with _HEAVY:
        handle = None
        try:
            lock = Path(settings.video_media_dir) / "ecom-video" / ".compose.lock"
            lock.parent.mkdir(parents=True, exist_ok=True)
            handle = lock.open("w")
            fcntl.flock(handle, fcntl.LOCK_EX)
        except OSError:
            logger.warning("ecom talk compose lock file unavailable")
        waited = time.monotonic() - asked
        if waited >= 1.0:
            logger.warning(
                "ecom talk compose queued project=%s waited=%.1fs", project_id, waited
            )
        try:
            yield
        finally:
            if handle is not None:
                handle.close()


def held_back(session: Session, settings: Settings, project: Any) -> bool:
    """这个用户同时在做的项目已经到上限，这一条排在后面：先不开始新的步骤。

    按点「生成」的时间排；已经开始的步骤不受影响。前面的做完（或失败）后，
    下一轮 ``advance`` / ``sweep`` 自动开始。
    """
    limit = int(settings.ecom_talk_max_active_per_user)
    table = EcomVideoProjectRecord
    rows = session.execute(
        select(table.id, table.settings).where(
            table.workspace_id == project.workspace_id,
            table.owner_user_id == project.owner_user_id,
            table.mode == "talk",
            table.updated_at > _now() - SWEEP_WINDOW,
        )
    ).all()
    active: list[tuple[str, str]] = []
    for row_id, options in cast(Any, rows):
        produce = (options or {}).get("produce") or {}
        if produce.get("active") and produce.get("stage") in IN_PROGRESS:
            active.append((str(produce.get("started_at") or ""), str(row_id)))
    active.sort()
    mine = (str(produce_of(project).get("started_at") or ""), str(project.id))
    return mine in active and active.index(mine) >= limit


def _waiting_projects(session: Session, project: Any) -> list[str]:
    """同一个用户其余还在做的项目（这一条做完后，排队的那条可以开始了）。"""
    table = EcomVideoProjectRecord
    rows = session.execute(
        select(table.id, table.settings).where(
            table.workspace_id == project.workspace_id,
            table.owner_user_id == project.owner_user_id,
            table.mode == "talk",
            table.id != project.id,
            table.updated_at > _now() - SWEEP_WINDOW,
        )
    ).all()
    return [
        str(row_id)
        for row_id, options in cast(Any, rows)
        if ((options or {}).get("produce") or {}).get("active")
    ]


# 测试里换成立刻执行
submit: Callable[..., None] = _pool_submit


def _lock(project_id: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(project_id, threading.Lock())


# ------------------------------------------------------------------ 计价和启动


def is_silent(script: dict[str, Any]) -> bool:
    """这条片子不加配音（穿搭上身建项目时选的）：没有口播、配音和字幕。"""
    return bool(script.get("silent"))


def silent_seconds(model: str) -> int:
    """不配音时每镜提交多少秒：固定档位（模型没有这一档就取不短于它的最近一档）。"""
    try:
        fitted = provider.seconds_at_least(model, float(scripts.SILENT_CLIP))
    except EcomVideoError:
        fitted = None
    return int(fitted or scripts.SILENT_CLIP)


def lay_silent(
    project: EcomVideoProjectRecord, shots: list[EcomVideoShotRecord]
) -> None:
    """不配音的片子点「生成」时：没有配音可等，直接把每镜的时间排好。

    每镜用固定时长，镜头里的几条画面说明平分这一镜；写进稿子的形状和配好音的
    一样（每句 ``start`` / ``end``、每镜 ``need``、``voice_track``），所以出首帧、
    出视频、重做、合成都走同一条路。``voice_track.silent`` 标明这不是真的配音。
    """
    script = script_of(project)
    lines = [dict(line) for line in script.get("lines") or []]
    specs = [dict(spec) for spec in script.get("shots") or []]
    at = 0.0
    for spec, shot in zip(specs, shots, strict=True):
        need = min(float(scripts.SILENT_NEED), float(shot.seconds))
        share = need / max(1, len(spec["lines"]))
        for order, index in enumerate(spec["lines"]):
            start = at + share * order
            lines[index].update(
                start=round(start, 2), end=round(start + share - scripts.GAP, 2)
            )
        spec["need"] = round(need, 2)
        at += need
    script.update(
        lines=lines,
        shots=specs,
        voice_track={
            "silent": True,
            "speed": 0.0,
            "total": round(at, 2),
            "rate": 0.0,
            "voice": "",
        },
    )
    rules = features_table.of(project.settings)
    for position, shot in enumerate(shots):
        shot.video_prompt = rules.beat_prompt(script, position, int(shot.seconds))[
            :6000
        ]
    _set_script(project, script)


def planned_seconds(script: dict[str, Any], model: str) -> list[int | None]:
    """点「生成」时每镜先按多少秒预扣：按字数估配音时长，取不短于它的档位。

    最长档都不够是 None。这只是报价和预扣用的上限；配音出来以后
    ``fit_seconds`` 按真实时长改成够用的最小档位，多扣的退回。
    """
    lines = script.get("lines") or []
    rules = features_table.get(script.get("feature"))
    result: list[int | None] = []
    for index, spec in enumerate(script.get("shots") or []):
        chars = sum(len(scripts.plain(lines[i].get("text", ""))) for i in spec["lines"])
        estimate = scripts.estimate_seconds(chars, len(spec["lines"]))
        estimate = rules.clip_need(script, index, estimate)
        result.append(provider.seconds_at_least(model, estimate))
    return result


def seconds_for_voice(model: str, need: float, planned: int) -> int:
    """这一镜真正提交多少秒：不短于配音（加一点富余）的最小档位，不超过预扣的档位。"""
    try:
        fitted = provider.seconds_at_least(model, need + CLIP_MARGIN)
    except EcomVideoError:
        return planned
    return min(planned, fitted) if fitted else planned


def fit_seconds(
    session: Session,
    project: EcomVideoProjectRecord,
    shots: list[EcomVideoShotRecord],
    needs: list[float],
) -> None:
    """配音出来了：还没出片的镜头按真实配音时长改档位，预扣跟着改小。

    只会改短（配音是按预扣档位减 0.3 秒的上限配的），所以不会多扣；
    视频仍然不短于配音，合成时不用补帧。
    """
    changed: list[EcomVideoShotRecord] = []
    for shot, need in zip(shots, needs, strict=True):
        if shot.video_status != "idle" or shot.video_file:
            continue
        fitted = seconds_for_voice(str(shot.video_model), need, int(shot.seconds))
        if fitted != int(shot.seconds):
            shot.seconds = fitted
            changed.append(shot)
    if not changed:
        return
    session.flush()
    for shot in changed:
        billing.release(
            session,
            shot.id,
            owner_type=project_billing.OWNER_TYPE,
            action=project_billing.VIDEO,
        )
    try:
        with session.begin_nested():
            project_billing.hold(session, project, videos=changed)
    except ApiError:
        # 这里没扣上不要紧：镜头开始出片时 _start_clip 会再扣一次
        logger.warning("ecom talk re-hold after voice failed project=%s", project.id)


def _video_price(model: str, seconds: int) -> int:
    project_billing.check_video_model(model, stored=True)
    spec = gen_catalog.for_upstream("video", model)
    assert spec is not None
    return gen_catalog.quote(
        spec, {"seconds": gen_catalog.nearest_seconds(spec, seconds)}
    )


@dataclass
class _Plan:
    model: str
    seconds: list[int]
    need_voice: bool
    # 不配音的片子第一次生成：不等配音，点生成时直接排好每镜的时间
    lay_silent: bool
    images: list[EcomVideoShotRecord]
    videos: list[EcomVideoShotRecord]
    parts: dict[str, int]

    @property
    def credits(self) -> int:
        return sum(self.parts.values())


def _plan(
    project: EcomVideoProjectRecord,
    shots: list[EcomVideoShotRecord],
    *,
    strict: bool,
) -> _Plan:
    """What 「生成视频」 still has to make and what it costs (nothing is changed)."""
    script = script_of(project)
    first_run = not script.get("voice_track")
    silent = is_silent(script)
    need_voice = first_run and not silent
    model = pick_model() if first_run else str(shots[0].video_model if shots else "")
    if not model:
        raise ApiError(503, "ECOM_TALK_NO_MODEL", "视频模型暂时不可用，请稍后再试。")
    seconds: list[int] = []
    if first_run and silent:
        seconds = [silent_seconds(model)] * len(shots)
    elif need_voice:
        for number, value in enumerate(planned_seconds(script, model), 1):
            if value is None and strict:
                raise ApiError(
                    422,
                    "ECOM_TALK_LINES_TOO_LONG",
                    f"第 {number} 个镜头的句子太长，一个镜头放不下，"
                    "请把这一镜的句子改短一些。",
                )
            seconds.append(value or max(STEPS_NEEDED))
    else:
        seconds = [int(shot.seconds) for shot in shots]
    images = [
        shot
        for shot in shots
        if not (shot.image_status == "ready" and shot.image_file)
        and shot.video_status != SKIPPED
    ]
    videos = [
        shot
        for shot in shots
        if (shot.video_status != "ready" or shot in images)
        and shot.video_status != SKIPPED
    ]
    chars = int(script.get("chars") or 0)
    parts = {
        "voice": voice_price(chars) if need_voice else 0,
        "images": project_billing.image_price(project) * len(images),
        "videos": sum(
            _video_price(model, seconds[shots.index(shot)]) for shot in videos
        ),
        "lip": lip_price(project, [shots.index(shot) for shot in videos]),
    }
    return _Plan(
        model, seconds, need_voice, first_run and silent, images, videos, parts
    )


def quote(
    project: EcomVideoProjectRecord, shots: list[EcomVideoShotRecord]
) -> dict[str, Any]:
    """按钮上显示的总积分（不落库）。``lip``：这个功能有「口型精修」时，开它要多花
    多少、多等多久（页面在开关旁边写明；开着时已经算进 ``credits``）。"""
    _require_script(project, shots)
    plan = _plan(project, shots, strict=False)
    result: dict[str, Any] = {"credits": plan.credits, "parts": plan.parts}
    rules = features_table.of(project.settings)
    if rules.refine_quote is not None:
        result["lip"] = rules.refine_quote(script_of(project), None)
    return result


def _require_script(
    project: EcomVideoProjectRecord, shots: list[EcomVideoShotRecord]
) -> None:
    if project.mode != "talk":
        raise ApiError(422, "ECOM_TALK_ONLY", "只有手持讲解项目支持这个操作。")
    if project.plan_status == "planning":
        raise ApiError(409, "ECOM_VIDEO_BUSY", "正在写口播稿，请稍等。")
    # 镜头数以稿子为准（手持讲解、穿搭 4 镜；口播带货标准版 7 镜、短版 4 镜）
    script = script_of(project)
    if not script.get("lines") or len(shots) != len(script.get("shots") or []):
        raise ApiError(422, "ECOM_TALK_NO_SCRIPT", "还没有口播稿，先写口播稿。")


def busy(project: EcomVideoProjectRecord, shots: list[EcomVideoShotRecord]) -> bool:
    """Something of this project is being generated right now."""
    return (
        produce_of(project).get("voice") == "running"
        or project.final_status == "running"
        or any(
            shot.image_status == "running"
            or shot.video_status in {"running", "waiting"}
            for shot in shots
        )
    )


def start(
    session: Session, project: EcomVideoProjectRecord, shots: list[EcomVideoShotRecord]
) -> None:
    """「生成视频」: plan the shot lengths and hold every credit in one transaction.

    Also the retry after a stage failure: it only reserves and queues what is
    still missing. 402 ``GEN_CREDITS_INSUFFICIENT`` when the balance is short
    (the caller rolls back; nothing is held or started), 409 while generating,
    422 when a shot's lines do not fit the longest clip. The caller commits and
    then calls ``advance``.
    """
    _require_script(project, shots)
    cleanup.require_intact(project)
    if busy(project, shots):
        raise ApiError(409, "ECOM_VIDEO_BUSY", "这条视频正在生成。")
    if canon_kit.waiting(project.product):
        raise ApiError(
            409,
            "ECOM_TALK_CANON_UNCONFIRMED",
            "先确认一下标准图是不是这件商品，再生成视频。",
        )
    plan = _plan(project, shots, strict=True)
    nothing_left = not (plan.need_voice or plan.images or plan.videos)
    if nothing_left and project.final_status == "ready":
        raise ApiError(409, "ECOM_TALK_DONE", "这条视频已经生成好了。")
    spendable = billing.available(session, project.workspace_id)
    if spendable is not None and spendable < plan.credits:
        raise billing.insufficient(plan.credits, spendable, "生成这条视频")
    for shot, seconds in zip(shots, plan.seconds, strict=True):
        shot.seconds, shot.video_model = seconds, plan.model
    for shot in plan.videos:
        # 要重出的片段先回到「没有」：预扣挂在 idle 的镜头上，等首帧好了再排队
        if shot.video_status != "ready" or shot in plan.images:
            shot.video_status, shot.video_file, shot.video_error = "idle", None, None
            shot.video_task_id = None
    session.flush()
    produce = produce_of(project)
    produce.update(active=True, error=None, started_at=_now().isoformat())
    produce.pop("revoice", None)
    if plan.need_voice:
        chars = int(script_of(project).get("chars") or 0)
        hold_voice(session, project, chars)
        produce.update(stage="voice", voice="running", voice_at=None)
    else:
        if plan.lay_silent:
            lay_silent(project, shots)
        produce.update(stage="frames" if plan.images else "videos", voice="done")
    # 镜头预扣要认 produce.active（E1 的 _video_pending），所以先写状态再预扣
    project.settings = {
        **(project.settings or {}),
        "produce": produce,
        "video_model": plan.model,
        "audio": True,
    }
    session.flush()
    project_billing.hold(session, project, images=plan.images, videos=plan.videos)
    if plan.parts.get("lip"):
        hold_lip(session, project, plan.parts["lip"])
    for shot in plan.images:
        # running 且没有开始时间 = 排着队（等配音或等第 1 镜）；
        # 预扣因此不会被兜底扫描退掉
        shot.image_status, shot.image_error = "running", None
        shot.image_started_at = None
    if project.final_status != "running":
        project.final_status, project.final_error = "idle", None


def apply_settings(
    session: Session,
    settings: Settings,
    project: EcomVideoProjectRecord,
    shots: list[EcomVideoShotRecord],
    *,
    voice: str | None,
    subtitles: bool | None,
    lip: bool | None = None,
) -> None:
    """配音和字幕开关、口型精修开关（设计 3.1 ``PATCH /talk``）。

    Before the voice-over exists both are just stored. Afterwards a new voice
    re-voices and recomposes (one voice hold, clips untouched) and a subtitle
    change recomposes for free. The caller commits and calls ``advance``.
    """
    if project.mode != "talk":
        raise ApiError(422, "ECOM_TALK_ONLY", "只有手持讲解项目支持这个操作。")
    options = dict(project.settings or {})
    script = script_of(project)
    if is_silent(script) or options.get("narration") is False:
        raise ApiError(
            422, "ECOM_TALK_SILENT", "这条视频没有配音，不能换音色或开关字幕。"
        )
    voiced = bool(script.get("voice_track"))
    changing_voice = voice is not None and voice != options.get("voice")
    if changing_voice:
        assert voice is not None
        talk_voices.check(
            settings, session, project.workspace_id, project.owner_user_id, voice
        )
    changing_subtitles = subtitles is not None and subtitles != (
        options.get("subtitles") is not False
    )
    # 口型精修（只有登记了 refine 的功能）：成片前只存；成片后打开 = 预扣精修的积分
    # 并重新合成（合成前精修），关掉 = 免费重新合成
    rules = features_table.of(options)
    changing_lip = lip is not None and lip != (options.get("lip_refine") is True)
    if changing_lip and rules.refine is None:
        raise ApiError(422, "ECOM_TALK_NO_LIP", "这个功能没有口型精修。")
    if (changing_voice or changing_subtitles or changing_lip) and voiced:
        cleanup.require_intact(project)
    if (changing_voice or changing_subtitles or changing_lip) and busy(project, shots):
        raise ApiError(409, "ECOM_VIDEO_BUSY", "正在生成，完成后再改。")
    produce = produce_of(project)
    if changing_voice:
        assert voice is not None
        if voiced:
            hold_voice(session, project, int(script.get("chars") or 0))
            produce.update(
                active=True,
                stage="voice",
                voice="running",
                voice_at=None,
                revoice=True,
                previous_voice=options.get("voice"),
                error=None,
                started_at=_now().isoformat(),
            )
        options["voice"] = voice
    if subtitles is not None:
        options["subtitles"] = subtitles
    if changing_lip:
        options["lip_refine"] = lip
    options["produce"] = produce
    project.settings = options
    if (
        voiced
        and options.get("lip_refine") is True
        and (changing_voice or changing_lip)
    ):
        # 新配音或刚打开：人物镜头都要按（新的）配音重画嘴部
        hold_lip(session, project, lip_price(project, list(range(len(shots)))))
    if (
        (changing_subtitles or changing_lip)
        and voiced
        and not changing_voice
        and project.final_status in {"ready", "failed"}
    ):
        project.final_status, project.final_error = "idle", None
        produce.update(stage="compose", error=None, started_at=_now().isoformat())
        project.settings = {**options, "produce": produce}


def redo_frame(
    session: Session,
    project: EcomVideoProjectRecord,
    shots: list[EcomVideoShotRecord],
    shot: EcomVideoShotRecord,
    settings: Settings | None = None,
) -> None:
    """「重出画面」: this shot's first frame again, then its clip, then the film.

    Holds the image and the clip together (402 when short). Shot 1 does not drag
    the other shots along: they only used it to match the hand and the light.
    The caller commits and calls ``advance``.
    """
    if produce_of(project).get("voice") == "running" or not script_of(project).get(
        "voice_track"
    ):
        raise ApiError(422, "ECOM_TALK_NOT_STARTED", "先点「生成视频」。")
    if shot.image_status == "running" or shot.video_status in {"running", "waiting"}:
        raise ApiError(409, "ECOM_VIDEO_BUSY", "这个镜头正在生成。")
    if project.final_status == "running":
        raise ApiError(409, "ECOM_VIDEO_BUSY", "成片正在合成，完成后再重出。")
    cleanup.require_intact(project)
    never_made = [
        other
        for other in shots
        if other.id != shot.id and other.image_status == "idle" and not other.image_file
    ]
    if never_made and not busy(project, shots):
        # 第 1 镜首帧失败时其余镜头没开始：在这一镜上重试 = 把缺的都接着做完
        start(session, project, shots)
        return
    # 旧片段作废：先回到「没有」，新预扣才不会被当成已出片结算
    shot.video_status, shot.video_file, shot.video_error = "idle", None, None
    shot.video_task_id = None
    produce = produce_of(project)
    produce.update(
        active=True, stage="frames", error=None, started_at=_now().isoformat()
    )
    _set_produce(project, produce)
    session.flush()
    project_billing.hold(session, project, images=[shot], videos=[shot])
    add_lip(session, project, shots.index(shot), settings)
    shot.image_status, shot.image_error = "running", None
    shot.image_started_at = None


def redo_clip(
    project: EcomVideoProjectRecord,
    session: Session | None = None,
    position: int | None = None,
    settings: Settings | None = None,
) -> None:
    """「重做视频」(旧接口 ``/shots/{id}/video``): 这一次从现在算起。

    The route holds and queues the clip itself; this only marks the run so the
    waiting text counts from now. The film is recomposed by ``advance``. With
    ``session`` and ``position``, a lip-refined project also holds the refine of
    this shot (402 when short).
    """
    if produce_of(project).get("voice") == "running" or not script_of(project).get(
        "voice_track"
    ):
        raise ApiError(422, "ECOM_TALK_NOT_STARTED", "先点「生成视频」。")
    if project.final_status == "running":
        raise ApiError(409, "ECOM_VIDEO_BUSY", "成片正在合成，完成后再重做。")
    cleanup.require_intact(project)
    if session is not None and position is not None:
        add_lip(session, project, position, settings)
    produce = produce_of(project)
    produce.update(
        active=True, stage="videos", error=None, started_at=_now().isoformat()
    )
    _set_produce(project, produce)


def recompose(
    project: EcomVideoProjectRecord, shots: list[EcomVideoShotRecord]
) -> None:
    """「重新合成」: the caller commits and calls ``advance``, which starts it."""
    cleanup.require_intact(project)
    if not script_of(project).get("voice_track") or not all(
        shot.video_status == "ready" for shot in shots
    ):
        raise ApiError(422, "ECOM_VIDEO_NO_CLIPS", "镜头还没有全部生成好。")
    project.final_status, project.final_error = "idle", None
    produce = produce_of(project)
    produce.update(stage="compose", error=None, started_at=_now().isoformat())
    _set_produce(project, produce)


# ------------------------------------------------------------------ advance / sweep


def advance(
    factory: sessionmaker[Session], settings: Settings, project_id: str
) -> None:
    """Start whatever this project is ready for. Never raises; safe to repeat."""
    try:
        with _lock(project_id):
            jobs = _advance(factory, settings, project_id)
    except Exception:
        logger.exception("ecom talk advance failed project=%s", project_id)
        return
    for job, *args in jobs:
        submit(job, *args)


def _claim_frame(
    session: Session, shot_id: str, previous: datetime | None, now: datetime
) -> bool:
    shot = EcomVideoShotRecord
    same = (
        shot.image_started_at.is_(None)
        if previous is None
        else shot.image_started_at == previous
    )
    result = session.execute(
        update(shot)
        .where(shot.id == shot_id, shot.image_status == "running", same)
        .values(image_started_at=now)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1  # type: ignore[attr-defined]


def _start_clip(
    session: Session, project: EcomVideoProjectRecord, shot: EcomVideoShotRecord
) -> bool:
    """Queue this shot's clip for the engine, making sure its hold exists.

    The hold was taken at 「生成视频」; if the fallback sweep gave it back in the
    meantime (the shot sat idle through 配音 and 首帧), it is taken again here.
    Not enough credits by now → only this shot fails, with the reason.
    """
    table = EcomVideoShotRecord
    claimed = session.execute(
        update(table)
        .where(
            table.id == shot.id,
            table.video_status == "idle",
            table.image_status == "ready",
        )
        .values(
            video_status="running",
            video_error=None,
            video_task_id=None,
            video_lease_until=None,
            video_started_at=_now(),
        )
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:  # type: ignore[attr-defined]
        return False
    session.refresh(shot)
    try:
        with session.begin_nested():
            project_billing.hold(session, project, videos=[shot])
    except ApiError as exc:
        shot.video_status, shot.video_error = "failed", exc.message
    return True


def _advance(
    factory: sessionmaker[Session], settings: Settings, project_id: str
) -> list[tuple[Any, ...]]:
    jobs: list[tuple[Any, ...]] = []
    now = _now()
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None or project.mode != "talk":
            return jobs
        produce = produce_of(project)
        script = script_of(project)
        if produce["stage"] == "idle" or not script:
            return jobs
        voicing = produce.get("voice") == "running"
        held = held_back(session, settings, project)
        if bool(produce.get("queued")) != held:
            # 记下来给页面看：排在后面还没开始的项目显示「排队中」，不是卡住
            produce["queued"] = held
            _set_produce(project, produce)
            if held or voicing:
                session.commit()
            # 轮到了：和下面「开始出片段」一起提交。先单独提交的话，页面正好在这中间
            # 查一次，会看到「不排队、片段也没开始」，闪一下「生成中断了」
        if voicing:
            started = _parse(produce.get("voice_at"))
            stale = started is None or now - started > VOICE_LEASE
            if stale and not held and f"voice:{project_id}" not in _RUNNING:
                produce["voice_at"] = now.isoformat()
                _set_produce(project, produce)
                session.commit()
                jobs.append((run_voice, factory, settings, project_id))
            if produce.get("revoice"):
                return jobs  # 换音色：片段都在，只等新配音
            # 第一次配音：首帧不用等它（只有出视频才要每镜的秒数），下面照常出首帧
        elif not script.get("voice_track"):
            return jobs  # 配音失败，等用户重新生成
        shots = _ordered(session, project_id)
        if not shots:
            return jobs
        touched: list[str] = []
        first = shots[0]
        # ---- 首帧：第 1 镜先出，好了再出其余（它们拿它对齐手和光线）。
        # 功能登记了 ``frame_anchor``（桌拍）：等它指定的那一镜出好才轮到这一镜
        anchor_of = features_table.of(project.settings or {}).frame_anchor
        for at, shot in enumerate(shots):
            if shot.image_status != "running":
                continue
            began = shot.image_started_at
            if began is None:
                ready_to_go = not held and (
                    shot.id == first.id
                    or (
                        first.image_status == "ready"
                        and not (
                            anchor_of is not None
                            and shots[
                                min(anchor_of(script, at) or 0, len(shots) - 1)
                            ].image_status
                            == "running"
                        )
                    )
                )
                if ready_to_go and _claim_frame(session, shot.id, None, now):
                    jobs.append((run_frame, factory, settings, shot.id))
            elif (
                now - _aware(began) > FRAME_LEASE and f"frame:{shot.id}" not in _RUNNING
            ) and _claim_frame(session, shot.id, began, now):
                jobs.append((run_frame, factory, settings, shot.id))
        waiting = [
            shot
            for shot in shots[1:]
            if shot.image_status == "running" and shot.image_started_at is None
        ]
        if first.image_status == "failed" and waiting:
            # 第 1 镜失败：其余镜头不开始，整个阶段停住。首帧和视频的预扣退回；
            # 配音已经做了（或正在做），照常结算，重新生成时不再配、不再扣
            for shot in waiting:
                shot.image_status = "idle"
            produce.update(
                active=False,
                error=(
                    "生成服务暂时不可用，请稍后再试。"
                    if _quota(first.image_error)
                    else "第 1 个镜头的首帧图没有生成成功，其余镜头没有开始。"
                )
                + "首帧图和视频的积分已退回；配音已经配好的照常扣，"
                "重新生成时不再扣配音。",
            )
            touched = [shot.id for shot in shots]
        # ---- 视频：配音和首帧都好了、片段是空的，就交给引擎
        for shot in shots:
            if (
                not voicing
                and not held
                and shot.image_status == "ready"
                and shot.image_file
                and shot.video_status == "idle"
                and shot.video_prompt.strip()
                and _start_clip(session, project, shot)
            ):
                touched.append(shot.id)
        session.flush()
        # ---- 合成：镜头都好了、成片不是最新
        if not voicing and _all_done(shots):
            table = EcomVideoProjectRecord
            used = script.get("final_clips")
            if (
                project.final_status == "ready"
                and used
                and used != [str(shot.video_file) for shot in shots]
            ):
                # 成片出过之后有镜头重做了：成片不再是最新的
                project.final_status, project.final_started_at = "idle", None
                session.flush()
            began = project.final_started_at
            stale = (
                project.final_status == "running"
                and began is not None
                and now - _aware(began) > COMPOSE_LEASE
                and f"final:{project_id}" not in _RUNNING
            )
            if project.final_status == "idle" or stale:
                claimed = session.execute(
                    update(table)
                    .where(
                        table.id == project_id,
                        table.final_status == project.final_status,
                        table.final_started_at.is_(None)
                        if began is None
                        else table.final_started_at == began,
                    )
                    .values(
                        final_status="running", final_error=None, final_started_at=now
                    )
                    .execution_options(synchronize_session=False)
                )
                if claimed.rowcount == 1:  # type: ignore[attr-defined]
                    session.refresh(project)
                    jobs.append((run_talk_compose, factory, settings, project_id))
        stage, _error = stage_of(project, shots)
        if stage != produce["stage"] or (stage in {"ready", "failed"}) == bool(
            produce["active"]
        ):
            produce["stage"] = stage
            if stage in {"ready", "failed"}:
                produce["active"] = False
                if stage == "failed":
                    touched = [shot.id for shot in shots]  # 没用上的预扣退回
            _set_produce(project, produce)
        if stage in {"ready", "failed"}:
            # 这一条不占名额了：同一个用户排着队的项目可以开始（重复调用无妨）
            for other in _waiting_projects(session, project):
                jobs.append((advance, factory, settings, other))
        session.flush()
        if touched:
            project_billing.after_change(
                session, settings, project_id, sorted(set(touched))
            )
        session.commit()
    return jobs


def sweep(factory: sessionmaker[Session], settings: Settings) -> None:
    """About once a minute: pick up talk projects nobody is driving (restarts).

    Never raises. Looks at talk projects touched in the last day that are in
    progress or whose film is not the latest.
    """
    try:
        with factory() as session:
            rows = session.execute(
                select(
                    EcomVideoProjectRecord.id,
                    EcomVideoProjectRecord.settings,
                    EcomVideoProjectRecord.final_status,
                )
                .where(
                    EcomVideoProjectRecord.mode == "talk",
                    EcomVideoProjectRecord.updated_at > _now() - SWEEP_WINDOW,
                )
                .order_by(EcomVideoProjectRecord.updated_at.desc())
                .limit(200)
            ).all()
        due = []
        for project_id, options, final_status in cast(Any, rows):
            produce = (options or {}).get("produce") or {}
            stage = produce.get("stage") or "idle"
            if stage in IN_PROGRESS or (stage != "idle" and final_status != "ready"):
                due.append(str(project_id))
    except Exception:
        logger.exception("ecom talk sweep failed")
        return
    for project_id in due:
        advance(factory, settings, project_id)
    if _real(project_billing, "hold_voice") is None:
        _sweep_voice_holds(factory)
    _sweep_lip_holds(factory)


# ------------------------------------------------------------------ 配音


def channel_voice(
    settings: Settings, session: Session, project: EcomVideoProjectRecord, key: str
) -> str:
    """音色 id → 配音通道认的音色（``speak_lines`` 要的是后者）。

    克隆音色在这里再核一遍归属和状态，用不了抛 ``EcomVideoError``（中文原因）。
    """
    try:
        return talk_voices.channel(
            settings, session, project.workspace_id, project.owner_user_id, key
        )
    except ApiError as exc:
        raise EcomVideoError("ECOM_TALK_VOICE_FAILED", exc.message) from None


def run_voice(
    factory: sessionmaker[Session], settings: Settings, project_id: str
) -> None:
    """配音、校语速、排时间；然后按配音时间写每镜的视频提示词。"""
    key = f"voice:{project_id}"
    _RUNNING.add(key)
    try:
        _run_voice(factory, settings, project_id)
    finally:
        _RUNNING.discard(key)
    advance(factory, settings, project_id)


def _run_voice(
    factory: sessionmaker[Session], settings: Settings, project_id: str
) -> None:
    speak, line_type = voice_api()
    directory = pipeline.project_dir(settings, project_id)
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None or produce_of(project).get("voice") != "running":
            return
        produce = produce_of(project)
        produce["voice_at"] = _now().isoformat()
        _set_produce(project, produce)
        script = script_of(project)
        shots = _ordered(session, project_id)
        options = dict(project.settings or {})
        voice = str(options.get("voice") or default_voice())
        target = float(
            options.get("target_seconds") or script.get("target_seconds") or 30
        )
        # 第一次配音：镜头档位还是估的，留 0.3 秒；换音色：片段已经出好、长度是
        # 整秒，新配音只要不超过片段（留合成要的那点富余），成片长度以现有配音
        # 为准（片段是按它取的档位，再去凑 30 秒会和每镜的上限打架，校不进去）
        margin = CLIP_MARGIN if produce.get("revoice") else 0.3
        previous_total = float((script.get("voice_track") or {}).get("total") or 0)
        if produce.get("revoice") and previous_total > 0:
            target = previous_total
        rules = features_table.of(options)
        if not produce.get("revoice"):
            target = rules.voice_target(script, target)
        limits = [
            max(1.0, rules.voice_limit(script, index, int(shot.seconds) - margin))
            for index, shot in enumerate(shots)
        ]
        lines = [
            line_type(text=str(line["text"]), shot=int(line["shot"]))
            for line in script["lines"]
        ]
        revoicing = bool(produce.get("revoice"))
        channel: str | None = None
        error: str | None = None
        try:
            channel = channel_voice(settings, session, project, voice)
        except EcomVideoError as exc:
            error = exc.message  # 克隆音色选完之后被删了，或者暂时用不了
        session.commit()
    track: Any = None
    for attempt in range(VOICE_TRIES):
        again = attempt + 1 < VOICE_TRIES
        try:
            if channel is None:
                again = False  # 音色用不了：再配也一样
                raise EcomVideoError("ECOM_TALK_VOICE_FAILED", error or "")
            track = speak(
                settings,
                voice=channel,
                lines=lines,
                directory=directory,
                target_seconds=target,
                shot_limits=limits,  # 硬上限：余量在上面减过了
                # 换音色：片段长度已经定了，新配音略长时允许小幅加快去贴合
                **({"max_tempo": REVOICE_TEMPO} if revoicing else {}),
            )  # 起步语速档由 speak_lines 自己记（每个音色上次校进去的那一档）
            error = None
            break
        except EcomVideoError as exc:
            error = exc.message
            if exc.code == "ECOM_TALK_VOICE_FIT":
                again = False  # 配音放不进镜头：是稿子和音色的事，再配也一样
        except Exception:
            logger.exception("ecom talk voice failed project=%s", project_id)
            error = "配音没有成功，请重试。"
        if not again:
            break
        usage.note(directory, "voice_retry")
        logger.warning("ecom talk voice retry project=%s reason=%s", project_id, error)
        if not settings.ecom_video_mock:
            time.sleep(STEP_RETRY_WAIT)
    # 拿项目锁再读写：advance 在锁里读 produce、中途会写回（记排队），不排开的话
    # 它会把读到的「配音中」连同排队标记一起写回去，盖掉这里写的「配好了」，
    # 项目要等配音租约（6 分钟）过期重配
    with _lock(project_id), factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            return
        produce = produce_of(project)
        if produce.get("voice") != "running":
            return
        shots = _ordered(session, project_id)
        revoice = bool(produce.pop("revoice", False))
        previous = produce.pop("previous_voice", None)
        if error is not None or track is None:
            release_voice(session, project_id)
            if revoice:
                # 换音色没成功：音色换回去，原来的成片不动
                produce.update(
                    voice="done",
                    error=f"换音色没有成功，仍是原来的配音：{error}配音的积分已退回。",
                )
                project.settings = {
                    **(project.settings or {}),
                    "voice": previous,
                    "produce": produce,
                }
            else:
                # 第 1 镜首帧和配音是同时开始的：还在出的那张不要了（run_frame 回来
                # 看到状态不是 running 会把图丢掉），预扣退回；已经出好的留着，
                # 照常计费，重新生成时不再出
                for shot in shots:
                    if shot.image_status == "running":
                        shot.image_status, shot.image_started_at = "idle", None
                kept = any(shot.image_status == "ready" for shot in shots)
                produce.update(
                    active=False,
                    stage="failed",
                    voice="failed",
                    error=f"{error}已经出的首帧图会留着，其余积分已退回。"
                    if kept
                    else f"{error}积分已全部退回。",
                )
                _set_produce(project, produce)
                session.flush()
                project_billing.after_change(
                    session, settings, project_id, [shot.id for shot in shots]
                )
            session.commit()
            return
        tempo_lines = int(getattr(track, "tempo_lines", 0) or 0)
        if tempo_lines:
            usage.note(
                directory,
                "tempo",
                lines=tempo_lines,
                factor=float(getattr(track, "tempo", 1.0) or 1.0),
            )
            logger.warning(
                "ecom talk revoice tempo project=%s lines=%s factor=%s",
                project_id,
                tempo_lines,
                getattr(track, "tempo", None),
            )
        script = script_of(project)
        new_lines = [dict(line) for line in script["lines"]]
        for line, spoken in zip(new_lines, track.lines, strict=True):
            line.update(
                audio=Path(str(spoken.file)).name,
                dur=round(float(spoken.seconds), 2),
                start=round(float(spoken.start), 2),
                end=round(float(spoken.end), 2),
            )
        specs = [dict(spec) for spec in script["shots"]]
        for spec, need in zip(specs, track.shot_seconds, strict=True):
            spec["need"] = round(float(need), 2)
        script.update(
            lines=new_lines,
            shots=specs,
            voice_track={
                "speed": float(track.speed),
                "total": round(float(track.total), 2),
                "rate": round(float(track.rate), 2),
                "voice": voice,
            },
        )
        if not revoice:
            rules = features_table.of(project.settings)
            fit_seconds(
                session,
                project,
                shots,
                [
                    rules.clip_need(script, index, float(spec["need"]))
                    for index, spec in enumerate(specs)
                ],
            )
            for position, shot in enumerate(shots):
                shot.video_prompt = rules.beat_prompt(
                    script, position, int(shot.seconds)
                )[:6000]
        _set_script(project, script)
        settle_voice(session, project_id)
        produce.update(voice="done", error=None)
        if revoice and project.final_status != "running":
            project.final_status, project.final_error = "idle", None  # 用新配音重合成
        _set_produce(project, produce)
        session.commit()


# ------------------------------------------------------------------ 首帧


def _mock_frame(source: Path | None, aspect: str, prompt: str) -> bytes:
    """模拟通道：不调生图，用商品图补边当首帧。"""
    if MOCK_FAIL in prompt:
        raise EcomVideoError(
            "ECOM_VIDEO_IMAGE_REJECTED", "首帧图没有生成成功（模拟失败）。"
        )
    size = provider.ASPECTS.get(aspect, (720, 1280))
    try:
        assert source is not None
        with Image.open(source) as image:
            frame = pipeline.pad_frame(image, aspect)
    except (AssertionError, OSError, Image.DecompressionBombError):
        frame = Image.new("RGB", size, (138, 132, 119))
    out = io.BytesIO()
    frame.save(out, "JPEG", quality=88)
    return out.getvalue()


def checked_frame(
    settings: Settings,
    check: Callable[[Settings, dict[str, Any], int, list[Path], Path], str],
    *,
    script: dict[str, Any],
    position: int,
    products: list[Path],
    directory: Path,
    name: str,
    hosted: str | None,
    redraw: Callable[[str], tuple[bytes, str | None]],
    stem: str,
    redos: int = FRAME_REDOS,
) -> tuple[str, str | None]:
    """首帧出图后按功能的规则看一次；有问题就把问题写进提示词重出，最多重出
    ``redos`` 次（功能表的 ``frame_redos``）。返回最后用的那张（文件名、托管地址）。

    重出失败（通道拒绝）或重出到头仍有问题，都用手上最新的一张继续，不让整条
    片子停在这里；重出到头仍有问题的留一个记号（``unsure_mark``）。每一次的结果
    记日志。多出的图不向用户另收积分。
    """
    for attempt in range(redos + 1):
        problem = check(settings, script, position, products, directory / name)
        usage.note(directory, "frame_check", shot=position, passed=not problem)
        logger.info(
            "ecom talk frame check shot=%s attempt=%s problem=%s",
            stem,
            attempt + 1,
            problem or "-",
        )
        if not problem:
            break
        if attempt == redos:
            # 重出到头还是有问题：不卡住流程，用这一张，并留一个记号（成片页在
            # 这一镜上给一句提示）。记号跟着图片文件名走，重出画面后自然失效
            unsure_mark(directory / name).write_text(problem, encoding="utf-8")
            break
        logger.warning(
            "ecom talk frame redraw shot=%s attempt=%s problem=%s",
            stem,
            attempt + 2,
            problem,
        )
        try:
            data, again = redraw(f"{FRAME_FIX}{problem}。")
        except EcomVideoError:
            break
        fresh = f"{stem}-{uuid4().hex[:6]}{provider.image_suffix(data)}"
        (directory / fresh).write_bytes(data)
        (directory / name).unlink(missing_ok=True)
        name, hosted = fresh, again
    return name, hosted


def draw_frame(
    settings: Settings,
    directory: Path,
    position: int,
    why: str,
    prompt: str,
    references: list[Path],
    aspect: str,
    model: str,
    *,
    video_model: str = "",
) -> tuple[bytes, str | None]:
    """向通道要一张首帧图，并记账（``why``：first 第一次出 / redraw 核对没过重出）。

    被通道拒绝（回复里提到审核的 4xx，例如 477「需要审核，请更换提示词后重试」）
    或服务不可用时，隔 ``FRAME_RETRY_WAIT`` 秒原样再发 1 次，仍不行才算失败。
    提示词一个字不改：不是去绕审核，是这类拒绝多数是偶发的（12-03 两条线共 7 次，
    原样重发都过了）。别的 4xx ``storyboard_image`` 自己已经重发过，这里不再发。

    主通道最后还是额度不足、不可用（5xx、超时、连不上）时，开了
    ``ecom_frame_fallback`` 就这一张改走备用线路（artflow）。备用出的图没有公网
    地址，所以只在 ``video_model`` 收 data URI 时切；只收公网地址的型号照原样失败。
    能切备用时，主通道连不上（建连接超过 ``IMAGE_CONNECT_TIMEOUT`` 秒、连接被拒、
    域名解析失败）不再原样重发，直接切。积分不变：仍是这一镜首帧的那一笔。
    """
    quick = provider.fallback_possible(settings, video_model)
    for attempt in range(2):
        try:
            data, hosted = provider.storyboard_image(
                settings, prompt, references, aspect, model, fail_fast=quick
            )
        except EcomVideoError as exc:
            # 通道额度用完（ChannelQuota）不在这两类里：重发也一样，立即失败；
            # 连不上（ImageUnreachable，只在能切备用时报）也不再重发
            again = (
                attempt == 0
                and not isinstance(exc, provider.ImageUnreachable)
                and (
                    exc.code in FRAME_RETRY_CODES
                    or (isinstance(exc, provider.ImageRejected) and exc.final)
                )
            )
            usage.note(directory, "image_refused", shot=position, code=exc.code)
            logger.warning(
                "ecom talk frame refused dir=%s shot=%s code=%s retry=%s",
                directory.name,
                position + 1,
                exc.code,
                again,
            )
            if again:
                time.sleep(FRAME_RETRY_WAIT)
                continue
            if not provider.fallback_ready(settings, exc):
                raise
            if not provider.takes_data_frame(video_model):
                logger.warning(
                    "ecom talk frame fallback skipped dir=%s shot=%s video_model=%s "
                    "(needs a hosted frame)",
                    directory.name,
                    position + 1,
                    video_model,
                )
                raise
            data = provider.fallback_image(settings, prompt, references, aspect)
            usage.note(
                directory,
                "image",
                shot=position,
                why=why,
                retried=bool(attempt),
                route="fallback",
                main_code=exc.code,
            )
            logger.warning(
                "ecom talk frame fallback used dir=%s shot=%s main_code=%s",
                directory.name,
                position + 1,
                exc.code,
            )
            return data, None
        usage.note(directory, "image", shot=position, why=why, retried=bool(attempt))
        return data, hosted
    raise AssertionError("unreachable")


def unsure_mark(frame: Path) -> Path:
    """首帧没过功能自己的核对、但仍然用了它时留的记号文件。"""
    return frame.with_name(frame.name + ".unsure")


def run_frame(factory: sessionmaker[Session], settings: Settings, shot_id: str) -> None:
    """One shot's first frame (小样 ``step_frames3``)，然后这一镜的视频排队。"""
    key = f"frame:{shot_id}"
    _RUNNING.add(key)
    try:
        project_id = _run_frame(factory, settings, shot_id)
    finally:
        _RUNNING.discard(key)
    if project_id:
        advance(factory, settings, project_id)


def _run_frame(
    factory: sessionmaker[Session], settings: Settings, shot_id: str
) -> str | None:
    with factory() as session:
        shot = session.get(EcomVideoShotRecord, shot_id)
        if shot is None or shot.image_status != "running":
            return None
        project = session.get(EcomVideoProjectRecord, shot.project_id)
        if project is None:
            return None
        project_id = project.id
        directory = pipeline.project_dir(settings, project_id)
        options = dict(project.settings or {})
        aspect = str(options.get("aspect") or "9:16")
        model = str(options.get("image_model") or provider.IMAGE_MODELS[0][0])
        products = [
            directory / str(name)
            for name in (project.files or {}).get("product_images", [])
        ]
        # 定妆过的项目（稳定性开关）：首帧参考和核对只认标准图
        products = canon_kit.frame_products(project.product, directory) or products
        rules = features_table.of(options)
        lead = rules.follow()
        base = shot.image_prompt.removeprefix(lead)
        ordered = _ordered(session, project_id)
        first = ordered[0]
        anchor: EcomVideoShotRecord | None = None
        if shot.id != first.id and rules.frame_anchor is not None:
            # 功能指定对齐哪一镜（桌拍：前面最近一个状态变了的镜头）；那一镜没出好
            # （失败了）就往前找最近一个出好的
            at = next(i for i, other in enumerate(ordered) if other.id == shot.id)
            wanted = min(rules.frame_anchor(script_of(project), at) or 0, at - 1)
            anchor = next(
                (
                    other
                    for other in reversed(ordered[: wanted + 1])
                    if other.image_status == "ready" and other.image_file
                ),
                first,
            )
        elif shot.id != first.id:
            anchor = first
        elif rules.first_follows_peer:
            # 重出第 1 镜：画面里有人的功能要带上别的镜头，否则会换一个人
            anchor = next(
                (
                    other
                    for other in (*ordered[2:], *ordered[1:2])
                    if other.image_status == "ready" and other.image_file
                ),
                None,
            )
        if anchor is not None and anchor.image_status == "ready" and anchor.image_file:
            # 商品图前 2 张 + 同一条片子里另一个镜头的首帧（第 2 镜起是第 1 镜的）：
            # 只用来对齐同一双手 / 同一个人、同一件商品、同一个地方、同一种光线
            prompt = lead + base
            references = [*products[:2], directory / str(anchor.image_file)]
        else:
            prompt, references = base, products[:3]
        refs = features_table.refs_of(project.files, directory)
        if not canon_kit.unbox_allowed(project.product):
            refs = {
                k: v for k, v in refs.items() if k != features_table.refs_kit.PACKAGE
            }
        if rules.frame_refs is not None and refs:
            # 用户另外给了模特 / 场景照（穿搭上身）：每镜都带上，提示词前面写清每张
            # 参考图是什么；另一个镜头的首帧照样带
            peer = (
                directory / str(anchor.image_file)
                if anchor is not None
                and anchor.image_status == "ready"
                and anchor.image_file
                else None
            )
            prompt, references = rules.frame_refs(base, products, refs, peer)
        script = script_of(project)
        position = next(
            (index for index, other in enumerate(ordered) if other.id == shot.id), 0
        )
        video_model = str(shot.video_model or options.get("video_model") or "")
    name: str | None = None
    hosted: str | None = None
    error: str | None = None
    try:
        if settings.ecom_video_mock:
            data = _mock_frame(products[0] if products else None, aspect, prompt)
        else:
            data, hosted = draw_frame(
                settings,
                directory,
                position,
                "first",
                prompt,
                references,
                aspect,
                model,
                video_model=video_model,
            )
        name = f"shot-{shot_id[:8]}-{uuid4().hex[:6]}{provider.image_suffix(data)}"
        (directory / name).write_bytes(data)
        if rules.frame_check is not None and not settings.ecom_video_mock:
            name, hosted = checked_frame(
                settings,
                rules.frame_check,
                script=script,
                position=position,
                products=products,
                directory=directory,
                name=name,
                hosted=hosted,
                redraw=lambda fix: draw_frame(
                    settings,
                    directory,
                    position,
                    "redraw",
                    prompt + fix,
                    references,
                    aspect,
                    model,
                    video_model=video_model,
                ),
                stem=f"shot-{shot_id[:8]}",
                redos=rules.frame_redos,
            )
    except EcomVideoError as exc:
        error = exc.message
    except Exception:
        logger.exception("ecom talk frame failed shot=%s", shot_id)
        error = "首帧图生成失败，请重试。"
    with factory() as session:
        shot = session.get(EcomVideoShotRecord, shot_id)
        if shot is None:
            return project_id
        if shot.image_status != "running":
            if name:
                (directory / name).unlink(missing_ok=True)
            return project_id
        if error is not None or name is None:
            shot.image_status, shot.image_error = "failed", error
        else:
            shot.image_file, shot.image_status, shot.image_error = name, "ready", None
            shot.image_url, shot.image_prompt = hosted, prompt
            if shot.video_status != "running":
                # 首帧换了，旧片段不再对应；新片段在同一个事务里排队
                shot.video_status, shot.video_file = "idle", None
                session.flush()
                project = session.get(EcomVideoProjectRecord, project_id)
                # 配音还在做（它和第 1 镜首帧同时开始）：这一镜的秒数和提示词还没定，
                # 等配音完成后的 advance 来排
                if (
                    project is not None
                    and shot.video_prompt.strip()
                    and produce_of(project).get("voice") != "running"
                    and script_of(project).get("voice_track")
                ):
                    _start_clip(session, project, shot)
        session.flush()
        project_billing.after_change(session, settings, project_id, [shot_id])
        session.commit()
    return project_id


# ------------------------------------------------------------------ 合成和尺子


def run_talk_compose(
    factory: sessionmaker[Session], settings: Settings, project_id: str
) -> None:
    """裁到配音长度、混音、字幕（E1 ``compose_talk``），然后过尺子。"""
    key = f"final:{project_id}"
    _RUNNING.add(key)
    try:
        _run_compose(factory, settings, project_id)
    finally:
        _RUNNING.discard(key)
    advance(factory, settings, project_id)


def _run_compose(
    factory: sessionmaker[Session], settings: Settings, project_id: str
) -> None:
    compose, clip_type = compose_api()
    directory = pipeline.project_dir(settings, project_id)
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None or project.final_status != "running":
            return
        script = script_of(project)
        shots = _ordered(session, project_id)
        options = dict(project.settings or {})
        size = provider.ASPECTS.get(str(options.get("aspect") or "9:16"), (720, 1280))
        used_files = [str(shot.video_file) for shot in shots]
        skipped = {shot.position for shot in shots if shot.video_status == SKIPPED}
        ready = bool(script.get("voice_track")) and _all_done(shots)
        clips = [
            clip_type(file=directory / str(shot.video_file), need=float(spec["need"]))
            for shot, spec in zip(shots, script.get("shots") or [], strict=False)
            if ready and shot.position not in skipped
        ]
        # 用户跳过的镜头：稿子里这一镜和它的句子去掉，后面的句子往前挪
        script = without_shots(script, skipped)
        silent = is_silent(script)
        name = f"final-{uuid4().hex[:8]}.mp4"
        rules = features_table.of(options)
        voice_key = str(
            (script.get("voice_track") or {}).get("voice") or default_voice()
        )
        try:
            voice_id = channel_voice(settings, session, project, voice_key)
        except EcomVideoError:
            # 只有个别句子要重配时才用得到；音色用不了就不重配，照现有配音合成
            voice_id = voice_key
    error: str | None = None
    composed: Any = None
    ruler: dict[str, Any] = {}
    retimed: Any = None
    refined: set[int] = set()
    if ready and not silent and rules.refine is not None and options.get("lip_refine"):
        # 口型精修：人物镜头先交给视频数字人按配音重画嘴部（几分钟，不占合成锁）；
        # 做成的镜头换用新片段，没做成的用原来的。新做成的按镜头计积分，其余退回
        clips, refined = _refine(factory, settings, project_id, script, clips)
    base_script, base_clips = script, clips

    def build() -> tuple[Any, dict[str, Any], Any]:
        """合成一次：(成片, 尺子, 换声音的结果)。每次都从原稿和原片段开始。"""
        script, clips = base_script, list(base_clips)
        lines = list(script.get("lines") or [])
        # 不配音：没有配音轨和字幕，保留片段自带的环境声并压到合适的响度
        voice = (
            []
            if silent
            else [
                (directory / str(line["audio"]), float(line["start"])) for line in lines
            ]
        )
        captions = (
            [
                (float(line["start"]), float(line["end"]), str(line["text"]))
                for line in lines
            ]
            if options.get("subtitles") is not False and not silent
            else None
        )
        extra: dict[str, Any] = {"ambient_only": True} if silent else {}
        title = rules.title_rows(script, options)
        if title:
            extra["title"] = title  # 顶部标题条（桌拍带货）
        redone: Any = None
        measured: dict[str, Any] = {}
        with _heavy(settings, project_id):
            try:
                if rules.dub is not None and not silent:
                    # 人物对镜头说话的功能：照片段里实际的人声重排配音和每镜的长度
                    redone = rules.dub(
                        settings,
                        directory,
                        script,
                        [clip.file for clip in clips],
                        voice_id,
                    )
                    script = retimed_script(script, redone)
                    lines = list(script["lines"])
                    clips = [
                        clip_type(file=file, need=need) for file, need in redone.clips
                    ]
                    voice = list(redone.voice)
                    if captions is not None:
                        captions = [
                            (
                                float(line["start"]),
                                float(line["end"]),
                                str(line["text"]),
                            )
                            for line in lines
                        ]
                    # 片头已经按开口的位置裁好
                    extra = {**extra, "trim_static_head": 0.0}
                clips = with_cuts(rules, script, clips, clip_type)
                made = compose(
                    settings,
                    clips=clips,
                    voice=voice,
                    captions=captions,
                    size=size,
                    target=directory / name,
                    **extra,
                )
                try:
                    measured = measure(settings, script, Path(made.file), made)
                except Exception:
                    logger.exception("ecom talk ruler failed project=%s", project_id)
            finally:
                if redone is not None:
                    for file in redone.made:
                        Path(file).unlink(missing_ok=True)
        return made, measured, redone

    for attempt in range(COMPOSE_TRIES):
        again = attempt + 1 < COMPOSE_TRIES
        try:
            if not ready:
                again = False
                raise EcomVideoError("ECOM_VIDEO_NO_CLIPS", "镜头还没有全部生成好。")
            composed, ruler, retimed = build()
            error = None
            break
        except EcomVideoError as exc:
            error = exc.message
        except Exception:
            logger.exception("ecom talk compose failed project=%s", project_id)
            error = "成片合成失败，请重试。"
        if not again:
            break
        # 合成失败（ffmpeg 被杀、磁盘或内存一时不够等）：片段和配音都在，再合 1 次
        (directory / name).unlink(missing_ok=True)
        usage.note(directory, "compose_retry")
        logger.warning(
            "ecom talk compose retry project=%s reason=%s", project_id, error
        )
        if not settings.ecom_video_mock:
            time.sleep(STEP_RETRY_WAIT)
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        if project is None:
            return
        produce = produce_of(project)
        if error is not None or composed is None:
            project.final_status, project.final_error = "failed", error
            produce.update(active=False, stage="failed")
            _set_produce(project, produce)
            session.commit()
            return
        shots = _ordered(session, project_id)
        if [str(shot.video_file) for shot in shots] != used_files:
            # 合成期间有镜头重做了：这一版作废，下一轮 advance 再合
            (directory / name).unlink(missing_ok=True)
            project.final_status, project.final_started_at = "idle", None
            session.commit()
            return
        script = script_of(project)
        if retimed is not None and not skipped:
            # 跳过了镜头时换声音的结果对不上原稿的句子，不写回（成片照样用了它）
            script = retimed_script(script, retimed)
        specs = [dict(spec) for spec in script.get("shots") or []]
        kept = [i for i in range(len(specs)) if i not in skipped]
        for position in skipped:
            # 跳过的镜头没进成片：上一次合成留下的用量清掉
            for key in ("used", "trim", "stretch", "lip"):
                specs[position].pop(key, None)
        for position, detail in zip(kept, composed.clips, strict=False):
            spec = specs[position]
            spec.update(
                used=detail.get("used"),
                trim=detail.get("trim_head"),
                stretch=detail.get("stretch"),
            )
            # 这一镜用的是口型精修过的片段（成片页不再提示口型）
            spec.pop("lip", None)
            if kept.index(position) in refined:
                spec["lip"] = True
        rules = features_table.of(project.settings)
        ordered_now = _ordered(session, project_id)
        for spec, shot in zip(specs, ordered_now, strict=False):
            # 视频抽帧核对重出到头仍没过的片段（稳定性 full）：记下是哪一段、问题是什么
            spec.pop("drift", None)
            spec.pop("drift_clip", None)
            mark = (
                drift_mark(directory / str(shot.video_file))
                if shot.video_file and shot.video_status == "ready"
                else None
            )
            if mark is not None and mark.is_file():
                spec["drift"] = mark.read_text("utf-8").strip() or DRIFT_NOTE
                spec["drift_clip"] = shot.video_file
        if rules.shot_note is not None:
            # 这个功能要在个别镜头上给用户一句提示（口型可能没对上、商品可能有出入）
            for spec, shot in zip(specs, ordered_now, strict=False):
                unsure = (
                    bool(shot.image_file)
                    and unsure_mark(directory / str(shot.image_file)).is_file()
                )
                spec["note"] = rules.shot_note(spec, unsure)
        for spec in specs:
            if spec.get("drift"):
                spec["note"] = "；".join(
                    note for note in (str(spec.get("note") or ""), DRIFT_NOTE) if note
                )
        script["shots"] = specs
        script["final_clips"] = used_files
        # 成片实际多长（跳过镜头、校语速后和预估的「约 N 秒」对不上，页面按这个写）
        script["final_seconds"] = round(float(composed.seconds), 1)
        project.analysis = {
            **(project.analysis or {}),
            "script": script,
            "ruler": ruler,
            "usage": {
                **usage.totals(directory),
                # 重出上限（稳定性 full 才有视频核对和重出）
                **(
                    {"clip_redo_cap": redo_cap(ordered_now)} if rules.check_clip else {}
                ),
            },
        }
        project.final_file, project.final_status = Path(composed.file).name, "ready"
        project.final_error = None
        produce.update(active=False, stage="ready")
        _set_produce(project, produce)
        session.flush()
        project_billing.register_final(session, settings, project_id)
        session.commit()
    logger.warning(
        "ecom talk usage project=%s %s",
        project_id,
        " ".join(f"{key}={value}" for key, value in usage.totals(directory).items()),
    )
    if ruler:
        logger.info(
            "ecom talk ruler project=%s passed=%s/%s failed=%s",
            project_id,
            ruler.get("passed"),
            ruler.get("total"),
            [name for name, ok in (ruler.get("checks") or {}).items() if not ok],
        )


def _refine(
    factory: sessionmaker[Session],
    settings: Settings,
    project_id: str,
    script: dict[str, Any],
    clips: list[Any],
) -> tuple[list[Any], set[int]]:
    """合成前的口型精修（功能规则的 ``refine``）。返回换好片段的 clips 和精修过的
    镜头。新做成几镜就按几镜扣，预扣的其余部分退回；精修出错按全部没做成处理。"""
    directory = pipeline.project_dir(settings, project_id)
    with factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        rules = features_table.of(project.settings if project else None)
    if rules.refine is None:
        return clips, set()
    try:
        files, made = rules.refine(
            settings, directory, script, [Path(clip.file) for clip in clips]
        )
    except Exception:
        logger.exception("ecom talk lip refine failed project=%s", project_id)
        files, made = [None] * len(clips), 0
    with factory() as session:
        settle_lip(session, project_id, made * _lip_each(rules, script))
        session.commit()
    _, clip_type = compose_api()
    done = {index for index, file in enumerate(files) if file is not None}
    logger.warning(
        "ecom talk lip project=%s shots=%s new=%s",
        project_id,
        sorted(done),
        made,
    )
    return [
        clip_type(file=files[index], need=clip.need) if index in done else clip
        for index, clip in enumerate(clips)
    ], done


def retimed_script(script: dict[str, Any], retimed: Any) -> dict[str, Any]:
    """换声音以后的稿子：每句的起止、每镜的长度换成成片里实际的；每镜多一份
    ``sync``（这一镜的配音是怎么对到片段人声上的，只做记录）。"""
    lines = [dict(line) for line in script.get("lines") or []]
    for line, (start, end) in zip(lines, retimed.lines, strict=True):
        line.update(start=start, end=end)
    specs = [dict(spec) for spec in script.get("shots") or []]
    for spec, (_file, need), report in zip(
        specs, retimed.clips, retimed.report, strict=True
    ):
        spec.update(need=round(float(need), 2), sync=report)
    return {**script, "lines": lines, "shots": specs}


def freezes(settings: Settings, video: Path) -> list[list[float | None]]:
    """ffmpeg freezedetect 找到的静止段 ``[[start, end], …]``（小样 ``freezes``）。"""
    result = subprocess.run(
        [
            settings.video_editing_ffmpeg,
            "-hide_banner",
            "-i",
            str(video),
            "-vf",
            "freezedetect=n=-60dB:d=0.3",
            "-an",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    ).stderr
    starts = [float(x) for x in re.findall(r"freeze_start: ([\d.]+)", result)]
    ends = [float(x) for x in re.findall(r"freeze_end: ([\d.]+)", result)]
    return [
        [round(start, 2), round(ends[i], 2) if i < len(ends) else None]
        for i, start in enumerate(starts)
    ]


def measure(
    settings: Settings, script: dict[str, Any], final: Path, composed: Any
) -> dict[str, Any]:
    """程序能量的那部分尺子（设计 2.8）。只记录，不拦成片，不给用户看。"""
    lines = list(script.get("lines") or [])
    specs = list(script.get("shots") or [])
    target = float(script.get("target_seconds") or 30)
    duration = float(getattr(composed, "seconds", 0) or 0)
    if duration <= 0:
        duration = pipeline.probe_duration(settings, final)
    chars = int(script.get("chars") or 0)
    word = scripts.plain(str(script.get("product_word") or ""))
    full = "".join(scripts.plain(str(line["text"])) for line in lines)
    position = full.find(word) if word else -1
    word_at: float | None = None
    if position >= 0:
        seen = 0
        for line in lines:
            count = len(scripts.plain(str(line["text"])))
            if seen + count > position:
                span = float(line["end"]) - float(line["start"])
                word_at = round(
                    float(line["start"]) + span * (position - seen) / max(count, 1), 1
                )
                break
            seen += count
    rate = round(chars / duration, 2) if duration else 0.0
    details = [dict(item) for item in getattr(composed, "clips", [])]
    # 稳定性 full 一镜切成几个画面：景别按切开后的画面算
    scales = picture_scales(specs, details)
    # 镜头末尾有没有静止：除最后一镜外，每镜结束前 1 秒内不能落在静止段里
    frozen = freezes(settings, final)
    cuts: list[float] = []
    at = 0.0
    for spec in specs[:-1]:
        at += float(spec.get("need") or 0)
        cuts.append(at)
    tail = [
        item
        for item in frozen
        for cut in cuts
        if float(item[0] or 0) < cut and float(item[1] or 1e9) > cut - 1.0
    ]
    slow, fast = features_table.get(script.get("feature")).ruler_rate
    checks = {
        "时长与目标相差不超过 3 秒": abs(duration - target) <= 3,
        "0.5 秒内开口": bool(lines) and float(lines[0]["start"]) <= 0.5,
        "3 秒内说出商品": word_at is not None and word_at <= 3,
        f"语速 {slow:g}–{fast:g} 字每秒": slow <= rate <= fast,
    }
    if is_silent(script):
        checks = {"时长与目标相差不超过 3 秒": abs(duration - target) <= 3}
    checks = {
        **checks,
        "镜头数 2–8": 2 <= len(specs) <= 8,
        "镜头末尾没有静止画面": not tail,
        "至少两种景别且相邻不同": len(set(scales)) >= 2
        and all(a != b for a, b in zip(scales, scales[1:], strict=False)),
        "合成时没有补帧": all(
            float(item.get("stretch") or 1.0) <= 1.06 for item in details
        ),
    }
    return {
        "program": {
            "duration": round(duration, 2),
            "target": target,
            "first_line_at": float(lines[0]["start"]) if lines else None,
            "product_word_at": word_at,
            "chars": chars,
            "chars_per_sec": rate,
            "shots": len(specs),
            "pictures": len(scales),
            "scales": scales,
        },
        "checks": checks,
        "passed": sum(1 for ok in checks.values() if ok),
        "total": len(checks),
        "freezes": frozen,
        "freezes_at_shot_tail": tail,
        "clips": details,
        "measured_at": _now().isoformat(),
    }


# ====================================================================================
# E1 的四个函数（合同 v2 第 3 节）：取得到真实现就用，取不到用下面的替身。
# ====================================================================================


def _real(module: Any, name: str) -> Any:
    return getattr(module, name, None)


def _module(name: str) -> Any:
    full = f"{__package__}.{name}"
    try:
        return importlib.import_module(full)
    except ModuleNotFoundError as exc:
        if exc.name != full:  # 文件在，但它自己的依赖缺了：要让人看见
            logger.exception("ecom talk: %s failed to import", full)
        return None
    except Exception:
        logger.exception("ecom talk: %s failed to import", full)
        return None


@dataclass(frozen=True)
class Line:  # 一句口播
    text: str
    shot: int


@dataclass(frozen=True)
class Spoken:  # 配好的一句
    file: str
    seconds: float
    start: float
    end: float


@dataclass(frozen=True)
class VoiceTrack:
    lines: list[Spoken]
    speed: float
    total: float
    rate: float
    shot_seconds: list[float]  # 每镜配音需要的秒数


@dataclass(frozen=True)
class Clip:
    file: Path
    need: float  # 这一镜要播多久
    # 一镜切成几个画面（稳定性 full）：((从第几秒起, 放大倍数, 中心 x, 中心 y), ...)
    cuts: tuple[tuple[float, float, float, float], ...] = ()
    clear_from: float | None = None  # 字幕不压住的高度（见 gen_compose.Clip）


@dataclass(frozen=True)
class Composed:
    file: Path
    seconds: float
    clips: list[dict[str, Any]]  # 每镜 {used, trim_head, stretch}


def voice_api() -> tuple[Callable[..., Any], Callable[..., Any]]:
    """(speak_lines, Line)：E1 的 ``gen_voice``，没有就用替身。"""
    module = _module("gen_voice")
    if module is not None and _real(module, "speak_lines") is not None:
        return module.speak_lines, module.Line
    return fake_speak_lines, Line


def compose_api() -> tuple[Callable[..., Any], Callable[..., Any]]:
    """(compose_talk, Clip)：E1 的 ``gen_compose``，没有就用替身。"""
    module = _module("gen_compose")
    if module is not None and _real(module, "compose_talk") is not None:
        return module.compose_talk, module.Clip
    return fake_compose_talk, Clip


def fake_speak_lines(
    settings: Settings,
    *,
    voice: str,
    lines: list[Any],
    directory: Path,
    target_seconds: float,
    shot_limits: list[float],
    start_speed: float | None = None,
    max_tempo: float = 1.0,
) -> VoiceTrack:
    """替身：模拟通道下按字数出等长的静音文件；真实通道下直接报没接通。"""
    if not settings.ecom_video_mock:
        raise EcomVideoError(
            "ECOM_TALK_VOICE_UNAVAILABLE", "配音还没有接通，暂时不能生成。"
        )
    if any(MOCK_FAIL in line.text for line in lines):
        raise EcomVideoError(
            "ECOM_TALK_VOICE_FIT", "配音没对上镜头时长，请重试或把句子改短。"
        )
    speed = float(start_speed or 1.2)
    lengths = [
        max(0.4, len(scripts.plain(line.text)) / scripts.CHARS_PER_SECOND)
        for line in lines
    ]
    count = len(shot_limits)

    def per_shot(values: list[float]) -> list[float]:
        return [
            sum(v for v, line in zip(values, lines, strict=True) if line.shot == k)
            + scripts.GAP * sum(1 for line in lines if line.shot == k)
            for k in range(count)
        ]

    # 「校语速」：最长的一镜超了就整体加快，最多加快 20%
    over = max(
        (
            need / limit
            for need, limit in zip(per_shot(lengths), shot_limits, strict=True)
        ),
        default=1.0,
    )
    if over > 1.2:
        raise EcomVideoError(
            "ECOM_TALK_VOICE_FIT", "配音没对上镜头时长，请重试或把句子改短。"
        )
    if over > 1.0:
        lengths = [value / over for value in lengths]
        speed = round(speed * over, 2)
    directory.mkdir(parents=True, exist_ok=True)
    spoken: list[Spoken] = []
    at = 0.0
    tag = uuid4().hex[:6]
    for index, length in enumerate(lengths):
        name = f"voice-{index:02d}-{tag}.wav"
        with wave.open(str(directory / name), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(16000)
            out.writeframes(b"\x00\x00" * int(16000 * length))
        spoken.append(
            Spoken(name, round(length, 3), round(at, 3), round(at + length, 3))
        )
        at += length + scripts.GAP
    needs = per_shot(lengths)
    needs[-1] = needs[-1] - scripts.GAP + scripts.TAIL  # 最后留 0.4 秒收尾
    total = at - scripts.GAP + scripts.TAIL
    chars = sum(len(scripts.plain(line.text)) for line in lines)
    return VoiceTrack(spoken, speed, round(total, 3), round(chars / total, 2), needs)


def fake_compose_talk(
    settings: Settings,
    *,
    clips: list[Any],
    voice: list[tuple[Path, float]],
    captions: list[tuple[float, float, str]] | None,
    size: tuple[int, int],
    target: Path,
    ambient: float = 0.10,
    trim_static_head: float = 0.5,
    ambient_only: bool = False,
    title: list[str] | None = None,
) -> Composed:
    """替身：每镜裁到配音需要的长度后直接拼接，静音轨；不混配音、不贴字幕和标题条。"""
    width, height = size
    args = [settings.video_editing_ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    filters: list[str] = []
    details: list[dict[str, Any]] = []
    total = 0.0
    for index, clip in enumerate(clips):
        have = pipeline.probe_duration(settings, clip.file)
        stretch = clip.need / have if have and clip.need > have else 1.0
        if not have or stretch > 1.06:
            raise EcomVideoError(
                "ECOM_TALK_CLIP_SHORT",
                f"第 {index + 1} 个镜头的片段比配音短太多，请重做这个镜头。",
            )
        args += ["-t", f"{clip.need:.3f}", "-i", str(clip.file)]
        slow = f"setpts=PTS*{stretch:.4f}," if stretch > 1.0 else ""
        filters.append(
            f"[{index}:v]{slow}scale={width}:{height}:"
            f"force_original_aspect_ratio=increase,crop={width}:{height},setsar=1,"
            f"fps=30,format=yuv420p[v{index}]"
        )
        details.append(
            {
                "used": round(min(have, clip.need), 2),
                "trim_head": 0.0,
                "stretch": stretch,
            }
        )
        total += clip.need
    args += ["-f", "lavfi", "-t", f"{total:.3f}", "-i", "anullsrc=r=44100:cl=stereo"]
    filters.append(
        "".join(f"[v{i}]" for i in range(len(clips)))
        + f"concat=n={len(clips)}:v=1:a=0[out]"
    )
    args += [
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[out]",
        "-map",
        f"{len(clips)}:a",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "23",
        "-c:a",
        "aac",
        "-b:a",
        "96k",
        "-t",
        f"{total:.3f}",
        "-movflags",
        "+faststart",
        str(target),
    ]
    result = subprocess.run(
        args, capture_output=True, text=True, timeout=900, check=False
    )
    if result.returncode != 0 or not target.is_file():
        logger.error("ecom talk fake compose: %s", result.stderr[-600:])
        raise EcomVideoError("ECOM_VIDEO_COMPOSE_FAILED", "成片合成失败，请重试。")
    return Composed(
        target, round(pipeline.probe_duration(settings, target), 2), details
    )


def pick_model() -> str:
    """用户不选模型：支持首帧、有 6/8/10 秒档的已启用模型里每秒积分最低的那个。

    只看 caps 和档位，不看模型名（合同 v2 第 1 节）。返回旧流程用的模型 id；
    没有可用的返回 ""。
    """
    real = _real(gen_catalog, "pick_for")
    spec = real() if real is not None else _fake_pick_for()
    return (spec.upstream or spec.id) if spec is not None else ""


def _fake_pick_for(
    *, first_frame: bool = True, seconds: tuple[int, ...] = STEPS_NEEDED
) -> gen_catalog.ModelSpec | None:
    fits = [
        spec
        for spec in (
            gen_catalog.MODEL_IDS[item] for item in gen_catalog.enabled_video_ids()
        )
        if (spec.caps.first_frame or not first_frame)
        and all(step in spec.seconds for step in seconds)
        and spec.channel in {"main", "wuye"}
    ]
    return min(fits, key=lambda spec: spec.credits.per_second) if fits else None


VOICE_OWNER = "ecom_project"
VOICE_ACTION = "gen_audio"
VOICE_MODEL = "voice-basic"


def voice_price(chars: int) -> int:
    """配音一笔多少积分：单价来自登记表，不在这里写死（合同第 1 节第 7 条）。"""
    real = _real(project_billing, "voice_price")
    if real is not None:
        return int(real(chars))
    spec = gen_catalog.MODEL_IDS.get(VOICE_MODEL)
    return gen_catalog.quote(spec, {"count": 1}) if spec is not None else 0


def hold_voice(session: Session, project: EcomVideoProjectRecord, chars: int) -> int:
    real = _real(project_billing, "hold_voice")
    if real is not None:
        return int(real(session, project, chars))
    if billing.active_hold(
        session, project.id, owner_type=VOICE_OWNER, action=VOICE_ACTION
    ):
        return 0
    reservation = billing.hold(
        session,
        project.workspace_id,
        project.id,
        "audio",
        voice_price(chars),
        owner_type=VOICE_OWNER,
        what="配音",
    )
    return int(reservation.reserved_credits) if reservation else 0


def settle_voice(session: Session, project_id: str) -> None:
    real = _real(project_billing, "settle_voice")
    if real is not None:
        real(session, project_id)
        return
    billing.settle(session, project_id, owner_type=VOICE_OWNER, action=VOICE_ACTION)


def release_voice(session: Session, project_id: str) -> None:
    real = _real(project_billing, "release_voice")
    if real is not None:
        real(session, project_id)
        return
    billing.release(session, project_id, owner_type=VOICE_OWNER, action=VOICE_ACTION)


# ------------------------------------------------------------------ 口型精修的积分

# 一个项目一笔：点「生成」（或成片后打开精修、开着精修换音色）时预扣，合成前精修
# 做完按新做成的镜头数结算、其余退回
LIP_OWNER = "ecom_lip"
LIP_ACTION = "gen_video"
LIP_ORPHAN_AFTER = timedelta(minutes=40)


def _lip_each(rules: features_table.FeatureRules, script: dict[str, Any]) -> int:
    if rules.refine_quote is None:
        return 0
    quote = rules.refine_quote(script, None)
    return int(quote["credits"]) // max(1, int(quote["shots"]))


def lip_price(project: EcomVideoProjectRecord, positions: list[int]) -> int:
    """这几个镜头要出新片段时，口型精修要预扣多少（没开精修、不配音是 0）。"""
    options = dict(project.settings or {})
    rules = features_table.of(options)
    script = script_of(project)
    if rules.refine_quote is None or options.get("lip_refine") is not True:
        return 0
    if is_silent(script):
        return 0
    return int(rules.refine_quote(script, positions)["credits"])


def hold_lip(session: Session, project: EcomVideoProjectRecord, credits: int) -> None:
    """预扣口型精修。已经有一笔没结的（上次没走到合成）先退掉再扣。"""
    release_lip(session, project.id)
    billing.hold(
        session,
        project.workspace_id,
        project.id,
        "video",
        credits,
        owner_type=LIP_OWNER,
        what="口型精修",
    )


def _lip_held(session: Session, project_id: str) -> int:
    """这个项目没结的精修预扣有多少（没有是 0）。"""
    from .models import CreditReservationRecord

    held = session.scalar(
        select(CreditReservationRecord.reserved_credits).where(
            CreditReservationRecord.owner_type == LIP_OWNER,
            CreditReservationRecord.owner_id == project_id,
            CreditReservationRecord.charge_action == LIP_ACTION,
            CreditReservationRecord.status == billing.ACTIVE,
        )
    )
    return int(held or 0)


def add_lip(
    session: Session,
    project: EcomVideoProjectRecord,
    position: int,
    settings: Settings | None = None,
) -> None:
    """单镜重出画面 / 重出视频：合成时要精修的镜头补扣上。

    要精修的 = 这一镜（出了新片段）+ 别的人物镜头里现在的片段还没精修过的（例如上一轮
    出片失败、预扣已经退回，这一轮合成时它们也要第一次精修）。已经精修过、结果还在的
    不算。一个项目只有一笔精修预扣：有没结的取两者大的（几镜接连重做时不重复扣），
    合成时照样按新做成的镜头结算，其余退回。没开精修、不是人物镜头、不配音的都是 0，
    不动。"""
    if lip_price(project, [position]) <= 0:
        return
    rules = features_table.of(project.settings)
    script = script_of(project)
    count = len(script.get("shots") or [])
    cached: set[int] = set()
    if rules.refine_cached is not None and settings is not None:
        directory = pipeline.project_dir(settings, project.id)
        clips = [
            directory / str(shot.video_file) if shot.video_file else None
            for shot in _ordered(session, project.id)
        ]
        cached = set(rules.refine_cached(directory, script, clips))
    pending = sorted({position} | (set(range(count)) - cached))
    need = lip_price(project, pending)
    cap = lip_price(project, list(range(count)))
    hold_lip(session, project, min(cap, max(_lip_held(session, project.id), need)))


def settle_lip(session: Session, project_id: str, charged: int) -> None:
    """精修做完：按新做成的镜头扣，其余退回（一镜都没做成就全退）。最多扣到预扣的
    数（没预扣的不扣）。"""
    charged = min(charged, _lip_held(session, project_id))
    if charged > 0:
        billing.settle(
            session, project_id, charged, owner_type=LIP_OWNER, action=LIP_ACTION
        )
    else:
        release_lip(session, project_id)


def release_lip(session: Session, project_id: str) -> None:
    billing.release(session, project_id, owner_type=LIP_OWNER, action=LIP_ACTION)


def _sweep_lip_holds(factory: sessionmaker[Session]) -> None:
    """项目删了、或者不在生成而精修预扣挂了很久（进程重启没走到合成）：退回。"""
    from .models import CreditReservationRecord

    try:
        with factory() as session:
            held = session.execute(
                select(
                    CreditReservationRecord.owner_id,
                    CreditReservationRecord.created_at,
                )
                .where(
                    CreditReservationRecord.owner_type == LIP_OWNER,
                    CreditReservationRecord.status == billing.ACTIVE,
                )
                .limit(200)
            ).all()
            for project_id, created in cast(Any, held):
                project = session.get(EcomVideoProjectRecord, str(project_id))
                old = created is None or _now() - _aware(created) > LIP_ORPHAN_AFTER
                working = project is not None and (
                    produce_of(project).get("active")
                    or project.final_status == "running"
                )
                if project is None or (old and not working):
                    release_lip(session, str(project_id))
            session.commit()
    except Exception:
        logger.exception("ecom talk lip hold sweep failed")


def _sweep_voice_holds(factory: sessionmaker[Session]) -> None:
    """替身扣费的兜底：项目删了或配音已经不在跑，还挂着的配音预扣退回。"""
    from .models import CreditReservationRecord

    try:
        with factory() as session:
            owners = [
                str(owner)
                for owner in session.scalars(
                    select(CreditReservationRecord.owner_id)
                    .where(
                        CreditReservationRecord.owner_type == VOICE_OWNER,
                        CreditReservationRecord.status == billing.ACTIVE,
                    )
                    .limit(200)
                )
                if owner
            ]
            for project_id in owners:
                project = session.get(EcomVideoProjectRecord, project_id)
                if project is None or produce_of(project).get("voice") != "running":
                    billing.release(
                        session, project_id, owner_type=VOICE_OWNER, action=VOICE_ACTION
                    )
            session.commit()
    except Exception:
        logger.exception("ecom talk voice hold sweep failed")
