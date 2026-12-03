"""通用生成底座的接口：模型登记表、算价、生成任务、资产（合同 1、2、3）。

Access, workspace and error format follow ``ecom_video_routes`` (the video
studio gate via ``VideoWorkspace``; ``ApiError(code, message)``). Everything is
scoped to the workspace *and* the requesting user.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote as url_quote

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, PlainTextResponse, Response
from pydantic import Field, model_validator
from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from . import gen_assets as files
from . import gen_billing as billing
from .auth import SessionDependency, WorkspaceContext, require_workspace_write
from .config import Settings
from .errors import ApiError
from .gen_catalog import (
    ROLE_ASSET_KIND,
    ROLE_LABELS,
    CatalogError,
    ModelSpec,
    catalog,
    check_inputs,
    normalize,
    quote,
    resolve,
)
from .gen_engine import TEXT_LEASE, compose_prompt, get_engine
from .gen_models import GenAssetRecord, GenJobRecord
from .services import new_id
from .video_studio_routes import VideoWorkspace
from .video_studio_schemas import StrictVideoModel

PREFIX = "/api/v1/gen/workspaces/{workspace_id}"
router = APIRouter(prefix=PREFIX, tags=["gen"])

Status = Literal["queued", "running", "ready", "failed", "canceled"]
JobKind = Literal["text", "image", "video", "audio"]
Role = Literal[
    "first_frame",
    "last_frame",
    "reference_image",
    "reference_video",
    "reference_audio",
    "text",
]
MAX_BATCH = 100


# ------------------------------------------------------------------ schemas


class GenParams(StrictVideoModel):
    prompt: str = Field(default="", max_length=4000)
    aspect: str | None = Field(default=None, max_length=8)
    seconds: int | None = Field(default=None, ge=1, le=120)
    resolution: str | None = Field(default=None, max_length=8)
    count: int | None = Field(default=None, ge=1, le=8)
    audio: bool | None = None
    system: str | None = Field(default=None, max_length=4000)
    voice: str | None = Field(default=None, max_length=60)


class GenInput(StrictVideoModel):
    role: Role
    asset_id: str | None = Field(default=None, max_length=40)
    text: str | None = Field(default=None, max_length=8000)

    @model_validator(mode="after")
    def _one_of(self) -> GenInput:
        if self.role == "text":
            if self.text is None or self.asset_id is not None:
                raise ValueError("text 输入只带 text")
        elif not self.asset_id or self.text is not None:
            raise ValueError(f"{self.role} 输入只带 asset_id")
        return self


class GenSource(StrictVideoModel):
    kind: Literal["canvas", "project", "tool"]
    id: str = Field(min_length=1, max_length=80)
    ref: str | None = Field(default=None, max_length=80)


class GenJobCreate(StrictVideoModel):
    kind: JobKind
    model: str = Field(min_length=1, max_length=60)
    params: GenParams = Field(default_factory=GenParams)
    inputs: list[GenInput] = Field(default_factory=list, max_length=20)
    source: GenSource | None = None


class GenQuote(StrictVideoModel):
    credits: int


class GenAsset(StrictVideoModel):
    id: str
    workspace_id: str
    owner_user_id: str
    kind: str
    origin: str
    name: str
    public_url: str | None
    meta: dict[str, Any]
    job_id: str | None
    text: str | None
    created_at: datetime
    url: str
    thumb_url: str | None


class GenJob(StrictVideoModel):
    id: str
    workspace_id: str
    owner_user_id: str
    kind: str
    model: str
    params: dict[str, Any]
    inputs: list[dict[str, Any]]
    status: Status
    stage: str | None
    error_code: str | None
    error: str | None
    credits_reserved: int
    credits_charged: int
    outputs: list[str]
    source: dict[str, Any] | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    output_assets: list[GenAsset]
    # 视频：这一单已自动重提几次（文字回复式拒绝 / 网关繁忙 / 连不上，合计最多 2）
    auto_retries: int = 0


# ------------------------------------------------------------------ helpers


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    if not settings.ecom_video_enabled:
        raise ApiError(503, "GEN_DISABLED", "生成服务暂未开放。")
    return settings


def _aware(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value


def _base(workspace_id: str) -> str:
    return PREFIX.format(workspace_id=workspace_id)


def asset_response(row: GenAssetRecord) -> GenAsset:
    url = f"{_base(row.workspace_id)}/assets/{row.id}"
    return GenAsset(
        id=row.id,
        workspace_id=row.workspace_id,
        owner_user_id=row.owner_user_id,
        kind=row.kind,
        origin=row.origin,
        name=row.name,
        public_url=row.public_url,
        meta=dict(row.meta or {}),
        job_id=row.job_id,
        text=row.text,
        created_at=_aware(row.created_at) or datetime.now(UTC),
        url=url + "/file",
        thumb_url=url + "/thumb" if row.kind in {"image", "video"} else None,
    )


def job_response(
    row: GenJobRecord, assets: dict[str, GenAssetRecord], retries: int = 0
) -> GenJob:
    outputs = [str(item) for item in row.outputs or []]
    return GenJob(
        id=row.id,
        workspace_id=row.workspace_id,
        owner_user_id=row.owner_user_id,
        kind=row.kind,
        model=row.model,
        params=dict(row.params or {}),
        inputs=list(row.inputs or []),
        status=row.status,  # type: ignore[arg-type]
        stage=row.stage,
        error_code=row.error_code,
        error=row.error,
        credits_reserved=int(row.credits_reserved or 0),
        credits_charged=int(row.credits_charged or 0),
        outputs=outputs,
        source=row.source,
        created_at=_aware(row.created_at) or datetime.now(UTC),
        started_at=_aware(row.started_at),
        finished_at=_aware(row.finished_at),
        output_assets=[
            asset_response(assets[item]) for item in outputs if item in assets
        ],
        auto_retries=retries,
    )


def _jobs_response(session: Session, rows: list[GenJobRecord]) -> list[GenJob]:
    ids = {str(item) for row in rows for item in row.outputs or []}
    assets = (
        {
            asset.id: asset
            for asset in session.scalars(
                select(GenAssetRecord).where(GenAssetRecord.id.in_(ids))
            )
        }
        if ids
        else {}
    )
    retries = billing.retries_of(
        session, [row.id for row in rows if row.kind == "video"]
    )
    return [job_response(row, assets, retries.get(row.id, 0)) for row in rows]


def _own_job(
    session: Session, workspace: WorkspaceContext, job_id: str
) -> GenJobRecord:
    row = session.scalar(
        select(GenJobRecord).where(
            GenJobRecord.id == job_id,
            GenJobRecord.workspace_id == workspace.workspace_id,
            GenJobRecord.owner_user_id == workspace.principal.user_id,
        )
    )
    if row is None:
        raise ApiError(404, "GEN_JOB_NOT_FOUND", "未找到这个生成任务。")
    return row


def _own_asset(
    session: Session, workspace: WorkspaceContext, asset_id: str
) -> GenAssetRecord:
    row = session.scalar(
        select(GenAssetRecord).where(
            GenAssetRecord.id == asset_id,
            GenAssetRecord.workspace_id == workspace.workspace_id,
            GenAssetRecord.owner_user_id == workspace.principal.user_id,
        )
    )
    if row is None:
        raise ApiError(404, "GEN_ASSET_NOT_FOUND", "未找到这个素材。")
    return row


def _prepare(
    session: Session,
    workspace: WorkspaceContext,
    settings: Settings,
    body: GenJobCreate,
) -> tuple[ModelSpec, dict[str, Any], list[dict[str, Any]], int]:
    """Validate a create/quote request; returns the normalised job and its price."""
    given = {
        name
        for name in body.params.model_fields_set
        if getattr(body.params, name) is not None
    }
    inputs = [item.model_dump(exclude_none=True) for item in body.inputs]
    try:
        spec = resolve(body.kind, body.model, settings.ecom_video_mock)
        params = normalize(spec, body.params.model_dump(), given)
        check_inputs(spec, inputs)
    except CatalogError as exc:
        raise ApiError(400, exc.code, exc.message) from None
    wanted = [item for item in inputs if item["role"] != "text"]
    if wanted:
        found = {
            row.id: row
            for row in session.scalars(
                select(GenAssetRecord).where(
                    GenAssetRecord.id.in_({item["asset_id"] for item in wanted}),
                    GenAssetRecord.workspace_id == workspace.workspace_id,
                    GenAssetRecord.owner_user_id == workspace.principal.user_id,
                )
            )
        }
        for item in wanted:
            asset = found.get(item["asset_id"])
            label = ROLE_LABELS[item["role"]]
            if asset is None:
                raise ApiError(
                    400,
                    "GEN_INPUT_INVALID",
                    f"{label}的素材已删除或不存在，请重新选择。",
                )
            if asset.kind != ROLE_ASSET_KIND[item["role"]]:
                raise ApiError(400, "GEN_INPUT_INVALID", f"{label}放的素材类型不对。")
    has_frame = any(item["role"] == "first_frame" for item in inputs)
    if not compose_prompt(params["prompt"], inputs) and not (
        spec.kind == "video" and has_frame
    ):
        raise ApiError(400, "GEN_PROMPT_REQUIRED", "请先写一句描述。")
    return spec, params, inputs, quote(spec, params)


# ------------------------------------------------------------------ catalog & quote


@router.get("/catalog")
def get_catalog(request: Request, workspace: VideoWorkspace) -> dict[str, Any]:
    settings = _settings(request)
    return catalog(settings.ecom_video_mock)


@router.post("/quote", response_model=GenQuote)
def post_quote(
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
    body: GenJobCreate,
) -> GenQuote:
    settings = _settings(request)
    return GenQuote(credits=_prepare(session, workspace, settings, body)[3])


# ------------------------------------------------------------------ jobs


@router.post("/jobs", response_model=GenJob)
def create_job(
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
    body: GenJobCreate,
) -> GenJob:
    require_workspace_write(workspace)
    settings = _settings(request)
    spec, params, inputs, credits = _prepare(session, workspace, settings, body)
    now = datetime.now(UTC)
    text = spec.kind == "text"
    job_id = new_id("job")
    source = body.source.model_dump(exclude_none=True) if body.source else None
    row = GenJobRecord(
        id=job_id,
        workspace_id=workspace.workspace_id,
        owner_user_id=workspace.principal.user_id,
        kind=spec.kind,
        model=spec.id,
        params=params,
        inputs=inputs,
        status="running" if text else "queued",
        stage="generating" if text else "queued",
        started_at=now if text else None,
        lease_until=now + TEXT_LEASE if text else None,
        attempts=0,
        credits_reserved=0,
        credits_charged=0,
        outputs=[],
        source=source,
        source_kind=source["kind"] if source else None,
        source_id=source["id"] if source else None,
        created_at=now,
    )
    session.add(row)
    session.flush()
    try:
        hold = billing.hold(session, workspace.workspace_id, job_id, spec.kind, credits)
    except ApiError:
        session.rollback()
        raise
    row.credits_reserved = int(hold.reserved_credits) if hold else 0
    session.commit()
    engine = get_engine(request.app)
    if text:
        engine.run_text(job_id)  # 同步完成，直接返回 ready
    else:
        engine.wake()
    session.expire_all()
    return _jobs_response(session, [_own_job(session, workspace, job_id)])[0]


@router.get("/jobs", response_model=list[GenJob])
def list_jobs(
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
    ids: str | None = Query(default=None, max_length=MAX_BATCH * 41),
    source_kind: str | None = Query(default=None, max_length=16),
    source_id: str | None = Query(default=None, max_length=80),
    status: Status | None = None,
    limit: int = Query(default=50, ge=1, le=MAX_BATCH),
) -> list[GenJob]:
    _settings(request)
    get_engine(request.app)  # 确保调度在跑（进程重启后接着处理排队的任务）
    query = select(GenJobRecord).where(
        GenJobRecord.workspace_id == workspace.workspace_id,
        GenJobRecord.owner_user_id == workspace.principal.user_id,
    )
    if ids is not None:
        wanted = [item for item in (part.strip() for part in ids.split(",")) if item]
        if len(wanted) > MAX_BATCH:
            raise ApiError(400, "GEN_TOO_MANY_IDS", f"一次最多查 {MAX_BATCH} 个任务。")
        query = query.where(GenJobRecord.id.in_(wanted))
    if source_kind:
        query = query.where(GenJobRecord.source_kind == source_kind)
    if source_id:
        query = query.where(GenJobRecord.source_id == source_id)
    if status:
        query = query.where(GenJobRecord.status == status)
    rows = list(
        session.scalars(
            query.order_by(
                GenJobRecord.created_at.desc(), GenJobRecord.id.desc()
            ).limit(MAX_BATCH if ids is not None else limit)
        )
    )
    return _jobs_response(session, rows)


@router.get("/jobs/{job_id}", response_model=GenJob)
def get_job(
    job_id: str, request: Request, workspace: VideoWorkspace, session: SessionDependency
) -> GenJob:
    _settings(request)
    get_engine(request.app)
    return _jobs_response(session, [_own_job(session, workspace, job_id)])[0]


@router.post("/jobs/{job_id}/cancel", response_model=GenJob)
def cancel_job(
    job_id: str, request: Request, workspace: VideoWorkspace, session: SessionDependency
) -> GenJob:
    """Queued: canceled and refunded. Submitted: marked canceled and refunded;
    the provider may still finish it, its output is discarded."""
    require_workspace_write(workspace)
    _settings(request)
    row = _own_job(session, workspace, job_id)
    if row.status in {"ready", "failed"}:
        raise ApiError(409, "GEN_JOB_FINISHED", "任务已经结束，不能取消。")
    if row.status in {"queued", "running"}:
        changed = session.execute(
            update(GenJobRecord)
            .where(GenJobRecord.id == job_id, GenJobRecord.status == row.status)
            .values(
                status="canceled",
                stage=None,
                lease_until=None,
                finished_at=datetime.now(UTC),
                error_code="GEN_CANCELED",
                error="已取消，积分已退回。",
            )
            .execution_options(synchronize_session=False)
        )
        if changed.rowcount == 1:  # type: ignore[attr-defined]
            billing.release(session, job_id)
            session.commit()
        else:
            session.rollback()  # 刚好结束了：返回它的最终状态
    session.expire_all()
    return _jobs_response(session, [_own_job(session, workspace, job_id)])[0]


# ------------------------------------------------------------------ assets


async def _store(upload: UploadFile, target: Path, limit: int, too_large: str) -> int:
    size = 0
    with target.open("wb") as out:
        while chunk := await upload.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                raise ApiError(413, "GEN_ASSET_TOO_LARGE", too_large)
            out.write(chunk)
    if size == 0:
        raise ApiError(422, "GEN_ASSET_EMPTY", "上传的文件是空的。")
    return size


@router.post("/assets", response_model=GenAsset)
async def upload_asset(
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
    file: Annotated[UploadFile, File()],
    name: Annotated[str, Form(max_length=200)] = "",
) -> GenAsset:
    require_workspace_write(workspace)
    settings = _settings(request)
    suffix = Path(file.filename or "").suffix.lower()
    kind = files.kind_of(suffix)
    if kind is None:
        raise ApiError(
            422,
            "GEN_ASSET_TYPE",
            "只支持图片（JPG/PNG/WebP）、视频（MP4/MOV/WebM）、音频（MP3/WAV/M4A）。",
        )
    asset_id = new_id("ast")
    directory = files.asset_dir(settings, workspace.workspace_id)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{asset_id}{suffix}"
    try:
        await _store(file, target, files.UPLOAD_LIMITS[kind], files.LIMIT_LABELS[kind])
        if kind == "image":
            # 按内容存后缀（.png 里装着 WebP 的图，提交给视频通道会被拒）
            target = files.fix_image_suffix(target)
        try:
            meta = await run_in_threadpool(files.media_meta, settings, kind, target)
        except ValueError:
            raise ApiError(
                422, "GEN_ASSET_INVALID", "文件读不出来，可能已损坏，请换一个文件。"
            ) from None
        await run_in_threadpool(files.make_thumb, settings, kind, target)
    except BaseException:
        target.unlink(missing_ok=True)
        files.thumb_path(target).unlink(missing_ok=True)
        raise
    clean = " ".join(name.split()) or Path(file.filename or "").stem or "素材"
    row = GenAssetRecord(
        id=asset_id,
        workspace_id=workspace.workspace_id,
        owner_user_id=workspace.principal.user_id,
        kind=kind,
        origin="upload",
        name=clean[:200],
        file=target.name,
        public_url=None,
        meta=meta,
        job_id=None,
        text=None,
        created_at=datetime.now(UTC),
    )
    session.add(row)
    session.commit()
    return asset_response(row)


@router.get("/assets", response_model=list[GenAsset])
def list_assets(
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
    kind: Literal["image", "video", "audio", "text"] | None = None,
    origin: Literal["upload", "generated", "parsed"] | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    before: str | None = Query(default=None, max_length=40),
) -> list[GenAsset]:
    """Newest first; ``before`` = the last asset id of the previous page."""
    _settings(request)
    asset = GenAssetRecord
    query = select(asset).where(
        asset.workspace_id == workspace.workspace_id,
        asset.owner_user_id == workspace.principal.user_id,
    )
    if kind:
        query = query.where(asset.kind == kind)
    if origin:
        query = query.where(asset.origin == origin)
    if before:
        anchor = _own_asset(session, workspace, before)
        query = query.where(
            or_(
                asset.created_at < anchor.created_at,
                and_(asset.created_at == anchor.created_at, asset.id < anchor.id),
            )
        )
    rows = session.scalars(
        query.order_by(asset.created_at.desc(), asset.id.desc()).limit(limit)
    )
    return [asset_response(row) for row in rows]


@router.get("/assets/{asset_id}", response_model=GenAsset)
def get_asset(
    asset_id: str,
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> GenAsset:
    _settings(request)
    return asset_response(_own_asset(session, workspace, asset_id))


CACHE = {"Cache-Control": "private, max-age=86400"}


@router.get("/assets/{asset_id}/file", response_model=None)
def asset_file(
    asset_id: str,
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
    download: bool = False,
) -> Response:
    """The file; Range requests are honoured so a video can be scrubbed."""
    settings = _settings(request)
    row = _own_asset(session, workspace, asset_id)
    filename_base = row.name or row.id
    if row.kind == "text" or not row.file:
        response = PlainTextResponse(row.text or "", headers=CACHE)
        if download:
            response.headers["Content-Disposition"] = (
                "attachment; filename*=utf-8''" + url_quote(f"{filename_base}.txt")
            )
        return response
    path = files.asset_dir(settings, row.workspace_id) / row.file
    if not path.is_file():
        raise ApiError(404, "GEN_ASSET_FILE_MISSING", "素材文件不存在了。")
    return FileResponse(
        path,
        media_type=files.MEDIA_TYPES.get(
            path.suffix.lower(), "application/octet-stream"
        ),
        filename=f"{filename_base}{path.suffix}" if download else None,
        content_disposition_type="attachment" if download else "inline",
        headers=CACHE,
    )


@router.get("/assets/{asset_id}/thumb", response_model=None)
def asset_thumb(
    asset_id: str,
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> Response:
    settings = _settings(request)
    row = _own_asset(session, workspace, asset_id)
    if row.kind not in {"image", "video"} or not row.file:
        raise ApiError(404, "GEN_THUMB_UNAVAILABLE", "这个素材没有缩略图。")
    path = files.asset_dir(settings, row.workspace_id) / row.file
    thumb = files.make_thumb(settings, row.kind, path) if path.is_file() else None
    if thumb is None:
        raise ApiError(404, "GEN_THUMB_UNAVAILABLE", "缩略图暂时生成不了。")
    return FileResponse(thumb, media_type="image/jpeg", headers=CACHE)


@router.delete("/assets/{asset_id}", status_code=204, response_model=None)
def delete_asset(
    asset_id: str,
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> Response:
    """Allowed even when a canvas still points at it (it shows「素材已删除」)."""
    require_workspace_write(workspace)
    settings = _settings(request)
    row = _own_asset(session, workspace, asset_id)
    file = row.file
    session.delete(row)
    session.commit()
    if file:
        path = files.asset_dir(settings, workspace.workspace_id) / file
        path.unlink(missing_ok=True)
        files.thumb_path(path).unlink(missing_ok=True)
    return Response(status_code=204)
