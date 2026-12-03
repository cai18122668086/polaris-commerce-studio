"""手持讲解的接口（第一期，设计 3.1）。和 ``ecom_video_routes`` 同一个前缀。

建项目并写稿 → 改一句 / 重写一版 / 换场景 → 看报价 → 一键生成。项目的读取、
单镜重做、重新合成、取文件沿用 ``ecom_video_routes`` 里的接口（那边对 talk 项目
有分支）。写稿和认品类不扣积分；点「生成视频」时一次预扣全部。
"""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, File, Form, Request, UploadFile
from pydantic import Field

from . import ecom_talk_features as features_table
from . import ecom_talk_flow as flow
from . import ecom_talk_script as scripts
from . import ecom_talk_voices as talk_voices
from . import ecom_video_pipeline as pipeline
from . import ecom_video_provider as provider
from .auth import SessionDependency, require_workspace_write
from .ecom_video_engine import get_engine
from .ecom_video_models import EcomVideoProjectRecord
from .ecom_video_routes import (
    IMAGE_BYTES,
    IMAGE_SUFFIXES,
    EcomVideoProject,
    _load,
    _own_project,
    _response,
    _settings,
    _shots,
    _store,
)
from .errors import ApiError
from .video_studio_routes import VideoWorkspace
from .video_studio_schemas import StrictVideoModel

router = APIRouter(
    prefix="/api/v1/ecom-video/workspaces/{workspace_id}", tags=["ecom-video"]
)


class EcomTalkLineUpdate(StrictVideoModel):
    # 改口播：text；不配音的片子改画面说明：action。一次只改一样
    text: str | None = Field(default=None, min_length=1, max_length=60)
    action: str | None = Field(default=None, min_length=1, max_length=60)


class EcomTalkScriptRequest(StrictVideoModel):
    change: Literal["rewrite", "scene"]


class EcomTalkSettingsUpdate(StrictVideoModel):
    voice: str | None = Field(default=None, max_length=60)
    subtitles: bool | None = None


class EcomTalkQuoteParts(StrictVideoModel):
    voice: int
    images: int
    videos: int


class EcomTalkQuote(StrictVideoModel):
    credits: int
    parts: EcomTalkQuoteParts


def _talk_project(
    session: SessionDependency, workspace: VideoWorkspace, project_id: UUID
) -> EcomVideoProjectRecord:
    project = _own_project(session, workspace, project_id)
    if project.mode != "talk":
        raise ApiError(422, "ECOM_TALK_ONLY", "只有手持讲解项目支持这个操作。")
    return project


@router.post("/talk/projects", response_model=EcomVideoProject)
async def create_talk(
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
    images: Annotated[list[UploadFile], File()],
    name: Annotated[str, Form(max_length=80)],
    points: Annotated[str, Form(max_length=1500)],
    feature: Annotated[str, Form(max_length=24)] = scripts.FEATURE,
    price: Annotated[str, Form(max_length=20)] = "",
    seconds: Annotated[int, Form(ge=0, le=120)] = 0,
    voice: Annotated[str, Form(max_length=60)] = "",
    gender: Annotated[str, Form(max_length=12)] = "",
    narration: Annotated[str, Form(max_length=8)] = "",
) -> EcomVideoProject:
    """建项目并开始写口播稿（不扣积分）。``feature`` 决定用哪套规则；``gender``
    （模特的性别，默认女）和 ``narration``（``on`` 加配音，默认；``off`` 不加）
    只有穿搭上身用，手持讲解忽略它们。"""
    require_workspace_write(workspace)
    settings = _settings(request)
    available = {item["id"] for item in flow.FEATURES if item["enabled"]}
    if feature not in available:
        raise ApiError(422, "ECOM_TALK_FEATURE_UNAVAILABLE", "这个功能即将上线。")
    clean_name = " ".join(name.split())
    clean_points = points.strip()
    if not clean_name:
        raise ApiError(422, "ECOM_TALK_NAME_REQUIRED", "请填写商品名。")
    if not clean_points:
        raise ApiError(422, "ECOM_TALK_POINTS_REQUIRED", "请填写卖点。")
    if not 1 <= len(images) <= flow.MAX_IMAGES:
        raise ApiError(
            422, "ECOM_VIDEO_IMAGES_REQUIRED", f"请上传 1–{flow.MAX_IMAGES} 张商品图。"
        )
    lengths = flow.seconds_of(feature)
    seconds = seconds or lengths[0]  # 不传就是这个功能的默认时长
    if seconds not in lengths:
        raise ApiError(
            422,
            "ECOM_TALK_SECONDS",
            "目前只支持 " + "、".join(str(item) for item in lengths) + " 秒。",
        )
    if voice:  # 系统音色库里的，或者自己的克隆音色
        talk_voices.check(
            settings,
            session,
            workspace.workspace_id,
            workspace.principal.user_id,
            voice,
        )
    try:
        extra = features_table.get(feature).options(gender=gender, narration=narration)
    except ValueError as exc:
        raise ApiError(422, "ECOM_TALK_OPTION", str(exc)) from None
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
        project = EcomVideoProjectRecord(
            id=project_id,
            workspace_id=workspace.workspace_id,
            owner_user_id=workspace.principal.user_id,
            mode="talk",
            title=clean_name[:120],
            product={
                "name": clean_name,
                "info": clean_points,
                "price": " ".join(price.split()),
            },
            settings={
                "feature": feature,
                "aspect": "9:16",
                "target_seconds": seconds,
                "voice": voice or flow.default_voice(),
                "subtitles": extra.get("narration") is not False,
                "video_model": flow.pick_model(),
                "image_model": provider.IMAGE_MODELS[0][0],
                "resolution": "720p",
                "audio": True,  # 保留模型自带的环境音，合成时压低
                "chain": [],
                "produce": flow.idle_produce(),
                **extra,
            },
            files={"product_images": names},
            plan_status="planning",
            plan_started_at=datetime.now(UTC),
        )
        session.add(project)
        session.commit()
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    get_engine(request.app).submit_job(
        scripts.run_script, request.app.state.session_factory, settings, project_id
    )
    session.refresh(project)
    return _response(project, _shots(session, project.id))


def _editable(project: EcomVideoProjectRecord, session: SessionDependency) -> None:
    """改稿、重写、换场景只在点「生成视频」之前（或配音失败后）开放。"""
    if project.plan_status == "planning":
        raise ApiError(409, "ECOM_VIDEO_BUSY", "正在写口播稿，请稍等。")
    shots = _shots(session, project.id)
    if flow.busy(project, shots):
        raise ApiError(409, "ECOM_VIDEO_BUSY", "还有镜头在生成，完成后再改口播稿。")
    if flow.script_of(project).get("voice_track"):
        raise ApiError(
            409,
            "ECOM_TALK_SCRIPT_LOCKED",
            "这条视频已经按现在的口播稿配音出片，不能再改稿；想换稿子请新建一条。",
        )


@router.patch(
    "/projects/{project_id}/script/lines/{index}", response_model=EcomVideoProject
)
def update_line(
    request: Request,
    project_id: UUID,
    index: int,
    body: EcomTalkLineUpdate,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    """改一句口播：只改文字；超出字数只提醒（``script.warnings``），不拦。

    不配音的片子没有口播，改的是这一条的画面说明（``action``）：这一镜的首帧
    提示词跟着重写。有配音的片子不开放改画面说明。"""
    require_workspace_write(workspace)
    project = _talk_project(session, workspace, project_id)
    _editable(project, session)
    script = flow.script_of(project)
    silent = flow.is_silent(script)
    if (body.text is None) == (body.action is None) or silent != (body.text is None):
        raise ApiError(
            422,
            "ECOM_TALK_LINE_FIELD",
            "这条视频没有配音，只能改画面说明。"
            if silent
            else "这里只能改口播的文字。",
        )
    try:
        if body.action is not None:
            action = " ".join(body.action.split())
            rules = features_table.of(project.settings)
            problem = rules.action_problem(action)
            if not action or len(action) > scripts.ACTION_MAX:
                problem = f"画面说明不能是空的，最多 {scripts.ACTION_MAX} 个字。"
            if problem:
                raise ApiError(422, "ECOM_TALK_ACTION", problem)
            updated = scripts.edit_action(script, index, action)
            position = int(updated["lines"][index]["shot"])
            shots = _shots(session, project.id)
            if position < len(shots):
                shots[position].image_prompt = rules.frame_prompt(updated, position)
        else:
            text = " ".join(str(body.text).split())
            if not scripts.plain(text):
                raise ApiError(422, "ECOM_TALK_LINE_EMPTY", "这一句不能是空的。")
            updated = scripts.edit_line(script, index, text)
    except IndexError:
        raise ApiError(404, "ECOM_TALK_LINE_NOT_FOUND", "没有这一句。") from None
    project.analysis = {**(project.analysis or {}), "script": updated}
    session.commit()
    return _load(request, session, project)


@router.post("/projects/{project_id}/script", response_model=EcomVideoProject)
def rewrite_script(
    request: Request,
    project_id: UUID,
    body: EcomTalkScriptRequest,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    """重写一版（换话术组合）或换场景（下一个推荐场景）。不扣积分，合计最多 10 次。"""
    require_workspace_write(workspace)
    settings = _settings(request)
    project = _talk_project(session, workspace, project_id)
    _editable(project, session)
    analysis = dict(project.analysis or {})
    runs = dict(analysis.get("script_runs") or {})
    rewrites = int(runs.get("rewrites") or 0)
    if rewrites >= scripts.MAX_REWRITES:
        raise ApiError(
            429,
            "ECOM_TALK_REWRITE_LIMIT",
            f"这条视频已经重写了 {scripts.MAX_REWRITES} 次，不能再重写了；"
            "可以直接改句子，或新建一条。",
        )
    current = analysis.get("script") or {}
    if (
        body.change == "scene"
        and current
        and not (current.get("scene") or {}).get("can_change")
    ):
        raise ApiError(422, "ECOM_TALK_SCENE_ONLY_ONE", "这个品类暂时只有一个场景。")
    analysis["script_runs"] = {**runs, "rewrites": rewrites + 1}
    project.analysis = analysis
    project.plan_status, project.plan_error = "planning", None
    project.plan_started_at = datetime.now(UTC)
    session.commit()
    get_engine(request.app).submit_job(
        _run_change,
        request.app.state.session_factory,
        settings,
        project.id,
        body.change if analysis.get("script") else None,
    )
    session.refresh(project)
    return _response(project, _shots(session, project.id))


def _run_change(factory, settings, project_id, change):  # type: ignore[no-untyped-def]
    scripts.run_script(factory, settings, project_id, change=change)


@router.patch("/projects/{project_id}/talk", response_model=EcomVideoProject)
def update_talk(
    request: Request,
    project_id: UUID,
    body: EcomTalkSettingsUpdate,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    """配音和字幕开关。成片已出时：换音色 = 重配音 + 重合成（预扣一笔配音）；
    开关字幕 = 重合成（不扣）。都不重出视频。"""
    require_workspace_write(workspace)
    settings = _settings(request)
    project = _talk_project(session, workspace, project_id)
    try:
        flow.apply_settings(
            session,
            settings,
            project,
            _shots(session, project.id),
            voice=body.voice,
            subtitles=body.subtitles,
        )
        session.commit()
    except ApiError:
        session.rollback()
        raise
    flow.advance(
        request.app.state.session_factory, request.app.state.settings, project.id
    )
    session.expire_all()
    return _load(request, session, project)


@router.get("/projects/{project_id}/quote", response_model=EcomTalkQuote)
def quote(
    project_id: UUID, workspace: VideoWorkspace, session: SessionDependency
) -> dict[str, object]:
    """「生成视频」要多少积分（配音 + 还没出的首帧 + 还没出的视频）。不落库。"""
    project = _talk_project(session, workspace, project_id)
    return flow.quote(project, _shots(session, project.id))


@router.post("/projects/{project_id}/produce", response_model=EcomVideoProject)
def produce(
    request: Request,
    project_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    """一键生成：一次预扣全部，之后不用再操作。阶段失败后的「重新生成」也是它。"""
    require_workspace_write(workspace)
    _settings(request)
    project = _talk_project(session, workspace, project_id)
    try:
        flow.start(session, project, _shots(session, project.id))
        session.commit()
    except ApiError:
        session.rollback()  # 积分不够等：什么都不留
        raise
    flow.advance(
        request.app.state.session_factory, request.app.state.settings, project.id
    )
    session.expire_all()
    return _load(request, session, project)
