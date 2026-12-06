"""项目/镜头流程接入生成底座：积分与资产（第二轮）。

The older project flow (``ecom_video_routes`` / ``_pipeline`` / ``_engine``)
keeps its own shot rows and statuses; this module only hooks into it:

* **Hold** when the user asks for work (route, same transaction that marks the
  shot running/waiting): one hold per shot and action, keyed
  ``owner_type="ecom_shot"``, ``owner_id=shot.id``, ``charge_action`` =
  ``gen_image`` | ``gen_video``. Prices come from ``gen_catalog.quote``. A
  short balance is a 402 ``GEN_CREDITS_INSUFFICIENT`` (same code and body as
  ``/gen/.../jobs``) and nothing starts.
* **Reconcile** whenever a shot's status changes (pipeline/engine hooks, same
  transaction): ready → settle, failed/idle → release, running/waiting →
  keep. A periodic ``sweep`` does the same for every live hold, so a hold
  never outlives a deleted shot or a missed hook.
* **Register** generated outputs as ``gen_assets`` (idempotent): storyboard
  images and clips get one asset per file; the final cut gets one asset per
  project that is updated in place when the cut is recomposed. Files are
  hard-linked into ``gen-assets`` (no extra disk), copied if linking fails.
* **Voice-over** (手持讲解, 第一期): one hold per project, keyed
  ``owner_type="ecom_project"``, ``owner_id=project.id``, ``gen_audio``. The
  talk flow settles it when the voice is done and releases it when the stage
  fails; ``sweep`` only cleans up after a deleted or abandoned project.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import gen_assets as files
from . import gen_billing as billing
from . import gen_retry
from .config import Settings
from .ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from .errors import ApiError
from .gen_catalog import (
    COMING_SOON_MESSAGE,
    MODEL_IDS,
    default_video,
    for_upstream,
    is_available,
    is_enabled,
    nearest_seconds,
    quote,
)
from .gen_models import GenAssetRecord
from .models import CreditReservationRecord
from .video_replica_models import REPLICA_VIDEO_MODEL, VIDEO_REPLICA_MODE

logger = logging.getLogger(__name__)

OWNER_TYPE = "ecom_shot"
PROJECT_OWNER_TYPE = "ecom_project"  # 一个项目一笔的预扣（手持讲解的配音）
IMAGE = "gen_image"
VIDEO = "gen_video"
AUDIO = "gen_audio"
VOICE_MODEL = "voice-basic"  # 配音单价登记在这一行
VOICE_CHARS_PER_SECOND = 5.4  # 按字数估配音秒数（登记表按秒计价时用）
# 配音预扣的兜底：项目不在生成中、这笔预扣又放了这么久，才由 sweep 退回
VOICE_ORPHAN_AFTER = timedelta(minutes=15)
DEFAULT_IMAGE_MODEL = "gpt-image-2"


# ------------------------------------------------------------------ models


def default_video_model() -> str:
    """The project flow's default clip model: the first one the config enables."""
    spec = default_video()
    return (spec.upstream or spec.id) if spec else ""


def video_enabled(model_id: str) -> bool:
    """Whether the project flow may use this video model (启用且不是即将上线)."""
    spec = for_upstream("video", model_id)
    return spec is not None and is_enabled(spec) and is_available(spec)


def check_video_model(model_id: str, *, stored: bool = False) -> None:
    """400 with a Chinese reason for a model the catalog does not enable.

    ``stored``: the model comes from an existing project/shot (an old project
    saved earlier, or a model switched off since), so the message asks to
    switch the shot to a model that is on.
    """
    spec = for_upstream("video", model_id)
    if spec is None:
        raise ApiError(400, "GEN_MODEL_UNKNOWN", "没有这个视频模型，请换一个。")
    if not is_enabled(spec):
        raise ApiError(
            400,
            "GEN_MODEL_DISABLED",
            f"{spec.label} 暂未开放，请把这个镜头换成已开放的模型再生成。"
            if stored
            else f"{spec.label} 暂未开放，请换一个已开放的模型。",
        )
    if not is_available(spec):
        # 即将上线：在预扣之前拒绝（video_price 也走这里），不扣积分
        raise ApiError(
            400,
            "GEN_MODEL_COMING_SOON",
            "该模型即将上线，暂不可用，请把这个镜头换成已开放的模型再生成。"
            if stored
            else COMING_SOON_MESSAGE,
        )


# ------------------------------------------------------------------ prices


def image_price(project: EcomVideoProjectRecord) -> int:
    model = str((project.settings or {}).get("image_model") or DEFAULT_IMAGE_MODEL)
    spec = for_upstream("image", model) or for_upstream("image", DEFAULT_IMAGE_MODEL)
    assert spec is not None
    return quote(spec, {"count": 1})


def video_price(shot: EcomVideoShotRecord, *, replica: bool = False) -> int:
    if not (replica and shot.video_model == REPLICA_VIDEO_MODEL):
        check_video_model(shot.video_model, stored=True)
    spec = for_upstream("video", shot.video_model)
    assert spec is not None
    seconds = int(shot.seconds or spec.default_seconds or 5)
    # 和提交用同一个取法：按实际提交的秒数计价
    return quote(spec, {"seconds": nearest_seconds(spec, seconds)})


# ------------------------------------------------------------------ hold


def hold(
    session: Session,
    project: EcomVideoProjectRecord,
    images: list[EcomVideoShotRecord] = (),  # type: ignore[assignment]
    videos: list[EcomVideoShotRecord] = (),  # type: ignore[assignment]
) -> int:
    """Reserve credits for these shots' images/clips; returns the total held.

    Call before the shots are marked running, in the request's transaction:
    a 402 leaves nothing held (the caller's session is rolled back).
    """
    wanted: list[tuple[EcomVideoShotRecord, str, int]] = []
    for shot in images:
        reconcile_shot(session, project, shot)
        wanted.append((shot, IMAGE, image_price(project)))
    for shot in videos:
        reconcile_shot(session, project, shot)
        wanted.append(
            (shot, VIDEO, video_price(shot, replica=project.mode == VIDEO_REPLICA_MODE))
        )
    total = sum(price for _, _, price in wanted)
    what = _describe(images, videos)
    spendable = billing.available(session, project.workspace_id)
    if spendable is not None and spendable < total:
        raise billing.insufficient(total, spendable, what)
    held = 0
    for shot, action, price in wanted:
        if billing.active_hold(session, shot.id, owner_type=OWNER_TYPE, action=action):
            continue  # 这一镜已经扣着（重复点击）
        try:
            reservation = billing.hold(
                session,
                project.workspace_id,
                shot.id,
                action.removeprefix("gen_"),
                price,
                owner_type=OWNER_TYPE,
                what=what,
            )
        except ApiError as exc:
            if exc.code == "GEN_CREDITS_INSUFFICIENT":
                raise billing.insufficient(total, spendable or 0, what) from None
            raise
        held += int(reservation.reserved_credits) if reservation else 0
    return held


def _describe(
    images: list[EcomVideoShotRecord], videos: list[EcomVideoShotRecord]
) -> str:
    parts = []
    if images:
        parts.append(f"{len(images)} 张分镜图" if len(images) > 1 else "分镜图")
    if videos:
        parts.append(f"{len(videos)} 段镜头视频" if len(videos) > 1 else "镜头视频")
    return "生成" + "和".join(parts) if parts else ""


# ------------------------------------------------------------------ voice-over


def voice_price(chars: int) -> int:
    """Credits for one project's voice-over, from the registry (never a constant).

    ``base`` + ``per_second`` × the estimated length of ``chars`` characters.
    """
    spec = MODEL_IDS[VOICE_MODEL]
    seconds = math.ceil(max(0, int(chars)) / VOICE_CHARS_PER_SECOND)
    return quote(spec, {"seconds": seconds})


def hold_voice(session: Session, project: EcomVideoProjectRecord, chars: int) -> int:
    """Reserve the voice-over of a talk project; returns the credits held now.

    Call in the transaction of 「生成」, next to ``hold`` for the frames and
    clips: a 402 ``GEN_CREDITS_INSUFFICIENT`` leaves nothing held once the
    caller rolls back. 0 when the project already has a live voice hold
    (repeated click) or holds are off.
    """
    price = voice_price(chars)
    if billing.active_hold(
        session, project.id, owner_type=PROJECT_OWNER_TYPE, action=AUDIO
    ):
        return 0
    reservation = billing.hold(
        session,
        project.workspace_id,
        project.id,
        AUDIO.removeprefix("gen_"),
        price,
        owner_type=PROJECT_OWNER_TYPE,
        what="配音",
    )
    return int(reservation.reserved_credits) if reservation else 0


def settle_voice(session: Session, project_id: str) -> None:
    """The voice-over is done: charge its hold. Idempotent."""
    billing.settle(session, project_id, owner_type=PROJECT_OWNER_TYPE, action=AUDIO)


def release_voice(session: Session, project_id: str) -> None:
    """The voice-over failed or the project is gone: give it back. Idempotent."""
    billing.release(session, project_id, owner_type=PROJECT_OWNER_TYPE, action=AUDIO)


def _producing(project: EcomVideoProjectRecord) -> bool:
    """手持讲解点了「生成」、还在往下做（``settings["produce"]["active"]``）。"""
    produce = (project.settings or {}).get("produce")
    return isinstance(produce, dict) and bool(produce.get("active"))


def _voice_orphaned(
    project: EcomVideoProjectRecord | None, held_at: datetime | None
) -> bool:
    """Whether ``sweep`` should give this voice hold back.

    The talk flow settles or releases the hold itself. The sweep only steps in
    when nobody will: the project was deleted, or it is not producing and the
    hold has sat there long past any voice-over (so a re-voice that briefly
    runs outside ``produce.active`` is not refunded under its feet).
    """
    if project is None:
        return True
    if _producing(project):
        return False
    if held_at is None:
        return True
    held_at = held_at if held_at.tzinfo else held_at.replace(tzinfo=UTC)
    return datetime.now(UTC) - held_at > VOICE_ORPHAN_AFTER


# ------------------------------------------------------------------ reconcile


def _image_pending(project: EcomVideoProjectRecord, shot: EcomVideoShotRecord) -> bool:
    if shot.image_status == "running":
        return True
    # 手持讲解：点「生成」时首帧就预扣了，要等配音（第 2 镜起还要等第 1 镜）才开始出
    return shot.image_status == "idle" and _producing(project)


def _video_pending(project: EcomVideoProjectRecord, shot: EcomVideoShotRecord) -> bool:
    if shot.video_status in {"running", "waiting", "reconciliation"}:
        return True
    if shot.video_status != "idle":
        return False
    # 手持讲解：视频在点「生成」时预扣，要等配音和首帧；首帧失败这一镜就不等了
    if _producing(project) and shot.image_status != "failed":
        return True
    # 自由创作：首帧出好后会自动出片，在此之前视频是 idle（每段一个标记；
    # auto_video 是只有一段时的老标记，老项目还带着）
    options = project.settings or {}
    auto = shot.id in (options.get("auto_video_shots") or []) or bool(
        options.get("auto_video")
    )
    return auto and shot.image_status == "running"


# 视频核对标记过的片段（桌拍 / 口播稳定性 full，片段旁有 ``<片段>.drift``）：12-05
# 第三轮用户定，用户点「跳过这一镜，直接合成」时这一镜的视频预扣退回。所以这类片段出好时
# 视频预扣先不结算，等用户决定：跳过 → 退回（``reconcile_shot`` 照常 release）；不跳过
# 的，预扣满 ``DRIFT_DECIDE`` 后由兜底扫描结算；删项目、重写稿子时直接结算。
# 首帧图出好时已经结算，不在此列（和失败镜头的退回规则一样）。
DRIFT_DECIDE = timedelta(hours=24)
DRIFT_SUFFIX = ".drift"


def drift_held(
    session: Session,
    settings: Settings,
    project: EcomVideoProjectRecord | None,
    shot: EcomVideoShotRecord | None,
) -> bool:
    """这一镜的视频预扣要不要先留着不结算（被视频核对标记、还在等用户决定）。"""
    if project is None or shot is None or project.mode != "talk":
        return False
    if shot.video_status != "ready" or not shot.video_file:
        return False
    mark = _project_dir(settings, project.id) / f"{shot.video_file}{DRIFT_SUFFIX}"
    if not mark.is_file():
        return False
    hold = billing.active_hold(session, shot.id, owner_type=OWNER_TYPE, action=VIDEO)
    if hold is None or hold.created_at is None:
        return False
    created = hold.created_at
    created = created if created.tzinfo else created.replace(tzinfo=UTC)
    return datetime.now(UTC) - created < DRIFT_DECIDE


def reconcile_shot(
    session: Session,
    project: EcomVideoProjectRecord | None,
    shot: EcomVideoShotRecord | None,
    *,
    shot_id: str | None = None,
    keep_video: bool = False,
) -> None:
    """Settle/release this shot's live holds from its current statuses.

    ``keep_video``: the clip is ready but flagged by the clip check and the
    user may still skip it (``drift_held``): leave its video hold as it is.
    """
    owner = shot.id if shot is not None else shot_id
    assert owner
    if shot is None or project is None:
        billing.release(session, owner, owner_type=OWNER_TYPE, action=IMAGE)
        billing.release(session, owner, owner_type=OWNER_TYPE, action=VIDEO)
        return
    if shot.image_status == "ready":
        billing.settle(session, owner, owner_type=OWNER_TYPE, action=IMAGE)
    elif not _image_pending(project, shot):
        billing.release(session, owner, owner_type=OWNER_TYPE, action=IMAGE)
    if shot.video_status == "ready":
        if not keep_video:
            billing.settle(session, owner, owner_type=OWNER_TYPE, action=VIDEO)
    elif not _video_pending(project, shot):
        billing.release(session, owner, owner_type=OWNER_TYPE, action=VIDEO)


def after_change(
    session: Session, settings: Settings, project_id: str, shot_ids: list[str]
) -> None:
    """Hook: reconcile and register these shots (call before the commit).

    Never raises into the caller: a billing hiccup must not lose a finished
    image or clip; the sweep retries.
    """
    try:
        with session.begin_nested():
            project = session.get(EcomVideoProjectRecord, project_id)
            for shot_id in shot_ids:
                shot = session.get(EcomVideoShotRecord, shot_id)
                mine = shot if shot and shot.project_id == project_id else None
                reconcile_shot(
                    session,
                    project,
                    mine,
                    shot_id=shot_id,
                    keep_video=drift_held(session, settings, project, mine),
                )
                if project is not None and shot is not None:
                    register_shot(session, settings, project, shot)
    except Exception:
        logger.exception(
            "gen project billing hook failed project=%s shots=%s", project_id, shot_ids
        )


def waiting_since(session: Session, shot_ids: list[str]) -> dict[str, datetime]:
    """When the user asked for each shot's current clip (its live hold's time).

    Automatic resubmissions keep the hold, so the time does not move; a manual
    retry is a new hold and starts over.
    """
    if not shot_ids:
        return {}
    rows = session.execute(
        select(
            CreditReservationRecord.owner_id, CreditReservationRecord.created_at
        ).where(
            CreditReservationRecord.owner_type == OWNER_TYPE,
            CreditReservationRecord.owner_id.in_(shot_ids),
            CreditReservationRecord.charge_action == VIDEO,
            CreditReservationRecord.status == "active",
        )
    ).all()
    return {
        str(owner): created if created.tzinfo else created.replace(tzinfo=UTC)
        for owner, created in rows
    }


def bump_retry(
    session: Session, shot_id: str, kind: str
) -> tuple[int, timedelta] | None:
    """One automatic resubmission of this shot's clip (see ``gen_retry``)."""
    return gen_retry.bump(
        session, shot_id, owner_type=OWNER_TYPE, action=VIDEO, kind=kind
    )


def release_shots(session: Session, shot_ids: list[str]) -> None:
    """Hook for deleted shots/projects: give back whatever they still hold."""
    for shot_id in shot_ids:
        reconcile_shot(session, None, None, shot_id=shot_id)


def settle_ready_videos(session: Session, shots: list[EcomVideoShotRecord]) -> None:
    """Before ``release_shots`` on a project's shots: a ready clip whose hold is
    still live (flagged by the clip check, the user never skipped it) was
    delivered, so it is charged, not given back. No-op for every other shot."""
    for shot in shots:
        if shot.video_status == "ready":
            billing.settle(session, shot.id, owner_type=OWNER_TYPE, action=VIDEO)


def sweep(factory: sessionmaker[Session], settings: Settings, limit: int = 200) -> int:
    """Resolve every live shot hold from its shot (crash / missed-hook safety)."""
    with factory() as session:
        owners = sorted(
            {
                str(owner)
                for owner in session.scalars(
                    select(CreditReservationRecord.owner_id)
                    .where(
                        CreditReservationRecord.owner_type == OWNER_TYPE,
                        CreditReservationRecord.status == billing.ACTIVE,
                    )
                    .limit(limit)
                )
                if owner
            }
        )
    done = 0
    for shot_id in owners:
        try:
            with factory() as session:
                shot = session.get(EcomVideoShotRecord, shot_id)
                project = (
                    session.get(EcomVideoProjectRecord, shot.project_id)
                    if shot is not None
                    else None
                )
                reconcile_shot(
                    session,
                    project,
                    shot,
                    shot_id=shot_id,
                    keep_video=drift_held(session, settings, project, shot),
                )
                session.commit()
                done += 1
        except Exception:
            logger.exception("gen project billing sweep failed shot=%s", shot_id)
    return done + _sweep_voice(factory, limit)


def _sweep_voice(factory: sessionmaker[Session], limit: int) -> int:
    """Give back voice holds nobody will resolve (see ``_voice_orphaned``)."""
    with factory() as session:
        held = [
            (str(owner), created)
            for owner, created in session.execute(
                select(
                    CreditReservationRecord.owner_id,
                    CreditReservationRecord.created_at,
                )
                .where(
                    CreditReservationRecord.owner_type == PROJECT_OWNER_TYPE,
                    CreditReservationRecord.charge_action == AUDIO,
                    CreditReservationRecord.status == billing.ACTIVE,
                )
                .limit(limit)
            )
            if owner
        ]
    done = 0
    for project_id, created in held:
        try:
            with factory() as session:
                project = session.get(EcomVideoProjectRecord, project_id)
                if _voice_orphaned(project, created):
                    release_voice(session, project_id)
                    session.commit()
                    done += 1
        except Exception:
            logger.exception("gen project billing sweep failed voice=%s", project_id)
    return done


# ------------------------------------------------------------------ assets


def _asset_id(*parts: str) -> str:
    return "ast_" + hashlib.sha1("/".join(parts).encode()).hexdigest()[:32]


def _link(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    partial.unlink(missing_ok=True)
    try:
        os.link(source, partial)
    except OSError:
        shutil.copyfile(source, partial)
    partial.replace(target)


def _register(
    session: Session,
    settings: Settings,
    project: EcomVideoProjectRecord,
    *,
    asset_id: str,
    kind: str,
    source: Path,
    name: str,
    ref: str | None,
    replace: bool = False,
) -> GenAssetRecord | None:
    """Create (or, with ``replace``, repoint) the asset for ``source``."""
    if not source.is_file():
        return None
    existing = session.get(GenAssetRecord, asset_id)
    if existing is not None and (
        not replace or (existing.meta or {}).get("source_file") == source.name
    ):
        return existing
    directory = files.asset_dir(settings, project.workspace_id)
    target = directory / f"{asset_id}{source.suffix.lower()}"
    _link(source, target)
    files.thumb_path(target).unlink(missing_ok=True)  # 成片换了，缩略图重做
    meta: dict[str, Any] = files.media_meta(settings, kind, target)
    meta["source"] = {"kind": "project", "id": project.id, "ref": ref}
    meta["source_file"] = source.name
    files.make_thumb(settings, kind, target)
    if existing is None:
        existing = GenAssetRecord(
            id=asset_id,
            workspace_id=project.workspace_id,
            owner_user_id=project.owner_user_id,
            kind=kind,
            origin="generated",
            name=name[:200],
            file=target.name,
            public_url=None,
            meta=meta,
            job_id=None,
            text=None,
        )
        session.add(existing)
    else:
        existing.file, existing.meta, existing.name = target.name, meta, name[:200]
    return existing


def _project_dir(settings: Settings, project_id: str) -> Path:
    return settings.video_media_dir / "ecom-video" / project_id


def register_shot(
    session: Session,
    settings: Settings,
    project: EcomVideoProjectRecord,
    shot: EcomVideoShotRecord,
) -> None:
    """Storyboard image (generated ones only) and clip of a ready shot."""
    directory = _project_dir(settings, project.id)
    label = shot.role or f"镜头 {shot.position + 1}"
    if (
        shot.image_status == "ready"
        and shot.image_file
        and shot.image_file.startswith("shot-")  # 不含上传的首帧、上一镜尾帧
    ):
        _register(
            session,
            settings,
            project,
            asset_id=_asset_id(project.id, shot.image_file),
            kind="image",
            source=directory / shot.image_file,
            name=f"{project.title} · {label} 分镜图",
            ref=shot.id,
        )
    if shot.video_status == "ready" and shot.video_file:
        _register(
            session,
            settings,
            project,
            asset_id=_asset_id(project.id, shot.video_file),
            kind="video",
            source=directory / shot.video_file,
            name=f"{project.title} · {label}",
            ref=shot.id,
        )


def register_final(session: Session, settings: Settings, project_id: str) -> None:
    """The project's final cut: one asset per project, repointed on recompose."""
    try:
        with session.begin_nested():
            project = session.get(EcomVideoProjectRecord, project_id)
            if (
                project is None
                or project.final_status != "ready"
                or not project.final_file
            ):
                return
            _register(
                session,
                settings,
                project,
                asset_id=_asset_id(project.id, "final"),
                kind="video",
                source=_project_dir(settings, project.id) / project.final_file,
                name=project.title or "电商视频",
                ref=None,
                replace=True,
            )
    except Exception:
        logger.exception("gen project final asset failed project=%s", project_id)
