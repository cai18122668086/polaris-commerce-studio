"""The Aurora video replica workbench, using Aurora accounts and media only."""

from __future__ import annotations

import fcntl
import hashlib
import shutil
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from PIL import Image
from pydantic import Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select

from . import ecom_ref_analyze as analyze
from . import ecom_ref_make as remake
from . import ecom_ref_routes as reference
from . import ecom_video_pipeline as pipeline
from . import ecom_video_provider as provider
from . import ecom_video_routes as video
from . import gen_project_billing as billing
from . import video_replica_delivery as delivery
from . import video_replica_import as link_import
from . import video_replica_upscale as upscale
from . import video_replica_wuye as wuye
from .auth import SessionDependency, WorkspaceContext, require_workspace_write
from .config import Settings
from .ecom_ref_models import EcomRefAnalysisRecord
from .ecom_video_engine import get_engine
from .ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from .errors import ApiError
from .video_replica_models import (
    REPLICA_VIDEO_MODEL,
    VIDEO_REPLICA_ANALYSIS_PREFIX,
    VIDEO_REPLICA_MODE,
    VideoReplicaRecord,
    VideoReplicaUpscaleRecord,
)
from .video_replica_runtime import claim_compositions, run_plan
from .video_studio_routes import VideoWorkspace
from .video_studio_schemas import StrictVideoModel

router = APIRouter(
    prefix="/api/v1/ecom-video/workspaces/{workspace_id}/replica",
    tags=["video-replica"],
)

Audio = Literal["voiceover", "clips", "source", "mute"]
Slot = Literal["person", "product", "scene"]
ReplicaStatus = Literal[
    "draft",
    "planning",
    "review",
    "producing",
    "composing",
    "ready",
    "failed",
    "reconciliation",
]
MAX_BATCH_FILES = 10


class LinkImportRequest(StrictVideoModel):
    share_text: str = Field(min_length=1, max_length=8192)
    request_id: UUID
    consent: bool = False


class ReplaceLinkRequest(LinkImportRequest):
    revision: int = Field(ge=0)


class DraftChange(StrictVideoModel):
    revision: int = Field(ge=0)
    title: str = Field(min_length=1, max_length=120, pattern=r"\S")
    requirement: str = Field(max_length=5000)
    audio: Audio = "voiceover"


class PlanRequest(DraftChange):
    message: str = Field(default="", max_length=2000)


class ShotChange(StrictVideoModel):
    revision: int = Field(ge=0)
    image_prompt: str = Field(min_length=1, max_length=1500)
    video_prompt: str = Field(min_length=1, max_length=1500)


class ProduceRequest(StrictVideoModel):
    revision: int = Field(ge=0)
    credits: int = Field(ge=0)
    output_resolution: upscale.OutputResolution | None = None

    @field_validator("output_resolution", mode="before")
    @classmethod
    def _previous_standard_resolution(cls, value: Any) -> Any:
        return "720p" if value == "original" else value


class ReplicaSummary(StrictVideoModel):
    id: str
    title: str
    status: ReplicaStatus
    has_cover: bool
    batch_id: str | None
    batch_name: str | None
    updated_at: datetime


class ReplicaVersion(StrictVideoModel):
    id: str
    number: int
    status: ReplicaStatus
    instruction: str
    message: str
    summary: str
    has_film: bool
    output_resolution: upscale.OutputResolution
    film_resolution: upscale.OutputResolution | None
    created_at: datetime


class ReplicaShot(StrictVideoModel):
    id: str
    position: int
    start: float
    end: float
    note: str
    image_prompt: str
    video_prompt: str
    image_status: str
    video_status: str
    error: str | None


class ReplicaProject(ReplicaSummary):
    revision: int
    requirement: str
    audio: Audio
    materials: list[Slot]
    analysis_stage: str | None
    error: str | None
    source_id: str
    source_duration: float | None
    latest_version: str | None
    version: ReplicaVersion | None
    versions: list[ReplicaVersion]
    shots: list[ReplicaShot]
    credits: int | None


class LibraryMaterial(StrictVideoModel):
    project_id: str
    title: str
    slot: Slot


def _settings(request: Request) -> Settings:
    return video._settings(request)


def _owned(workspace: WorkspaceContext) -> tuple[Any, ...]:
    return (
        VideoReplicaRecord.workspace_id == workspace.workspace_id,
        VideoReplicaRecord.owner_user_id == workspace.principal.user_id,
    )


def _project(
    session: Session,
    workspace: WorkspaceContext,
    project_id: UUID,
    *,
    lock: bool = False,
) -> VideoReplicaRecord:
    query = select(VideoReplicaRecord).where(
        VideoReplicaRecord.id == str(project_id), *_owned(workspace)
    )
    row = session.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise ApiError(404, "REPLICA_NOT_FOUND", "未找到该复刻项目。")
    return row


def _analysis(session: Session, analysis_id: str) -> EcomRefAnalysisRecord:
    row = session.get(EcomRefAnalysisRecord, analysis_id)
    if row is None:
        raise ApiError(404, "REPLICA_SOURCE_MISSING", "原片记录已不存在。")
    return row


def _ref(version: EcomVideoProjectRecord) -> dict[str, Any]:
    return (version.settings or {}).get("ref") or {}


def _versions(row: VideoReplicaRecord) -> Select[EcomVideoProjectRecord]:
    project = EcomVideoProjectRecord
    return select(project).where(
        project.mode == VIDEO_REPLICA_MODE,
        project.workspace_id == row.workspace_id,
        project.owner_user_id == row.owner_user_id,
        project.settings["ref"]["replica_id"].as_string() == row.id,
    )


def _latest(session: Session, row: VideoReplicaRecord) -> EcomVideoProjectRecord | None:
    return session.scalar(
        _versions(row)
        .order_by(EcomVideoProjectRecord.settings["ref"]["number"].as_integer().desc())
        .limit(1)
    )


def _version(
    session: Session, row: VideoReplicaRecord, version_id: UUID
) -> EcomVideoProjectRecord:
    result = session.scalar(
        _versions(row).where(EcomVideoProjectRecord.id == str(version_id))
    )
    if result is None:
        raise ApiError(404, "REPLICA_VERSION_NOT_FOUND", "未找到该制作版本。")
    return result


def _output_pending(job: VideoReplicaUpscaleRecord | None) -> bool:
    return job is not None and job.status in {"waiting", "submitting", "processing"}


def _status(
    version: EcomVideoProjectRecord | None,
    shots: list[EcomVideoShotRecord],
    output: VideoReplicaUpscaleRecord | None = None,
) -> ReplicaStatus:
    if version is None:
        return "draft"
    if version.plan_status == "planning":
        return "planning"
    if version.final_status == "ready":
        return "composing" if _output_pending(output) else "ready"
    if version.final_status == "running":
        return "composing"
    if any(
        "running" in (shot.image_status, shot.video_status)
        or shot.video_status == "waiting"  # 接上一段尾帧，等上一段出片
        for shot in shots
    ):
        return "producing"
    if any(shot.video_status == "reconciliation" for shot in shots):
        return "reconciliation"
    if (
        version.plan_status == "failed"
        or version.final_status == "failed"
        or any("failed" in (shot.image_status, shot.video_status) for shot in shots)
    ):
        return "failed"
    return "review"


def _asset_dir(settings: Settings, row: VideoReplicaRecord) -> Path:
    owner = hashlib.sha256(
        f"{row.workspace_id}/{row.owner_user_id}".encode()
    ).hexdigest()
    return Path(settings.video_media_dir) / "video-replica" / owner


async def _upload_image(upload: UploadFile, directory: Path) -> str:
    stem = uuid4().hex
    target = directory / f"{stem}{Path(upload.filename or '').suffix.lower()}"
    try:
        name = await reference._store_image(upload, directory, stem)
        try:
            with Image.open(target, formats=["JPEG", "PNG", "WEBP"]) as image:
                image.verify()
        except (OSError, Image.DecompressionBombError) as exc:
            raise ApiError(
                422, "REPLICA_IMAGE_UNREADABLE", "参考图无法读取，请重新选择。"
            ) from exc
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return name


async def _upload_source(
    settings: Settings, upload: UploadFile, row: VideoReplicaRecord
) -> EcomRefAnalysisRecord:
    suffix = Path(upload.filename or "").suffix.lower()
    if suffix not in reference.VIDEO_SUFFIXES:
        raise ApiError(422, "REPLICA_VIDEO_TYPE", "请选择 MP4、MOV 或 WebM 原片。")

    async def store(path: Path) -> None:
        await reference._store(upload, path, reference.VIDEO_BYTES, "原片最大 200 MB。")

    return await _stage_source(settings, row, suffix, store)


async def _stage_source(
    settings: Settings,
    row: VideoReplicaRecord,
    suffix: str,
    store: Callable[[Path], Awaitable[None]],
    *,
    mp4_only: bool = False,
) -> EcomRefAnalysisRecord:
    analysis_id = f"{VIDEO_REPLICA_ANALYSIS_PREFIX}{uuid4().hex}"
    directory = analyze.ref_dir(settings, analysis_id)
    directory.mkdir(parents=True)
    name = f"reference{suffix}"
    try:
        await store(directory / name)
        if mp4_only:
            info = await run_in_threadpool(
                analyze.probe, settings, directory / name, mp4_only=True
            )
        else:
            info = await run_in_threadpool(analyze.probe, settings, directory / name)
        if info["duration"] > reference.MAX_REMAKE_SECONDS + 0.5:
            raise ApiError(
                422, "REPLICA_VIDEO_TOO_LONG", "请使用 60 秒以内的参考视频。"
            )
    except provider.EcomVideoError as exc:
        shutil.rmtree(directory)
        raise ApiError(422, exc.code, exc.message) from None
    except BaseException:
        shutil.rmtree(directory)
        raise
    return EcomRefAnalysisRecord(
        id=analysis_id,
        workspace_id=row.workspace_id,
        owner_user_id=row.owner_user_id,
        title=row.title,
        video_file=name,
        status="draft",
        result=info,
        prompts={},
        consent_at=datetime.now(UTC),
    )


async def _import_source(
    settings: Settings, row: VideoReplicaRecord, name: str, url: str, request_id: UUID
) -> EcomRefAnalysisRecord:
    async def store(path: Path) -> None:
        await run_in_threadpool(
            link_import.download_reference, settings, name, url, path
        )

    analysis = await _stage_source(settings, row, ".mp4", store, mp4_only=True)
    analysis.result = {**analysis.result, "link_import_id": str(request_id)}
    return analysis


@contextmanager
def _link_import_lock(
    settings: Settings, workspace: WorkspaceContext
) -> Iterator[None]:
    # The media volume is shared by video-api processes. A file lock survives
    # across requests while keeping a database connection free during downloads.
    directory = analyze.ref_dir(settings, "replica-import-locks")
    directory.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(workspace.principal.user_id.encode()).hexdigest()
    with (directory / name).open("a+b") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ApiError(
                409, "REPLICA_LINK_BUSY", "已有视频正在导入，请稍候。"
            ) from None
        yield


def _new_row(workspace: WorkspaceContext, id: str, title: str) -> VideoReplicaRecord:
    return VideoReplicaRecord(
        id=id,
        workspace_id=workspace.workspace_id,
        owner_user_id=workspace.principal.user_id,
        title=(" ".join(title.split()) or "未命名视频复刻")[:120],
        materials={},
        requirement="",
        audio="voiceover",
        revision=0,
        version=0,
    )


def _require_consent(consent: bool) -> None:
    if not consent:
        raise ApiError(
            422, "REPLICA_CONSENT_REQUIRED", "请确认你有权使用原片和参考素材。"
        )


def _match_revision(row: VideoReplicaRecord, revision: int) -> None:
    if row.revision != revision:
        raise ApiError(409, "REPLICA_UPDATED", "项目已更新，请打开最新草稿后继续。")


def _film_output(
    version: EcomVideoProjectRecord, job: VideoReplicaUpscaleRecord | None
) -> tuple[str | None, upscale.OutputResolution | None]:
    if (
        version.final_status != "ready"
        or not version.final_file
        or _output_pending(job)
    ):
        return None, None
    if job is not None:
        if job.status == "ready" and job.file:
            return job.file, cast(upscale.OutputResolution, job.resolution)
        if job.status == "original":
            return version.final_file, cast(upscale.OutputResolution, job.resolution)
    return version.final_file, "720p"


def _version_view(
    version: EcomVideoProjectRecord,
    shots: list[EcomVideoShotRecord],
    job: VideoReplicaUpscaleRecord | None,
) -> ReplicaVersion:
    ref = _ref(version)
    name, resolution = _film_output(version, job)
    return ReplicaVersion(
        id=version.id,
        number=ref["number"],
        status=_status(version, shots, job),
        instruction=ref["requirement"],
        message=ref.get("message", ""),
        summary=(version.analysis or {}).get("summary", ""),
        has_film=bool(name),
        output_resolution=cast(upscale.OutputResolution, job.resolution)
        if job
        else "720p",
        film_resolution=resolution,
        created_at=version.created_at,
    )


def _summary(
    row: VideoReplicaRecord, analysis: EcomRefAnalysisRecord, status: ReplicaStatus
) -> ReplicaSummary:
    source_shots = (analysis.result or {}).get("shots") or []
    return ReplicaSummary(
        id=row.id,
        title=row.title,
        status=status,
        has_cover=bool(source_shots and source_shots[0].get("frame")),
        batch_id=row.batch_id,
        batch_name=row.batch_name,
        updated_at=row.updated_at,
    )


def _needs(
    shots: list[EcomVideoShotRecord],
) -> tuple[list[EcomVideoShotRecord], list[EcomVideoShotRecord]]:
    videos = [shot for shot in shots if shot.video_status != "ready"]
    return [shot for shot in videos if shot.image_status != "ready"], videos


def _quote(version: EcomVideoProjectRecord, shots: list[EcomVideoShotRecord]) -> int:
    images, videos = _needs(shots)
    return sum(billing.image_price(version) for _ in images) + sum(
        billing.video_price(shot, replica=True) for shot in videos
    )


def _matches_draft(row: VideoReplicaRecord, version: EcomVideoProjectRecord) -> bool:
    ref = _ref(version)
    return (
        ref["number"] == row.version
        and ref["analysis_id"] == row.analysis_id
        and ref["requirement"] == row.requirement
        and ref["audio"] == row.audio
        and ref["materials"] == row.materials
    )


def _public_shot_error(shot: EcomVideoShotRecord) -> str | None:
    if shot.video_status == "reconciliation":
        return "制作状态待核对。"
    if shot.video_error and shot.video_status == "running":
        return "制作仍在进行，请稍后查看。"
    if shot.image_error:
        return "镜头画面生成失败，请重试。"
    if shot.video_error:
        return "镜头视频生成失败，请重试。"
    return None


def _detail(
    session: Session, row: VideoReplicaRecord, version_id: UUID | None = None
) -> ReplicaProject:
    version_rows = list(
        session.scalars(
            _versions(row).order_by(
                EcomVideoProjectRecord.settings["ref"]["number"].as_integer().desc()
            )
        )
    )
    latest = version_rows[0] if version_rows else None
    version = _version(session, row, version_id) if version_id else latest
    historical = version is not None and latest is not None and version.id != latest.id
    snapshot = _ref(version) if historical and version is not None else {}
    analysis = _analysis(session, snapshot.get("analysis_id", row.analysis_id))
    shots_by_version = {
        item.id: remake.shot_rows(session, item.id) for item in version_rows
    }
    job_model = VideoReplicaUpscaleRecord
    outputs = (
        {
            job.version_id: job
            for job in session.scalars(
                select(job_model).where(
                    job_model.version_id.in_(tuple(shots_by_version))
                )
            )
        }
        if version_rows
        else {}
    )
    views = {
        item.id: _version_view(item, shots_by_version[item.id], outputs.get(item.id))
        for item in version_rows
    }
    current = views.get(version.id) if version else None
    shots = shots_by_version[version.id] if version else []
    mapping = (
        {item["shot_id"]: item for item in (version.analysis or {}).get("ref_map", [])}
        if version
        else {}
    )
    status = current.status if current else "draft"
    old_model = any(shot.video_model != REPLICA_VIDEO_MODEL for shot in shots)
    error = None
    if old_model and status in {"review", "failed"}:
        error = wuye.REPLAN_MESSAGE
    elif analysis.error:
        error = "原片分析失败，请核对视频后重试。"
    elif version and version.plan_error:
        error = "方案生成失败，请重试。"
    elif version and version.final_error:
        error = "成片合成失败，请重试。"
    return ReplicaProject(
        **_summary(row, analysis, status).model_dump(),
        revision=row.revision,
        requirement=snapshot.get("requirement", row.requirement),
        audio=snapshot.get("audio", row.audio),
        materials=list(snapshot.get("materials", row.materials)),
        source_id=hashlib.sha256(analysis.id.encode()).hexdigest(),
        source_duration=(analysis.result or {}).get("duration"),
        analysis_stage=analysis.stage,
        error=error,
        latest_version=latest.id if latest else None,
        version=current,
        versions=list(views.values()),
        shots=[
            ReplicaShot(
                id=shot.id,
                position=shot.position + 1,
                start=mapping.get(shot.id, {}).get("start", 0),
                end=mapping.get(shot.id, {}).get("end", shot.seconds),
                note=shot.reference_note,
                image_prompt=shot.image_prompt,
                video_prompt=shot.video_prompt,
                image_status=shot.image_status,
                video_status=shot.video_status,
                error=_public_shot_error(shot),
            )
            for shot in shots
        ],
        credits=_quote(version, shots)
        if version
        and version.plan_status == "planned"
        and status in {"review", "failed"}
        and not old_model
        and _matches_draft(row, version)
        else None,
    )


@router.get("/projects", response_model=list[ReplicaSummary])
def projects(
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
    batch_id: UUID | None = None,
) -> list[ReplicaSummary]:
    _settings(request)
    query = select(VideoReplicaRecord).where(*_owned(workspace))
    if batch_id is not None:
        query = query.where(VideoReplicaRecord.batch_id == str(batch_id))
    rows = session.scalars(
        query.order_by(VideoReplicaRecord.updated_at.desc()).limit(120)
    )
    result = []
    for row in rows:
        analysis = _analysis(session, row.analysis_id)
        version = _latest(session, row)
        shots = remake.shot_rows(session, version.id) if version is not None else []
        output = (
            session.get(VideoReplicaUpscaleRecord, version.id)
            if version is not None and version.final_status == "ready"
            else None
        )
        result.append(_summary(row, analysis, _status(version, shots, output)))
    return result


@router.post("/projects", response_model=ReplicaProject)
async def upload(
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
    video_file: Annotated[UploadFile, File()],
    request_id: Annotated[UUID, Form()],
    consent: Annotated[bool, Form()] = False,
) -> ReplicaProject:
    settings = _settings(request)
    require_workspace_write(workspace)
    _require_consent(consent)
    project_id = _intake_project_id(workspace, request_id)
    existing = session.get(VideoReplicaRecord, project_id)
    if existing is not None:
        return _detail(session, existing)
    row = _new_row(workspace, project_id, Path(video_file.filename or "").stem)
    analysis = await _upload_source(settings, video_file, row)
    return _save_new_project(session, settings, row, analysis)


def _intake_project_id(workspace: WorkspaceContext, request_id: UUID) -> str:
    name = (
        f"aurora-video-replica:{workspace.workspace_id}:"
        f"{workspace.principal.user_id}:{request_id}"
    )
    return str(uuid5(NAMESPACE_URL, name))


def _save_new_project(
    session: Session,
    settings: Settings,
    row: VideoReplicaRecord,
    analysis: EcomRefAnalysisRecord,
) -> ReplicaProject:
    project_id = row.id
    try:
        session.add(analysis)
        session.flush()
        row.analysis_id = analysis.id
        session.add(row)
        session.commit()
    except IntegrityError:
        session.rollback()
        shutil.rmtree(analyze.ref_dir(settings, analysis.id))
        existing = session.get(VideoReplicaRecord, project_id)
        if existing is not None:
            return _detail(session, existing)
        raise
    except BaseException:
        shutil.rmtree(analyze.ref_dir(settings, analysis.id))
        raise
    return _detail(session, row)


@router.post("/reference-import", response_model=ReplicaProject)
async def import_reference(
    request: Request,
    body: LinkImportRequest,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> ReplicaProject:
    settings = _settings(request)
    require_workspace_write(workspace)
    _require_consent(body.consent)
    name, url = link_import.parse_share_text(body.share_text)
    project_id = _intake_project_id(workspace, body.request_id)
    with _link_import_lock(settings, workspace):
        existing = session.get(VideoReplicaRecord, project_id)
        if existing is not None:
            return _detail(session, existing)
        row = _new_row(
            workspace, project_id, f"{link_import.PLATFORMS[name].label}视频复刻"
        )
        session.rollback()
        analysis = await _import_source(settings, row, name, url, body.request_id)
        return _save_new_project(session, settings, row, analysis)


@router.get("/projects/{project_id}", response_model=ReplicaProject)
def get_project(
    request: Request,
    project_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
    version: UUID | None = None,
) -> ReplicaProject:
    _settings(request)
    row = _project(session, workspace, project_id)
    current = _latest(session, row)
    if current is not None:
        video._expire(session, current, remake.shot_rows(session, current.id))
        reference._expire(session, _analysis(session, _ref(current)["analysis_id"]))
    return _detail(session, row, version)


@router.patch("/projects/{project_id}", response_model=ReplicaProject)
def save_draft(
    request: Request,
    project_id: UUID,
    body: DraftChange,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> ReplicaProject:
    _settings(request)
    require_workspace_write(workspace)
    row = _project(session, workspace, project_id, lock=True)
    _match_revision(row, body.revision)
    row.title, row.requirement, row.audio = (
        body.title.strip(),
        body.requirement.strip(),
        body.audio,
    )
    row.revision += 1
    session.commit()
    return _detail(session, row)


@router.post("/projects/{project_id}/source", response_model=ReplicaProject)
async def replace_source(
    request: Request,
    project_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
    video_file: Annotated[UploadFile, File()],
    revision: Annotated[int, Form(ge=0)],
    consent: Annotated[bool, Form()] = False,
) -> ReplicaProject:
    settings = _settings(request)
    require_workspace_write(workspace)
    _require_consent(consent)
    row = _project(session, workspace, project_id)
    _match_revision(row, revision)
    analysis = await _upload_source(settings, video_file, row)
    return _save_replacement(session, settings, row, analysis, revision)


def _save_replacement(
    session: Session,
    settings: Settings,
    row: VideoReplicaRecord,
    analysis: EcomRefAnalysisRecord,
    revision: int,
) -> ReplicaProject:
    try:
        session.refresh(row, with_for_update=True)
        _match_revision(row, revision)
        session.add(analysis)
        session.flush()
        row.analysis_id = analysis.id
        row.revision += 1
        session.commit()
    except BaseException:
        shutil.rmtree(analyze.ref_dir(settings, analysis.id))
        raise
    return _detail(session, row)


@router.post("/projects/{project_id}/reference-import", response_model=ReplicaProject)
async def replace_reference(
    request: Request,
    project_id: UUID,
    body: ReplaceLinkRequest,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> ReplicaProject:
    settings = _settings(request)
    require_workspace_write(workspace)
    _require_consent(body.consent)
    name, url = link_import.parse_share_text(body.share_text)
    with _link_import_lock(settings, workspace):
        row = _project(session, workspace, project_id)
        current = _analysis(session, row.analysis_id)
        if (current.result or {}).get("link_import_id") == str(body.request_id):
            return _detail(session, row)
        _match_revision(row, body.revision)
        session.rollback()
        analysis = await _import_source(settings, row, name, url, body.request_id)
        return _save_replacement(session, settings, row, analysis, body.revision)


@router.get("/materials", response_model=list[LibraryMaterial])
def library(
    request: Request, workspace: VideoWorkspace, session: SessionDependency
) -> list[LibraryMaterial]:
    _settings(request)
    seen = set()
    result = []
    for row in session.scalars(
        select(VideoReplicaRecord)
        .where(*_owned(workspace))
        .order_by(VideoReplicaRecord.updated_at.desc())
        .limit(120)
    ):
        for slot, name in row.materials.items():
            if name not in seen:
                seen.add(name)
                result.append(
                    LibraryMaterial(
                        project_id=row.id, title=row.title, slot=cast(Slot, slot)
                    )
                )
    return result


@router.put("/projects/{project_id}/materials/{slot}", response_model=ReplicaProject)
async def set_material(
    request: Request,
    project_id: UUID,
    slot: Slot,
    workspace: VideoWorkspace,
    session: SessionDependency,
    revision: Annotated[int, Form(ge=0)],
    image: Annotated[UploadFile | None, File()] = None,
    library_project: Annotated[UUID | None, Form()] = None,
) -> ReplicaProject:
    settings = _settings(request)
    require_workspace_write(workspace)
    row = _project(session, workspace, project_id)
    _match_revision(row, revision)
    stored: Path | None = None
    try:
        if image is not None:
            directory = _asset_dir(settings, row)
            directory.mkdir(parents=True, exist_ok=True)
            name = await _upload_image(image, directory)
            stored = directory / name
        elif library_project is not None:
            name = _project(session, workspace, library_project).materials.get(slot, "")
            if not name:
                raise ApiError(404, "REPLICA_MATERIAL_MISSING", "素材已不存在。")
        else:
            raise ApiError(422, "REPLICA_MATERIAL_REQUIRED", "请选择参考图片。")
        session.refresh(row, with_for_update=True)
        _match_revision(row, revision)
        row.materials = {**row.materials, slot: name}
        row.revision += 1
        session.commit()
    except BaseException:
        if stored:
            stored.unlink(missing_ok=True)
        raise
    return _detail(session, row)


@router.delete("/projects/{project_id}/materials/{slot}", response_model=ReplicaProject)
def remove_material(
    request: Request,
    project_id: UUID,
    slot: Slot,
    workspace: VideoWorkspace,
    session: SessionDependency,
    revision: int,
) -> ReplicaProject:
    _settings(request)
    require_workspace_write(workspace)
    row = _project(session, workspace, project_id, lock=True)
    _match_revision(row, revision)
    row.materials = {key: value for key, value in row.materials.items() if key != slot}
    row.revision += 1
    session.commit()
    return _detail(session, row)


@router.post("/batches", response_model=list[ReplicaSummary])
async def create_batch(
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
    videos: Annotated[list[UploadFile], File()],
    people: Annotated[list[UploadFile], File()],
    request_id: Annotated[UUID, Form()],
    title: Annotated[str, Form(max_length=120)],
    requirement: Annotated[str, Form(min_length=1, max_length=5000)],
    audio: Annotated[Audio, Form()] = "voiceover",
    consent: Annotated[bool, Form()] = False,
) -> list[ReplicaSummary]:
    settings = _settings(request)
    require_workspace_write(workspace)
    _require_consent(consent)
    if (
        not 1 <= len(videos) <= MAX_BATCH_FILES
        or not 1 <= len(people) <= MAX_BATCH_FILES
    ):
        raise ApiError(
            422, "REPLICA_BATCH_SIZE", "每批请选择 1–10 条原片和 1–10 张人物图。"
        )
    batch_id = str(
        uuid5(
            NAMESPACE_URL,
            f"aurora-video-batch:{workspace.workspace_id}:{workspace.principal.user_id}:{request_id}",
        )
    )
    existing = projects(request, workspace, session, UUID(batch_id))
    if existing:
        return existing
    batch_name = title.strip() or "批量视频复刻"
    owner = _new_row(workspace, batch_id, batch_name)
    directory = _asset_dir(settings, owner)
    directory.mkdir(parents=True, exist_ok=True)
    assets: list[str] = []
    analyses: list[EcomRefAnalysisRecord] = []
    try:
        for person in people:
            assets.append(await _upload_image(person, directory))
        for source in videos:
            template = _new_row(workspace, owner.id, Path(source.filename or "").stem)
            analyses.append(await _upload_source(settings, source, template))
        session.add_all(analyses)
        session.flush()
        for source_number, analysis in enumerate(analyses, 1):
            for index, asset in enumerate(assets, 1):
                id = str(uuid5(UUID(batch_id), f"{source_number}:{index}"))
                project = _new_row(
                    workspace, id, f"{analysis.title[:106]} · 人物 {index}"
                )
                project.analysis_id = analysis.id
                project.requirement, project.audio = requirement.strip(), audio
                project.materials = {"person": asset}
                project.batch_id, project.batch_name = batch_id, batch_name
                session.add(project)
        session.commit()
    except BaseException as exc:
        session.rollback()
        for asset in assets:
            (directory / asset).unlink(missing_ok=True)
        for analysis in analyses:
            shutil.rmtree(analyze.ref_dir(settings, analysis.id))
        if isinstance(exc, IntegrityError):
            existing = projects(request, workspace, session, UUID(batch_id))
            if existing:
                return existing
        raise
    return projects(request, workspace, session, UUID(batch_id))


@router.post("/projects/{project_id}/plans", response_model=ReplicaProject)
def discuss(
    request: Request,
    project_id: UUID,
    body: PlanRequest,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> ReplicaProject:
    settings = _settings(request)
    require_workspace_write(workspace)
    row = _project(session, workspace, project_id, lock=True)
    _match_revision(row, body.revision)
    previous = _latest(session, row)
    if previous:
        output = session.get(VideoReplicaUpscaleRecord, previous.id)
        status = _status(previous, remake.shot_rows(session, previous.id), output)
        if status in {"planning", "producing", "composing", "reconciliation"}:
            raise ApiError(409, "REPLICA_BUSY", "当前版本还在处理，请稍后继续讨论。")
    requirement = body.requirement.strip()
    message = body.message.strip()
    if not requirement and not message and not row.materials:
        raise ApiError(
            422, "REPLICA_REQUIREMENT_REQUIRED", "请添加参考图或写清希望怎么改。"
        )
    if not requirement and message:
        requirement = message
    previous_ref = _ref(previous) if previous else {}
    earlier = (
        previous_ref.get("guidance", "")
        if previous_ref.get("analysis_id") == row.analysis_id
        else ""
    )
    guidance = "\n".join(value for value in (earlier, message) if value)[-8000:]
    instruction = (
        requirement if not guidance else f"{requirement}\n后续讨论\n{guidance}"
    )
    analysis = session.scalar(
        select(EcomRefAnalysisRecord)
        .where(EcomRefAnalysisRecord.id == row.analysis_id)
        .with_for_update()
    )
    if analysis is None:
        raise ApiError(404, "REPLICA_SOURCE_MISSING", "原片记录已不存在。")
    aspect = (analysis.result or {}).get("aspect")
    aspect = aspect if aspect in provider.ASPECTS else "9:16"
    id = str(uuid4())
    directory = pipeline.project_dir(settings, id)
    directory.mkdir(parents=True)
    try:
        files = {}
        for slot, name in row.materials.items():
            source = _asset_dir(settings, row) / name
            filename = f"{slot}{source.suffix}"
            if not source.is_file():
                raise ApiError(
                    422, "REPLICA_MATERIAL_MISSING", "参考图已不存在，请重新添加。"
                )
            shutil.copyfile(source, directory / filename)
            files[f"{slot}_image"] = filename
        row.title, row.requirement, row.audio = (
            body.title.strip(),
            requirement,
            body.audio,
        )
        row.revision += 1
        row.version += 1
        if analysis.status in {"draft", "failed"}:
            analysis.status, analysis.error, analysis.stage = "queued", None, None
            analysis.started_at = None
        version = EcomVideoProjectRecord(
            id=id,
            workspace_id=row.workspace_id,
            owner_user_id=row.owner_user_id,
            mode=VIDEO_REPLICA_MODE,
            title=f"{row.title} · v{row.version}"[:120],
            product={"extra": instruction},
            files=files,
            analysis={},
            settings={
                "aspect": aspect,
                "video_model": REPLICA_VIDEO_MODEL,
                "resolution": wuye.SPEC.resolutions[0],
                "auto_video": True,
                "image_model": billing.DEFAULT_IMAGE_MODEL,
                "ref": {
                    "kind": "remake",
                    "kind_id": VIDEO_REPLICA_MODE,
                    "replica_id": row.id,
                    "number": row.version,
                    "analysis_id": analysis.id,
                    "video_file": analysis.video_file,
                    "slots": list(row.materials),
                    "materials": row.materials,
                    "audio": body.audio,
                    "requirement": requirement,
                    "message": message,
                    "guidance": guidance,
                    "auto": False,
                },
            },
            plan_status="planning",
            plan_started_at=datetime.now(UTC),
        )
        session.add(version)
        session.commit()
    except BaseException:
        shutil.rmtree(directory)
        raise
    get_engine(request.app).submit_job(
        run_plan, request.app.state.session_factory, settings, id, analysis.id
    )
    return _detail(session, row)


@router.patch(
    "/projects/{project_id}/versions/{version_id}/shots/{shot_id}",
    response_model=ReplicaProject,
)
def edit_shot(
    request: Request,
    project_id: UUID,
    version_id: UUID,
    shot_id: UUID,
    body: ShotChange,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> ReplicaProject:
    _settings(request)
    require_workspace_write(workspace)
    row = _project(session, workspace, project_id, lock=True)
    _match_revision(row, body.revision)
    version = _version(session, row, version_id)
    shots = remake.shot_rows(session, version.id)
    if not _matches_draft(row, version) or _status(version, shots) != "review":
        raise ApiError(409, "REPLICA_PLAN_LOCKED", "请在可确认的最新方案中编辑镜头。")
    shot = video._own_shot(session, version, shot_id)
    shot.image_prompt, shot.video_prompt = (
        body.image_prompt.strip(),
        body.video_prompt.strip(),
    )
    row.revision += 1
    session.commit()
    return _detail(session, row)


def _prepare(
    session: Session,
    version: EcomVideoProjectRecord,
    shots: list[EcomVideoShotRecord],
    quoted: int,
) -> list[str]:
    if version.plan_status != "planned" or not shots:
        raise ApiError(409, "REPLICA_PLAN_NOT_READY", "请先完成镜头方案。")
    if _quote(version, shots) != quoted:
        raise ApiError(
            409, "REPLICA_QUOTE_CHANGED", "本次制作的积分已变化，请刷新并确认。"
        )
    images, videos = _needs(shots)
    billing.hold(session, version, images=images, videos=videos)
    version.final_status, version.final_error = "idle", None
    image_ids = {shot.id for shot in images}
    chain = pipeline.chained(version)
    for shot in videos:
        if shot.id in image_ids:
            shot.image_status, shot.image_error = "running", None
            shot.image_started_at = datetime.now(UTC)
        elif shot.id in chain:
            # 接上一段尾帧：上一段出片后再排队（release_chain）
            shot.video_status, shot.video_error = "waiting", None
            shot.video_task_id, shot.video_lease_until = None, None
        else:
            video._start_video(shot)
    return [shot.id for shot in images]


@router.post(
    "/projects/{project_id}/versions/{version_id}/produce",
    response_model=ReplicaProject,
)
def produce(
    request: Request,
    project_id: UUID,
    version_id: UUID,
    body: ProduceRequest,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> ReplicaProject:
    settings = _settings(request)
    require_workspace_write(workspace)
    row = _project(session, workspace, project_id, lock=True)
    version = _version(session, row, version_id)
    shots = remake.shot_rows(session, version.id)
    phase = _status(version, shots)
    if phase in {"producing", "composing", "ready", "reconciliation"}:
        upscale.choose(
            session, settings, version.id, body.output_resolution, can_create=False
        )
        return _detail(session, row, version_id)
    _match_revision(row, body.revision)
    if not _matches_draft(row, version):
        raise ApiError(
            409, "REPLICA_PLAN_OUTDATED", "素材或需求已更新，请先让助手重新拟定方案。"
        )
    if any(shot.video_model != REPLICA_VIDEO_MODEL for shot in shots):
        raise ApiError(409, "REPLICA_MODEL_CHANGED", wuye.REPLAN_MESSAGE)
    if any(
        not shot.image_prompt.strip() or not shot.video_prompt.strip() for shot in shots
    ):
        raise ApiError(
            422, "REPLICA_SHOT_PROMPT_MISSING", "请先补齐每个镜头的画面和动作说明。"
        )
    if _needs(shots)[1]:
        try:
            if not wuye.video_settings(settings).ecom_video_mock:
                delivery.connection(settings)
        except provider.EcomVideoError:
            raise ApiError(
                503, "REPLICA_PRODUCTION_UNAVAILABLE", "视频制作暂不可用，请稍后重试。"
            ) from None
    upscale.choose(session, settings, version.id, body.output_resolution)
    image_ids = _prepare(session, version, shots, body.credits)
    session.commit()
    engine = get_engine(request.app)
    factory = request.app.state.session_factory
    if any(shot.video_status == "waiting" for shot in shots):
        engine.submit_job(pipeline.release_chain, factory, settings, version.id)
    if image_ids:
        engine.submit_job(
            reference._frames_job, factory, settings, version.id, image_ids, True
        )
    elif not _needs(shots)[1]:
        for id in claim_compositions(factory, version.id):
            engine.submit_job(remake.run_ref_compose, factory, settings, id)
    return _detail(session, row, version_id)


@router.get("/output-resolutions", response_model=list[upscale.OutputResolution])
def output_resolutions(
    request: Request, workspace: VideoWorkspace
) -> list[upscale.OutputResolution]:
    if upscale.configured(_settings(request)):
        return ["720p", *upscale.RESOLUTIONS]
    return ["720p"]


@router.get("/projects/{project_id}/source")
def source_file(
    request: Request,
    project_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
    version: UUID | None = None,
    cover: bool = False,
) -> FileResponse:
    settings = _settings(request)
    row = _project(session, workspace, project_id)
    analysis_id = (
        _ref(_version(session, row, version))["analysis_id"]
        if version
        else row.analysis_id
    )
    analysis = _analysis(session, analysis_id)
    name = analysis.video_file
    if cover:
        shots = (analysis.result or {}).get("shots", [])
        name = shots[0].get("frame", "") if shots else ""
    response = reference._file(analyze.ref_dir(settings, analysis.id), name, None)
    if version is None:
        response.headers["Cache-Control"] = "private, no-store"
    return response


@router.get("/projects/{project_id}/materials/{slot}")
def material_file(
    request: Request,
    project_id: UUID,
    slot: Slot,
    workspace: VideoWorkspace,
    session: SessionDependency,
    version: UUID | None = None,
) -> FileResponse:
    settings = _settings(request)
    row = _project(session, workspace, project_id)
    materials = (
        _ref(_version(session, row, version))["materials"] if version else row.materials
    )
    response = reference._file(_asset_dir(settings, row), materials.get(slot, ""), None)
    if version is None:
        response.headers["Cache-Control"] = "private, no-store"
    return response


@router.get("/projects/{project_id}/versions/{version_id}/film")
def film(
    request: Request,
    project_id: UUID,
    version_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
    download: bool = False,
) -> FileResponse:
    settings = _settings(request)
    row = _project(session, workspace, project_id)
    version = _version(session, row, version_id)
    output = session.get(VideoReplicaUpscaleRecord, version.id)
    file_name, resolution = _film_output(version, output)
    if file_name is None:
        raise ApiError(404, "REPLICA_FILM_NOT_READY", "成片尚未就绪。")
    return reference._file(
        pipeline.project_dir(settings, version.id),
        file_name,
        f"{row.title}-v{_ref(version)['number']}-{resolution}.mp4"
        if download
        else None,
    )
