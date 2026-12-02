"""电商视频生成（与数字人口播的「视频创作」并列的独立板块）。

Flow: create a project (商品图 + 商品信息, optionally 对标视频) → ``/plan`` 反推或
策划分镜 → the user edits/polishes prompts → storyboard images → one clip per
shot on the chosen video model → ``/compose`` concatenates the ready clips.
Access uses the same owner-only gate as the video studio until launch.
"""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import ecom_video_pipeline as pipeline
from . import ecom_video_provider as provider
from .auth import SessionDependency, WorkspaceContext, require_workspace_write
from .config import Settings
from .ecom_video_engine import get_engine
from .ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from .ecom_video_provider import EcomVideoError
from .errors import ApiError
from .video_studio_routes import VideoWorkspace
from .video_studio_schemas import StrictVideoModel

router = APIRouter(
    prefix="/api/v1/ecom-video/workspaces/{workspace_id}", tags=["ecom-video"]
)

Mode = Literal["benchmark", "auto"]
Aspect = Literal["9:16", "16:9"]
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm"}
IMAGE_BYTES = 10 * 1024 * 1024
VIDEO_BYTES = 200 * 1024 * 1024
MAX_PRODUCT_IMAGES = 6
STALE = timedelta(minutes=12)  # 规划 / 分镜图 / 合成：进程重启后没人接手的任务


class EcomVideoShot(StrictVideoModel):
    id: str
    position: int
    role: str
    seconds: int
    reference_note: str
    reference_frame: str | None
    image_prompt: str
    video_prompt: str
    caption: str
    image_status: str
    image_file: str | None
    image_error: str | None
    video_model: str
    video_status: str
    # running 时：queued = 在我们的队列里等并发名额，generating = 已提交给视频模型
    video_stage: str | None = None
    video_file: str | None
    video_error: str | None


class EcomVideoProject(StrictVideoModel):
    id: str
    mode: Mode
    title: str
    product: dict[str, Any]
    settings: dict[str, Any]
    product_images: list[str]
    reference_video: str | None
    plan_status: str
    plan_error: str | None
    style: str
    notes: list[str] = []
    final_status: str
    final_file: str | None
    final_error: str | None
    shots: list[EcomVideoShot]
    created_at: datetime
    updated_at: datetime


class EcomVideoProjectSummary(StrictVideoModel):
    id: str
    mode: Mode
    title: str
    cover: str | None
    plan_status: str
    final_status: str
    shot_count: int
    updated_at: datetime


class EcomVideoShotUpdate(StrictVideoModel):
    role: str | None = Field(default=None, max_length=40)
    seconds: int | None = Field(default=None, ge=3, le=60)
    image_prompt: str | None = Field(default=None, max_length=1500)
    video_prompt: str | None = Field(default=None, max_length=1500)
    caption: str | None = Field(default=None, max_length=60)
    video_model: str | None = Field(default=None, max_length=60)


class EcomVideoSettingsUpdate(StrictVideoModel):
    video_model: str | None = Field(default=None, max_length=60)
    image_model: str | None = Field(default=None, max_length=60)
    resolution: Literal["720p", "1080p"] | None = None
    style: str | None = Field(default=None, max_length=300)


class EcomVideoPolishRequest(StrictVideoModel):
    kind: Literal["image", "video", "brief"]
    text: str = Field(min_length=1, max_length=1500)
    project_id: UUID | None = None


class EcomVideoPolishResponse(StrictVideoModel):
    text: str


class EcomVideoPlanRequest(StrictVideoModel):
    extra: str = Field(default="", max_length=500)


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    if not settings.ecom_video_enabled:
        raise ApiError(503, "ECOM_VIDEO_DISABLED", "电商视频生成暂未开放。")
    return settings


def _aware(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value


def _own_project(
    session: Session, workspace: WorkspaceContext, project_id: UUID | str
) -> EcomVideoProjectRecord:
    row = session.scalar(
        select(EcomVideoProjectRecord).where(
            EcomVideoProjectRecord.id == str(project_id),
            EcomVideoProjectRecord.workspace_id == workspace.workspace_id,
            EcomVideoProjectRecord.owner_user_id == workspace.principal.user_id,
        )
    )
    if row is None:
        raise ApiError(404, "ECOM_VIDEO_PROJECT_NOT_FOUND", "未找到这个视频项目。")
    return row


def _shots(session: Session, project_id: str) -> list[EcomVideoShotRecord]:
    return list(
        session.scalars(
            select(EcomVideoShotRecord)
            .where(EcomVideoShotRecord.project_id == project_id)
            .order_by(EcomVideoShotRecord.position, EcomVideoShotRecord.id)
        ).all()
    )


def _own_shot(
    session: Session, project: EcomVideoProjectRecord, shot_id: UUID
) -> EcomVideoShotRecord:
    shot = session.get(EcomVideoShotRecord, str(shot_id))
    if shot is None or shot.project_id != project.id:
        raise ApiError(404, "ECOM_VIDEO_SHOT_NOT_FOUND", "未找到这个镜头。")
    return shot


def _expire(
    session: Session, project: EcomVideoProjectRecord, shots: list[EcomVideoShotRecord]
) -> None:
    cutoff = datetime.now(UTC) - STALE
    changed = False
    started = _aware(project.plan_started_at)
    if project.plan_status == "planning" and started and started < cutoff:
        project.plan_status, project.plan_error = "failed", "分镜规划被中断，请重试。"
        changed = True
    started = _aware(project.final_started_at)
    if project.final_status == "running" and started and started < cutoff:
        project.final_status, project.final_error = "failed", "合成被中断，请重试。"
        changed = True
    for shot in shots:
        started = _aware(shot.image_started_at)
        if shot.image_status == "running" and started and started < cutoff:
            shot.image_status, shot.image_error = "failed", "分镜图生成被中断，请重试。"
            changed = True
    if changed:
        session.commit()


def _response(
    project: EcomVideoProjectRecord, shots: list[EcomVideoShotRecord]
) -> EcomVideoProject:
    files = project.files or {}
    analysis = project.analysis or {}
    segments = analysis.get("segments") or []
    return EcomVideoProject(
        id=project.id,
        mode=project.mode,  # type: ignore[arg-type]
        title=project.title,
        product=project.product or {},
        settings=project.settings or {},
        product_images=list(files.get("product_images", [])),
        reference_video=files.get("reference_video"),
        plan_status=project.plan_status,
        plan_error=project.plan_error,
        style=str(analysis.get("style") or ""),
        notes=[str(note) for note in analysis.get("notes") or []],
        final_status=project.final_status,
        final_file=project.final_file,
        final_error=project.final_error,
        shots=[
            EcomVideoShot(
                id=shot.id,
                position=shot.position,
                role=shot.role,
                seconds=shot.seconds,
                reference_note=shot.reference_note,
                reference_frame=(
                    segments[shot.position]["frame"]
                    if shot.reference_note and shot.position < len(segments)
                    else None
                ),
                image_prompt=shot.image_prompt,
                video_prompt=shot.video_prompt,
                caption=shot.caption,
                image_status=shot.image_status,
                image_file=shot.image_file,
                image_error=shot.image_error,
                video_model=shot.video_model,
                video_status=shot.video_status,
                video_stage=(
                    ("generating" if shot.video_task_id else "queued")
                    if shot.video_status == "running"
                    else None
                ),
                video_file=shot.video_file,
                video_error=shot.video_error,
            )
            for shot in shots
        ],
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


def _load(
    request: Request, session: Session, project: EcomVideoProjectRecord
) -> EcomVideoProject:
    shots = _shots(session, project.id)
    _expire(session, project, shots)
    get_engine(request.app)  # 确保调度在跑（进程重启后接着处理排队的镜头）
    return _response(project, shots)


async def _store(upload: UploadFile, target: Path, limit: int, too_large: str) -> None:
    size = 0
    with target.open("wb") as out:
        while chunk := await upload.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                raise ApiError(413, "ECOM_VIDEO_FILE_TOO_LARGE", too_large)
            out.write(chunk)
    if size == 0:
        raise ApiError(422, "ECOM_VIDEO_FILE_EMPTY", "上传的文件是空的。")


# ------------------------------------------------------------------ 目录与项目


class EcomVideoModelOption(StrictVideoModel):
    id: str
    label: str
    note: str = ""
    seconds: list[int] = []
    resolutions: list[str] = []


class EcomVideoShotTemplate(StrictVideoModel):
    id: str
    title: str
    group: str
    tip: str


class EcomVideoTemplateRequest(StrictVideoModel):
    template_id: str = Field(min_length=1, max_length=12)


class EcomVideoCatalog(StrictVideoModel):
    enabled: bool
    film_types: list[EcomVideoModelOption] = []
    shot_templates: list[EcomVideoShotTemplate] = []
    video_models: list[EcomVideoModelOption]
    image_models: list[EcomVideoModelOption]
    aspects: list[str]
    max_product_images: int
    max_shots: int


@router.get("/catalog", response_model=EcomVideoCatalog)
def catalog(request: Request, workspace: VideoWorkspace) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    return {
        "enabled": settings.ecom_video_enabled,
        "video_models": [
            {
                "id": model.id,
                "label": model.label,
                "note": model.note,
                "seconds": list(model.seconds),
                "resolutions": list(model.resolutions),
            }
            for model in provider.VIDEO_MODELS
        ],
        "image_models": [
            {"id": model_id, "label": label}
            for model_id, label in provider.IMAGE_MODELS
        ],
        "film_types": [
            {"id": key, "label": value[0], "note": value[1]}
            for key, value in pipeline.FILM_TYPES.items()
        ],
        "shot_templates": [
            {key: item[key] for key in ("id", "title", "group", "tip")}
            for item in pipeline.shot_templates()
        ],
        "aspects": list(provider.ASPECTS),
        "max_product_images": MAX_PRODUCT_IMAGES,
        "max_shots": pipeline.MAX_SHOTS,
    }


@router.post("/projects", response_model=EcomVideoProject)
async def create_project(
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
    mode: Annotated[Mode, Form()],
    images: Annotated[list[UploadFile], File()],
    name: Annotated[str, Form(max_length=80)] = "",
    info: Annotated[str, Form(max_length=1500)] = "",
    extra: Annotated[str, Form(max_length=500)] = "",
    aspect: Annotated[Aspect, Form()] = "9:16",
    shot_count: Annotated[int, Form(ge=1, le=10)] = 5,
    # 单段时长（秒）：所选视频模型一次生成多长，就按多长出分镜；0 = 用模型默认
    shot_seconds: Annotated[int, Form(ge=0, le=60)] = 0,
    film_type: Annotated[str, Form(max_length=24)] = pipeline.DEFAULT_FILM_TYPE,
    pace: Annotated[Literal["fast", "normal"], Form()] = "normal",
    video_model: Annotated[str, Form(max_length=60)] = "",
    image_model: Annotated[str, Form(max_length=60)] = "",
    reference: Annotated[UploadFile | None, File()] = None,
) -> EcomVideoProject:
    require_workspace_write(workspace)
    settings = _settings(request)
    if not 1 <= len(images) <= MAX_PRODUCT_IMAGES:
        raise ApiError(
            422,
            "ECOM_VIDEO_IMAGES_REQUIRED",
            f"请上传 1–{MAX_PRODUCT_IMAGES} 张商品图。",
        )
    if mode == "benchmark" and reference is None:
        raise ApiError(422, "ECOM_VIDEO_REFERENCE_REQUIRED", "请上传对标视频。")
    if video_model and video_model not in provider.VIDEO_MODEL_IDS:
        raise ApiError(422, "ECOM_VIDEO_MODEL_UNKNOWN", "这个视频模型暂不可用。")
    if image_model and image_model not in dict(provider.IMAGE_MODELS):
        raise ApiError(422, "ECOM_VIDEO_MODEL_UNKNOWN", "这个生图模型暂不可用。")
    project_id = str(uuid4())
    directory = pipeline.project_dir(settings, project_id)
    directory.mkdir(parents=True)
    try:
        names: list[str] = []
        for index, upload in enumerate(images):
            suffix = Path(upload.filename or "").suffix.lower()
            if suffix not in IMAGE_SUFFIXES:
                raise ApiError(
                    422, "ECOM_VIDEO_IMAGE_TYPE", "商品图只支持 JPG、PNG、WebP。"
                )
            target = directory / f"product-{index + 1}{suffix}"
            await _store(upload, target, IMAGE_BYTES, "单张商品图最大 10 MB。")
            names.append(target.name)
        files: dict[str, Any] = {"product_images": names}
        if mode == "benchmark" and reference is not None:
            suffix = Path(reference.filename or "").suffix.lower()
            if suffix not in VIDEO_SUFFIXES:
                raise ApiError(
                    422, "ECOM_VIDEO_REFERENCE_TYPE", "对标视频只支持 MP4、MOV、WebM。"
                )
            target = directory / f"reference{suffix}"
            await _store(reference, target, VIDEO_BYTES, "对标视频最大 200 MB。")
            files["reference_video"] = target.name
        clean_name = " ".join(name.split())
        project = EcomVideoProjectRecord(
            id=project_id,
            workspace_id=workspace.workspace_id,
            owner_user_id=workspace.principal.user_id,
            mode=mode,
            title=clean_name
            or ("对标复刻视频" if mode == "benchmark" else "AI 电商视频"),
            product={"name": clean_name, "info": info.strip(), "extra": extra.strip()},
            settings={
                "aspect": aspect,
                "shot_count": shot_count,
                "shot_seconds": shot_seconds,
                "pace": pace,
                "film_type": film_type
                if film_type in pipeline.FILM_TYPES
                else pipeline.DEFAULT_FILM_TYPE,
                "video_model": video_model or provider.VIDEO_MODELS[0].id,
                "image_model": image_model or provider.IMAGE_MODELS[0][0],
                "resolution": "720p",
            },
            files=files,
            plan_status="planning",
            plan_started_at=datetime.now(UTC),
        )
        session.add(project)
        session.commit()
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    get_engine(request.app).submit_job(
        pipeline.run_plan, request.app.state.session_factory, settings, project_id
    )
    return _response(project, [])


@router.get("/projects", response_model=list[EcomVideoProjectSummary])
def list_projects(
    workspace: VideoWorkspace, session: SessionDependency
) -> list[EcomVideoProjectSummary]:
    rows = session.scalars(
        select(EcomVideoProjectRecord)
        .where(
            EcomVideoProjectRecord.workspace_id == workspace.workspace_id,
            EcomVideoProjectRecord.owner_user_id == workspace.principal.user_id,
        )
        .order_by(EcomVideoProjectRecord.updated_at.desc())
        .limit(60)
    ).all()
    result = []
    for row in rows:
        shots = _shots(session, row.id)
        cover = next((s.image_file for s in shots if s.image_file), None)
        result.append(
            EcomVideoProjectSummary(
                id=row.id,
                mode=row.mode,  # type: ignore[arg-type]
                title=row.title,
                cover=cover
                or next(iter((row.files or {}).get("product_images", [])), None),
                plan_status=row.plan_status,
                final_status=row.final_status,
                shot_count=len(shots),
                updated_at=row.updated_at,
            )
        )
    return result


@router.get("/projects/{project_id}", response_model=EcomVideoProject)
def get_project(
    request: Request,
    project_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    return _load(request, session, _own_project(session, workspace, project_id))


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(
    request: Request,
    project_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> None:
    require_workspace_write(workspace)
    project = _own_project(session, workspace, project_id)
    for shot in _shots(session, project.id):
        session.delete(shot)
    session.delete(project)
    session.commit()
    shutil.rmtree(
        pipeline.project_dir(request.app.state.settings, project.id), ignore_errors=True
    )


@router.patch("/projects/{project_id}", response_model=EcomVideoProject)
def update_settings(
    request: Request,
    project_id: UUID,
    body: EcomVideoSettingsUpdate,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    require_workspace_write(workspace)
    project = _own_project(session, workspace, project_id)
    options = dict(project.settings or {})
    if body.video_model is not None:
        if body.video_model not in provider.VIDEO_MODEL_IDS:
            raise ApiError(422, "ECOM_VIDEO_MODEL_UNKNOWN", "这个视频模型暂不可用。")
        options["video_model"] = body.video_model
        for shot in _shots(session, project.id):  # 整片换模型：未在生成的镜头一起换
            if shot.video_status != "running":
                shot.video_model = body.video_model
    if body.image_model is not None:
        if body.image_model not in dict(provider.IMAGE_MODELS):
            raise ApiError(422, "ECOM_VIDEO_MODEL_UNKNOWN", "这个生图模型暂不可用。")
        options["image_model"] = body.image_model
    if body.resolution is not None:
        options["resolution"] = body.resolution
    project.settings = options
    if body.style is not None:
        project.analysis = {**(project.analysis or {}), "style": body.style.strip()}
    session.commit()
    return _load(request, session, project)


@router.post("/projects/{project_id}/plan", response_model=EcomVideoProject)
def replan(
    request: Request,
    project_id: UUID,
    body: EcomVideoPlanRequest,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    require_workspace_write(workspace)
    settings = _settings(request)
    project = _own_project(session, workspace, project_id)
    shots = _shots(session, project.id)
    _expire(session, project, shots)
    if project.plan_status == "planning":
        raise ApiError(409, "ECOM_VIDEO_BUSY", "正在规划分镜，请稍等。")
    if any("running" in (s.image_status, s.video_status) for s in shots):
        raise ApiError(409, "ECOM_VIDEO_BUSY", "还有镜头在生成，完成后再重新规划。")
    if body.extra.strip():
        project.product = {**(project.product or {}), "extra": body.extra.strip()}
    project.plan_status, project.plan_error = "planning", None
    project.plan_started_at = datetime.now(UTC)
    session.commit()
    get_engine(request.app).submit_job(
        pipeline.run_plan, request.app.state.session_factory, settings, project.id
    )
    return _response(project, shots)


# ------------------------------------------------------------------ 分镜编辑


@router.patch("/projects/{project_id}/shots/{shot_id}", response_model=EcomVideoProject)
def update_shot(
    request: Request,
    project_id: UUID,
    shot_id: UUID,
    body: EcomVideoShotUpdate,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    require_workspace_write(workspace)
    project = _own_project(session, workspace, project_id)
    shot = _own_shot(session, project, shot_id)
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if (
        "video_model" in changes
        and changes["video_model"] not in provider.VIDEO_MODEL_IDS
    ):
        raise ApiError(422, "ECOM_VIDEO_MODEL_UNKNOWN", "这个视频模型暂不可用。")
    for field, value in changes.items():
        setattr(shot, field, value.strip() if isinstance(value, str) else value)
    session.commit()
    return _load(request, session, project)


@router.post("/projects/{project_id}/shots", response_model=EcomVideoProject)
def add_shot(
    request: Request,
    project_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    require_workspace_write(workspace)
    project = _own_project(session, workspace, project_id)
    shots = _shots(session, project.id)
    if len(shots) >= pipeline.MAX_SHOTS:
        raise ApiError(
            422, "ECOM_VIDEO_SHOT_LIMIT", f"最多 {pipeline.MAX_SHOTS} 个镜头。"
        )
    session.add(
        EcomVideoShotRecord(
            id=str(uuid4()),
            project_id=project.id,
            position=(shots[-1].position + 1) if shots else 0,
            role="新镜头",
            seconds=5,
            video_model=(project.settings or {}).get("video_model")
            or provider.VIDEO_MODELS[0].id,
        )
    )
    if project.plan_status in {"draft", "failed"}:
        project.plan_status, project.plan_error = "planned", None
    session.commit()
    return _load(request, session, project)


@router.delete(
    "/projects/{project_id}/shots/{shot_id}", response_model=EcomVideoProject
)
def delete_shot(
    request: Request,
    project_id: UUID,
    shot_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    require_workspace_write(workspace)
    project = _own_project(session, workspace, project_id)
    shot = _own_shot(session, project, shot_id)
    if "running" in (shot.image_status, shot.video_status):
        raise ApiError(409, "ECOM_VIDEO_BUSY", "这个镜头还在生成，完成后再删除。")
    session.delete(shot)
    project.final_status, project.final_file = "idle", None
    session.commit()
    return _load(request, session, project)


@router.post(
    "/projects/{project_id}/shots/{shot_id}/template",
    response_model=EcomVideoProject,
)
def apply_shot_template(
    request: Request,
    project_id: UUID,
    shot_id: UUID,
    body: EcomVideoTemplateRequest,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    """Rewrite one shot's two prompts from a shot template, fitted to the product."""
    require_workspace_write(workspace)
    settings = _settings(request)
    project = _own_project(session, workspace, project_id)
    shot = _own_shot(session, project, shot_id)
    if "running" in (shot.image_status, shot.video_status):
        raise ApiError(409, "ECOM_VIDEO_BUSY", "这个镜头还在生成，完成后再套用模板。")
    template = next(
        (t for t in pipeline.shot_templates() if t["id"] == body.template_id), None
    )
    if template is None:
        raise ApiError(404, "ECOM_VIDEO_TEMPLATE_NOT_FOUND", "没有这个镜头模板。")
    try:
        prompts = pipeline.apply_template(
            settings, project, pipeline.project_dir(settings, project.id), template
        )
    except EcomVideoError as exc:
        raise ApiError(502, exc.code, exc.message) from None
    shot.image_prompt = prompts["image_prompt"]
    shot.video_prompt = prompts["video_prompt"]
    shot.role = template["title"].split("｜")[0][:40]
    session.commit()
    return _load(request, session, project)


@router.post("/polish", response_model=EcomVideoPolishResponse)
def polish(
    request: Request,
    body: EcomVideoPolishRequest,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoPolishResponse:
    require_workspace_write(workspace)
    settings = _settings(request)
    context = ""
    if body.project_id is not None:
        project = _own_project(session, workspace, body.project_id)
        product = project.product or {}
        context = "\n".join(
            part
            for part in (
                f"商品：{product.get('name')}" if product.get("name") else "",
                f"卖点：{product.get('info')}" if product.get("info") else "",
                f"整片风格：{(project.analysis or {}).get('style')}"
                if (project.analysis or {}).get("style")
                else "",
            )
            if part
        )
    try:
        return EcomVideoPolishResponse(
            text=pipeline.polish(settings, body.kind, body.text.strip(), context)
        )
    except EcomVideoError as exc:
        raise ApiError(502, exc.code, exc.message) from None


# ------------------------------------------------------------------ 生成


def _start_image(
    request: Request, settings: Settings, shot: EcomVideoShotRecord
) -> None:
    shot.image_status, shot.image_error = "running", None
    shot.image_started_at = datetime.now(UTC)
    get_engine(request.app).submit_job(
        pipeline.run_image, request.app.state.session_factory, settings, shot.id
    )


def _start_video(shot: EcomVideoShotRecord) -> None:
    shot.video_status, shot.video_error = "running", None
    shot.video_task_id = None
    shot.video_lease_until = None
    shot.video_started_at = datetime.now(UTC)


@router.post(
    "/projects/{project_id}/shots/{shot_id}/image", response_model=EcomVideoProject
)
def generate_image(
    request: Request,
    project_id: UUID,
    shot_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    require_workspace_write(workspace)
    settings = _settings(request)
    project = _own_project(session, workspace, project_id)
    shot = _own_shot(session, project, shot_id)
    if shot.image_status == "running":
        raise ApiError(409, "ECOM_VIDEO_BUSY", "这张分镜图正在生成。")
    if not shot.image_prompt.strip():
        raise ApiError(422, "ECOM_VIDEO_PROMPT_REQUIRED", "请先写这一镜的画面描述。")
    session.commit()
    shot.image_status = "running"
    shot.image_error = None
    shot.image_started_at = datetime.now(UTC)
    session.commit()
    _start_image(request, settings, shot)
    session.commit()
    return _load(request, session, project)


@router.post("/projects/{project_id}/images", response_model=EcomVideoProject)
def generate_images(
    request: Request,
    project_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    """Storyboard images for every shot that has a prompt and no image yet."""
    require_workspace_write(workspace)
    settings = _settings(request)
    project = _own_project(session, workspace, project_id)
    pending = [
        shot
        for shot in _shots(session, project.id)
        if shot.image_status in {"idle", "failed"} and shot.image_prompt.strip()
    ]
    for shot in pending:
        shot.image_status, shot.image_error = "running", None
        shot.image_started_at = datetime.now(UTC)
    session.commit()
    for shot in pending:
        _start_image(request, settings, shot)
    session.commit()
    return _load(request, session, project)


def _check_video(shot: EcomVideoShotRecord) -> None:
    if not shot.video_prompt.strip():
        raise ApiError(422, "ECOM_VIDEO_PROMPT_REQUIRED", "请先写这一镜的镜头运动。")
    if shot.image_status != "ready" or not shot.image_file:
        raise ApiError(422, "ECOM_VIDEO_IMAGE_REQUIRED", "请先生成这一镜的分镜图。")


@router.post(
    "/projects/{project_id}/shots/{shot_id}/video", response_model=EcomVideoProject
)
def generate_video(
    request: Request,
    project_id: UUID,
    shot_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    require_workspace_write(workspace)
    _settings(request)
    project = _own_project(session, workspace, project_id)
    shot = _own_shot(session, project, shot_id)
    if shot.video_status == "running":
        raise ApiError(409, "ECOM_VIDEO_BUSY", "这个镜头正在生成。")
    _check_video(shot)
    _start_video(shot)
    session.commit()
    return _load(request, session, project)  # resume_running 启动提交与轮询


@router.post("/projects/{project_id}/videos", response_model=EcomVideoProject)
def generate_videos(
    request: Request,
    project_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    """Clips for every shot that has a storyboard image and no clip yet."""
    require_workspace_write(workspace)
    _settings(request)
    project = _own_project(session, workspace, project_id)
    started = 0
    for shot in _shots(session, project.id):
        if (
            shot.video_status in {"idle", "failed"}
            and shot.image_status == "ready"
            and shot.image_file
            and shot.video_prompt.strip()
        ):
            _start_video(shot)
            started += 1
    if not started:
        raise ApiError(
            422, "ECOM_VIDEO_NOTHING_TO_DO", "没有可生成的镜头：先生成分镜图。"
        )
    session.commit()
    return _load(request, session, project)


@router.post("/projects/{project_id}/compose", response_model=EcomVideoProject)
def compose(
    request: Request,
    project_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    require_workspace_write(workspace)
    settings = _settings(request)
    project = _own_project(session, workspace, project_id)
    shots = _shots(session, project.id)
    _expire(session, project, shots)
    if project.final_status == "running":
        raise ApiError(409, "ECOM_VIDEO_BUSY", "成片正在合成。")
    if not any(shot.video_status == "ready" for shot in shots):
        raise ApiError(422, "ECOM_VIDEO_NO_CLIPS", "还没有生成好的镜头。")
    project.final_status, project.final_error = "running", None
    project.final_started_at = datetime.now(UTC)
    session.commit()
    get_engine(request.app).submit_job(
        pipeline.run_compose, request.app.state.session_factory, settings, project.id
    )
    return _response(project, shots)


@router.get("/projects/{project_id}/files/{name}")
def project_file(
    request: Request,
    project_id: UUID,
    name: str,
    workspace: VideoWorkspace,
    session: SessionDependency,
    download: bool = False,
) -> FileResponse:
    project = _own_project(session, workspace, project_id)
    if not name or "/" in name or "\\" in name or name.startswith("."):
        raise ApiError(404, "ECOM_VIDEO_FILE_NOT_FOUND", "文件不存在。")
    directory = pipeline.project_dir(request.app.state.settings, project.id)
    path = directory / name
    if path.suffix == ".part" or not path.is_file() or path.parent != directory:
        raise ApiError(404, "ECOM_VIDEO_FILE_NOT_FOUND", "文件不存在。")
    return FileResponse(
        path,
        filename=f"{project.title}-{name}" if download else None,
        headers={"Cache-Control": "private, max-age=3600"},
    )
