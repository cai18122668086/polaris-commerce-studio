"""对标做同款：拆解、爆款复刻、参考同款重拍、视频反推提示词。

前缀 ``/api/v1/ecom-video/workspaces/{workspace_id}/reference``。拆解是独立资源
（``ecom_ref_analyses``）；复刻与重拍的产物是现有电商视频项目（mode=benchmark,
``settings.ref`` 标明来源），出分镜图、出片沿用 ``ecom_video_routes`` 的接口，
这里只加两条路线特有的步骤（改帧、台词、带字幕合成）。鉴权与门禁同电商视频。
"""

from __future__ import annotations

import os
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import ecom_ref_analyze as analyze
from . import ecom_ref_make as make
from . import ecom_video_pipeline as pipeline
from . import ecom_video_provider as provider
from . import ecom_video_routes as video_routes
from . import gen_catalog as registry
from .auth import SessionDependency, WorkspaceContext, require_workspace_write
from .config import Settings
from .ecom_ref_models import EcomRefAnalysisRecord
from .ecom_video_engine import get_engine
from .ecom_video_models import EcomVideoProjectRecord
from .errors import ApiError
from .video_replica_models import VIDEO_REPLICA_ANALYSIS_PREFIX
from .video_studio_routes import VideoWorkspace
from .video_studio_schemas import StrictVideoModel

router = APIRouter(
    prefix="/api/v1/ecom-video/workspaces/{workspace_id}/reference",
    tags=["ecom-reference"],
)

VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_BYTES = 200 * 1024 * 1024
IMAGE_BYTES = 10 * 1024 * 1024
MAX_PRODUCT_IMAGES = 9
MAX_ANALYSIS_SECONDS = 180
MAX_REMAKE_SECONDS = 60
STALE = timedelta(minutes=25)
CONSENT_TEXT = "我确认有权参考该视频，生成内容不照搬原视频的台词、人物肖像和品牌标识"
# 复刻/重拍的「生成」开关（12-02 用户决定复刻放缓，等专门做复刻的同事接入）。
# 关着时：拆解、反推提示词、查看已有项目、合成照常；新建复刻/重拍、出首帧拒绝。
GENERATE_ENV = "POLARIS_ECOM_REF_GENERATE"
Market = Literal["cn", "any"]
Aspect = Literal["9:16", "16:9"]
RemakeKind = Literal["product", "person", "person_product", "person_product_scene"]
AudioChoice = Literal["clips", "original_music", "mute"]


# ------------------------------------------------------------------ 返回体


class RefShot(StrictVideoModel):
    index: int
    start: float
    end: float
    frame: str
    frames: list[str] = []
    first_frame: str = ""
    scale: str = ""
    camera: str = ""
    subject: str = ""
    action: str = ""
    scene: str = ""
    role: str = ""
    speech: str = ""
    onscreen_text: str = ""


class RefWord(StrictVideoModel):
    word: str
    start: float
    end: float


class RefSentence(StrictVideoModel):
    text: str
    start: float
    end: float


class RefMusic(StrictVideoModel):
    has_music: bool = False
    tempo: str = ""
    bpm: int | None = None


class RefPrompts(StrictVideoModel):
    status: Literal["idle", "running", "ready", "failed"] = "idle"
    error: str | None = None
    overall: str = ""
    shots: list[str] = []


class RefAnalysis(StrictVideoModel):
    id: str
    title: str
    status: str
    stage: str | None
    error: str | None
    video_file: str
    duration: float | None = None
    aspect: str | None = None
    has_audio: bool = False
    shots: list[RefShot] = []
    speech: list[RefWord] = []
    sentences: list[RefSentence] = []
    speech_note: str = ""
    music: RefMusic = RefMusic()
    summary: str = ""
    hooks: list[str] = []
    prompts: RefPrompts = RefPrompts()
    created_at: datetime
    updated_at: datetime


class RefAnalysisSummary(StrictVideoModel):
    id: str
    title: str
    status: str
    stage: str | None
    cover: str | None
    duration: float | None
    shot_count: int
    has_prompts: bool
    updated_at: datetime


class RefMapItem(StrictVideoModel):
    shot_id: str
    sources: list[int]
    start: float
    end: float
    target: float
    part: int | None = None
    parts: int | None = None
    keep: str = ""
    change: str = ""
    line: str = ""
    first_frame: str | None = None


class RefProject(StrictVideoModel):
    kind: Literal["replicate", "remake"]
    kind_id: str | None = None
    kind_label: str
    analysis_id: str
    audio: AudioChoice = "clips"
    subtitles: bool = True
    can_keep_music: bool = False
    map: list[RefMapItem]
    project: video_routes.EcomVideoProject
    analysis: RefAnalysis | None


class RefProjectSummary(StrictVideoModel):
    id: str
    kind: Literal["replicate", "remake"]
    kind_label: str
    title: str
    cover: str | None
    plan_status: str
    final_status: str
    shot_count: int
    updated_at: datetime


class RefOption(StrictVideoModel):
    id: str
    label: str
    note: str = ""
    seconds: list[int] = []


class RefRemakeKind(StrictVideoModel):
    id: str
    label: str
    slots: list[str]


class RefCatalog(StrictVideoModel):
    enabled: bool
    generate_enabled: bool = False
    consent_text: str
    video_models: list[RefOption]
    image_models: list[RefOption]
    markets: list[RefOption]
    aspects: list[str]
    remake_kinds: list[RefRemakeKind]
    max_product_images: int
    max_analysis_seconds: int
    max_remake_seconds: int


class RefPromptsUpdate(StrictVideoModel):
    overall: str = Field(max_length=3000)
    shots: list[Annotated[str, Field(max_length=1500)]] = Field(max_length=40)


class RefLineUpdate(StrictVideoModel):
    line: str = Field(max_length=300)


class RefFramesRequest(StrictVideoModel):
    shot_ids: list[str] | None = Field(default=None, max_length=40)
    start_videos: bool = False


class RefComposeRequest(StrictVideoModel):
    subtitles: bool = True
    audio: AudioChoice | None = None


# ------------------------------------------------------------------ 工具


def generate_enabled() -> bool:
    return os.environ.get(GENERATE_ENV, "").strip().lower() in {"1", "true", "yes"}


def _require_generate() -> None:
    if not generate_enabled():
        raise ApiError(
            503,
            "ECOM_REF_GENERATE_PAUSED",
            "爆款复刻和参考同款重拍正在升级，暂不能新建或生成；拆解和反推提示词照常可用。",
        )


def video_models() -> list[provider.VideoModel]:
    """Enabled video models (config order, default first) that can start from a
    first frame: both flows redraw each shot's first frame and shoot from it, so
    this is a capability check on the registry, not a list of names."""
    out = []
    for model in provider.enabled_video_models():
        spec = registry.for_upstream("video", model.id)
        # 「即将上线」的型号不能选
        if spec is not None and spec.caps.first_frame and registry.is_available(spec):
            out.append(model)
    return out


def default_video_model() -> str:
    models = video_models()
    if not models:
        raise ApiError(503, "ECOM_VIDEO_MODEL_UNAVAILABLE", "暂时没有可用的视频模型。")
    return models[0].id


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    if not settings.ecom_video_enabled:
        raise ApiError(503, "ECOM_VIDEO_DISABLED", "电商视频生成暂未开放。")
    if not settings.ecom_reference_enabled:
        raise ApiError(503, "ECOM_REF_DISABLED", "爆款复刻即将上线。")
    return settings


def _aware(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value


def _own_analysis(
    session: Session, workspace: WorkspaceContext, analysis_id: str
) -> EcomRefAnalysisRecord:
    row = session.scalar(
        select(EcomRefAnalysisRecord).where(
            EcomRefAnalysisRecord.id == analysis_id,
            EcomRefAnalysisRecord.workspace_id == workspace.workspace_id,
            EcomRefAnalysisRecord.owner_user_id == workspace.principal.user_id,
            ~EcomRefAnalysisRecord.id.startswith(
                VIDEO_REPLICA_ANALYSIS_PREFIX, autoescape=True
            ),
        )
    )
    if row is None:
        raise ApiError(404, "ECOM_REF_NOT_FOUND", "未找到这条对标视频。")
    return row


def _expire(session: Session, row: EcomRefAnalysisRecord) -> None:
    cutoff = datetime.now(UTC) - STALE
    changed = False
    started = _aware(row.started_at) or _aware(row.updated_at)
    if row.status in {"queued", "running"} and started and started < cutoff:
        row.status, row.stage, row.error = "failed", None, "拆解被中断，请重试。"
        changed = True
    prompts = dict(row.prompts or {})
    asked = prompts.get("started_at")
    if prompts.get("status") == "running" and asked:
        when = _aware(datetime.fromisoformat(str(asked)))
        if when and when < cutoff:
            prompts.update(status="failed", error="提示词生成被中断，请重试。")
            row.prompts = prompts
            changed = True
    if changed:
        session.commit()


def _analysis(row: EcomRefAnalysisRecord) -> RefAnalysis:
    result = row.result or {}
    prompts = {
        key: value
        for key, value in (row.prompts or {}).items()
        if key in {"status", "error", "overall", "shots"}
    }
    return RefAnalysis(
        id=row.id,
        title=row.title,
        status=row.status,
        stage=row.stage,
        error=row.error,
        video_file=row.video_file,
        duration=result.get("duration"),
        aspect=result.get("aspect"),
        has_audio=bool(result.get("has_audio")),
        shots=[RefShot(**shot) for shot in result.get("shots") or []],
        speech=[RefWord(**word) for word in result.get("speech") or []],
        sentences=[RefSentence(**s) for s in result.get("sentences") or []],
        speech_note=str(result.get("speech_note") or ""),
        music=RefMusic(**(result.get("music") or {})),
        summary=str(result.get("summary") or ""),
        hooks=[str(h) for h in result.get("hooks") or []],
        prompts=RefPrompts(**prompts),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _store(upload: UploadFile, target: Path, limit: int, too_large: str) -> None:
    size = 0
    with target.open("wb") as out:
        while chunk := await upload.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                raise ApiError(413, "ECOM_REF_FILE_TOO_LARGE", too_large)
            out.write(chunk)
    if size == 0:
        raise ApiError(422, "ECOM_REF_FILE_EMPTY", "上传的文件是空的。")


async def _store_image(upload: UploadFile, directory: Path, stem: str) -> str:
    suffix = Path(upload.filename or "").suffix.lower()
    if suffix not in IMAGE_SUFFIXES:
        raise ApiError(422, "ECOM_REF_IMAGE_TYPE", "图片只支持 JPG、PNG、WebP。")
    target = directory / f"{stem}{suffix}"
    await _store(upload, target, IMAGE_BYTES, "单张图片最大 10 MB。")
    return target.name


def _file(directory: Path, name: str, download_name: str | None) -> FileResponse:
    if not name or "/" in name or "\\" in name or name.startswith("."):
        raise ApiError(404, "ECOM_REF_FILE_NOT_FOUND", "文件不存在。")
    path = directory / name
    if not path.is_file() or path.parent != directory or path.suffix == ".part":
        raise ApiError(404, "ECOM_REF_FILE_NOT_FOUND", "文件不存在。")
    return FileResponse(
        path, filename=download_name, headers={"Cache-Control": "private, max-age=3600"}
    )


# ------------------------------------------------------------------ 目录


@router.get("/catalog", response_model=RefCatalog)
def catalog(request: Request, workspace: VideoWorkspace) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    return {
        "enabled": settings.ecom_video_enabled and settings.ecom_reference_enabled,
        "consent_text": CONSENT_TEXT,
        "generate_enabled": generate_enabled(),
        "video_models": [
            {
                "id": model.id,
                "label": model.label,
                "note": model.note,
                "seconds": list(model.seconds),
            }
            for model in video_models()
        ],
        "image_models": [
            {"id": model_id, "label": label}
            for model_id, label in provider.IMAGE_MODELS
        ],
        "markets": [{"id": "cn", "label": "中国大陆"}, {"id": "any", "label": "不限"}],
        "aspects": list(provider.ASPECTS),
        "remake_kinds": [
            {"id": key, "label": label, "slots": list(slots)}
            for key, (label, slots) in make.REMAKE_KINDS.items()
        ],
        "max_product_images": MAX_PRODUCT_IMAGES,
        "max_analysis_seconds": MAX_ANALYSIS_SECONDS,
        "max_remake_seconds": MAX_REMAKE_SECONDS,
    }


# ------------------------------------------------------------------ 拆解


@router.post("/analyses", response_model=RefAnalysis)
async def create_analysis(
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
    video: Annotated[UploadFile, File()],
    consent: Annotated[bool, Form()] = False,
    title: Annotated[str, Form(max_length=80)] = "",
) -> RefAnalysis:
    require_workspace_write(workspace)
    settings = _settings(request)
    if not consent:
        raise ApiError(422, "ECOM_REF_CONSENT_REQUIRED", f"请先勾选：{CONSENT_TEXT}。")
    suffix = Path(video.filename or "").suffix.lower()
    if suffix not in VIDEO_SUFFIXES:
        raise ApiError(422, "ECOM_REF_VIDEO_TYPE", "对标视频只支持 MP4、MOV、WebM。")
    analysis_id = f"ref_{uuid4().hex}"
    directory = analyze.ref_dir(settings, analysis_id)
    directory.mkdir(parents=True)
    try:
        target = directory / f"reference{suffix}"
        await _store(video, target, VIDEO_BYTES, "对标视频最大 200 MB。")
        info = analyze.probe(settings, target)
        if info["duration"] > MAX_ANALYSIS_SECONDS + 0.5:
            raise ApiError(
                422,
                "ECOM_REF_VIDEO_TOO_LONG",
                f"对标视频最长 {MAX_ANALYSIS_SECONDS // 60} 分钟，请先剪短。",
            )
        stem = Path(video.filename or "").stem.strip()
        row = EcomRefAnalysisRecord(
            id=analysis_id,
            workspace_id=workspace.workspace_id,
            owner_user_id=workspace.principal.user_id,
            title=(" ".join(title.split()) or stem or "对标视频")[:80],
            video_file=target.name,
            status="queued",
            result={},
            prompts={},
            consent_at=datetime.now(UTC),
        )
        session.add(row)
        session.commit()
    except analyze.EcomVideoError as exc:
        shutil.rmtree(directory, ignore_errors=True)
        raise ApiError(422, exc.code, exc.message) from None
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    get_engine(request.app).submit_job(
        analyze.run_analysis, request.app.state.session_factory, settings, analysis_id
    )
    return _analysis(row)


@router.get("/analyses", response_model=list[RefAnalysisSummary])
def list_analyses(
    workspace: VideoWorkspace, session: SessionDependency
) -> list[RefAnalysisSummary]:
    rows = session.scalars(
        select(EcomRefAnalysisRecord)
        .where(
            EcomRefAnalysisRecord.workspace_id == workspace.workspace_id,
            EcomRefAnalysisRecord.owner_user_id == workspace.principal.user_id,
            ~EcomRefAnalysisRecord.id.startswith(
                VIDEO_REPLICA_ANALYSIS_PREFIX, autoescape=True
            ),
        )
        .order_by(EcomRefAnalysisRecord.updated_at.desc())
        .limit(60)
    ).all()
    result = []
    for row in rows:
        shots = (row.result or {}).get("shots") or []
        result.append(
            RefAnalysisSummary(
                id=row.id,
                title=row.title,
                status=row.status,
                stage=row.stage,
                cover=shots[0]["frame"] if shots else None,
                duration=(row.result or {}).get("duration"),
                shot_count=len(shots),
                has_prompts=(row.prompts or {}).get("status") == "ready",
                updated_at=row.updated_at,
            )
        )
    return result


@router.get("/analyses/{analysis_id}", response_model=RefAnalysis)
def get_analysis(
    analysis_id: str, workspace: VideoWorkspace, session: SessionDependency
) -> RefAnalysis:
    row = _own_analysis(session, workspace, analysis_id)
    _expire(session, row)
    return _analysis(row)


@router.post("/analyses/{analysis_id}/retry", response_model=RefAnalysis)
def retry_analysis(
    request: Request,
    analysis_id: str,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> RefAnalysis:
    require_workspace_write(workspace)
    settings = _settings(request)
    row = _own_analysis(session, workspace, analysis_id)
    _expire(session, row)
    if row.status in {"queued", "running"}:
        raise ApiError(409, "ECOM_REF_BUSY", "正在拆解，请稍等。")
    row.status, row.error, row.stage = "queued", None, None
    row.started_at = None
    session.commit()
    get_engine(request.app).submit_job(
        analyze.run_analysis, request.app.state.session_factory, settings, row.id
    )
    return _analysis(row)


@router.delete("/analyses/{analysis_id}", status_code=204)
def delete_analysis(
    request: Request,
    analysis_id: str,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> None:
    require_workspace_write(workspace)
    row = _own_analysis(session, workspace, analysis_id)
    if row.status in {"queued", "running"}:
        raise ApiError(409, "ECOM_REF_BUSY", "正在拆解，完成后再删除。")
    session.delete(row)
    session.commit()
    shutil.rmtree(
        analyze.ref_dir(request.app.state.settings, analysis_id), ignore_errors=True
    )


@router.get("/analyses/{analysis_id}/files/{name}")
def analysis_file(
    request: Request,
    analysis_id: str,
    name: str,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> FileResponse:
    row = _own_analysis(session, workspace, analysis_id)
    return _file(analyze.ref_dir(request.app.state.settings, row.id), name, None)


# ------------------------------------------------------------------ 反推提示词


def _run_prompts(factory: Any, settings: Settings, analysis_id: str) -> None:
    with factory() as session:
        row = session.get(EcomRefAnalysisRecord, analysis_id)
        if row is None:
            return
        result = dict(row.result or {})
    try:
        written = analyze.write_prompts(settings, result)
        update: dict[str, Any] = {"status": "ready", "error": None, **written}
    except analyze.EcomVideoError as exc:
        update = {"status": "failed", "error": exc.message}
    except Exception:
        analyze.logger.exception("ecom ref prompts failed id=%s", analysis_id)
        update = {"status": "failed", "error": "提示词生成失败，请重试。"}
    with factory() as session:
        row = session.get(EcomRefAnalysisRecord, analysis_id)
        if row is not None:
            row.prompts = {**(row.prompts or {}), **update}
            session.commit()


@router.post("/analyses/{analysis_id}/prompts", response_model=RefAnalysis)
def generate_prompts(
    request: Request,
    analysis_id: str,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> RefAnalysis:
    require_workspace_write(workspace)
    settings = _settings(request)
    row = _own_analysis(session, workspace, analysis_id)
    _expire(session, row)
    if row.status != "ready":
        raise ApiError(409, "ECOM_REF_NOT_READY", "拆解完成后才能反推提示词。")
    if (row.prompts or {}).get("status") == "running":
        raise ApiError(409, "ECOM_REF_BUSY", "正在生成提示词，请稍等。")
    row.prompts = {
        **(row.prompts or {}),
        "status": "running",
        "error": None,
        "started_at": datetime.now(UTC).isoformat(),
    }
    session.commit()
    get_engine(request.app).submit_job(
        _run_prompts, request.app.state.session_factory, settings, row.id
    )
    return _analysis(row)


@router.patch("/analyses/{analysis_id}/prompts", response_model=RefAnalysis)
def update_prompts(
    analysis_id: str,
    body: RefPromptsUpdate,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> RefAnalysis:
    require_workspace_write(workspace)
    row = _own_analysis(session, workspace, analysis_id)
    if (row.prompts or {}).get("status") != "ready":
        raise ApiError(409, "ECOM_REF_NOT_READY", "提示词还没有生成。")
    count = len((row.result or {}).get("shots") or [])
    if len(body.shots) != count:
        raise ApiError(422, "ECOM_REF_PROMPTS_COUNT", f"分镜提示词应为 {count} 条。")
    row.prompts = {
        **(row.prompts or {}),
        "overall": body.overall.strip(),
        "shots": [text.strip() for text in body.shots],
    }
    session.commit()
    return _analysis(row)


# ------------------------------------------------------------------ 复刻与重拍


def _new_project(
    workspace: WorkspaceContext,
    project_id: str,
    title: str,
    product: dict[str, Any],
    options: dict[str, Any],
    files: dict[str, Any],
) -> EcomVideoProjectRecord:
    return EcomVideoProjectRecord(
        id=project_id,
        workspace_id=workspace.workspace_id,
        owner_user_id=workspace.principal.user_id,
        mode="benchmark",
        title=title[:120],
        product=product,
        settings=options,
        files=files,
        plan_status="planning",
        plan_started_at=datetime.now(UTC),
        analysis={},
    )


def _usable_analysis(
    session: Session, workspace: WorkspaceContext, analysis_id: str
) -> EcomRefAnalysisRecord:
    row = _own_analysis(session, workspace, analysis_id)
    _expire(session, row)
    if row.status == "failed":
        raise ApiError(
            409, "ECOM_REF_ANALYSIS_FAILED", row.error or "对标视频拆解失败。"
        )
    return row


@router.post("/replicate", response_model=RefProject)
async def create_replicate(
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
    analysis_id: Annotated[str, Form(max_length=40)],
    images: Annotated[list[UploadFile], File()],
    requirement: Annotated[str, Form(min_length=1, max_length=1000)],
    market: Annotated[Market, Form()] = "cn",
    seconds: Annotated[float, Form(ge=0, le=MAX_ANALYSIS_SECONDS)] = 0,
    aspect: Annotated[Aspect, Form()] = "9:16",
    video_model: Annotated[str, Form(max_length=60)] = "",
    image_model: Annotated[str, Form(max_length=60)] = "",
    name: Annotated[str, Form(max_length=80)] = "",
) -> RefProject:
    """爆款复刻：对标视频 + 商品图 + 创作需求 → 映射成我的分镜。"""
    require_workspace_write(workspace)
    settings = _settings(request)
    _require_generate()
    video_model = video_model or default_video_model()
    analysis = _usable_analysis(session, workspace, analysis_id)
    if not requirement.strip():
        raise ApiError(422, "ECOM_REF_REQUIREMENT_REQUIRED", "请写创作需求。")
    if not 1 <= len(images) <= MAX_PRODUCT_IMAGES:
        raise ApiError(
            422,
            "ECOM_VIDEO_IMAGES_REQUIRED",
            f"请上传 1–{MAX_PRODUCT_IMAGES} 张商品图。",
        )
    if video_model not in {model.id for model in video_models()}:
        raise ApiError(422, "ECOM_VIDEO_MODEL_UNKNOWN", "这个视频模型暂不可用。")
    if image_model and image_model not in dict(provider.IMAGE_MODELS):
        raise ApiError(422, "ECOM_VIDEO_MODEL_UNKNOWN", "这个生图模型暂不可用。")
    project_id = str(uuid4())
    directory = pipeline.project_dir(settings, project_id)
    directory.mkdir(parents=True)
    try:
        names = [
            await _store_image(upload, directory, f"product-{index + 1}")
            for index, upload in enumerate(images)
        ]
        clean = " ".join(name.split())
        project = _new_project(
            workspace,
            project_id,
            clean or f"爆款复刻 · {analysis.title}",
            {"name": clean, "info": requirement.strip(), "extra": ""},
            {
                "aspect": aspect,
                "video_model": video_model,
                "image_model": image_model or provider.IMAGE_MODELS[0][0],
                "resolution": "720p",
                "ref": {
                    "kind": "replicate",
                    "analysis_id": analysis.id,
                    "video_file": analysis.video_file,
                    "market": market,
                    "seconds": seconds,
                    "subtitles": True,
                    "audio": "clips",
                },
            },
            {"product_images": names},
        )
        session.add(project)
        session.commit()
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    get_engine(request.app).submit_job(
        make.run_replicate_plan, request.app.state.session_factory, settings, project_id
    )
    return _ref_project(request, session, project)


@router.post("/remake", response_model=RefProject)
async def create_remake(
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
    analysis_id: Annotated[str, Form(max_length=40)],
    kind: Annotated[RemakeKind, Form()],
    person: Annotated[UploadFile | None, File()] = None,
    product: Annotated[UploadFile | None, File()] = None,
    scene: Annotated[UploadFile | None, File()] = None,
    note: Annotated[str, Form(max_length=500)] = "",
    audio: Annotated[AudioChoice, Form()] = "clips",
    auto: Annotated[bool, Form()] = True,
    image_model: Annotated[str, Form(max_length=60)] = "",
    video_model: Annotated[str, Form(max_length=60)] = "",
) -> RefProject:
    """参考同款重拍：参考视频 + 人物/商品/场景图 → 逐镜改首帧 → 重拍 → 拼接。"""
    require_workspace_write(workspace)
    settings = _settings(request)
    _require_generate()
    video_model = video_model or default_video_model()
    if video_model not in {model.id for model in video_models()}:
        raise ApiError(422, "ECOM_VIDEO_MODEL_UNKNOWN", "这个视频模型暂不可用。")
    analysis = _usable_analysis(session, workspace, analysis_id)
    duration = (analysis.result or {}).get("duration")
    if duration and float(duration) > MAX_REMAKE_SECONDS + 0.5:
        raise ApiError(
            422,
            "ECOM_REF_VIDEO_TOO_LONG",
            f"参考同款重拍支持 {MAX_REMAKE_SECONDS} 秒以内的视频，请先剪短。",
        )
    label, slots = make.REMAKE_KINDS[kind]
    uploads = {"person": person, "product": product, "scene": scene}
    missing = [make.SLOT_LABELS[s] for s in slots if uploads[s] is None]
    if missing:
        raise ApiError(
            422, "ECOM_REF_IMAGES_REQUIRED", f"{label}需要上传{'、'.join(missing)}图。"
        )
    if image_model and image_model not in dict(provider.IMAGE_MODELS):
        raise ApiError(422, "ECOM_VIDEO_MODEL_UNKNOWN", "这个生图模型暂不可用。")
    project_id = str(uuid4())
    directory = pipeline.project_dir(settings, project_id)
    directory.mkdir(parents=True)
    try:
        files: dict[str, Any] = {"product_images": []}
        for slot in slots:
            upload = uploads[slot]
            assert upload is not None
            files[f"{slot}_image"] = await _store_image(upload, directory, slot)
        if "product_image" in files:
            files["product_images"] = [files["product_image"]]
        result = analysis.result or {}
        project = _new_project(
            workspace,
            project_id,
            f"{label} · {analysis.title}",
            {"name": "", "info": "", "extra": note.strip()},
            {
                "aspect": "16:9" if result.get("aspect") in {"16:9", "4:3"} else "9:16",
                "video_model": video_model,
                "image_model": image_model or provider.IMAGE_MODELS[0][0],
                "resolution": "720p",
                "ref": {
                    "kind": "remake",
                    "kind_id": kind,
                    "analysis_id": analysis.id,
                    "video_file": analysis.video_file,
                    "audio": audio,
                    "subtitles": False,
                    "auto": auto,
                },
            },
            files,
        )
        session.add(project)
        session.commit()
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    get_engine(request.app).submit_job(
        make.run_remake_plan, request.app.state.session_factory, settings, project_id
    )
    return _ref_project(request, session, project)


def _ref_of(project: EcomVideoProjectRecord) -> dict[str, Any]:
    ref = (project.settings or {}).get("ref")
    if not isinstance(ref, dict) or ref.get("kind") not in {"replicate", "remake"}:
        raise ApiError(404, "ECOM_REF_PROJECT_NOT_FOUND", "这不是对标做同款的项目。")
    return ref


def _can_keep_music(analysis: EcomRefAnalysisRecord | None) -> bool:
    result = (analysis.result or {}) if analysis is not None else {}
    return bool(result.get("has_audio")) and not result.get("speech")


def _ref_project(
    request: Request, session: Session, project: EcomVideoProjectRecord
) -> RefProject:
    ref = _ref_of(project)
    loaded = video_routes._load(request, session, project)
    analysis = session.get(EcomRefAnalysisRecord, str(ref.get("analysis_id")))
    if analysis is not None:
        _expire(session, analysis)
    kind = str(ref["kind"])
    kind_id = ref.get("kind_id")
    return RefProject(
        kind=kind,  # type: ignore[arg-type]
        kind_id=kind_id,
        kind_label="爆款复刻"
        if kind == "replicate"
        else make.REMAKE_KINDS.get(str(kind_id), ("参考同款重拍", ()))[0],
        analysis_id=str(ref.get("analysis_id")),
        audio=ref.get("audio") or "clips",
        subtitles=bool(ref.get("subtitles", kind == "replicate")),
        can_keep_music=_can_keep_music(analysis),
        map=[
            RefMapItem(**item) for item in (project.analysis or {}).get("ref_map") or []
        ],
        project=loaded,
        analysis=_analysis(analysis) if analysis is not None else None,
    )


@router.get("/projects", response_model=list[RefProjectSummary])
def list_ref_projects(
    workspace: VideoWorkspace, session: SessionDependency
) -> list[RefProjectSummary]:
    rows = session.scalars(
        select(EcomVideoProjectRecord)
        .where(
            EcomVideoProjectRecord.workspace_id == workspace.workspace_id,
            EcomVideoProjectRecord.owner_user_id == workspace.principal.user_id,
            EcomVideoProjectRecord.mode == "benchmark",
        )
        .order_by(EcomVideoProjectRecord.updated_at.desc())
        .limit(120)
    ).all()
    result = []
    for row in rows:
        ref = (row.settings or {}).get("ref")
        if not isinstance(ref, dict) or ref.get("kind") not in {"replicate", "remake"}:
            continue
        shots = make.shot_rows(session, row.id)
        segments = (row.analysis or {}).get("segments") or []
        cover = next((s.image_file for s in shots if s.image_file), None) or next(
            (s.get("frame") for s in segments if s.get("frame")), None
        )
        result.append(
            RefProjectSummary(
                id=row.id,
                kind=ref["kind"],
                kind_label="爆款复刻"
                if ref["kind"] == "replicate"
                else make.REMAKE_KINDS.get(
                    str(ref.get("kind_id")), ("参考同款重拍", ())
                )[0],
                title=row.title,
                cover=cover,
                plan_status=row.plan_status,
                final_status=row.final_status,
                shot_count=len(shots),
                updated_at=row.updated_at,
            )
        )
    return result[:60]


@router.get("/projects/{project_id}", response_model=RefProject)
def get_ref_project(
    request: Request,
    project_id: str,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> RefProject:
    project = video_routes._own_project(session, workspace, project_id)
    return _ref_project(request, session, project)


@router.patch("/projects/{project_id}/lines/{shot_id}", response_model=RefProject)
def update_line(
    request: Request,
    project_id: str,
    shot_id: str,
    body: RefLineUpdate,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> RefProject:
    require_workspace_write(workspace)
    project = video_routes._own_project(session, workspace, project_id)
    _ref_of(project)
    analysis = dict(project.analysis or {})
    mapping = [dict(item) for item in analysis.get("ref_map") or []]
    found = next((item for item in mapping if item.get("shot_id") == shot_id), None)
    if found is None:
        raise ApiError(404, "ECOM_VIDEO_SHOT_NOT_FOUND", "未找到这个镜头。")
    found["line"] = " ".join(body.line.split())
    project.analysis = {**analysis, "ref_map": mapping}
    if project.final_status != "running":
        project.final_status = "idle"
    session.commit()
    return _ref_project(request, session, project)


@router.post("/projects/{project_id}/frames", response_model=RefProject)
def remake_frames(
    request: Request,
    project_id: str,
    body: RefFramesRequest,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> RefProject:
    """出首帧：重拍是改原片首帧，复刻是出分镜图；全部未完成的或指定的几镜。

    先出第一镜，其余镜头以它为人物参考，保证同一个人。可选出好后自动出片。
    """
    require_workspace_write(workspace)
    settings = _settings(request)
    _require_generate()
    project = video_routes._own_project(session, workspace, project_id)
    if project.plan_status != "planned":
        raise ApiError(409, "ECOM_REF_NOT_READY", "还在拆解和规划，请稍等。")
    rows = make.shot_rows(session, project.id)
    wanted = [
        row
        for row in rows
        if (body.shot_ids is None and row.image_status in {"idle", "failed"})
        or (body.shot_ids is not None and row.id in body.shot_ids)
    ]
    if any("running" in (r.image_status, r.video_status) for r in wanted):
        raise ApiError(409, "ECOM_VIDEO_BUSY", "选中的镜头还在生成，完成后再改。")
    if not wanted:
        raise ApiError(422, "ECOM_VIDEO_NOTHING_TO_DO", "没有需要出的首帧。")
    for row in wanted:
        row.image_status, row.image_error = "running", None
        row.image_started_at = datetime.now(UTC)
    session.commit()
    get_engine(request.app).submit_job(
        _frames_job,
        request.app.state.session_factory,
        settings,
        project.id,
        [row.id for row in wanted],
        body.start_videos,
    )
    return _ref_project(request, session, project)


def _frames_job(
    factory: Any,
    settings: Settings,
    project_id: str,
    shot_ids: list[str],
    start_videos: bool,
) -> None:
    make.run_remake_frames(
        factory, settings, project_id, start_videos=start_videos, shot_ids=shot_ids
    )


@router.post("/projects/{project_id}/compose", response_model=RefProject)
def compose(
    request: Request,
    project_id: str,
    body: RefComposeRequest,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> RefProject:
    """合成：按镜头时长裁剪拼接；复刻默认烧字幕；重拍可保留原片背景音乐。"""
    require_workspace_write(workspace)
    settings = _settings(request)
    project = video_routes._own_project(session, workspace, project_id)
    ref = dict(_ref_of(project))
    shots = make.shot_rows(session, project.id)
    video_routes._expire(session, project, shots)
    if project.final_status == "running":
        raise ApiError(409, "ECOM_VIDEO_BUSY", "成片正在合成。")
    if not any(shot.video_status == "ready" for shot in shots):
        raise ApiError(422, "ECOM_VIDEO_NO_CLIPS", "还没有生成好的镜头。")
    if body.audio == "original_music":
        analysis = session.get(EcomRefAnalysisRecord, str(ref.get("analysis_id")))
        if not _can_keep_music(analysis):
            raise ApiError(
                422,
                "ECOM_REF_MUSIC_HAS_SPEECH",
                "参考视频里有人声，不能直接保留原声；可以选「片段自带声音」或「静音」。",
            )
    ref["subtitles"] = body.subtitles
    if body.audio is not None:
        ref["audio"] = body.audio
    project.settings = {**(project.settings or {}), "ref": ref}
    project.final_status, project.final_error = "running", None
    project.final_started_at = datetime.now(UTC)
    session.commit()
    get_engine(request.app).submit_job(
        make.run_ref_compose, request.app.state.session_factory, settings, project.id
    )
    return _ref_project(request, session, project)
