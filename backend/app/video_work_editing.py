"""Editing stage for work batches (W3): batch editing with a per-user queue.

Each work item gets its own pipeline, entirely server side:

    recognition -> free check -> paid planning -> render -> automatic export

The user confirms the batch once (template, music, supplement per item). Every
task the pipeline creates uses a request id derived from the item, its attempt
and the step, and every step first looks for the task it would create, so a
lost response, a reload, a second tab or an API restart never creates or
charges for a second task. At most ``EDITING_PARALLEL`` items per user are in
the pipeline at once; the rest wait with a queue position. The site has one
shared editing worker, so the queue estimate counts every user's work.

Tasks are only persisted here; the editing maintenance service delivers queued
editing and planning tasks to the worker (the durable outbox), as before.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from threading import Event, Thread
from typing import Any, Literal
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from . import video_credit_billing as video_credits
from .auth import SessionDependency, WorkspaceContext, require_workspace_write
from .config import Settings
from .errors import ApiError
from .models import WorkspaceCreditAccountRecord, utc_now
from .services import credit_enforcement_enabled
from .video_dispatch_lock import DispatchLock
from .video_editing_contracts import (
    EditingOptions,
    EditingPlanningTaskCreate,
    EditingSupplementOptions,
    EditingTaskCreate,
)
from .video_editing_planning_preview import persist_planning_preview
from .video_editing_planning_store import (
    create_planning_task,
    planning_response,
    require_active_planning_template,
    same_request_generate,
)
from .video_editing_task_models import (
    EditingArtifactRecord,
    EditingPlanningTaskRecord,
    EditingSourceRecord,
    EditingTaskRecord,
)
from .video_editing_task_routes import confirm_export_task, persist_editing_task
from .video_generation_models import VideoGenerationRecord
from .video_studio_access import require_video_studio_access
from .video_studio_routes import VideoWorkspace
from .video_studio_schemas import StrictVideoModel
from .video_work_editing_models import ACTIVE_PHASES, VideoWorkEditingRunRecord
from .video_work_models import VideoWorkBatchRecord, VideoWorkItemRecord
from .video_work_routes import (
    WorkBatchResponse,
    batch_items,
    batch_response,
    require_sources_not_owned,
)
from .video_work_talking import _workspace_for, _write

logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/api/v1/video-studio/workspaces/{workspace_id}",
    tags=["video-work"],
    dependencies=[Depends(require_video_studio_access)],
)

EDITING_PARALLEL = 2
# A saved answer that is empty or broke the template contract would fail the same
# way again: retrying these plans afresh (a new planning, not a re-check).
FRESH_PLAN_CODES = frozenset(
    {
        "EDITING_PLAN_EMPTY_RESPONSE",
        "EDITING_PLAN_CONTRACT_INVALID",
        "EDITING_APPLE_BUNDLE_CHANGED",
    }
)
# The template engine was upgraded (a release) after this item was planned: the
# saved plan is bound to the old engine and its check/render refuses it every
# time. Retrying plans afresh on today's engine; the planning fee already paid
# is not charged again (billing=platform_retry; the render as usual).
BUNDLE_CHANGED_CODES = frozenset({"EDITING_APPLE_BUNDLE_CHANGED"})
# The planning service itself was down (no connection, or 5xx/408 to the
# request): an immediate retry meets the same outage (12-07: both tries failed
# within a minute). The platform's retry waits a little first.
OUTAGE_CODES = frozenset(
    {"VIDEO_ASSISTANCE_UNAVAILABLE", "VIDEO_ASSISTANCE_OUTCOME_UNKNOWN"}
)
OUTAGE_RETRY_DELAY = timedelta(minutes=2)
# R4/E2 计费口径: a planning that finally failed for the provider's or our own
# reason (after E1's in-task repair, feedback answer and fallback layout) is
# never charged (its hold is released) and the platform retries it once on its
# own: a fresh prepare + planning with ``billing=platform_retry`` (no planning
# hold; the render of the video it makes is an ordinary render). Only when that
# retry fails too is the item marked failed. User-side or configuration stops
# (no credits, cancelled, planning switched off, changed inputs) never retry.
PLATFORM_RETRY_CODES = frozenset(
    {
        "EDITING_PLAN_CONTRACT_INVALID",
        "EDITING_PLAN_EMPTY_RESPONSE",
        "EDITING_PLANNING_INTERNAL_ERROR",
        "EDITING_PLAN_TIME_LIMIT_EXCEEDED",
        "EDITING_PLAN_LEASE_EXPIRED",
        # The worker restarted (deploy, out of memory) after sending the
        # request: its answer never comes; a new attempt asks again (12-12).
        "EDITING_PLAN_ALREADY_SUBMITTED",
        "VIDEO_ASSISTANCE_FAILED",
        "VIDEO_ASSISTANCE_UNAVAILABLE",
        "VIDEO_ASSISTANCE_OUTCOME_UNKNOWN",
        "VIDEO_ASSISTANCE_REJECTED",
        "EDITING_APPLE_BUNDLE_CHANGED",
    }
)
# One item through recognition, planning, render and export on the shared
# worker, measured on dev (8 cores, worker concurrency 1): about 6 minutes.
# Used only when the source video's length is not known yet.
MINUTES_PER_ITEM = 6
# C7: an item's own time grows with its video. Fitted on the 31 finished dev
# renders of 11-23..11-28 (recognition + check + planning + render attempts,
# 10-78 s sources): minutes = 2 + 11.5 x source minutes, median deviation 16%.
BASE_MINUTES, MINUTES_PER_SOURCE_MINUTE = 2.0, 11.5
# What is left of an item's time once a step is behind it.
REMAINING_SHARE = {
    "transcribing": 1.0,
    "preparing": 0.9,
    "planning": 0.9,
    "rendering": 0.8,
}
# What a task already on the shared worker still costs: a render about 5
# minutes, a recognition or planning step about 1.
RENDER_MINUTES, STEP_MINUTES = 5, 1
NAMESPACE = UUID("0b7c2f4e-3a59-4d8e-9c61-5e2a8f7d4b30")
MusicChoice = Literal["template", "lower", "raise", "off"]

FAILURE_COPY = {
    "EDITING_NO_SPEECH_RECOGNIZED": "没有识别到清晰的口播声音，请换一条视频。",
    "EDITING_ORIENTATION_REVIEW_REQUIRED": (
        "这个模板需要竖屏 9:16 的视频，这条画幅不符，可换模板或换视频。"
    ),
    "EDITING_TEMPLATE_GROUPS_INSUFFICIENT": (
        "这条口播配这个模板可用的动效太少，换一个模板试试。"
    ),
    "EDITING_PLAN_EMPTY_RESPONSE": "画面编排这次没有返回内容，可以重试或换一版。",
    "EDITING_PLAN_CONTRACT_INVALID": "这次的画面编排没有通过检查，可以重试或换一版。",
    "EDITING_TRANSCRIPT_REVIEW_REQUIRED": (
        "识别出的字幕和口播稿差别较大，请到「精修这一条」里校对字幕后再剪。"
    ),
    "BUDGET_LIMIT_EXCEEDED": "积分不足，充值后点重试。",
    "EDITING_PLANNING_DISABLED": "自动剪辑暂未开放，请稍后再试。",
    "EDITING_APPLE_BUNDLE_CHANGED": (
        "模板刚升级过，点重试会按新版重新编排，不会重复扣编排费。"
    ),
}
# Said after the automatic retry failed too (failed plannings are never charged).
RETRIED_COPY = "平台已自动重试过一次，这两次编排都没有扣积分。"
STEP_COPY = {
    "transcribing": "口播识别没有完成，可以重试。",
    "preparing": "素材检查没有通过，可以换模板或重试。",
    "planning": "画面编排没有完成，可以重试或换一版。",
    "rendering": "视频生成中断，可以免费重试，不会重复扣编排费。",
}


# --------------------------------------------------------------------------- API models


class EditingItemChoice(StrictVideoModel):
    template_id: str | None = Field(default=None, min_length=1, max_length=64)
    material_ids: list[UUID] = Field(default_factory=list, max_length=24)
    supplement: EditingSupplementOptions | None = None


class EditingBatchSubmit(StrictVideoModel):
    request_id: UUID
    template_id: str = Field(min_length=1, max_length=64)
    music: MusicChoice = "template"
    # Only these items (default: every item with a finished source video).
    item_ids: list[str] | None = Field(default=None, max_length=20)
    # Per item: its own template, materials and supplement (C5).
    items: dict[str, EditingItemChoice] = Field(default_factory=dict)


class EditingRedo(StrictVideoModel):
    """换一版: edit finished (or failed) items again, with the same template
    (``template_id`` left out) or another one (the former 换模板重剪).

    Its own endpoint, never the submit one: submit skips items that already have
    a run, which is what keeps a repeat click from paying twice. ``request_id``
    makes a repeated redo a no-op; an item already being re-edited is left alone.
    The first 换一版 of a finished item is free; the backend decides that.
    """

    request_id: UUID
    template_id: str | None = Field(default=None, min_length=1, max_length=64)
    music: MusicChoice = "template"
    # Batch redo only: these items (default: every finished or failed item).
    item_ids: list[str] | None = Field(default=None, max_length=20)


class EditingHistoryView(StrictVideoModel):
    """An earlier cut of the item, kept when it was re-edited with another template."""

    attempt: int
    template_id: str
    archived_at: str
    final_url: str | None = None
    poster_url: str | None = None
    duration_ms: int | None = None


class EditingItemView(StrictVideoModel):
    item_id: str
    position: int
    phase: str | None = None
    template_id: str | None = None
    attempt: int | None = None
    # Earlier cuts (换模板重剪), oldest first.
    history: list[EditingHistoryView] = Field(default_factory=list)
    # The source video's length (when known), the basis of the estimate.
    source_duration_ms: int | None = None
    queue_position: int | None = None
    # Tasks of every user ahead on the single shared editing worker.
    queue_ahead: int | None = None
    estimate_minutes: int | None = None
    error: str | None = None
    can_retry: bool = False
    render_task_id: str | None = None
    project_id: str | None = None
    final_url: str | None = None
    poster_url: str | None = None
    duration_ms: int | None = None
    # Not editable yet: the talking video is not finished (or failed).
    waiting_for_source: bool = False
    # R4/E2: the next 换一版 of this item is free (the backend decides; the
    # page only shows 「这次免费」 or the planning + render price).
    redo_free: bool = False
    # 换一版 already made from a finished video (the first one is free).
    redo_count: int = 0
    # The platform retried this round's planning once on its own (free).
    platform_retried: bool = False
    # E1: the cut uses the simplified layout (person + subtitles + title).
    simplified: bool = False
    # E1: what was repaired automatically, in plain words for the user.
    repair_notes: list[str] = Field(default_factory=list)
    # The template needs this many product images and the item has fewer
    # (not a broken edit: add images or switch template).
    needs_images: int | None = None
    # 逐段开关动效 is possible for this finished cut (frozen native plan);
    # whole-suite templates cannot switch single segments.
    effects_available: bool = False


class EditingBatchResponse(StrictVideoModel):
    batch: WorkBatchResponse
    editing: list[EditingItemView]
    parallel_limit: int = EDITING_PARALLEL
    notice: str | None = None


class EditingSourceView(StrictVideoModel):
    id: str
    project_id: str
    created_at: Any
    video_url: str
    duration_ms: int | None = None
    width: int | None = None
    height: int | None = None
    file_name: str | None = None


# --------------------------------------------------------------------------- helpers


def _request_id(run: VideoWorkEditingRunRecord, step: str) -> UUID:
    return uuid5(NAMESPACE, f"{run.item_id}:{run.attempt}:{step}")


def _pre_transcript_id(item: VideoWorkItemRecord) -> UUID:
    """The recognition started before editing, to find materials for an upload."""
    return uuid5(NAMESPACE, f"{item.id}:pre:transcript")


def _own_batch(
    session: Session, workspace: WorkspaceContext, batch_id: str
) -> VideoWorkBatchRecord:
    batch = session.get(VideoWorkBatchRecord, batch_id)
    if batch is None or (batch.workspace_id, batch.owner_user_id) != (
        workspace.workspace_id,
        workspace.principal.user_id,
    ):
        raise ApiError(404, "VIDEO_WORK_BATCH_NOT_FOUND", "未找到这个批次。")
    return batch


def _own_item(
    session: Session, workspace: WorkspaceContext, item_id: str
) -> VideoWorkItemRecord:
    item = session.get(VideoWorkItemRecord, item_id)
    if item is None or (item.workspace_id, item.owner_user_id) != (
        workspace.workspace_id,
        workspace.principal.user_id,
    ):
        raise ApiError(404, "VIDEO_WORK_ITEM_NOT_FOUND", "未找到这条作品。")
    return item


def source_ready(item: VideoWorkItemRecord) -> bool:
    """The item has a finished video to edit."""
    ref = item.source_video_ref or {}
    if not ref.get("id"):
        return False
    if ref.get("kind") == "talking":
        return item.stage != "talking" or item.status == "succeeded"
    return True


def item_minutes(duration_ms: int | None) -> float:
    """C7: one item's own minutes on the shared worker, from its video length."""
    if not duration_ms or duration_ms <= 0:
        return float(MINUTES_PER_ITEM)
    return BASE_MINUTES + MINUTES_PER_SOURCE_MINUTE * duration_ms / 60000


def _source_duration_ms(
    session: Session,
    item: VideoWorkItemRecord,
    run: VideoWorkEditingRunRecord | None,
) -> int | None:
    """The source video's length: the recognition's, else the talking result's
    or the upload's own probe. ``None`` when nothing says yet."""
    if run is not None and run.transcript_task_id:
        recognized = session.scalar(
            select(EditingArtifactRecord.duration_ms).where(
                EditingArtifactRecord.task_id == run.transcript_task_id,
                EditingArtifactRecord.role == "transcript",
            )
        )
        if recognized:
            return int(recognized)
    ref = item.source_video_ref or {}
    ident = str(ref.get("id") or "")
    if not ident:
        return None
    if ref.get("kind") in {"talking", "library"}:
        job = session.get(VideoGenerationRecord, ident)
        if job is not None:
            seconds = (job.details or {}).get("audio_duration_seconds")
            return int(float(seconds) * 1000) if seconds else None
    source = session.get(EditingSourceRecord, ident)
    if source is None:
        return None
    details = source.details or {}
    value = (details.get("probe") or {}).get("duration_ms") or details.get(
        "duration_ms"
    )
    return int(value) if isinstance(value, int | float) and value > 0 else None


def _source_body(
    session: Session, workspace: WorkspaceContext, item: VideoWorkItemRecord
) -> dict[str, UUID]:
    """Talking/library generation -> generation_task_id; uploads -> source_id."""
    ref = item.source_video_ref or {}
    ident = str(ref.get("id") or "")
    if ref.get("kind") in {"talking", "library"}:
        job = session.get(VideoGenerationRecord, ident)
        if job is not None:
            if (job.workspace_id, job.owner_user_id) != (
                workspace.workspace_id,
                workspace.principal.user_id,
            ) or job.status != "completed":
                raise ApiError(
                    409, "VIDEO_WORK_SOURCE_NOT_READY", "这条口播视频还没有生成完成。"
                )
            return {"generation_task_id": UUID(job.id)}
    source = session.get(EditingSourceRecord, ident)
    if source is None or (source.workspace_id, source.owner_user_id) != (
        workspace.workspace_id,
        workspace.principal.user_id,
    ):
        raise ApiError(404, "EDITING_SOURCE_NOT_FOUND", "未找到这条视频，请重新选择。")
    return {"source_id": UUID(source.id)}


def _keeps_finished_video(
    run: VideoWorkEditingRunRecord, item: VideoWorkItemRecord
) -> bool:
    """换模板重剪 of an item that already has a finished video: the work item keeps
    that video (and its stage) until the new cut is ready, so a re-edit that
    fails or is still running never takes a finished work away from 我的作品."""
    return bool(
        (run.options or {}).get("history")
        and item.editing_task_id
        and item.stage in {"finishing", "done"}
    )


def _mirror(
    session: Session,
    run: VideoWorkEditingRunRecord,
    item: VideoWorkItemRecord,
    **values: Any,
) -> None:
    """Mirror the run onto the work item, except while a re-edit runs on top of
    a finished video (see ``_keeps_finished_video``)."""
    if not _keeps_finished_video(run, item):
        _write(session, item, **values)


def _fail(
    session: Session,
    run: VideoWorkEditingRunRecord,
    item: VideoWorkItemRecord,
    code: str | None,
    step: str,
) -> None:
    message = FAILURE_COPY.get(code or "") or STEP_COPY.get(
        step, "这条没有剪成功，可以重试。"
    )
    if step == "planning" and _retried_round(run):
        message = f"{message}{RETRIED_COPY}"
    run.phase, run.error_code, run.error = "failed", code, message
    session.commit()
    _mirror(session, run, item, stage="editing", status="failed", error=message)


def _current_copy(run: VideoWorkEditingRunRecord) -> str | None:
    """Failures saved before R4 promised a paid retry (「按次计费」); show
    today's wording instead (failed plannings are never charged)."""
    if run.error and "按次计费" in run.error:
        return FAILURE_COPY.get(run.error_code or "") or STEP_COPY["planning"]
    return run.error


def _retried_round(run: VideoWorkEditingRunRecord) -> bool:
    """This round (since the user's last submit/retry/换一版) was retried once."""
    retry = (run.options or {}).get("platform_retry") or {}
    return retry.get("attempt") == run.attempt


def _billing(run: VideoWorkEditingRunRecord) -> str | None:
    """Who pays this attempt's planning: the platform (retry, first 换一版) or
    the user (``None``). Decided only here, from the run's own record."""
    options = run.options or {}
    # The first 换一版 waives planning and render, also on its automatic retry.
    if options.get("free_redo_attempt") == run.attempt:
        return "free_redo"
    if _retried_round(run):
        return "platform_retry"
    return None


def _planning_failure_code(
    settings: Settings, row: EditingPlanningTaskRecord
) -> str | None:
    """The failure code as the page sees it (an empty saved answer reads as
    EDITING_PLAN_EMPTY_RESPONSE)."""
    return planning_response(row, settings).get("error_code") or row.error_code


def missing_images(snapshot: dict[str, Any]) -> dict[str, Any] | None:
    """The template's signature picture lacks product images (the reason
    ``style_blockers`` refused it), as {name, required, selected}."""
    runtime = snapshot.get("planning_runtime") or {}
    policy = runtime.get("template_style") or {}
    signature = set(policy.get("signature_group_ids") or [])
    rows = [
        row
        for row in runtime.get("project_image_requirements") or []
        if row.get("group_id") in signature
        and row.get("selected_distinct_images", 0)
        < row.get("required_distinct_images", 0)
    ]
    if not rows or not signature:
        return None
    return {
        "name": str(policy.get("name") or "这个模板"),
        "required": min(int(row["required_distinct_images"]) for row in rows),
        "selected": max(int(row["selected_distinct_images"]) for row in rows),
    }


def images_copy(missing: dict[str, Any]) -> str:
    return (
        f"{missing['name']}需要至少 {missing['required']} 张产品图"
        f"（这条现在 {missing['selected']} 张），可以补图后重试，或换个模板。"
    )


def redo_is_free(run: VideoWorkEditingRunRecord) -> bool:
    """换一版 is free once per work item: the first one made from a finished
    video. A free 换一版 that failed stays free for the next try."""
    options = run.options or {}
    if run.phase == "done":
        return int(options.get("redo_count") or 0) == 0
    return run.phase == "failed" and options.get("free_redo_attempt") == run.attempt


def _platform_retry(
    session: Session,
    run: VideoWorkEditingRunRecord,
    item: VideoWorkItemRecord,
    code: str | None,
) -> None:
    """Start the one automatic, platform-paid retry of this round's planning.

    A new attempt from the free check on (the finished recognition is kept);
    the deterministic request ids of the new attempt make it idempotent.
    """
    options = dict(run.options or {})
    options["platform_retry"] = {
        "attempt": run.attempt + 1,
        "after_attempt": run.attempt,
        "failed_code": code,
        "failed_planning_task_id": run.generate_task_id,
        "at": utc_now().isoformat(),
    }
    if code in OUTAGE_CODES:
        options["platform_retry"]["not_before"] = (
            utc_now() + OUTAGE_RETRY_DELAY
        ).isoformat()
    if options.get("free_redo_attempt") == run.attempt:
        options["free_redo_attempt"] = run.attempt + 1  # Still the free 换一版.
    run.options = options
    run.attempt += 1
    run.prepare_task_id = run.generate_task_id = run.render_task_id = None
    run.phase = "transcribing"
    session.commit()
    logger.info(
        "editing_platform_retry item=%s attempt=%s failed_code=%s",
        run.item_id,
        run.attempt,
        code,
    )
    _mirror(session, run, item, stage="editing", status="running", error=None)


def _by_request(
    session: Session, model: Any, run: VideoWorkEditingRunRecord, request_id: UUID
) -> Any:
    return session.scalar(
        select(model).where(
            model.workspace_id == run.workspace_id,
            model.owner_user_id == run.owner_user_id,
            model.request_id == str(request_id),
        )
    )


# --------------------------------------------------------------------------- pipeline


def _start_transcript(
    session: Session,
    settings: Settings,
    workspace: WorkspaceContext,
    run: VideoWorkEditingRunRecord,
    item: VideoWorkItemRecord,
) -> None:
    request_id = _request_id(run, "transcript")
    kept = (
        session.get(EditingTaskRecord, run.transcript_task_id)
        if run.transcript_task_id
        else None
    )
    # A re-edit (换模板重剪) keeps the finished recognition of the same video.
    row = (
        kept
        if kept is not None and kept.status == "completed"
        else _by_request(session, EditingTaskRecord, run, request_id)
    )
    if row is None:
        source = _source_body(session, workspace, item)
        # An upload recognised while its materials were chosen is not run twice.
        early = _by_request(session, EditingTaskRecord, run, _pre_transcript_id(item))
        if (
            "source_id" in source
            and early is not None
            and early.status == "completed"
            and early.source_id == str(source["source_id"])
        ):
            row = early
        else:
            body = EditingTaskCreate(
                request_id=request_id,
                **source,
                options=EditingOptions(mode="transcript", source_subtitles="none"),
            )
            row, _ = persist_editing_task(body, settings, workspace, session)
    run.transcript_task_id, run.phase = row.id, "transcribing"
    session.commit()
    _mirror(session, run, item, stage="editing", status="running", error=None)


def _step(
    session: Session,
    settings: Settings,
    workspace: WorkspaceContext,
    run: VideoWorkEditingRunRecord,
    item: VideoWorkItemRecord,
) -> None:
    """Move one active run forward by at most one step (never pays twice)."""
    if run.phase == "transcribing":
        retry = (run.options or {}).get("platform_retry") or {}
        if (
            retry.get("attempt") == run.attempt
            and retry.get("not_before")
            and utc_now() < datetime.fromisoformat(retry["not_before"])
        ):
            return  # waiting out a planning-service outage before retrying
        base = session.get(EditingTaskRecord, run.transcript_task_id)
        if base is None or base.status in {"failed", "cancelled"}:
            _fail(session, run, item, base.error_code if base else None, run.phase)
        elif base.status == "completed":
            choice = run.options or {}
            request_id = _request_id(run, "prepare")
            prepared = _by_request(session, EditingPlanningTaskRecord, run, request_id)
            if prepared is None:
                body = EditingPlanningTaskCreate(
                    request_id=request_id,
                    mode="prepare",
                    template_id=run.template_id,
                    music=choice.get("music") or "template",
                    material_ids=[
                        UUID(value) for value in choice.get("material_ids") or []
                    ]
                    or None,
                    supplement=EditingSupplementOptions.model_validate(
                        choice["supplement"]
                    )
                    if choice.get("supplement")
                    else None,
                )
                prepared = create_planning_task(
                    session, workspace, base, body, settings
                )
            run.prepare_task_id, run.phase = prepared.id, "preparing"
            session.commit()
        return
    if run.phase == "preparing":
        prepared = session.get(EditingPlanningTaskRecord, run.prepare_task_id)
        if prepared is None or prepared.status in {"failed", "cancelled"}:
            _fail(
                session, run, item, prepared.error_code if prepared else None, run.phase
            )
            return
        if prepared.status != "prepared":
            return
        view = planning_response(prepared, settings)
        if not view["execution_available"]:
            _fail(session, run, item, "EDITING_PLANNING_DISABLED", run.phase)
            return
        blockers = view.get("template_style_blockers") or []
        if blockers or (view.get("available_template_group_count") or 1) < 1:
            run.phase, run.error_code = "failed", "EDITING_TEMPLATE_GROUPS_INSUFFICIENT"
            missing = missing_images(prepared.snapshot) if blockers else None
            if missing is not None:
                options = dict(run.options or {})
                options["needs_images"] = missing
                run.options = options
            run.error = (
                images_copy(missing)
                if missing is not None
                else f"这个模板需要的素材还不够：{blockers[0]}"
                if blockers and isinstance(blockers[0], str)
                else FAILURE_COPY["EDITING_TEMPLATE_GROUPS_INSUFFICIENT"]
            )
            session.commit()
            _mirror(
                session, run, item, stage="editing", status="failed", error=run.error
            )
            return
        request_id = _request_id(run, "generate")
        generated = _by_request(session, EditingPlanningTaskRecord, run, request_id)
        if generated is None:
            base = session.get(EditingTaskRecord, prepared.base_task_id)
            assert base is not None
            body = EditingPlanningTaskCreate(
                request_id=request_id,
                mode="generate",
                prepared_task_id=UUID(prepared.id),
                auto_preview=bool(view["auto_preview_available"]),
                # 换一版 (or its retry) must plan afresh even with the same
                # template, never join the finished plan it replaces.
                replan=bool((run.options or {}).get("history")) or _retried_round(run),
            )
            try:
                generated = create_planning_task(
                    session, workspace, base, body, settings, billing=_billing(run)
                )
            except ApiError as error:
                session.rollback()
                if error.code != "EDITING_PLAN_ALREADY_GENERATED":
                    raise
                # The same request already has a live or finished planning
                # (e.g. the user ran it on the old page): join it, pay nothing.
                generated = same_request_generate(session, workspace, prepared)
                if generated is None:
                    raise
        run.generate_task_id, run.phase = generated.id, "planning"
        session.commit()
        return
    if run.phase == "planning":
        generated = session.get(EditingPlanningTaskRecord, run.generate_task_id)
        if generated is None or generated.status in {"failed", "cancelled"}:
            code = (
                _planning_failure_code(settings, generated)
                if generated is not None and generated.status == "failed"
                else (generated.error_code if generated else None)
            )
            # The failed planning's hold is released by the worker/sweep; the
            # platform carries one more try before the user sees a failure.
            if code in PLATFORM_RETRY_CODES and not _retried_round(run):
                _platform_retry(session, run, item, code)
                return
            _fail(session, run, item, code, run.phase)
            return
        if generated.status != "completed":
            return
        preview_id = generated.result.get("preview_task_id")
        if not preview_id:
            waiting_auto = generated.checkpoint.get(
                "auto_preview"
            ) and not generated.result.get("auto_preview_error_code")
            if waiting_auto:
                return  # The worker links the automatic preview itself.
            linked, _ = persist_planning_preview(
                generated, workspace, session, settings
            )
            preview_id = linked.id
        run.render_task_id, run.phase = preview_id, "rendering"
        session.commit()
        _mirror(session, run, item, editing_task_id=preview_id)
        return
    if run.phase == "rendering":
        task = session.get(EditingTaskRecord, run.render_task_id)
        if task is None or task.status in {"failed", "cancelled"}:
            _fail(session, run, item, task.error_code if task else None, run.phase)
            return
        if task.status == "awaiting_review":
            preview = session.scalar(
                select(EditingArtifactRecord).where(
                    EditingArtifactRecord.task_id == task.id,
                    EditingArtifactRecord.role == "preview",
                )
            )
            if preview is None:
                return
            # Batch editing confirms by default: the preview and the export are
            # the same render, confirming is free, and the result box keeps
            # 「精修这一条」 and re-planning for anything the user dislikes.
            task = confirm_export_task(
                session, settings, workspace, task, preview.id, preview.sha256
            )
        if task.status == "completed":
            run.phase, run.error, run.error_code = "done", None, None
            session.commit()
            changes: dict[str, Any] = {
                "stage": "finishing",
                "status": "pending",
            }
            if (run.options or {}).get("history"):
                # A re-edit finished: the old cut goes to history["editing"] and
                # finishing tells the user the video changed and the cover can
                # be made again (video_updated_at). A finished work stays finished.
                history = {k: list(v) for k, v in (item.history or {}).items()}
                old = item.editing_task_id
                if old and old != task.id:
                    history.setdefault("editing", []).append(old)
                history["video_updated"] = [utc_now().isoformat()]
                changes["history"] = history
                if item.stage == "done":
                    changes = {**changes, "stage": "done", "status": "succeeded"}
            _write(session, item, editing_task_id=task.id, error=None, **changes)


def _active_count(session: Session, user_id: str) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(VideoWorkEditingRunRecord)
            .where(
                VideoWorkEditingRunRecord.owner_user_id == user_id,
                VideoWorkEditingRunRecord.phase.in_(ACTIVE_PHASES),
            )
        )
        or 0
    )


def dispatch(
    session: Session, settings: Settings, workspace: WorkspaceContext, batch_id: str
) -> None:
    """Advance the batch's active runs, then start waiting ones while slots last.

    Submit, retry, redo and the sweeper call this (page polls only read): one
    caller per user at a time, so the slot count and each next step are
    decided once.
    """
    lock = DispatchLock(session, "editing", workspace.principal.user_id)
    if not lock.acquire():
        return  # Another request is advancing this user's runs right now.
    try:
        _dispatch(lock.session, settings, workspace, batch_id)
    finally:
        lock.release()


def _dispatch(
    session: Session, settings: Settings, workspace: WorkspaceContext, batch_id: str
) -> None:
    runs = {
        run.item_id: run
        for run in session.scalars(
            select(VideoWorkEditingRunRecord).where(
                VideoWorkEditingRunRecord.batch_id == batch_id
            )
        )
    }
    items = batch_items(session, batch_id)
    for item in items:
        run = runs.get(item.id)
        if run is None or run.phase not in ACTIVE_PHASES:
            continue
        try:
            _step(session, settings, workspace, run, item)
        except ApiError as error:
            session.rollback()
            session.refresh(run)
            logger.info("editing item %s stopped: %s", item.id, error.code)
            _fail(session, run, item, error.code, run.phase)
        except Exception:
            # Unexpected: leave the step as it is; the sweep tries again.
            session.rollback()
            logger.exception("editing item %s step deferred", item.id)
    slots = EDITING_PARALLEL - _active_count(session, workspace.principal.user_id)
    for item in items:
        run = runs.get(item.id)
        if run is None or run.phase != "queued" or slots <= 0:
            continue
        try:
            _start_transcript(session, settings, workspace, run, item)
            slots -= 1
        except ApiError as error:
            session.rollback()
            session.refresh(run)
            _fail(session, run, item, error.code, "transcribing")


# --------------------------------------------------------------------------- views


def worker_queue(session: Session, before: Any = None) -> tuple[int, int]:
    """(tasks, minutes) already waiting or running on the shared worker.

    Counts every user's queued/running renders, recognitions and plannings
    (created before ``before`` when given), so an estimate never pretends the
    worker is free when other people's videos are ahead.

    The estimate is advisory: any failure is logged and reported as an empty
    queue, inside a savepoint so the caller's transaction stays usable and the
    batch view / submit response never fails because of it.
    """
    try:
        with session.begin_nested():
            return _worker_queue(session, before)
    except Exception:
        logger.exception("editing worker queue estimate failed")
        return 0, 0


def _worker_queue(session: Session, before: Any) -> tuple[int, int]:
    renders = steps = 0
    # One labelled expression for SELECT and GROUP BY: PostgreSQL treats two
    # separately bound ``options -> 'mode'`` subscripts as different expressions.
    mode = EditingTaskRecord.options["mode"].as_string().label("mode")
    rows = session.execute(
        select(mode, func.count())
        .where(
            EditingTaskRecord.status.in_(("queued", "running")),
            *((EditingTaskRecord.created_at < before,) if before is not None else ()),
        )
        .group_by(mode)
    ).all()
    for value, count in rows:
        number = count if isinstance(count, int) else 0
        if value == "transcript":
            steps += number
        else:
            renders += number
    steps += int(
        session.scalar(
            select(func.count())
            .select_from(EditingPlanningTaskRecord)
            .where(
                EditingPlanningTaskRecord.status.in_(("queued", "running")),
                *(
                    (EditingPlanningTaskRecord.created_at < before,)
                    if before is not None
                    else ()
                ),
            )
        )
        or 0
    )
    return renders + steps, renders * RENDER_MINUTES + steps * STEP_MINUTES


def _global_ahead(session: Session, run: VideoWorkEditingRunRecord) -> tuple[int, int]:
    """(tasks, minutes) ahead of a queued item: the worker queue plus items of
    every user confirmed earlier that have not started yet."""
    tasks, minutes = worker_queue(session)
    earlier = int(
        session.scalar(
            select(func.count())
            .select_from(VideoWorkEditingRunRecord)
            .where(
                VideoWorkEditingRunRecord.phase == "queued",
                VideoWorkEditingRunRecord.created_at < run.created_at,
            )
        )
        or 0
    )
    return tasks + earlier, minutes + earlier * MINUTES_PER_ITEM


def _history_views(
    session: Session, base: str, run: VideoWorkEditingRunRecord
) -> list[EditingHistoryView]:
    views = []
    for entry in (run.options or {}).get("history") or []:
        view = EditingHistoryView(
            attempt=int(entry.get("attempt") or 1),
            template_id=str(entry.get("template_id") or ""),
            archived_at=str(entry.get("archived_at") or ""),
        )
        task_id = entry.get("render_task_id")
        if task_id and entry.get("phase") == "done":
            for artifact in session.scalars(
                select(EditingArtifactRecord).where(
                    EditingArtifactRecord.task_id == task_id,
                    EditingArtifactRecord.role.in_(("final", "poster")),
                )
            ):
                url = f"{base}{task_id}/artifacts/{artifact.id}"
                if artifact.role == "final":
                    view.final_url, view.duration_ms = url, artifact.duration_ms
                else:
                    view.poster_url = url
        views.append(view)
    return views


def plan_recovery_view(result: dict[str, Any] | None) -> tuple[bool, list[str]]:
    """E1's repair record on the planning result, for the user: whether the
    simplified layout was used and what was repaired (plain words, deduped).
    Older plans carry neither field."""
    result = result or {}
    recovery = result.get("plan_recovery") or {}
    simplified = bool(result.get("fallback_layout")) or (
        isinstance(recovery, dict) and bool(recovery.get("simplified"))
    )
    notes: list[str] = []
    for repair in result.get("repairs") or []:
        message = repair.get("message") if isinstance(repair, dict) else None
        if isinstance(message, str) and message.strip() and message not in notes:
            notes.append(message.strip())
    if not notes and isinstance(recovery, dict):
        for message in recovery.get("user_notes") or []:
            if isinstance(message, str) and message.strip() and message not in notes:
                notes.append(message.strip())
    return simplified, notes[:6]


def editing_view(session: Session, batch: VideoWorkBatchRecord) -> EditingBatchResponse:
    items = batch_items(session, batch.id)
    runs = {
        run.item_id: run
        for run in session.scalars(
            select(VideoWorkEditingRunRecord).where(
                VideoWorkEditingRunRecord.batch_id == batch.id
            )
        )
    }
    base = f"/api/v1/video-studio/workspaces/{batch.workspace_id}/editing-tasks/"
    views: list[EditingItemView] = []
    position = 0
    for item in items:
        run = runs.get(item.id)
        view = EditingItemView(item_id=item.id, position=item.position)
        if run is None:
            view.waiting_for_source = not source_ready(item)
            views.append(view)
            continue
        view.phase, view.template_id = run.phase, run.template_id
        view.attempt = run.attempt
        view.error, view.can_retry = _current_copy(run), run.phase == "failed"
        view.render_task_id = run.render_task_id
        view.redo_free = redo_is_free(run)
        view.redo_count = int((run.options or {}).get("redo_count") or 0)
        view.platform_retried = _retried_round(run)
        if run.phase == "failed" and run.error_code == (
            "EDITING_TEMPLATE_GROUPS_INSUFFICIENT"
        ):
            view.needs_images = ((run.options or {}).get("needs_images") or {}).get(
                "required"
            )
        planned = (
            session.get(EditingPlanningTaskRecord, run.generate_task_id)
            if run.generate_task_id
            else None
        )
        if planned is not None:
            view.simplified, view.repair_notes = plan_recovery_view(planned.result)
        view.history = _history_views(session, base, run)
        duration = _source_duration_ms(session, item, run)
        view.source_duration_ms = duration
        own = item_minutes(duration)
        if run.phase == "queued":
            position += 1
            view.queue_position = position
            ahead, minutes = _global_ahead(session, run)
            view.queue_ahead = ahead
            view.estimate_minutes = math.ceil(minutes + own)
        elif run.phase in ACTIVE_PHASES:
            left = own * REMAINING_SHARE.get(run.phase, 1.0)
            current = session.get(
                EditingTaskRecord, run.render_task_id or run.transcript_task_id or ""
            )
            if current is not None and current.status == "queued":
                ahead, minutes = worker_queue(session, before=current.created_at)
                view.queue_ahead = ahead
                view.estimate_minutes = math.ceil(minutes + left)
            else:
                view.estimate_minutes = max(1, math.ceil(left))
        task_id = run.render_task_id or run.transcript_task_id
        task = session.get(EditingTaskRecord, task_id) if task_id else None
        if task is not None:
            view.project_id = task.project_id
        if run.phase == "done" and task is not None:
            view.effects_available = (task.options or {}).get(
                "mode"
            ) == "native_plan" and bool((task.options or {}).get("native_plan_id"))
            for artifact in session.scalars(
                select(EditingArtifactRecord).where(
                    EditingArtifactRecord.task_id == task.id,
                    EditingArtifactRecord.role.in_(("final", "poster")),
                )
            ):
                url = f"{base}{task.id}/artifacts/{artifact.id}"
                if artifact.role == "final":
                    view.final_url = url
                    view.duration_ms = artifact.duration_ms
                else:
                    view.poster_url = url
        views.append(view)
    return EditingBatchResponse(batch=batch_response(batch, items), editing=views)


# --------------------------------------------------------------------------- credits


def check_batch_credits(
    session: Session, settings: Settings, workspace_id: str, count: int
) -> None:
    """The whole batch is accepted or refused: N x (planning + render)."""
    prices = [
        video_credits.price_for(settings, action)
        for action in ("editing_planning", "editing_render")
    ]
    price = sum(value for value in prices if value)
    if not count or not price or not credit_enforcement_enabled(workspace_id):
        return
    account = session.get(WorkspaceCreditAccountRecord, workspace_id)
    if account is None:
        raise ApiError(409, "CREDIT_ACCOUNT_NOT_CONFIGURED", "工作区额度账户尚未配置。")
    from .credit_memberships import refresh

    account = refresh(session, workspace_id)
    available = max(0, account.balance_credits - account.reserved_credits)
    session.commit()
    required = price * count
    if available < required:
        raise ApiError(
            402,
            "BUDGET_LIMIT_EXCEEDED",
            f"{count} 条剪辑需要 {required} 积分，当前可用 {available} 积分，"
            "请充值或减少条数后再生成。",
            {"required_credits": required, "available_credits": available},
        )


def _require_own_talking_items(
    session: Session,
    workspace: WorkspaceContext,
    batch_id: str,
    items: list[VideoWorkItemRecord],
) -> None:
    """A talking result must be edited as its own work item, never a copy."""
    require_sources_not_owned(
        session,
        (workspace.workspace_id, workspace.principal.user_id),
        batch_id,
        [{"source_video_ref": item.source_video_ref} for item in items],
    )


# --------------------------------------------------------------------------- routes


@router.post("/work-batches/{batch_id}/editing", response_model=EditingBatchResponse)
def submit_editing(
    batch_id: str,
    body: EditingBatchSubmit,
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EditingBatchResponse:
    """The user confirmed: freeze each item's choices and queue the batch."""
    require_workspace_write(workspace)
    settings: Settings = request.app.state.settings
    batch = _own_batch(session, workspace, batch_id)
    items = batch_items(session, batch.id)
    wanted = set(body.item_ids) if body.item_ids is not None else None
    if wanted is not None and not wanted <= {item.id for item in items}:
        raise ApiError(404, "VIDEO_WORK_ITEM_NOT_FOUND", "批次里没有这条作品。")
    unknown = set(body.items) - {item.id for item in items}
    if unknown:
        raise ApiError(404, "VIDEO_WORK_ITEM_NOT_FOUND", "批次里没有这条作品。")
    existing = {
        run.item_id: run
        for run in session.scalars(
            select(VideoWorkEditingRunRecord).where(
                VideoWorkEditingRunRecord.batch_id == batch.id
            )
        )
    }
    chosen: list[VideoWorkItemRecord] = []
    skipped = 0
    for item in items:
        if wanted is not None and item.id not in wanted:
            continue
        if item.id in existing:
            continue  # Already submitted (a repeat click or a second tab).
        if item.deleted_at is not None:
            continue  # Removed from 我的作品: never edited again.
        if not source_ready(item):
            skipped += 1
            continue
        chosen.append(item)
    if batch.source == "editing_upload":
        _require_own_talking_items(session, workspace, batch.id, chosen)
    templates = {
        item.id: (body.items.get(item.id) or EditingItemChoice()).template_id
        or body.template_id
        for item in chosen
    }
    for template_id in set(templates.values()):
        require_active_planning_template(template_id, settings)
    check_batch_credits(session, settings, workspace.workspace_id, len(chosen))
    for item in chosen:
        choice = body.items.get(item.id) or EditingItemChoice()
        session.add(
            VideoWorkEditingRunRecord(
                item_id=item.id,
                batch_id=batch.id,
                workspace_id=workspace.workspace_id,
                owner_user_id=workspace.principal.user_id,
                request_id=str(body.request_id),
                attempt=1,
                template_id=templates[item.id],
                options={
                    "music": body.music,
                    "material_ids": sorted(str(value) for value in choice.material_ids),
                    "supplement": choice.supplement.model_dump(mode="json")
                    if choice.supplement
                    else None,
                },
                phase="queued",
            )
        )
    session.commit()
    for item in chosen:
        _write(session, item, stage="editing", status="queued", error=None)
    dispatch(session, settings, workspace, batch.id)
    view = editing_view(session, batch)
    if skipped:
        view.notice = f"还有 {skipped} 条口播没生成完，生成后可以再剪。"
    return view


@router.get("/work-batches/{batch_id}/editing", response_model=EditingBatchResponse)
def editing_status(
    batch_id: str,
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EditingBatchResponse:
    """Poll/restore: reads only. The sweeper advances the batch every
    ``video_recovery_interval_seconds`` (and submit/retry right away), so
    polls never hold dispatch connections (11-28 ``database_pool_busy``)."""
    batch = _own_batch(session, workspace, batch_id)
    return editing_view(session, batch)


class EditingSourceOwner(StrictVideoModel):
    generation_task_id: str
    batch_id: str
    item_id: str


@router.get("/editing-source-owners", response_model=list[EditingSourceOwner])
def editing_source_owners(
    workspace: VideoWorkspace,
    session: SessionDependency,
    generation_ids: str = "",
) -> list[EditingSourceOwner]:
    """Which talking work item a talking result belongs to (read-only).

    The editing page asks before it would create a direct-editing batch, so a
    talking result is always edited as its own item and no empty batch is left.
    """
    ids = [value for value in generation_ids.split(",") if value][:50]
    if not ids:
        return []
    rows = session.scalars(
        select(VideoWorkItemRecord).where(
            VideoWorkItemRecord.workspace_id == workspace.workspace_id,
            VideoWorkItemRecord.owner_user_id == workspace.principal.user_id,
            VideoWorkItemRecord.generation_task_id.in_(ids),
        )
    )
    return [
        EditingSourceOwner(
            generation_task_id=row.generation_task_id or "",
            batch_id=row.batch_id,
            item_id=row.id,
        )
        for row in rows
    ]


class EditingQueueView(StrictVideoModel):
    tasks_ahead: int
    minutes_ahead: int
    minutes_per_item: int = MINUTES_PER_ITEM
    # C7: own minutes of one item = base + per_source_minute x its video minutes.
    minutes_base: float = BASE_MINUTES
    minutes_per_source_minute: float = MINUTES_PER_SOURCE_MINUTE


@router.get("/editing-queue", response_model=EditingQueueView)
def editing_queue(
    workspace: VideoWorkspace, session: SessionDependency
) -> EditingQueueView:
    """The shared worker's current queue, for an honest estimate before submit."""
    tasks, minutes = worker_queue(session)
    return EditingQueueView(tasks_ahead=tasks, minutes_ahead=minutes)


class EditingItemTranscript(StrictVideoModel):
    status: Literal["running", "completed", "failed"]
    text: str = ""


@router.post(
    "/work-items/{item_id}/editing-transcript", response_model=EditingItemTranscript
)
def item_transcript(
    item_id: str,
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EditingItemTranscript:
    """Recognise an uploaded video's speech before editing (local, free).

    An upload has no script, so free stock and AI pictures had no sentences to
    look for. The text only feeds those searches -- it is never written into
    the item's script -- and editing later reuses this recognition. Repeated
    calls return the same task's state.
    """
    require_workspace_write(workspace)
    settings: Settings = request.app.state.settings
    item = _own_item(session, workspace, item_id)
    # 12-13: an upload picked again from the library (kind "library", an
    # editing source) has no script either; generated videos keep theirs.
    kind = (item.source_video_ref or {}).get("kind")
    source = (
        _source_body(session, workspace, item) if kind in {"upload", "library"} else {}
    )
    if "source_id" not in source:
        raise ApiError(
            409, "VIDEO_WORK_TRANSCRIPT_UNSUPPORTED", "只有上传的视频需要先识别口播。"
        )
    request_id = _pre_transcript_id(item)
    row = session.scalar(
        select(EditingTaskRecord).where(
            EditingTaskRecord.workspace_id == workspace.workspace_id,
            EditingTaskRecord.owner_user_id == workspace.principal.user_id,
            EditingTaskRecord.request_id == str(request_id),
        )
    )
    if row is None:
        body = EditingTaskCreate(
            request_id=request_id,
            **source,
            options=EditingOptions(mode="transcript", source_subtitles="none"),
        )
        row, _ = persist_editing_task(body, settings, workspace, session)
    if row.status in {"failed", "cancelled"}:
        return EditingItemTranscript(status="failed")
    if row.status != "completed":
        return EditingItemTranscript(status="running")
    from .video_editing_transcript_store import read_transcript_artifact

    record = session.scalar(
        select(EditingArtifactRecord).where(
            EditingArtifactRecord.task_id == row.id,
            EditingArtifactRecord.role == "transcript",
        )
    )
    try:
        transcript = read_transcript_artifact(
            record, row, settings.video_editing_tasks_dir
        )
    except ApiError:
        return EditingItemTranscript(status="failed")
    text = "".join(t.text for t in transcript.tokens).strip()
    return EditingItemTranscript(status="completed" if text else "failed", text=text)


@router.post("/work-items/{item_id}/editing-retry", response_model=EditingBatchResponse)
def retry_editing(
    item_id: str,
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EditingBatchResponse:
    """Retry one failed item; the others are not touched.

    A failed render or a planning whose answer was saved is retried for free
    on the same task. Anything earlier starts a new attempt from that step,
    keeping finished earlier steps (a finished recognition is reused).
    """
    require_workspace_write(workspace)
    settings: Settings = request.app.state.settings
    item = _own_item(session, workspace, item_id)
    run = session.get(VideoWorkEditingRunRecord, item.id)
    if run is None or run.phase != "failed":
        return editing_view(session, _own_batch(session, workspace, item.batch_id))
    from .video_editing_planning_routes import retry_task as retry_planning
    from .video_editing_task_routes import retry_task as retry_render

    render = (
        session.get(EditingTaskRecord, run.render_task_id)
        if run.render_task_id
        else None
    )
    generated = (
        session.get(EditingPlanningTaskRecord, run.generate_task_id)
        if run.generate_task_id
        else None
    )
    stale = run.error_code in BUNDLE_CHANGED_CODES or (
        render is not None and render.error_code in BUNDLE_CHANGED_CODES
    )
    if render is not None and render.status in {"failed", "cancelled"} and not stale:
        retry_render(UUID(render.id), request, workspace, session)
        run.phase = "rendering"
    elif (
        generated is not None
        and generated.status in {"failed", "cancelled"}
        and planning_response(generated, settings).get("call_state") == "response_saved"
        and run.error_code not in FRESH_PLAN_CODES
    ):
        retry_planning(UUID(generated.id), request, workspace, session)
        run.phase = "planning"
    else:
        transcript = (
            session.get(EditingTaskRecord, run.transcript_task_id)
            if run.transcript_task_id
            else None
        )
        keep = transcript is not None and transcript.status == "completed"
        options = dict(run.options or {})
        if options.get("free_redo_attempt") == run.attempt:
            # Retrying a free 换一版 that failed: still free.
            options["free_redo_attempt"] = run.attempt + 1
            run.options = options
        elif stale:
            # Planned on an engine a release replaced: the planning was paid
            # once already, so the platform pays the new one.
            options["platform_retry"] = {
                "attempt": run.attempt + 1,
                "after_attempt": run.attempt,
                "failed_code": run.error_code,
                "failed_planning_task_id": run.generate_task_id,
                "at": utc_now().isoformat(),
                "reason": "bundle_changed",
            }
            run.options = options
        else:
            check_batch_credits(session, settings, workspace.workspace_id, 1)
        run.attempt += 1
        run.prepare_task_id = run.generate_task_id = run.render_task_id = None
        run.phase = "transcribing" if keep else "queued"
        if not keep:
            run.transcript_task_id = None
    run.error = run.error_code = None
    session.commit()
    _mirror(
        session,
        run,
        item,
        stage="editing",
        status="queued" if run.phase == "queued" else "running",
        error=None,
    )
    dispatch(session, settings, workspace, item.batch_id)
    return editing_view(session, _own_batch(session, workspace, item.batch_id))


REDO_PHASES = ("done", "failed")


def _locked_runs(
    session: Session, batch_id: str, item_ids: list[str] | None
) -> list[VideoWorkEditingRunRecord]:
    """The batch's runs, row-locked until commit (PostgreSQL), in a fixed order
    so two redo requests never deadlock and the second sees the first's result."""
    query = (
        select(VideoWorkEditingRunRecord)
        .where(VideoWorkEditingRunRecord.batch_id == batch_id)
        .order_by(VideoWorkEditingRunRecord.item_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if item_ids is not None:
        query = query.where(VideoWorkEditingRunRecord.item_id.in_(item_ids))
    return list(session.scalars(query))


def _redo(
    session: Session,
    settings: Settings,
    workspace: WorkspaceContext,
    batch: VideoWorkBatchRecord,
    item_ids: list[str] | None,
    body: EditingRedo,
) -> EditingBatchResponse:
    """Archive each chosen finished/failed run and queue it again (换一版), with
    the new template or its own. The finished recognition is reused; planning
    and render are new. The first 换一版 of a finished item is free (no hold on
    its planning or render), later ones are charged as a normal edit.
    Idempotent per request id."""
    if body.template_id is not None:
        require_active_planning_template(body.template_id, settings)
    items = {item.id: item for item in batch_items(session, batch.id)}
    if item_ids is not None and not set(item_ids) <= set(items):
        raise ApiError(404, "VIDEO_WORK_ITEM_NOT_FOUND", "批次里没有这条作品。")

    def redoable(
        runs: list[VideoWorkEditingRunRecord],
    ) -> list[VideoWorkEditingRunRecord]:
        # A repeat of this request, or an item already being re-edited: untouched.
        return [
            run
            for run in runs
            if run.request_id != str(body.request_id) and run.phase in REDO_PHASES
        ]

    # The credit check commits, so it runs before the rows are locked; the
    # locked re-read can only find fewer items (another request took them).
    wanted = redoable(_locked_runs(session, batch.id, item_ids))
    free = {run.item_id for run in wanted if redo_is_free(run)}
    if body.template_id is None:
        for template_id in {run.template_id for run in wanted}:
            require_active_planning_template(template_id, settings)
    session.rollback()
    charged = [run for run in wanted if run.item_id not in free]
    if charged:
        check_batch_credits(session, settings, workspace.workspace_id, len(charged))
    chosen = (
        redoable(_locked_runs(session, batch.id, [run.item_id for run in wanted]))
        if wanted
        else []
    )
    if not chosen:
        session.rollback()  # Release the row locks.
        return editing_view(session, batch)
    now = utc_now().isoformat()
    for run in chosen:
        options = dict(run.options or {})
        options["history"] = [
            *(options.get("history") or []),
            {
                "attempt": run.attempt,
                "template_id": run.template_id,
                "phase": run.phase,
                "render_task_id": run.render_task_id,
                "archived_at": now,
            },
        ]
        options["music"] = body.music
        if run.phase == "done":
            options["redo_count"] = int(options.get("redo_count") or 0) + 1
        if run.item_id in free and redo_is_free(run):
            options["free_redo_attempt"] = run.attempt + 1
        else:
            options.pop("free_redo_attempt", None)
        transcript = (
            session.get(EditingTaskRecord, run.transcript_task_id)
            if run.transcript_task_id
            else None
        )
        if transcript is None or transcript.status != "completed":
            run.transcript_task_id = None
        run.options = options
        run.request_id = str(body.request_id)
        run.template_id = body.template_id or run.template_id
        run.attempt += 1
        run.prepare_task_id = run.generate_task_id = run.render_task_id = None
        run.phase, run.error, run.error_code = "queued", None, None
    session.commit()
    for run in chosen:
        # An item with a finished video keeps it until the new cut is ready;
        # an item that never finished goes back to editing like a retry.
        _mirror(
            session,
            run,
            items[run.item_id],
            stage="editing",
            status="queued",
            error=None,
        )
    dispatch(session, settings, workspace, batch.id)
    return editing_view(session, batch)


@router.post("/work-items/{item_id}/editing-redo", response_model=EditingBatchResponse)
def redo_item_editing(
    item_id: str,
    body: EditingRedo,
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EditingBatchResponse:
    """换模板重剪 one item (the page asks for confirmation first)."""
    require_workspace_write(workspace)
    item = _own_item(session, workspace, item_id)
    batch = _own_batch(session, workspace, item.batch_id)
    if session.get(VideoWorkEditingRunRecord, item.id) is None:
        raise ApiError(409, "EDITING_NOT_STARTED", "这条还没有剪过，请先开始剪辑。")
    return _redo(session, request.app.state.settings, workspace, batch, [item.id], body)


@router.post(
    "/work-batches/{batch_id}/editing-redo", response_model=EditingBatchResponse
)
def redo_batch_editing(
    batch_id: str,
    body: EditingRedo,
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EditingBatchResponse:
    """换模板重剪 the whole batch: every finished or failed item (or the chosen)."""
    require_workspace_write(workspace)
    batch = _own_batch(session, workspace, batch_id)
    return _redo(
        session, request.app.state.settings, workspace, batch, body.item_ids, body
    )


# ------------------------------------------------------------- 逐段开关动效 (R4/E2)

SUITE_EFFECTS_REASON = (
    "这个模板是整套版式，卡片、字幕和动效是一起排好的，暂时不能按段关动效；"
    "可以「换一版」或换一个模板。"
)


class EditingEffectSegment(StrictVideoModel):
    beat_id: str
    index: int
    text: str
    # The segment's motion is on in the current cut.
    on: bool
    # The segment has a motion item that can be switched off (others are
    # already plain picture).
    can_toggle: bool


class EditingEffectsView(StrictVideoModel):
    """The current cut's motion per segment, from its frozen plan."""

    available: bool
    reason: str | None = None
    render_task_id: str | None = None
    segments: list[EditingEffectSegment] = Field(default_factory=list)


class EditingEffectsSubmit(StrictVideoModel):
    request_id: UUID
    # Segments whose motion goes off (plain picture + subtitles); the others on.
    off_beat_ids: list[str] = Field(default_factory=list, max_length=120)


def _effects_source(
    session: Session, run: VideoWorkEditingRunRecord | None
) -> tuple[EditingTaskRecord | None, Any, str | None]:
    """(current render, its native plan, why segments cannot be switched)."""
    from .video_editing_task_models import EditingNativePlanRecord

    if run is None or run.phase != "done" or not run.render_task_id:
        return None, None, "这条剪完后才能逐段开关动效。"
    task = session.get(EditingTaskRecord, run.render_task_id)
    if task is None:
        return None, None, "这条剪完后才能逐段开关动效。"
    options = task.options or {}
    if options.get("mode") == "suite_plan":
        return task, None, SUITE_EFFECTS_REASON
    plan_id = options.get("native_plan_id")
    plan = session.get(EditingNativePlanRecord, plan_id) if plan_id else None
    if options.get("mode") != "native_plan" or plan is None:
        return task, None, "这条视频的剪法暂时不能逐段开关动效。"
    return task, plan, None


def _effects_view(
    session: Session, run: VideoWorkEditingRunRecord | None
) -> EditingEffectsView:
    from .video_editing_render_edits import SOURCE_GROUP, available_render_edits

    task, plan, reason = _effects_source(session, run)
    if plan is None or task is None:
        return EditingEffectsView(
            available=False,
            reason=reason,
            render_task_id=task.id if task is not None else None,
        )
    editable, _ = available_render_edits(
        plan.semantic, plan.recipes, plan.choice_snapshot
    )
    off = set(
        ((task.options or {}).get("native_edits") or {}).get("source_only_beat_ids")
        or []
    )
    details = plan.details.get("beats") or []
    segments = []
    for index, beat in enumerate(plan.semantic["beats"], start=1):
        detail = details[index - 1] if index - 1 < len(details) else {}
        has_motion = beat["group_id"] != SOURCE_GROUP
        segments.append(
            EditingEffectSegment(
                beat_id=beat["id"],
                index=index,
                text=str(detail.get("text") or ""),
                on=has_motion and beat["id"] not in off,
                can_toggle=beat["id"] in editable,
            )
        )
    toggles = any(segment.can_toggle for segment in segments)
    return EditingEffectsView(
        available=toggles,
        reason=None if toggles else "这条视频没有可以单独关掉的动效。",
        render_task_id=task.id,
        segments=segments,
    )


@router.get("/work-items/{item_id}/editing-effects", response_model=EditingEffectsView)
def editing_effects(
    item_id: str, workspace: VideoWorkspace, session: SessionDependency
) -> EditingEffectsView:
    """Which segments of the current cut have motion, and which can go off."""
    item = _own_item(session, workspace, item_id)
    return _effects_view(session, session.get(VideoWorkEditingRunRecord, item.id))


def check_render_credits(
    session: Session, settings: Settings, workspace_id: str
) -> None:
    price = video_credits.price_for(settings, "editing_render")
    if not price or not credit_enforcement_enabled(workspace_id):
        return
    if session.get(WorkspaceCreditAccountRecord, workspace_id) is None:
        raise ApiError(409, "CREDIT_ACCOUNT_NOT_CONFIGURED", "工作区额度账户尚未配置。")
    from .credit_memberships import refresh

    account = refresh(session, workspace_id)
    available = max(0, account.balance_credits - account.reserved_credits)
    session.commit()
    if available < price:
        raise ApiError(
            402,
            "BUDGET_LIMIT_EXCEEDED",
            f"重新生成需要 {price} 积分，当前可用 {available} 积分，请充值后再试。",
            {"required_credits": price, "available_credits": available},
        )


@router.post(
    "/work-items/{item_id}/editing-effects", response_model=EditingBatchResponse
)
def rerender_effects(
    item_id: str,
    body: EditingEffectsSubmit,
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EditingBatchResponse:
    """逐段开关动效: render the same frozen plan again with the chosen segments
    as plain picture (subtitles and speech stay). No new planning and no
    planning fee; the render is charged like a revision render (failed renders
    are not). The work keeps its current video until the new one is ready;
    the old cut goes to 「上一版」. Idempotent per request id."""
    from .video_editing_contracts import NativeRenderEdits

    require_workspace_write(workspace)
    settings: Settings = request.app.state.settings
    item = _own_item(session, workspace, item_id)
    batch = _own_batch(session, workspace, item.batch_id)
    run = session.get(VideoWorkEditingRunRecord, item.id)
    if run is not None and run.request_id == str(body.request_id):
        return editing_view(session, batch)  # A repeat of this very request.
    view = _effects_view(session, run)
    task, plan, _ = _effects_source(session, run)
    if not view.available or task is None or plan is None or run is None:
        raise ApiError(409, "EDITING_EFFECTS_UNAVAILABLE", view.reason or "")
    wanted = sorted(set(body.off_beat_ids))
    toggles = {segment.beat_id for segment in view.segments if segment.can_toggle}
    if not set(wanted) <= toggles:
        raise ApiError(
            422, "EDITING_EFFECTS_SEGMENT_INVALID", "有的段落不能单独关动效，请刷新。"
        )
    current = dict((task.options or {}).get("native_edits") or {})
    if sorted(current.get("source_only_beat_ids") or []) == wanted:
        return editing_view(session, batch)  # Nothing changes.
    current["source_only_beat_ids"] = wanted
    current["sound_muted_beat_ids"] = [
        beat for beat in current.get("sound_muted_beat_ids") or [] if beat not in wanted
    ]
    for key in ("highlight_edits", "image_edits", "effect_edits"):
        current[key] = [
            edit
            for edit in current.get(key) or []
            if isinstance(edit, dict) and edit.get("beat_id") not in wanted
        ]
    edits = {key: value for key, value in current.items() if value not in (None, [])}
    check_render_credits(session, settings, workspace.workspace_id)
    payload = EditingTaskCreate.model_validate(
        {
            "request_id": body.request_id,
            "source_id": plan.source_id,
            "options": {
                "mode": "native_plan",
                "native_plan_id": plan.id,
                "language": "zh",
                "source_subtitles": plan.details["source_subtitles"],
                "caption_font_id": plan.recipes["design"]["caption_font_id"],
                "delivery": "preview_first",
                **(
                    {"native_edits": NativeRenderEdits.model_validate(edits)}
                    if edits
                    else {}
                ),
                **(
                    {"tutorial_material_ids": task.options["tutorial_material_ids"]}
                    if task.options.get("tutorial_material_ids")
                    else {}
                ),
            },
        }
    )
    row, _ = persist_editing_task(payload, settings, workspace, session)
    locked = _locked_runs(session, batch.id, [item.id])
    if not locked or locked[0].phase != "done" or locked[0].render_task_id != task.id:
        session.rollback()  # Another click already moved this item on.
        return editing_view(session, batch)
    run = locked[0]
    video_credits.hold(
        session,
        settings,
        workspace.workspace_id,
        "editing_render",
        "video_editing",
        row.id,
    )
    options = dict(run.options or {})
    options["history"] = [
        *(options.get("history") or []),
        {
            "attempt": run.attempt,
            "template_id": run.template_id,
            "phase": run.phase,
            "render_task_id": run.render_task_id,
            "archived_at": utc_now().isoformat(),
            "kind": "effects",
        },
    ]
    options["effects_off"] = wanted
    run.options = options
    run.request_id = str(body.request_id)
    run.attempt += 1
    run.render_task_id, run.phase = row.id, "rendering"
    run.error = run.error_code = None
    session.commit()
    logger.info(
        "editing_effects_rerender item=%s render=%s off=%s",
        item.id,
        row.id,
        len(wanted),
    )
    dispatch(session, settings, workspace, batch.id)
    return editing_view(session, batch)


@router.get("/editing-sources", response_model=list[EditingSourceView])
def list_sources(
    workspace: VideoWorkspace,
    session: SessionDependency,
    limit: int = 50,
) -> list[EditingSourceView]:
    """The user's uploaded videos (视频库 · 已上传), newest first."""
    rows = session.scalars(
        select(EditingSourceRecord)
        .where(
            EditingSourceRecord.workspace_id == workspace.workspace_id,
            EditingSourceRecord.owner_user_id == workspace.principal.user_id,
            EditingSourceRecord.kind == "upload_asset",
        )
        .order_by(EditingSourceRecord.created_at.desc())
        .limit(max(1, min(limit, 100)))
    )
    base = f"/api/v1/video-studio/workspaces/{workspace.workspace_id}/editing-sources/"
    views = []
    for row in rows:
        details = row.details or {}
        probe = details.get("probe") or details
        views.append(
            EditingSourceView(
                id=row.id,
                project_id=row.project_id,
                created_at=row.created_at,
                video_url=base + row.id + "/video",
                duration_ms=probe.get("duration_ms"),
                width=probe.get("width"),
                height=probe.get("height"),
                file_name=details.get("file_name") or details.get("filename"),
            )
        )
    return views


# --------------------------------------------------------------------------- sweep


def sweep_once(factory: sessionmaker[Session], settings: Settings) -> int:
    """Restart safety net: keep every confirmed batch moving.

    Runs at API start-up and every few seconds after, so a queued or running
    item continues after an API restart or with the page closed. Each step
    looks up its deterministic request id before creating anything.
    """
    with factory() as session:
        rows = session.execute(
            select(
                VideoWorkEditingRunRecord.batch_id,
                VideoWorkEditingRunRecord.workspace_id,
                VideoWorkEditingRunRecord.owner_user_id,
            )
            .where(VideoWorkEditingRunRecord.phase.in_(("queued", *ACTIVE_PHASES)))
            # C8: most recently updated first; GROUP BY (not DISTINCT) so
            # PostgreSQL accepts the aggregate ORDER BY.
            .group_by(
                VideoWorkEditingRunRecord.batch_id,
                VideoWorkEditingRunRecord.workspace_id,
                VideoWorkEditingRunRecord.owner_user_id,
            )
            .order_by(func.max(VideoWorkEditingRunRecord.updated_at).desc())
            .limit(50)
        ).all()
    moved = 0
    for batch_id, workspace_id, owner in rows:
        try:
            with factory() as session:
                workspace = _workspace_for(session, workspace_id, owner)
                if workspace is None:
                    continue
                dispatch(session, settings, workspace, batch_id)
                moved += 1
        except Exception:
            logger.exception("editing sweep deferred batch %s", batch_id)
    return moved


class EditingSweeper:
    """Runs ``sweep_once`` inside the API process, starting right at start-up."""

    def __init__(self, factory: sessionmaker[Session], settings: Settings) -> None:
        self.factory, self.settings = factory, settings
        self.stopped = Event()
        self.thread: Thread | None = None

    def run(self) -> None:
        while not self.stopped.is_set():
            try:
                sweep_once(self.factory, self.settings)
            except Exception:
                logger.warning("editing sweep deferred after an error", exc_info=True)
            self.stopped.wait(self.settings.video_recovery_interval_seconds)

    def start(self) -> None:
        self.thread = Thread(target=self.run, daemon=True, name="video-editing-sweep")
        self.thread.start()

    def stop(self) -> None:
        self.stopped.set()
        if self.thread:
            self.thread.join(timeout=5)
