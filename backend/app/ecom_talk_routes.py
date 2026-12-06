"""手持讲解的接口（第一期，设计 3.1）。和 ``ecom_video_routes`` 同一个前缀。

建项目并写稿 → 改一句 / 重写一版 / 换场景 → 看报价 → 一键生成。项目的读取、
单镜重做、重新合成、取文件沿用 ``ecom_video_routes`` 里的接口（那边对 talk 项目
有分支）。写稿和认品类不扣积分；点「生成视频」时一次预扣全部。
"""

from __future__ import annotations

import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import Field

from . import ecom_talk_canon as canon_kit
from . import ecom_talk_features as features_table
from . import ecom_talk_flow as flow
from . import ecom_talk_people as people
from . import ecom_talk_refs as refs_kit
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


STABLE_FEATURES = ("desk", "koubo")


class EcomTalkCanonAction(StrictVideoModel):
    # 合成的标准图：confirm 就用它；redo 重出一张（最多 1 次）
    action: Literal["confirm", "redo"]


class EcomTalkLineUpdate(StrictVideoModel):
    # 改口播：text；不配音的片子改画面说明：action。一次只改一样
    text: str | None = Field(default=None, min_length=1, max_length=60)
    action: str | None = Field(default=None, min_length=1, max_length=60)


class EcomTalkScriptRequest(StrictVideoModel):
    change: Literal["rewrite", "scene"]


class EcomTalkSettingsUpdate(StrictVideoModel):
    voice: str | None = Field(default=None, max_length=60)
    subtitles: bool | None = None
    # 口型精修（只有口播带货有）：成片前只存；成片后打开会预扣并重新合成
    lip_refine: bool | None = None


class EcomTalkPersonSource(StrictVideoModel):
    # avatar 我的形象、persona 固定形象（公共数字人不列）
    kind: Literal["avatar", "persona"]
    id: str
    name: str
    cover_url: str
    # 固定形象搭的声音（页面拿它预选音色；用不了就不选）
    voice: str | None = None


class EcomTalkImageRoles(StrictVideoModel):
    # 和上传的图一一对应：product 商品、person 出镜人物（模特）、scene 场景
    roles: list[Literal["product", "person", "scene", "package"]]


class EcomTalkQuoteParts(StrictVideoModel):
    voice: int
    images: int
    videos: int
    # 口型精修（开着才有数）
    lip: int = 0


class EcomTalkLipQuote(StrictVideoModel):
    # 打开口型精修多花多少积分、精修几个人物镜头、大约多等几分钟
    credits: int
    shots: int
    minutes: int


class EcomTalkQuote(StrictVideoModel):
    credits: int
    parts: EcomTalkQuoteParts
    # 有口型精修选项的功能才有（口播带货）
    lip: EcomTalkLipQuote | None = None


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
    roles: Annotated[str, Form(max_length=200)] = "",
    cta: Annotated[str, Form(max_length=8)] = "",
    lip: Annotated[str, Form(max_length=8)] = "",
    person_from: Annotated[str, Form(max_length=120)] = "",
    title: Annotated[str, Form(max_length=8)] = "",
) -> EcomVideoProject:
    """建项目并开始写口播稿（不扣积分）。``feature`` 决定用哪套规则；``gender``
    （模特的性别，默认女）和 ``narration``（``on`` 加配音，默认；``off`` 不加）
    只有穿搭上身用，别的功能忽略它们；``title``（``on`` 加顶部标题条，默认；``off``
    不加）只有桌拍带货用。手持讲解已合进桌拍带货（catalog 里标 legacy，左栏不再出现），
    接口仍收 ``handheld``、不传 ``feature`` 也按它，留给旧客户端和旧测试。

    ``roles``（只有登记了参考图规则的功能收；见 ``ecom_talk_refs``）：逗号分隔，
    和 ``images`` 一一对应，``product`` 商品图；穿搭上身另收 ``person`` 人物（模特）照
    、``scene`` 场景照，桌拍带货另收 ``package`` 包装照（各最多 1 张）。不传 = 全是
    商品图（和原来一样）。口播带货收人物照、场景照。

    口播带货另收：``cta``（``on`` 带下单引导，默认不带）、``lip``（``on`` 打开口型
    精修，默认关）、``person_from``（出镜人物从形象库选：``avatar:<我的形象 id>`` 或
    ``persona:<固定形象 id>``，封面照存成人物照；和上传的人物照只能二选一）。"""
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
    kinds = _image_roles(feature, roles, len(images))
    if not 1 <= kinds.count("product") <= flow.MAX_IMAGES:
        raise ApiError(
            422,
            "ECOM_VIDEO_IMAGES_REQUIRED",
            f"请上传 1–{flow.MAX_IMAGES} 张商品图。"
            if len(kinds) == kinds.count("product")
            else f"商品图要 1–{flow.MAX_IMAGES} 张（人物照、场景照另算）。",
        )
    # 稳定性开关（12-05，默认关）：开着时新建的桌拍 / 口播项目记下档位，换用
    # ``ecom_talk_features.STABLE`` 的规则（口播 full 是 4 镜、约 28 秒）
    level = settings.ecom_talk_stability if feature in STABLE_FEATURES else ""
    lengths = (
        features_table.rules_for(feature, level).seconds
        if level
        else flow.seconds_of(feature)
    )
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
        extra = features_table.get(feature).options(
            gender=gender, narration=narration, cta=cta, lip=lip, title=title
        )
    except ValueError as exc:
        raise ApiError(422, "ECOM_TALK_OPTION", str(exc)) from None
    chosen = people.parse(person_from) if person_from.strip() else None
    cover: Path | None = None
    if chosen is not None:
        if features_table.get(feature).frame_refs is None:
            raise ApiError(
                422, "ECOM_TALK_PERSON_SOURCE", "这个功能不能从形象库选出镜人物。"
            )
        if "person" in kinds:
            raise ApiError(
                422,
                "ECOM_TALK_PERSON_SOURCE",
                "上传了人物照，就不用再从形象库选了；两样只留一样。",
            )
        cover = people.cover_of(session, workspace, *chosen)
    project_id = str(uuid4())
    directory = pipeline.project_dir(settings, project_id)
    directory.mkdir(parents=True)
    try:
        stored: dict[str, list[str]] = {}
        for upload, kind in zip(images, kinds, strict=True):
            suffix = Path(upload.filename or "").suffix.lower()
            if suffix not in IMAGE_SUFFIXES:
                raise ApiError(
                    422, "ECOM_VIDEO_IMAGE_TYPE", "商品图只支持 JPG、PNG、WebP。"
                )
            same = stored.setdefault(kind, [])
            # 商品图仍叫 product-N（和原来一样）；人物、场景照叫 person-1、scene-1
            target = directory / f"{kind}-{len(same) + 1}{suffix}"
            await _store(upload, target, IMAGE_BYTES, "单张商品图最大 10 MB。")
            same.append(target.name)
        if cover is not None:
            stored[refs_kit.PERSON] = [people.store(cover, directory)]
        names = stored.pop("product")
        refs = {refs_kit.REF_FILES[kind]: files for kind, files in stored.items()}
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
                **({"stability": level} if level else {}),
            },
            files={"product_images": names, **refs},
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


_ROLE_NAMES = {
    refs_kit.PERSON: "人物照",
    refs_kit.SCENE: "场景照",
    refs_kit.PACKAGE: "包装照",
}


def _image_roles(feature: str, roles: str, count: int) -> list[str]:
    """每张上传的图是什么。只有登记了 ``frame_refs`` 的功能看 ``roles``；别的功能、
    或者没传时全是商品图。"""
    if not roles.strip() or features_table.get(feature).frame_refs is None:
        return ["product"] * count
    kinds = [item.strip() for item in roles.split(",")]
    allowed = {refs_kit.PRODUCT, *features_table.get(feature).ref_roles}
    if len(kinds) != count or any(kind not in allowed for kind in kinds):
        raise ApiError(
            422, "ECOM_TALK_IMAGE_ROLES", "图片的用途没有标对，请重新放一次图片。"
        )
    for kind, label in _ROLE_NAMES.items():
        if kinds.count(kind) > 1:
            raise ApiError(
                422,
                "ECOM_TALK_IMAGE_ROLES",
                f"{label}只能放一张，多的请删掉或改成商品图。",
            )
    return kinds


@router.get("/talk/person-sources", response_model=list[EcomTalkPersonSource])
def person_sources(
    workspace: VideoWorkspace, session: SessionDependency
) -> list[dict[str, object]]:
    """创建页「出镜人物」能从形象库选的：我的形象、固定形象（公共数字人不列）。"""
    return people.sources(session, workspace)


@router.post("/talk/image-roles", response_model=EcomTalkImageRoles)
async def image_roles(
    request: Request,
    workspace: VideoWorkspace,
    images: Annotated[list[UploadFile], File()],
) -> dict[str, list[str]]:
    """创建页（收人物照、场景照的功能）：看一眼放进来的图，每张是商品、人物还是
    场景（不扣积分、不落库）。页面把结果显示出来，用户可以改；模拟通道下都按商品。"""
    require_workspace_write(workspace)
    settings = _settings(request)
    if not 1 <= len(images) <= flow.MAX_IMAGES + 2:
        raise ApiError(
            422,
            "ECOM_VIDEO_IMAGES_REQUIRED",
            f"一次最多 {flow.MAX_IMAGES + 2} 张图。",
        )
    with tempfile.TemporaryDirectory(prefix="ecom-roles-") as folder:
        paths: list[Path] = []
        for index, upload in enumerate(images):
            suffix = Path(upload.filename or "").suffix.lower()
            if suffix not in IMAGE_SUFFIXES:
                raise ApiError(
                    422, "ECOM_VIDEO_IMAGE_TYPE", "图片只支持 JPG、PNG、WebP。"
                )
            target = Path(folder) / f"image-{index + 1}{suffix}"
            await _store(upload, target, IMAGE_BYTES, "单张图片最大 10 MB。")
            paths.append(target)
        if settings.ecom_video_mock:
            return {"roles": ["product"] * len(paths)}
        roles = await run_in_threadpool(refs_kit.classify_images, settings, paths)
    return {"roles": roles}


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
        raise ApiError(
            422,
            "ECOM_TALK_SCENE_ONLY_ONE",
            "这条用的是你上传的场景照，不能换场景；想换地方请新建一条。"
            if (current.get("scene") or {}).get("key") == refs_kit.UPLOAD_SCENE
            else "这个品类暂时只有一个场景。",
        )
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
            lip=body.lip_refine,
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


# ------------------------------------------------------------------ 稳定性（12-05）


def _stable_project(
    session: SessionDependency, workspace: VideoWorkspace, project_id: UUID
) -> EcomVideoProjectRecord:
    project = _talk_project(session, workspace, project_id)
    if not features_table.stable_level(project.settings):
        raise ApiError(404, "ECOM_TALK_NOT_STABLE", "这条视频没有这个操作。")
    return project


@router.post("/projects/{project_id}/canon", response_model=EcomVideoProject)
async def canon_action(
    request: Request,
    project_id: UUID,
    body: EcomTalkCanonAction,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    """合成的标准图（用户没传合格的单件正面图时才有）：确认就用它，可以生成了；
    不像就重出一张（最多 1 次，要等约 1 分钟）。上传的标准图不用确认。"""
    require_workspace_write(workspace)
    settings = _settings(request)
    project = _stable_project(session, workspace, project_id)
    product = dict(project.product or {})
    canon = canon_kit.canon_of(product)
    if canon is None:
        raise ApiError(409, "ECOM_VIDEO_BUSY", "标准图还没准备好，请稍等。")
    if body.action == "confirm":
        canon = {**canon, "confirm": canon_kit.CONFIRMED}
    else:
        directory = pipeline.project_dir(settings, str(project.id))
        model = str(
            (project.settings or {}).get("image_model") or provider.IMAGE_MODELS[0][0]
        )
        try:
            canon = await run_in_threadpool(
                canon_kit.redo, settings, directory, canon, model=model
            )
        except provider.EcomVideoError as exc:
            raise ApiError(422, exc.code, exc.message) from None
    project.product = {**product, "canon": canon}
    session.commit()
    return _load(request, session, project)


@router.post(
    "/projects/{project_id}/shots/{shot_id}/skip", response_model=EcomVideoProject
)
def skip_shot(
    request: Request,
    project_id: UUID,
    shot_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    """「跳过这一镜，直接合成」：自动重试后仍失败的镜头，用户点了才跳过（不自动跳）。
    这一镜的预扣退回，口播里这一镜的句子一起去掉，用其余镜头合成。第 1 镜不能跳。"""
    require_workspace_write(workspace)
    settings = _settings(request)
    project = _stable_project(session, workspace, project_id)
    shots = _shots(session, project.id)
    try:
        flow.skip_shot(session, settings, project, shots, str(shot_id))
        session.commit()
    except ApiError:
        session.rollback()
        raise
    flow.advance(
        request.app.state.session_factory, request.app.state.settings, project.id
    )
    session.expire_all()
    return _load(request, session, project)
