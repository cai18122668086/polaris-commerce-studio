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
from PIL import Image
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from . import ecom_free_plan as free_plan
from . import ecom_talk_canon as talk_canon
from . import ecom_talk_flow as talk_flow
from . import ecom_talk_script as talk_script
from . import ecom_video_cleanup as cleanup
from . import ecom_video_pipeline as pipeline
from . import ecom_video_provider as provider
from . import ecom_video_scenarios as scenarios
from . import gen_catalog
from . import gen_project_billing as project_billing
from .auth import SessionDependency, WorkspaceContext, require_workspace_write
from .config import Settings
from .ecom_video_engine import get_engine
from .ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from .ecom_video_provider import EcomVideoError
from .errors import ApiError
from .video_replica_models import VIDEO_REPLICA_MODE
from .video_studio_routes import VideoWorkspace
from .video_studio_schemas import StrictVideoModel

router = APIRouter(
    prefix="/api/v1/ecom-video/workspaces/{workspace_id}", tags=["ecom-video"]
)

# benchmark = 对标复刻；auto = 场景目录（AI 按场景规则规划）；single = 自由创作
# （一条）；
# talk = 手持讲解（口播稿 + 配音 + 4 个镜头，见 ecom_talk_routes / ecom_talk_flow）
Mode = Literal["benchmark", "auto", "single", "talk"]
Aspect = Literal["9:16", "16:9"]
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm"}
IMAGE_BYTES = 10 * 1024 * 1024
VIDEO_BYTES = 200 * 1024 * 1024
MAX_PRODUCT_IMAGES = 9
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
    # idle | waiting（接上一镜，等上一镜出片）| running | ready | failed
    video_status: str
    # running 时：queued = 在我们的队列里等并发名额，generating = 已提交给视频模型；
    # waiting 时：waiting
    video_stage: str | None = None
    voiceover: str = ""
    chain_previous: bool = False
    # 「接上一镜」开关为什么不能打开（None = 可以开；已开的总能关）
    chain_block: str | None = None
    video_file: str | None
    video_error: str | None
    # 这一次出片从用户点生成起算的时间（running / waiting 时才有）；
    # 自动重提不重置，手动重试重新算
    video_waiting_since: datetime | None = None
    # 手持讲解才有：景别（近景 / 特写 / 中景）、用途（手持展示 / 细节特写 / 使用场景）、
    # 这一镜讲哪几句（script.lines 的下标）
    scale: str | None = None
    kind: str | None = None
    lines: list[int] = []
    # 单独重做这一镜要扣的积分：重出一张首帧图、重做这一镜的视频各多少
    # （和预扣用同一套算法）。算不出来（模型已停用等）为空，页面就不写数字
    image_credits: int | None = None
    video_credits: int | None = None
    # 桌拍 / 口播稳定性 full：视频抽帧核对自动重出过一次仍不过的那句问题（片段照用）
    drift: str | None = None
    # 页面上给不给「跳过这一镜，直接合成」（稳定性项目：没生成成功或被标记的镜头）
    can_skip: bool = False


class EcomTalkUnusedImage(StrictVideoModel):
    file: str
    why: str


class EcomTalkCanon(StrictVideoModel):
    """商品定妆（桌拍 / 口播稳定性开关开着时新建的项目才有）。"""

    # 标准图文件名（上传的那张，或合成的 canon-N.*）
    standard: str
    # upload 挑中的上传图 / made 用上传图合成的白底图
    source: str
    # auto 不用确认 / pending 等用户确认（确认前不能生成）/ confirmed
    confirm: str
    # 没有合格的单件正面图时的提示（「建议补一张单件正面图」）
    hint: str = ""
    # 合成的标准图还能不能重出（最多 1 次）
    can_redo: bool = False
    # 多部件商品（盒 + 内袋）另带的部件图和部件说明
    part: str | None = None
    kit: str = ""
    # 没送进生图的图（背面、整箱多配色、外包装）和原因
    dropped: list[str] = []
    unused: list[EcomTalkUnusedImage] = []


class EcomTalkScene(StrictVideoModel):
    key: str
    name: str
    text: str
    can_change: bool


class EcomTalkLine(StrictVideoModel):
    index: int
    shot: int
    text: str
    action: str
    tag: str
    # 配音完成前为空
    start: float | None = None
    end: float | None = None
    # 共用的逐句字段（ecom_talk_lines）：讲的是哪条卖点、画面怎么配合、手做的动作
    point: str | None = None
    shows: str = ""
    op: str = ""


class EcomTalkScript(StrictVideoModel):
    category: str
    dense_text: bool
    target_seconds: int
    # 最近一次合成出来的成片实际时长（秒）；还没合成过是 None
    final_seconds: float | None = None
    chars: int
    chars_min: int
    chars_max: int
    scene: EcomTalkScene
    use_scene: str
    light: str
    hand: str
    product_word: str
    voice: str
    subtitles: bool
    # 不加配音的片子：没有口播、配音和字幕，lines 里只有画面说明（action）
    silent: bool = False
    warnings: list[str] = []
    # 桌拍带货：standard 标准版 / short 短版（能演示的卖点不到 2 条时降级）
    mode: str = ""
    # 只能讲、画面里演示不了的卖点（页面上写明）
    speak_only: list[str] = []
    # 顶部标题条的两行，和这条片子加不加标题条
    title: list[str] = []
    title_bar: bool = False
    # 成片后个别镜头上的一句提示（按镜头顺序；没有就是空串）
    shot_notes: list[str] = []
    # 「重写一版」「换场景」合计还能用几次
    rewrites_left: int = 0
    lines: list[EcomTalkLine]


class EcomTalkProduce(StrictVideoModel):
    # idle | voice | frames | videos | compose | ready | failed
    stage: str
    error: str | None = None
    # stage = failed 时是哪一步：voice | frames | videos | compose
    failed_stage: str | None = None
    # 这一次（生成、重做、换配音、改字幕）的开始时间
    started_at: datetime | None = None
    # 同一用户同时在做的项目到上限了，这一条排在后面还没开始（轮到后自动开始）
    queued: bool = False
    typical_seconds: int | None = None
    slow_seconds: int | None = None
    # 这条片子实际用掉的（最近一次合成时的合计，核成本用，页面不显示）：
    # images 出图张数、image_refused 生图被拒次数、frame_redraws 首帧核对重出张数、
    # frame_checks 看图核对次数、respoken_lines 重配句数、tempo_lines 变速句数
    usage: dict[str, int] | None = None


class EcomVideoProject(StrictVideoModel):
    id: str
    mode: Mode
    title: str
    product: dict[str, Any]
    settings: dict[str, Any]
    product_images: list[str]
    # 用户另外给的人物照、场景照、包装照（可选，``ecom_talk_refs``；
    # 旧项目和没收的功能是空的）
    person_images: list[str] = []
    scene_images: list[str] = []
    package_images: list[str] = []
    reference_video: str | None
    scenario: str | None = None
    scenario_title: str = ""
    grids: list[str] = []
    plan_status: str
    plan_error: str | None
    style: str
    notes: list[str] = []
    final_status: str
    final_file: str | None
    final_error: str | None
    shots: list[EcomVideoShot]
    # 手持讲解才有（mode = talk）：功能 id、口播稿、一键生成的进度
    feature: str | None = None
    script: EcomTalkScript | None = None
    produce: EcomTalkProduce | None = None
    # 商品定妆（稳定性开关开着时新建的桌拍 / 口播；旧项目为空）
    canon: EcomTalkCanon | None = None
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
    scenario_title: str = ""
    # 历史卡片上的一个状态：planning | planned | generating | ready | failed
    status: str = "planned"
    clips_ready: int = 0
    # status = generating 时：排在同一用户别的项目后面，还没轮到
    queued: bool = False


class EcomVideoShotUpdate(StrictVideoModel):
    role: str | None = Field(default=None, max_length=40)
    seconds: int | None = Field(default=None, ge=3, le=60)
    image_prompt: str | None = Field(default=None, max_length=1500)
    video_prompt: str | None = Field(default=None, max_length=1500)
    caption: str | None = Field(default=None, max_length=60)
    video_model: str | None = Field(default=None, max_length=60)
    voiceover: str | None = Field(default=None, max_length=300)
    chain_previous: bool | None = None


class EcomVideoSettingsUpdate(StrictVideoModel):
    video_model: str | None = Field(default=None, max_length=60)
    image_model: str | None = Field(default=None, max_length=60)
    resolution: Literal["720p", "1080p"] | None = None
    style: str | None = Field(default=None, max_length=300)


class EcomVideoPolishRequest(StrictVideoModel):
    kind: Literal["image", "video", "brief", "free"]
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
            EcomVideoProjectRecord.mode != VIDEO_REPLICA_MODE,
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
            if project.mode == "talk" and f"frame:{shot.id}" in talk_flow._RUNNING:
                # 这张首帧还在本进程里做（线路排队、被拒重发、核对后重出都会拖过这个
                # 时限）：不能判成中断，否则出好的图会被丢掉。进程重启后没人接手的，
                # 由 talk_flow 的租约重新认领
                continue
            shot.image_status, shot.image_error = (
                "failed",
                "首帧图生成被中断，请重试。"
                if project.mode == "talk"
                else "分镜图生成被中断，请重试。",
            )
            changed = True
    if changed:
        session.commit()


TALK_UNSUPPORTED = "手持讲解不支持这个操作。"


def _no_talk(project: EcomVideoProjectRecord) -> None:
    """镜头增删改、套模板、重新规划、批量出图出片、换模型：手持讲解都不开放。"""
    if project.mode == "talk":
        title = _scenario_title(project)
        raise ApiError(422, "ECOM_TALK_UNSUPPORTED", f"{title}不支持这个操作。")


def _scenario_title(project: EcomVideoProjectRecord) -> str:
    if project.mode == "single":
        return "自由创作"
    if project.mode == "talk":
        feature = (project.settings or {}).get("feature")
        return next(
            (str(f["title"]) for f in talk_flow.FEATURES if f["id"] == feature),
            talk_script.FEATURE_TITLE,
        )
    found = scenarios.get((project.settings or {}).get("scenario"))
    if found is not None:
        return found.title
    if project.mode == "benchmark":
        return "对标复刻"
    return pipeline.project_scenario(project).title  # 旧项目：按片型对应的场景


def _card_status(
    project: EcomVideoProjectRecord, shots: list[EcomVideoShotRecord]
) -> str:
    if project.plan_status in {"planning", "failed"}:
        return project.plan_status
    if project.mode == "talk":
        # 手持讲解按一键生成的阶段说话：配音中、换音色中都算生成中；
        # 配音失败算失败，不退回「待确认」
        stage, _error = talk_flow.stage_of(project, shots)
        if stage == "idle":
            return "planned"
        return stage if stage in {"ready", "failed"} else "generating"
    if project.final_status == "running" or any(
        s.image_status == "running" or s.video_status in {"running", "waiting"}
        for s in shots
    ):
        return "generating"
    if project.final_status == "ready" or (
        # 自由创作只有一段时，出片就是成片；分了段的要等拼好
        project.mode == "single"
        and len(shots) == 1
        and shots[0].video_status == "ready"
    ):
        return "ready"
    if project.final_status == "failed":
        return "failed"
    if any(s.video_status == "failed" or s.image_status == "failed" for s in shots):
        return "failed"
    return "planned"


def _response(
    project: EcomVideoProjectRecord, shots: list[EcomVideoShotRecord]
) -> EcomVideoProject:
    files = project.files or {}
    analysis = project.analysis or {}
    segments = analysis.get("segments") or []
    voiceover = analysis.get("voiceover") or {}
    chain = pipeline.chained(project)
    session = object_session(project)
    pending = [s.id for s in shots if s.video_status in {"running", "waiting"}]
    since = (
        project_billing.waiting_since(session, pending) if session is not None else {}
    )
    talk = project.mode == "talk"
    talk_shots = talk_flow.shot_extras(project) if talk else {}
    talk_script_data = talk_flow.script_of(project) if talk else {}
    # 单独重出一张首帧图要扣的积分（整个项目同一个生图模型）
    image_credits = project_billing.image_price(project)
    return EcomVideoProject(
        feature=(project.settings or {}).get("feature") if talk else None,
        script=(
            EcomTalkScript(
                **talk_script.public(talk_script_data, project.settings or {}),
                rewrites_left=max(
                    0,
                    talk_script.MAX_REWRITES
                    - int((analysis.get("script_runs") or {}).get("rewrites") or 0),
                ),
            )
            if talk_script_data.get("lines")
            else None
        ),
        produce=(
            EcomTalkProduce(**talk_flow.produce_view(project, shots)) if talk else None
        ),
        canon=(EcomTalkCanon(**canon) if talk and (canon := _canon(project)) else None),
        id=project.id,
        mode=project.mode,  # type: ignore[arg-type]
        title=project.title,
        product=project.product or {},
        settings=project.settings or {},
        product_images=list(files.get("product_images", [])),
        person_images=list(files.get("person_images", [])),
        scene_images=list(files.get("scene_images", [])),
        package_images=list(files.get("package_images", [])),
        reference_video=files.get("reference_video"),
        scenario=(project.settings or {}).get("scenario") or None,
        scenario_title=_scenario_title(project),
        grids=[str(name) for name in files.get("grids", [])],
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
                    else "waiting"
                    if shot.video_status == "waiting"
                    else None
                ),
                video_file=shot.video_file,
                video_error=shot.video_error,
                video_waiting_since=(
                    since.get(shot.id) or _utc(shot.video_started_at)
                    if shot.id in pending
                    else None
                ),
                voiceover=str(voiceover.get(shot.id) or ""),
                chain_previous=shot.id in chain and index > 0,
                chain_block=pipeline.chain_block(
                    shots, index, chain, local=_local_frames(shot.video_model)
                ),
                image_credits=image_credits,
                video_credits=_video_credits(shot),
                **talk_shots.get(shot.id, {}),
                drift=talk_flow.drift_of(project, shot) if talk else None,
                can_skip=talk and talk_flow.can_skip(project, shot),
            )
            for index, shot in enumerate(shots)
        ],
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


def _canon(project: EcomVideoProjectRecord) -> dict[str, Any] | None:
    return talk_canon.public(project.product)


def _utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def _load(
    request: Request, session: Session, project: EcomVideoProjectRecord
) -> EcomVideoProject:
    shots = _shots(session, project.id)
    _expire(session, project, shots)
    get_engine(request.app)  # 确保调度在跑（进程重启后接着处理排队的镜头）
    if any(shot.video_status == "waiting" for shot in shots):
        # 兜底：上一镜出结果和放行下一镜之间进程重启过，这里补放行
        pipeline.release_chain(
            request.app.state.session_factory, request.app.state.settings, project.id
        )
        session.expire_all()
        shots = _shots(session, project.id)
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


class EcomVideoModelCaps(StrictVideoModel):
    """登记表（合同 3）里的能力；页面只按这些判断选项能不能用，不认模型名。"""

    text_only: bool = True
    first_frame: bool = False
    last_frame: bool = False
    max_ref_images: int = 0
    max_ref_videos: int = 0
    max_ref_audios: int = 0
    audio_out: bool = False
    refs_with_frames: bool = True


class EcomVideoModelCredits(StrictVideoModel):
    base: int = 0
    per_second: int = 0
    per_item: int = 0


class EcomVideoModelOption(StrictVideoModel):
    id: str
    label: str
    note: str = ""
    seconds: list[int] = []
    resolutions: list[str] = []
    # 这个型号能出的画幅（登记表里的，且在本流程的画幅范围内）；为空 = 不限
    aspects: list[str] = []
    # 本机图片可直接作首帧（宫格裁出的分镜图、上一镜尾帧、上传的图）；
    # false 的模型只收通道托管的公网图片地址，只能用逐张出的分镜图
    local_frames: bool = False
    # 上传的图能直接作参考图交给这个模型（自由创作的参考图模式）
    local_refs: bool = False
    # 视频模型才有：来自登记表；登记表里查不到时为空，页面按「只收首帧」处理
    caps: EcomVideoModelCaps | None = None
    credits: EcomVideoModelCredits | None = None
    # 通常多久出片（秒，登记表的实测上沿）；为空时前端按 4 分钟兜底判断线路繁忙
    typical_seconds: int | None = None
    # 上线状态（登记表 + 运行时覆盖文件）：coming_soon = 列出来但灰掉写「即将上线」，
    # 不能选、提交被拒
    availability: Literal["available", "coming_soon"] = "available"
    availability_note: str = ""


class EcomVideoScenario(StrictVideoModel):
    id: str
    group: str
    group_title: str
    title: str
    summary: str
    goal: str
    voiceover: bool
    seconds: list[int]
    shots: int
    pace: str
    roles: list[str]
    placeholder: str


class EcomVideoShotTemplate(StrictVideoModel):
    id: str
    title: str
    group: str
    tip: str


class EcomVideoTemplateRequest(StrictVideoModel):
    template_id: str = Field(min_length=1, max_length=12)


class EcomVideoFeature(StrictVideoModel):
    id: str
    title: str
    summary: str = ""
    seconds: list[int] = []
    default_seconds: int
    # 时长是大约的（页面写「约 N 秒」）：成片长度由画面里的人说话快慢定
    about_seconds: bool = False
    max_images: int
    enabled: bool
    # 已合进别的功能的旧功能（手持讲解）：旧项目照常打开，左栏不显示、不能新建
    legacy: bool = False


class EcomVideoVoice(StrictVideoModel):
    id: str
    name: str
    gender: str
    # 音色目录里现成的试听文件；没有就是空，不调配音
    preview_url: str | None = None


class EcomVideoCatalog(StrictVideoModel):
    enabled: bool
    scenarios: list[EcomVideoScenario] = []
    film_types: list[EcomVideoModelOption] = []
    shot_templates: list[EcomVideoShotTemplate] = []
    video_models: list[EcomVideoModelOption]
    image_models: list[EcomVideoModelOption]
    aspects: list[str]
    max_product_images: int
    max_shots: int
    # 「电商视频」里的功能（手持讲解可用，其余即将上线）和手持讲解可选的音色
    features: list[EcomVideoFeature] = []
    voices: list[EcomVideoVoice] = []
    # 爆款复刻、无限画布是否开放（没开：左栏「即将上线」，直达地址也显示即将上线）
    reference_enabled: bool = False
    canvas_enabled: bool = False


@router.get("/catalog", response_model=EcomVideoCatalog)
def catalog(request: Request, workspace: VideoWorkspace) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    return {
        "enabled": settings.ecom_video_enabled,
        # 默认模型排第一个：创作框不选时就用它
        "video_models": [
            _video_model_option(model) for model in provider.enabled_video_models()
        ],
        "scenarios": scenarios.catalog(),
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
        "features": talk_flow.features(settings.ecom_talk_stability),
        "voices": talk_flow.voices(settings, workspace.workspace_id),
        "reference_enabled": settings.ecom_video_enabled
        and settings.ecom_reference_enabled,
        "canvas_enabled": settings.ecom_video_enabled and settings.ecom_canvas_enabled,
    }


def _video_model_option(model: provider.VideoModel) -> dict[str, Any]:
    """One video model for the create box / shot inspector.

    Seconds and resolutions are what the project flow submits with; note, caps and
    credits come from the registry (合同 3), so the page never branches on a name.
    """
    option: dict[str, Any] = {
        "id": model.id,
        "label": model.label,
        "note": model.note,
        "seconds": list(model.seconds),
        "resolutions": list(model.resolutions),
        "local_frames": model.reference == "data",
    }
    spec = gen_catalog.for_upstream("video", model.id)
    if spec is not None:
        entry = gen_catalog.public(spec)
        option.update(
            note=entry["note"] or model.note,
            aspects=[item for item in entry["aspects"] if item in provider.ASPECTS],
            caps=entry["caps"],
            credits=entry["credits"],
            typical_seconds=entry["typical_seconds"],
            local_refs=free_plan.refs_from_files(spec),
            availability=entry["availability"],
            availability_note=entry["availability_note"],
        )
    return option


def _video_credits(shot: EcomVideoShotRecord) -> int | None:
    """What redoing this shot's clip holds; None when it cannot be priced
    (its model has been switched off). Same function the hold itself uses, so
    the confirm text on the page and the charge cannot drift apart."""
    try:
        return project_billing.video_price(shot)
    except ApiError:
        return None


def _local_frames(model_id: str) -> bool:
    spec = provider.VIDEO_MODEL_IDS.get(model_id)
    return spec is not None and spec.reference == "data"


def _takes_frame(model_id: str) -> bool:
    """False for a model the registry marks as text-only (no first frame)."""
    spec = gen_catalog.for_upstream("video", model_id)
    return spec is None or spec.caps.first_frame


def _check_aspect(model_id: str, aspect: str) -> None:
    spec = gen_catalog.for_upstream("video", model_id)
    if spec is not None and spec.aspects and aspect not in spec.aspects:
        raise ApiError(
            422,
            "ECOM_VIDEO_ASPECT_UNSUPPORTED",
            f"{spec.label} 不支持 {aspect} 画幅，可选：{'、'.join(spec.aspects)}。",
        )


def _free_layout(
    spec: gen_catalog.ModelSpec,
    plan: free_plan.FreePlan,
    images: int,
    first_frame: str,
) -> tuple[str, list[bool]]:
    """自由创作怎么用图：(inputs, 每段要不要先出一张首帧图)。

    inputs：text = 不用图（没传图，或型号只按文字出片）；refs = 全部图作参考图直接
    交给视频模型；frame = 每段一张首帧。上传的图只有一张、选了「直接用这张图」、
    型号收本机图时，第一段直接用它（补边）；两张及以上的图一律先合成首帧，
    每张都用上，不只取第一张。
    """
    inputs = free_plan.inputs_for(spec, images, first_frame)
    count = len(plan.segments)
    if inputs != "frame":
        return inputs, [False] * count
    upload_first = images == 1 and first_frame == "upload" and spec.reference == "data"
    return inputs, [not (index == 0 and upload_first) for index in range(count)]


def _free_shots(
    project: EcomVideoProjectRecord,
    directory: Path,
    plan: free_plan.FreePlan,
    inputs: str,
    draws: list[bool],
) -> list[EcomVideoShotRecord]:
    """自由创作的镜头：一段一个。要出首帧的先出图，出好自动出视频；其余直接出视频。

    段与段之间不互相等：每段的首帧都按同一组参考图出（人物不会越接越走样），
    出片可以并发；全部出好后自动合成成片（见 ``pipeline.free_compose_due``）。
    """
    options = project.settings or {}
    model = str(options["video_model"])
    shots: list[EcomVideoShotRecord] = []
    auto: list[str] = []
    for segment, draw in zip(plan.segments, draws, strict=True):
        shot = EcomVideoShotRecord(
            id=str(uuid4()),
            project_id=project.id,
            position=segment.index,
            role="自由创作" if not plan.split else f"第 {segment.index + 1} 段",
            seconds=segment.seconds,
            image_prompt=(
                free_plan.frame_prompt(plan, segment)[:1500]
                if inputs == "frame"
                else ""
            ),
            video_prompt=free_plan.video_prompt(plan, segment)[:1500],
            video_model=model,
        )
        shots.append(shot)
        if inputs == "frame" and not draw:
            name = f"first-{uuid4().hex[:8]}.jpg"
            source = directory / (project.files or {})["product_images"][0]
            try:
                with Image.open(source) as image:
                    pipeline.pad_frame(image, options["aspect"]).save(
                        directory / name, "JPEG", quality=92
                    )
            except (OSError, Image.DecompressionBombError):
                raise ApiError(
                    422, "ECOM_VIDEO_IMAGE_UNREADABLE", "这张图读不出来，换一张试试。"
                ) from None
            shot.image_file, shot.image_status = name, "ready"
        if draw:
            # 先出首帧（全部参考图一起用），出好自动出视频
            shot.image_status = "running"
            shot.image_started_at = datetime.now(UTC)
            auto.append(shot.id)
        else:
            pipeline.start_clip(shot)
    project.settings = {
        **options,
        "auto_video_shots": auto,
        "free": {
            "segments": len(plan.segments),
            "total": plan.total,
            "wanted": plan.wanted,
            "source": plan.source,
            "inputs": inputs,
        },
    }
    return shots


class EcomFreePlanRequest(StrictVideoModel):
    info: str = Field(default="", max_length=1500)
    video_model: str = Field(default="", max_length=60)
    total_seconds: int = Field(default=0, ge=0, le=free_plan.MAX_TOTAL_SECONDS)
    images: int = Field(default=0, ge=0, le=MAX_PRODUCT_IMAGES)
    first_frame: Literal["upload", "generate"] = "upload"


class EcomFreeSegment(StrictVideoModel):
    index: int
    start: float
    end: float
    seconds: int
    action: str


class EcomFreePlanResponse(StrictVideoModel):
    segments: list[EcomFreeSegment]
    # 实际出片的总秒数（各段之和）与用户想要的总时长
    total_seconds: int
    wanted_seconds: float
    # 这个型号一段最长几秒（登记表）
    max_clip: int
    # timeline = 按提示词里的时间线拆；total = 按选的总时长均分；single = 一段
    source: str
    # text = 不用图；refs = 图作参考图直接给视频模型；frame = 每段先出一张首帧
    inputs: str
    frames: int
    credits: int
    global_text: str = ""
    notes: list[str] = []
    # 拆不了（太长、段数超上限）时的原因；此时其余字段是空的
    error: str | None = None


def _free_quote(
    spec: gen_catalog.ModelSpec, plan: free_plan.FreePlan, frames: int
) -> int:
    """和创建时的预扣同一套算法：每段按提交秒数计价 + 每张首帧一张图的价。"""
    image = gen_catalog.for_upstream("image", project_billing.DEFAULT_IMAGE_MODEL)
    assert image is not None
    videos = sum(
        gen_catalog.quote(spec, {"seconds": segment.seconds})
        for segment in plan.segments
    )
    return videos + frames * gen_catalog.quote(image, {"count": 1})


@router.post("/free/plan", response_model=EcomFreePlanResponse)
def free_creation_plan(
    body: EcomFreePlanRequest, workspace: VideoWorkspace
) -> EcomFreePlanResponse:
    """提交前的预览：会分几段、每段几秒、共多少秒、大约多少积分（不扣费）。"""
    model_id = body.video_model or project_billing.default_video_model()
    project_billing.check_video_model(model_id)
    spec = gen_catalog.for_upstream("video", model_id)
    assert spec is not None
    empty = EcomFreePlanResponse(
        segments=[],
        total_seconds=0,
        wanted_seconds=0,
        max_clip=free_plan.max_clip(spec),
        source="single",
        inputs=free_plan.inputs_for(spec, body.images, body.first_frame),
        frames=0,
        credits=0,
    )
    try:
        plan = free_plan.plan(spec, body.info, body.total_seconds)
    except ValueError as exc:
        return empty.model_copy(update={"error": str(exc)})
    inputs, draws = _free_layout(spec, plan, body.images, body.first_frame)
    frames = sum(draws)
    return EcomFreePlanResponse(
        segments=[
            EcomFreeSegment(
                index=item.index,
                start=item.start,
                end=item.end,
                seconds=item.seconds,
                action=item.action[:200],
            )
            for item in plan.segments
        ],
        total_seconds=plan.total,
        wanted_seconds=plan.wanted,
        max_clip=plan.max_clip,
        source=plan.source,
        inputs=inputs,
        frames=frames,
        credits=_free_quote(spec, plan, frames),
        global_text=plan.global_text[:300],
        notes=plan.notes,
    )


@router.post("/projects", response_model=EcomVideoProject)
async def create_project(
    request: Request,
    workspace: VideoWorkspace,
    session: SessionDependency,
    mode: Annotated[Mode, Form()],
    images: Annotated[list[UploadFile] | None, File()] = None,
    name: Annotated[str, Form(max_length=80)] = "",
    info: Annotated[str, Form(max_length=1500)] = "",
    extra: Annotated[str, Form(max_length=500)] = "",
    aspect: Annotated[Aspect, Form()] = "9:16",
    shot_count: Annotated[int, Form(ge=1, le=10)] = 5,
    # 单段时长（秒）：所选视频模型一次生成多长，就按多长出分镜；0 = 用模型默认
    shot_seconds: Annotated[int, Form(ge=0, le=60)] = 0,
    # 自由创作的总时长（秒）：超过模型单段上限时拆成几段再拼；
    # 0 = 一段（按 shot_seconds）
    # 提示词里写了时间线（「0-5s：…」）时以时间线为准
    total_seconds: Annotated[int, Form(ge=0, le=free_plan.MAX_TOTAL_SECONDS)] = 0,
    # 场景目录里的场景 id；旧调用方仍可只传 film_type（会换成对应场景）
    scenario: Annotated[str, Form(max_length=24)] = "",
    film_type: Annotated[str, Form(max_length=24)] = "",
    pace: Annotated[Literal["fast", "normal"] | None, Form()] = None,
    video_model: Annotated[str, Form(max_length=60)] = "",
    image_model: Annotated[str, Form(max_length=60)] = "",
    # 自由创作的首帧：upload = 只有一张图时直接用它；generate = 按描述先出一张
    # （两张及以上的图总是合成首帧，或作参考图直接交给支持参考图的模型）
    first_frame: Annotated[Literal["upload", "generate"], Form()] = "upload",
    # 声音：true = 保留模型生成的环境音；false = 镜头下载后去掉音轨（后期配乐）
    audio: Annotated[bool, Form()] = True,
    reference: Annotated[UploadFile | None, File()] = None,
) -> EcomVideoProject:
    require_workspace_write(workspace)
    settings = _settings(request)
    images = images or []
    if video_model:
        project_billing.check_video_model(video_model)
    model_id = video_model or project_billing.default_video_model()
    free: free_plan.FreePlan | None = None
    if mode == "single":
        # 自由创作是通用的视频能力：图可以不传（型号能纯文字出片时），传了就全部用上
        spec = gen_catalog.for_upstream("video", model_id)
        if spec is None:
            raise ApiError(400, "GEN_MODEL_UNKNOWN", "没有这个视频模型，请换一个。")
        if images and free_plan.inputs_for(spec, len(images), first_frame) == "text":
            raise ApiError(
                422,
                "ECOM_VIDEO_FRAME_UNSUPPORTED",
                "这个模型只按文字出片，不收图片；请去掉图片，或换一个模型。",
            )
        if not images and not spec.caps.text_only:
            raise ApiError(
                422,
                "ECOM_VIDEO_IMAGES_REQUIRED",
                f"{spec.label} 需要至少一张图，请上传图片或换一个模型。",
            )
        if len(images) > MAX_PRODUCT_IMAGES:
            raise ApiError(
                422,
                "ECOM_VIDEO_IMAGES_REQUIRED",
                f"最多 {MAX_PRODUCT_IMAGES} 张图。",
            )
        _check_aspect(model_id, aspect)
        try:
            free = free_plan.plan(spec, info, total_seconds, shot_seconds)
        except ValueError as exc:
            raise ApiError(422, "ECOM_VIDEO_FREE_TOO_LONG", str(exc)) from None
    elif not 1 <= len(images) <= MAX_PRODUCT_IMAGES:
        raise ApiError(
            422,
            "ECOM_VIDEO_IMAGES_REQUIRED",
            f"请上传 1–{MAX_PRODUCT_IMAGES} 张商品图。",
        )
    if mode == "benchmark" and reference is None:
        raise ApiError(422, "ECOM_VIDEO_REFERENCE_REQUIRED", "请上传对标视频。")
    if mode == "single" and not info.strip():
        raise ApiError(422, "ECOM_VIDEO_DESCRIPTION_REQUIRED", "写一句想要的画面。")
    if scenario and scenarios.get(scenario) is None:
        raise ApiError(422, "ECOM_VIDEO_SCENARIO_UNKNOWN", "没有这个场景。")
    if image_model and image_model not in dict(provider.IMAGE_MODELS):
        raise ApiError(422, "ECOM_VIDEO_MODEL_UNKNOWN", "这个生图模型暂不可用。")
    chosen = (
        None
        if mode == "single"
        else scenarios.get(scenario)
        or scenarios.from_legacy(film_type)
        or (scenarios.resolve(None) if mode == "auto" else None)
    )
    project_id = str(uuid4())
    directory = pipeline.project_dir(settings, project_id)
    directory.mkdir(parents=True)
    try:
        names: list[str] = []
        for index, upload in enumerate(images):
            suffix = Path(upload.filename or "").suffix.lower()
            noun = "图片" if mode == "single" else "商品图"
            if suffix not in IMAGE_SUFFIXES:
                raise ApiError(
                    422, "ECOM_VIDEO_IMAGE_TYPE", f"{noun}只支持 JPG、PNG、WebP。"
                )
            target = directory / f"product-{index + 1}{suffix}"
            await _store(upload, target, IMAGE_BYTES, f"单张{noun}最大 10 MB。")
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
        # 自由创作保留换行：时间线（「0-5s：…」）一行一个节拍，页面回看时照原样显示
        description = info.strip()
        if mode == "single":
            title = clean_name or " ".join(description.split())[:24] or "自由创作"
        elif chosen is not None:
            title = clean_name or description[:24] or f"{chosen.title}视频"
        else:
            title = clean_name or "对标复刻视频"
        project = EcomVideoProjectRecord(
            id=project_id,
            workspace_id=workspace.workspace_id,
            owner_user_id=workspace.principal.user_id,
            mode=mode,
            title=title[:120],
            product={"name": clean_name, "info": description, "extra": extra.strip()},
            settings={
                "aspect": aspect,
                "shot_count": len(free.segments) if free else shot_count,
                "shot_seconds": shot_seconds,
                "pace": pace or (chosen.pace if chosen else "normal"),
                "scenario": chosen.id if chosen else "",
                "film_type": (chosen.legacy or "") if chosen else "",
                "video_model": model_id,
                "image_model": image_model or provider.IMAGE_MODELS[0][0],
                "resolution": "720p",
                "chain": [],
                "audio": audio,
            },
            files=files,
            plan_status="planned" if mode == "single" else "planning",
            plan_started_at=datetime.now(UTC),
        )
        shots: list[EcomVideoShotRecord] = []
        if free is not None:
            spec = gen_catalog.for_upstream("video", model_id)
            assert spec is not None
            inputs, draws = _free_layout(spec, free, len(names), first_frame)
            shots = _free_shots(project, directory, free, inputs, draws)
            # 积分：自由创作一次扣好全部段的首帧（需要出时）和视频，按段结算、失败的段
            # 退回；不足 402，什么都不建
            project_billing.hold(
                session,
                project,
                images=[shot for shot in shots if shot.image_status == "running"],
                videos=shots,
            )
        session.add(project)
        session.add_all(shots)
        session.commit()
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    engine = get_engine(request.app)
    if mode != "single":
        engine.submit_job(
            pipeline.run_plan, request.app.state.session_factory, settings, project_id
        )
    else:
        for shot in shots:
            if shot.image_status == "running":
                engine.submit_job(
                    pipeline.run_image,
                    request.app.state.session_factory,
                    settings,
                    shot.id,
                )
    return _response(project, shots)


@router.get("/projects", response_model=list[EcomVideoProjectSummary])
def list_projects(
    workspace: VideoWorkspace, session: SessionDependency
) -> list[EcomVideoProjectSummary]:
    rows = session.scalars(
        select(EcomVideoProjectRecord)
        .where(
            EcomVideoProjectRecord.workspace_id == workspace.workspace_id,
            EcomVideoProjectRecord.owner_user_id == workspace.principal.user_id,
            EcomVideoProjectRecord.mode != VIDEO_REPLICA_MODE,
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
                scenario_title=_scenario_title(row),
                status=_card_status(row, shots),
                clips_ready=sum(1 for s in shots if s.video_status == "ready"),
                queued=row.mode == "talk"
                and talk_flow.queued_of(row, talk_flow.stage_of(row, shots)[0]),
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
    shots = _shots(session, project.id)
    project_billing.settle_ready_videos(session, shots)  # 被标记、没跳过的片段照收
    project_billing.release_shots(session, [shot.id for shot in shots])
    if project.mode == "talk":
        project_billing.release_voice(session, project.id)  # 不等兜底扫描
    for shot in shots:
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
    _no_talk(project)
    options = dict(project.settings or {})
    if body.video_model is not None:
        project_billing.check_video_model(body.video_model)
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
    _no_talk(project)
    shots = _shots(session, project.id)
    _expire(session, project, shots)
    if project.plan_status == "planning":
        raise ApiError(409, "ECOM_VIDEO_BUSY", "正在规划分镜，请稍等。")
    if project.mode == "single":
        raise ApiError(
            422, "ECOM_VIDEO_SINGLE_NO_PLAN", "自由创作只有一个镜头，不需要规划。"
        )
    if any(
        "running" in (s.image_status, s.video_status) or s.video_status == "waiting"
        for s in shots
    ):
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
    _no_talk(project)
    shot = _own_shot(session, project, shot_id)
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if "video_model" in changes:
        project_billing.check_video_model(changes["video_model"])
    if "voiceover" in changes:
        lines = dict((project.analysis or {}).get("voiceover") or {})
        lines[shot.id] = changes.pop("voiceover").strip()
        project.analysis = {**(project.analysis or {}), "voiceover": lines}
    if "chain_previous" in changes:
        _set_chain(session, project, shot, changes.pop("chain_previous"))
    for field, value in changes.items():
        setattr(shot, field, value.strip() if isinstance(value, str) else value)
    session.commit()
    return _load(request, session, project)


def _set_chain(
    session: Session,
    project: EcomVideoProjectRecord,
    shot: EcomVideoShotRecord,
    on: bool,
) -> None:
    if shot.video_status in {"running", "waiting"}:
        raise ApiError(409, "ECOM_VIDEO_BUSY", "这个镜头还在生成，完成后再改。")
    shots = _shots(session, project.id)
    chain = pipeline.chained(project)
    index = next((i for i, item in enumerate(shots) if item.id == shot.id), -1)
    block = (
        pipeline.chain_block(shots, index, chain, local=_local_frames(shot.video_model))
        if on and index >= 0
        else None
    )
    if on and (index <= 0 or block == pipeline.CHAIN_FIRST):
        raise ApiError(422, "ECOM_VIDEO_CHAIN_FIRST", pipeline.CHAIN_FIRST)
    if block == pipeline.CHAIN_UNSUPPORTED:
        raise ApiError(422, "ECOM_VIDEO_CHAIN_UNSUPPORTED", block)
    if block is not None:
        raise ApiError(422, "ECOM_VIDEO_CHAIN_BLOCKED", block)
    chain = chain | {shot.id} if on else chain - {shot.id}
    project.settings = {**(project.settings or {}), "chain": sorted(chain)}


@router.post("/projects/{project_id}/shots", response_model=EcomVideoProject)
def add_shot(
    request: Request,
    project_id: UUID,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> EcomVideoProject:
    require_workspace_write(workspace)
    project = _own_project(session, workspace, project_id)
    _no_talk(project)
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
            or project_billing.default_video_model(),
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
    _no_talk(project)
    shot = _own_shot(session, project, shot_id)
    if "running" in (shot.image_status, shot.video_status) or (
        shot.video_status == "waiting"
    ):
        raise ApiError(409, "ECOM_VIDEO_BUSY", "这个镜头还在生成，完成后再删除。")
    project_billing.release_shots(session, [shot.id])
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
    _no_talk(project)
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
    if body.project_id is not None and project.mode == "single":
        # 自由创作不是电商功能：背景只给用户自己写的整段描述，不说「商品」「卖点」
        info = str(product.get("info") or "")
        context = f"整段视频的描述：{info}" if info else ""
    elif body.project_id is not None:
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
    cleanup.require_intact(project)
    if project.mode == "talk":
        # 手持讲解的「重出画面」：首帧走它自己的出图函数（带第 1 镜做参考），
        # 之后这一镜的视频和成片自动重做
        try:
            talk_flow.redo_frame(
                session, project, _shots(session, project.id), shot, settings
            )
            session.commit()
        except ApiError:
            session.rollback()
            raise
        talk_flow.advance(request.app.state.session_factory, settings, project.id)
        session.expire_all()
        return _load(request, session, project)
    if shot.image_status == "running":
        raise ApiError(409, "ECOM_VIDEO_BUSY", "这张分镜图正在生成。")
    if not shot.image_prompt.strip():
        raise ApiError(422, "ECOM_VIDEO_PROMPT_REQUIRED", "请先写这一镜的画面描述。")
    project_billing.hold(session, project, images=[shot])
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
    """Storyboard images for every shot that has a prompt and no image yet.

    Shots whose video model takes a local first frame come out of 2×2 grids (one
    image call per four shots, same person / outfit / set in every cell); shots
    on models that need the channel-hosted picture are drawn one by one.
    """
    require_workspace_write(workspace)
    settings = _settings(request)
    project = _own_project(session, workspace, project_id)
    cleanup.require_intact(project)
    _no_talk(project)
    chain = pipeline.chained(project)
    pending = [
        shot
        for shot in _shots(session, project.id)
        if shot.image_status in {"idle", "failed"}
        and shot.image_prompt.strip()
        # 接上一镜的镜头首帧取自上一镜尾帧，不用出分镜图
        and not (shot.id in chain and shot.position > 0)
    ]
    project_billing.hold(session, project, images=pending)
    for shot in pending:
        shot.image_status, shot.image_error = "running", None
        shot.image_started_at = datetime.now(UTC)
    session.commit()
    grid = [shot.id for shot in pending if _local_frames(shot.video_model)]
    if len(grid) >= 2:
        get_engine(request.app).submit_job(
            pipeline.run_grid,
            request.app.state.session_factory,
            settings,
            project.id,
            grid,
        )
    else:
        grid = []
    for shot in pending:
        if shot.id not in grid:
            _start_image(request, settings, shot)
    session.commit()
    return _load(request, session, project)


def _check_video(project: EcomVideoProjectRecord, shot: EcomVideoShotRecord) -> None:
    if not shot.video_prompt.strip():
        raise ApiError(422, "ECOM_VIDEO_PROMPT_REQUIRED", "请先写这一镜的镜头运动。")
    if not shot.image_file and not _takes_frame(shot.video_model):
        return  # 只按文字出片的型号：没有首帧也能出
    if (
        project.mode == "single"
        and not shot.image_file
        and pipeline.free_inputs(project) in {"text", "refs"}
    ):
        return  # 自由创作没传图（纯文字）或图作参考图：本来就不用首帧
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
    settings = _settings(request)
    project = _own_project(session, workspace, project_id)
    shot = _own_shot(session, project, shot_id)
    cleanup.require_intact(project)
    if shot.video_status in {"running", "waiting"}:
        raise ApiError(409, "ECOM_VIDEO_BUSY", "这个镜头正在生成。")
    shots = _shots(session, project.id)
    previous = _previous(shots, shot)
    if previous is not None and shot.id in pipeline.chained(project):
        if not shot.video_prompt.strip():
            raise ApiError(
                422, "ECOM_VIDEO_PROMPT_REQUIRED", "请先写这一镜的镜头运动。"
            )
        if previous.video_status not in {"ready", "running", "waiting"}:
            raise ApiError(
                422,
                "ECOM_VIDEO_CHAIN_PREVIOUS",
                "这一镜要接上一镜：先生成上一镜的视频。",
            )
        followers = _hold_with_followers(session, project, shots, shot)
        shot.video_status, shot.video_error = "waiting", None
        session.commit()
        pipeline.release_chain(
            request.app.state.session_factory, request.app.state.settings, project.id
        )
        session.expire_all()
        return _load(request, session, project)
    _check_video(project, shot)
    if project.mode == "talk":
        # 写状态在预扣之前，和「重出画面」一致；开了口型精修的这一镜也补扣精修
        talk_flow.redo_clip(project, session, shots.index(shot), settings)
        session.flush()
    followers = _hold_with_followers(session, project, shots, shot)
    _start_video(shot)
    session.commit()
    if followers:
        pipeline.release_chain(
            request.app.state.session_factory, request.app.state.settings, project.id
        )
        session.expire_all()
    return _load(request, session, project)  # resume_running 启动提交与轮询


FOLLOWERS_SHORT = "积分不够，这一镜没有自动接上；充值后点「生成全部视频」。"


def _broken_followers(
    project: EcomVideoProjectRecord,
    shots: list[EcomVideoShotRecord],
    shot: EcomVideoShotRecord,
) -> list[EcomVideoShotRecord]:
    """Chained shots right after ``shot`` that failed only because it failed."""
    chain = pipeline.chained(project)
    index = next(i for i, item in enumerate(shots) if item.id == shot.id)
    found: list[EcomVideoShotRecord] = []
    for item in shots[index + 1 :]:
        if (
            item.id not in chain
            or item.video_status != "failed"
            or item.video_error not in {pipeline.CHAIN_BROKEN, FOLLOWERS_SHORT}
            or not item.video_prompt.strip()
        ):
            break
        found.append(item)
    return found


def _hold_with_followers(
    session: Session,
    project: EcomVideoProjectRecord,
    shots: list[EcomVideoShotRecord],
    shot: EcomVideoShotRecord,
) -> list[EcomVideoShotRecord]:
    """Hold this shot's clip, and bring back the chained shots it broke.

    The followers go back to ``waiting`` (each with its own hold) and pick up
    the new tail frame once this shot is ready. If the credits cover only this
    shot, it still starts; the followers stay failed with a note saying so.
    Raises 402 only when this shot alone cannot be paid for.
    """
    followers = _broken_followers(project, shots, shot)
    if followers:
        try:
            with session.begin_nested():
                project_billing.hold(session, project, videos=[shot, *followers])
        except ApiError:
            followers_ok = False
        else:
            followers_ok = True
        if followers_ok:
            for item in followers:
                item.video_status, item.video_error = "waiting", None
            return followers
    project_billing.hold(session, project, videos=[shot])
    for item in followers:
        item.video_error = FOLLOWERS_SHORT
    return []


def _previous(
    shots: list[EcomVideoShotRecord], shot: EcomVideoShotRecord
) -> EcomVideoShotRecord | None:
    index = next(i for i, item in enumerate(shots) if item.id == shot.id)
    return shots[index - 1] if index > 0 else None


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
    cleanup.require_intact(project)
    _no_talk(project)
    chain = pipeline.chained(project)
    shots = _shots(session, project.id)
    started = 0
    waiting = False
    chosen: list[EcomVideoShotRecord] = []
    for index, shot in enumerate(shots):
        if shot.video_status not in {"idle", "failed"} or not shot.video_prompt.strip():
            continue
        if index > 0 and shot.id in chain:
            # 上一镜这一轮会出片（或已出片）才排上；否则这一镜接不上，先不动
            if shots[index - 1].video_status in {"ready", "running", "waiting"}:
                shot.video_status, shot.video_error = "waiting", None
                started += 1
                waiting = True
                chosen.append(shot)
            continue
        if shot.image_status == "ready" and shot.image_file:
            _start_video(shot)
            started += 1
            chosen.append(shot)
    if not started:
        raise ApiError(
            422, "ECOM_VIDEO_NOTHING_TO_DO", "没有可生成的镜头：先生成分镜图。"
        )
    project_billing.hold(session, project, videos=chosen)
    session.commit()
    if waiting:
        pipeline.release_chain(
            request.app.state.session_factory, request.app.state.settings, project.id
        )
        session.expire_all()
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
    cleanup.require_intact(project)
    _expire(session, project, shots)
    if project.final_status == "running":
        raise ApiError(409, "ECOM_VIDEO_BUSY", "成片正在合成。")
    if project.mode == "talk":
        # 手持讲解：带配音和字幕的合成，由编排发起
        talk_flow.recompose(project, shots)
        session.commit()
        talk_flow.advance(request.app.state.session_factory, settings, project.id)
        session.expire_all()
        return _load(request, session, project)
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
