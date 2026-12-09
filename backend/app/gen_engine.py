"""生成任务调度：照 ``ecom_video_engine`` 的做法，对象换成 ``gen_jobs``。

Everything is driven from the database, so nothing is lost on restart and
several API processes can share the work:

* each tick (3 s) leases due rows with a conditional UPDATE, so two processes
  never submit, poll or download the same job;
* ``queued`` jobs start while fewer than the kind's limit are ``running``
  (video: ``ecom_video_max_concurrent``; image/audio: ``IMAGE_CONCURRENCY``);
* a running video job is polled about every 10 s (``lease_until`` doubles as
  "next poll due"), downloaded once done, and turned into an asset;
* image and audio jobs run in one blocking step under a long lease; text jobs
  run synchronously in the request (``run_text``);
* the final status, the output assets and the credit settle/release are
  written in one transaction, conditional on the job still being the run we
  worked on (a cancel in between wins and nothing is charged).

No database session is held across a provider call.
"""

from __future__ import annotations

import io
import logging
import re
import shutil
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from PIL import Image
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from . import gen_assets as files
from . import gen_billing as billing
from . import gen_provider as provider
from . import gen_retry
from .config import Settings
from .ecom_video_models import EcomVideoShotRecord
from .ecom_video_provider import EcomVideoError
from .gen_catalog import MODEL_IDS, ROLE_ASSET_KIND, ModelSpec, quote
from .gen_models import GenAssetRecord, GenJobRecord
from .services import new_id

logger = logging.getLogger(__name__)

TICK_SECONDS = 3.0
POLL_EVERY = timedelta(seconds=10)
STEP_LEASE = timedelta(seconds=150)  # 一次提交或查询最多占用这么久
DOWNLOAD_LEASE = timedelta(minutes=12)
DOWNLOAD_RETRY = timedelta(seconds=60)
IMAGE_LEASE_EACH = timedelta(minutes=6)
TEXT_LEASE = timedelta(minutes=5)
AUDIO_LEASE = timedelta(minutes=3)
MAX_DOWNLOAD_ATTEMPTS = 4
MAX_RERUNS = 2  # 图片/音频步骤被进程重启打断后最多再跑几次
IMAGE_CONCURRENCY = 8
BATCH = 400
DEFAULT_SYSTEM = (
    "你是视频创作助手。按用户要求直接给出结果，用中文，不要寒暄，不要解释你在做什么。"
)


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value


_REF = re.compile(r"@(图|视频|音频)(\d+)")


def compose_prompt(prompt: str, inputs: list[dict[str, Any]]) -> str:
    """Upstream text nodes first, then the prompt; ``@图1`` → ``参考图1``."""
    texts = [
        str(item.get("text") or "").strip()
        for item in inputs
        if item.get("role") == "text"
    ]
    joined = "\n".join(part for part in [*texts, prompt.strip()] if part)
    return _REF.sub(r"参考\1\2", joined)


def lease_for(kind: str, count: int = 1) -> timedelta:
    if kind == "image":
        return IMAGE_LEASE_EACH * max(1, count) + timedelta(seconds=60)
    if kind == "audio":
        return AUDIO_LEASE
    if kind == "text":
        return TEXT_LEASE
    return STEP_LEASE


class InputMissing(EcomVideoError):
    def __init__(self) -> None:
        super().__init__("GEN_INPUT_MISSING", "引用的素材已被删除，请重新选择后再试。")


class GenEngine:
    def __init__(self, factory: sessionmaker[Session], settings: Settings):
        self.factory = factory
        self.settings = settings
        # 视频提交 / 查询 / 下载（短调用）
        self.net = ThreadPoolExecutor(max_workers=16, thread_name_prefix="gen-net")
        # 图片 / 音频（一次调用几分钟，单独的池，不挤占视频轮询）
        self.slow = ThreadPoolExecutor(
            max_workers=IMAGE_CONCURRENCY, thread_name_prefix="gen-slow"
        )
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._loop, name="gen-engine", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self.net.shutdown(wait=False, cancel_futures=True)
        self.slow.shutdown(wait=False, cancel_futures=True)

    def wake(self) -> None:
        """Run the next tick now (a job was just created)."""
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(TICK_SECONDS)
            self._wake.clear()
            if self._stop.is_set():
                return
            try:
                self.tick()
            except Exception:
                logger.exception("gen engine tick failed")

    @staticmethod
    def _guard(job: Callable[..., None], *args: Any) -> None:
        try:
            job(*args)
        except Exception:
            logger.exception("gen job step crashed")

    # ------------------------------------------------------------ scheduling

    def limits(self) -> dict[str, int]:
        return {
            "video": self.settings.ecom_video_max_concurrent,
            "image": IMAGE_CONCURRENCY,
            "audio": IMAGE_CONCURRENCY,
        }

    def tick(self, *, dispatch: bool = True) -> list[tuple[str, str]]:
        """Lease due jobs; hand them to the pools (or return them, for tests)."""
        now = _now()
        job = GenJobRecord
        stale_text: list[str] = []
        leased: list[tuple[str, str]] = []
        with self.factory() as session:
            running = {
                kind: int(count)
                for kind, count in session.execute(
                    select(job.kind, func.count())
                    .where(job.status == "running")
                    .group_by(job.kind)
                ).all()
            }
            free = {
                kind: limit - running.get(kind, 0)
                for kind, limit in self.limits().items()
            }
            # 通道同时在途的上限是整个站共用的：项目镜头（电商三功能）也算在内
            free["video"] -= int(
                session.scalar(
                    select(func.count())
                    .select_from(EcomVideoShotRecord)
                    .where(
                        EcomVideoShotRecord.video_status == "running",
                        EcomVideoShotRecord.video_task_id.is_not(None),
                    )
                )
                or 0
            )
            due = session.execute(
                select(job.id, job.kind, job.status, job.params)
                .where(
                    job.status.in_(("queued", "running")),
                    or_(job.lease_until.is_(None), job.lease_until < now),
                )
                .order_by(job.created_at, job.id)
                .limit(BATCH)
            ).all()
            for job_id, kind, status, params in cast(Any, due):
                if kind == "text":
                    if status == "running":
                        stale_text.append(job_id)  # 进程在同步调用中途退出
                    continue
                lease = now + lease_for(kind, int((params or {}).get("count") or 1))
                if status == "queued":
                    if free.get(kind, 0) <= 0:
                        continue  # 留在队列里，下一轮再看
                    values: dict[str, Any] = {
                        "status": "running",
                        "stage": "submitting" if kind == "video" else "generating",
                        "started_at": now,
                        "lease_until": lease,
                    }
                else:
                    values = {"lease_until": lease}
                    if kind != "video":
                        values["attempts"] = job.attempts + 1
                claimed = session.execute(
                    update(job)
                    .where(
                        job.id == job_id,
                        job.status == status,
                        or_(job.lease_until.is_(None), job.lease_until < now),
                    )
                    .values(**values)
                    .execution_options(synchronize_session=False)
                )
                if claimed.rowcount == 1:  # type: ignore[attr-defined]
                    leased.append((job_id, kind))
                    if status == "queued":
                        free[kind] -= 1
            session.commit()
        for job_id in stale_text:
            self._finish(
                job_id,
                None,
                status="failed",
                error_code="GEN_INTERRUPTED",
                error="生成被中断，积分已退回，请重试。",
            )
        if dispatch:
            for job_id, kind in leased:
                pool = self.net if kind == "video" else self.slow
                pool.submit(self._guard, self.step, job_id)
        return leased

    def step(self, job_id: str) -> None:
        with self.factory() as session:
            kind = session.scalar(
                select(GenJobRecord.kind).where(GenJobRecord.id == job_id)
            )
        if kind == "video":
            self.step_video(job_id)
        elif kind == "image":
            self.step_image(job_id)
        elif kind == "audio":
            self.step_audio(job_id)

    # ------------------------------------------------------------ shared

    def _inputs(
        self, session: Session, job: GenJobRecord, roles: set[str]
    ) -> list[tuple[str, GenAssetRecord]]:
        """The job's asset inputs of ``roles``, in order; a deleted one fails."""
        out: list[tuple[str, GenAssetRecord]] = []
        for item in job.inputs or []:
            role = str(item.get("role"))
            if role not in roles:
                continue
            asset = session.get(GenAssetRecord, str(item.get("asset_id")))
            if (
                asset is None
                or asset.workspace_id != job.workspace_id
                or asset.owner_user_id != job.owner_user_id
                or not asset.file
            ):
                raise InputMissing()
            out.append((role, asset))
        return out

    def _path(self, asset: GenAssetRecord) -> Path:
        assert asset.file
        return files.asset_dir(self.settings, asset.workspace_id) / asset.file

    def _write(self, job_id: str, task_id: str | None, **values: Any) -> bool:
        """Apply ``values`` only while the job is still the run we worked on."""
        job = GenJobRecord
        with self.factory() as session:
            result = session.execute(
                update(job)
                .where(
                    job.id == job_id,
                    job.status == "running",
                    job.provider_task_id.is_(None)
                    if task_id is None
                    else job.provider_task_id == task_id,
                )
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            session.commit()
            return result.rowcount == 1  # type: ignore[attr-defined]

    def _finish(
        self,
        job_id: str,
        task_id: str | None,
        *,
        status: str,
        error_code: str | None = None,
        error: str | None = None,
        assets: list[GenAssetRecord] | None = None,
        charged: int | None = None,
    ) -> bool:
        """Final status + outputs + credits in one transaction (see module doc)."""
        job = GenJobRecord
        now = _now()
        assets = assets or []
        with self.factory() as session:
            condition = [job.id == job_id, job.status == "running"]
            if task_id is not None:
                condition.append(job.provider_task_id == task_id)
            result = session.execute(
                update(job)
                .where(*condition)
                .values(
                    status=status,
                    stage=None,
                    lease_until=None,
                    finished_at=now,
                    error_code=error_code,
                    error=error,
                    outputs=[asset.id for asset in assets],
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:  # type: ignore[attr-defined]
                session.rollback()
                return False
            if status == "ready":
                session.add_all(assets)
                amount = billing.settle(session, job_id, charged)
                session.execute(
                    update(job).where(job.id == job_id).values(credits_charged=amount)
                )
            else:
                billing.release(session, job_id)
            session.commit()
        shutil.rmtree(files.work_dir(self.settings, job_id), ignore_errors=True)
        return True

    def _fail(self, job_id: str, task_id: str | None, exc: Exception) -> None:
        if isinstance(exc, EcomVideoError):
            code, message = exc.code, exc.message
        else:
            logger.exception("gen job failed job=%s", job_id, exc_info=exc)
            code, message = "GEN_INTERNAL", "生成失败，积分已退回，请重试。"
        self._finish(job_id, task_id, status="failed", error_code=code, error=message)

    def _asset(
        self,
        job: dict[str, Any],
        kind: str,
        asset_id: str,
        target: Path,
        *,
        name: str,
        public_url: str | None = None,
    ) -> GenAssetRecord:
        meta = files.media_meta(self.settings, kind, target)
        files.make_thumb(self.settings, kind, target)
        return GenAssetRecord(
            id=asset_id,
            workspace_id=job["workspace_id"],
            owner_user_id=job["owner_user_id"],
            kind=kind,
            origin="generated",
            name=name,
            file=target.name,
            public_url=public_url,
            meta=meta,
            job_id=job["id"],
        )

    @staticmethod
    def _snapshot(job: GenJobRecord) -> dict[str, Any]:
        return {
            "id": job.id,
            "workspace_id": job.workspace_id,
            "owner_user_id": job.owner_user_id,
            "model": job.model,
            "params": dict(job.params or {}),
            "inputs": list(job.inputs or []),
            "task_id": job.provider_task_id,
            "started": _aware(job.started_at) or _now(),
            "attempts": int(job.attempts or 0),
        }

    @staticmethod
    def _cleanup(*paths: Path) -> None:
        for path in paths:
            path.unlink(missing_ok=True)
            files.thumb_path(path).unlink(missing_ok=True)

    # ------------------------------------------------------------ video

    def step_video(self, job_id: str) -> None:
        """Submit a just-started job, or poll (and download) a submitted one."""
        task_id: str | None = None
        try:
            with self.factory() as session:
                row = session.get(GenJobRecord, job_id)
                if row is None or row.status != "running":
                    return
                job = self._snapshot(row)
                task_id = job["task_id"]
                given = self._inputs(session, row, set(ROLE_ASSET_KIND))
                frame, frame_url = None, None
                extras: dict[str, list[tuple[Path, str | None]]] = {}
                for role, asset in given:
                    if role == "first_frame":
                        frame, frame_url = self._path(asset), asset.public_url
                    else:
                        extras.setdefault(role, []).append(
                            (self._path(asset), asset.public_url)
                        )
            spec = MODEL_IDS[job["model"]]
            prepared = files.work_dir(self.settings, job_id) / "first-frame.jpg"
            if task_id is None:
                try:
                    self._submit(job, spec, frame, frame_url, prepared, extras)
                except provider.SubmitBusy as exc:
                    if self._auto_retry(job_id, None, kind=exc.kind):
                        return
                    if exc.kind == "gateway":
                        raise EcomVideoError(exc.code, provider.BUSY_MESSAGE) from None
                    raise
                return
            result = provider.video_result(self.settings, spec, task_id, ref=job_id)
            state = result.state
            if state == "failed":
                if result.code in provider.RETRY_CODES:
                    if self._auto_retry(job_id, task_id, kind="text_reply"):
                        return
                    raise EcomVideoError(
                        "GEN_GENERATION_FAILED",
                        "这条视频连续几次没有生成成功，积分已退回，"
                        "可以改一下描述（比如少一点人物动作）再试。",
                    )
                raise EcomVideoError(
                    "GEN_GENERATION_FAILED",
                    "这条视频没有生成成功，积分已退回，可以改一下描述再试。",
                )
            if state != "done":
                waited = (_now() - job["started"]).total_seconds()
                if waited > gen_retry.wait_limit(self.settings, spec.slow_seconds):
                    # 太久没有结果：旧任务不再理会，原样重提 1 次（等待从新任务算起）
                    if self._auto_retry(job_id, task_id, kind="timeout"):
                        return
                    raise EcomVideoError(
                        "GEN_GENERATION_TIMEOUT",
                        "视频排队太久，自动重新提交后还是没有出结果，"
                        "积分已退回，请稍后重试。",
                    )
                self._write(job_id, task_id, lease_until=_now() + POLL_EVERY)
                return
            self._download(job, spec, task_id, frame, prepared)
        except Exception as exc:
            self._fail(job_id, task_id, exc)

    def _auto_retry(self, job_id: str, task_id: str | None, *, kind: str) -> bool:
        """Resubmit the clip later, on the same hold (no new charge).

        ``kind`` and the limits and waits per kind: see ``gen_retry``. False
        once the retries on the hold are used up.
        """
        job = GenJobRecord
        with self.factory() as session:
            bumped = gen_retry.bump(
                session, job_id, owner_type=billing.OWNER_TYPE, action=None, kind=kind
            )
            if bumped is None:
                return False
            attempt, wait = bumped
            lease = _now() + wait if wait else None
            same_task = (
                job.provider_task_id.is_(None)
                if task_id is None
                else job.provider_task_id == task_id
            )
            reset = session.execute(
                update(job)
                .where(job.id == job_id, job.status == "running", same_task)
                .values(
                    provider_task_id=None,
                    stage="submitting",
                    lease_until=lease,
                    attempts=0,
                )
                .execution_options(synchronize_session=False)
            )
            if reset.rowcount != 1:  # type: ignore[attr-defined]
                session.rollback()  # 已取消：什么都不做
                return True
            session.commit()
        # 应用的 INFO 日志不输出，重提要能在日志里数得出来
        logger.warning(
            "gen video auto resubmit job=%s task=%s reason=%s attempt=%s wait=%ss",
            job_id,
            task_id,
            kind,
            attempt,
            int(wait.total_seconds()),
        )
        return True

    def _submit(
        self,
        job: dict[str, Any],
        spec: ModelSpec,
        frame: Path | None,
        frame_url: str | None,
        prepared: Path,
        extras: dict[str, list[tuple[Path, str | None]]] | None = None,
    ) -> None:
        params = job["params"]
        aspect = str(params.get("aspect") or "9:16")
        upload: Path | None = None
        url: str | None = None
        hosted = [(frame, frame_url)] if frame is not None else []
        for role, items in (extras or {}).items():
            if role == "reference_image" and spec.ref_reference not in {"", "url"}:
                continue  # 参考图另有传法（登记表 ref_reference），本机图也能用
            hosted += items
        if spec.needs_hosted_frames and any(
            not link for _, link in hosted
        ):  # 只收公网地址的模型：上传的素材没有地址，提交了也会被拒
            raise EcomVideoError(
                "GEN_REFERENCE_URL_REQUIRED",
                f"{spec.label} 只收在线图片地址：这张图没有在线地址（上传的图片，"
                "或生图主线路繁忙时由备用线路出的图），请换一张生成的图片做参考，"
                "或换一个模型。积分已退回。",
            )
        if frame is not None:
            if files.same_aspect(frame, aspect) or spec.needs_hosted_frames:
                upload, url = frame, frame_url
            else:
                # 首帧不是目标画幅时有的模型会改输出尺寸：先裁/补成目标画幅
                upload = files.fit_first_frame(frame, aspect, prepared)
        # 收 data URI 的型号在自己的通道上照旧传文件内容（provider 不看这个地址）；
        # 地址留着给通道轮换的备用线路用（无夜只收公网地址）
        new_task = provider.submit_video(
            self.settings,
            spec,
            prompt=compose_prompt(str(params.get("prompt") or ""), job["inputs"]),
            seconds=int(params.get("seconds") or spec.default_seconds or 5),
            aspect=aspect,
            resolution=str(params.get("resolution") or "720p"),
            first_frame=upload,
            first_frame_url=url,
            extras=extras,
        )
        if not self._write(
            job["id"],
            None,
            provider_task_id=new_task,
            stage="generating",
            started_at=_now(),  # 等待上限从真正提交时算起
            lease_until=_now() + POLL_EVERY,
        ):
            logger.warning("gen job %s canceled while submitting", job["id"])

    def _download(
        self,
        job: dict[str, Any],
        spec: ModelSpec,
        task_id: str,
        frame: Path | None,
        prepared: Path,
    ) -> None:
        job_id = job["id"]
        params = job["params"]
        self._write(
            job_id, task_id, stage="downloading", lease_until=_now() + DOWNLOAD_LEASE
        )
        asset_id = new_id("ast")
        directory = files.asset_dir(self.settings, job["workspace_id"])
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{asset_id}.mp4"
        try:
            provider.download_video(
                self.settings,
                spec,
                task_id,
                target,
                mock_source=prepared if prepared.is_file() else frame,
                seconds=int(params.get("seconds") or 5),
            )
        except EcomVideoError:
            attempts = job["attempts"] + 1
            if attempts >= MAX_DOWNLOAD_ATTEMPTS:
                # 任务说完成了却一直取不到视频：和文字回复式拒绝一样原样重提
                if self._auto_retry(job_id, task_id, kind="no_video"):
                    return
                raise EcomVideoError(
                    "GEN_DOWNLOAD_FAILED",
                    "视频已生成但多次下载失败，积分已退回，请重试。",
                ) from None
            # 留在 downloading，过一会儿下一轮再下
            self._write(
                job_id, task_id, attempts=attempts, lease_until=_now() + DOWNLOAD_RETRY
            )
            return
        try:
            if params.get("audio") is False and spec.caps.audio_out:
                files.strip_audio(self.settings, target)
            asset = self._asset(
                job, "video", asset_id, target, name=_title(params, "视频")
            )
        except Exception:
            self._cleanup(target)
            raise
        if not self._finish(job_id, task_id, status="ready", assets=[asset]):
            self._cleanup(target)  # 用户已取消

    # ------------------------------------------------------------ image

    def step_image(self, job_id: str) -> None:
        targets: list[Path] = []
        try:
            with self.factory() as session:
                row = session.get(GenJobRecord, job_id)
                if row is None or row.status != "running":
                    return
                job = self._snapshot(row)
                references = [
                    self._path(asset)
                    for _, asset in self._inputs(session, row, {"reference_image"})
                ]
            if job["attempts"] > MAX_RERUNS:
                raise EcomVideoError(
                    "GEN_INTERRUPTED", "生成被多次中断，积分已退回，请重试。"
                )
            spec = MODEL_IDS[job["model"]]
            params = job["params"]
            results, error = provider.generate_images(
                self.settings,
                spec,
                prompt=compose_prompt(str(params.get("prompt") or ""), job["inputs"]),
                aspect=str(params.get("aspect") or "9:16"),
                references=references,
                count=int(params.get("count") or 1),
            )
            if not results:
                raise error or EcomVideoError(
                    "GEN_IMAGE_INVALID", "图片没有生成成功，积分已退回，请重试。"
                )
            directory = files.asset_dir(self.settings, job["workspace_id"])
            directory.mkdir(parents=True, exist_ok=True)
            assets: list[GenAssetRecord] = []
            for index, (data, url) in enumerate(results):
                asset_id = new_id("ast")
                target = directory / f"{asset_id}.{_image_suffix(data)}"
                target.write_bytes(data)
                targets.append(target)
                name = _title(params, "图片") + (
                    f" {index + 1}" if len(results) > 1 else ""
                )
                assets.append(
                    self._asset(
                        job, "image", asset_id, target, name=name, public_url=url
                    )
                )
            charged = quote(spec, {**params, "count": len(results)})
            if not self._finish(
                job_id, None, status="ready", assets=assets, charged=charged
            ):
                self._cleanup(*targets)
        except Exception as exc:
            self._cleanup(*targets)
            self._fail(job_id, None, exc)

    # ------------------------------------------------------------ audio

    def step_audio(self, job_id: str) -> None:
        target: Path | None = None
        try:
            with self.factory() as session:
                row = session.get(GenJobRecord, job_id)
                if row is None or row.status != "running":
                    return
                job = self._snapshot(row)
            if not self.settings.ecom_video_mock:
                raise EcomVideoError(
                    "GEN_MODEL_DISABLED", "音频生成暂未开放，积分已退回。"
                )
            params = job["params"]
            directory = files.asset_dir(self.settings, job["workspace_id"])
            directory.mkdir(parents=True, exist_ok=True)
            asset_id = new_id("ast")
            target = directory / f"{asset_id}.wav"
            provider.mock_audio(int(params.get("seconds") or 5), target)
            asset = self._asset(
                job, "audio", asset_id, target, name=_title(params, "音频")
            )
            if not self._finish(job_id, None, status="ready", assets=[asset]):
                self._cleanup(target)
        except Exception as exc:
            if target is not None:
                self._cleanup(target)
            self._fail(job_id, None, exc)

    # ------------------------------------------------------------ text

    def run_text(self, job_id: str) -> None:
        """Synchronous text job (called from the create request)."""
        try:
            with self.factory() as session:
                row = session.get(GenJobRecord, job_id)
                if row is None or row.status != "running":
                    return
                job = self._snapshot(row)
                images = [
                    self._path(asset)
                    for _, asset in self._inputs(session, row, {"reference_image"})
                ]
            params = job["params"]
            answer = provider.chat_text(
                self.settings,
                system=str(params.get("system") or DEFAULT_SYSTEM),
                prompt=compose_prompt(str(params.get("prompt") or ""), job["inputs"]),
                images=images,
            )
            asset = GenAssetRecord(
                id=new_id("ast"),
                workspace_id=job["workspace_id"],
                owner_user_id=job["owner_user_id"],
                kind="text",
                origin="generated",
                name=_title({"prompt": answer}, "文本"),
                file=None,
                meta={"chars": len(answer)},
                job_id=job_id,
                text=answer,
            )
            self._finish(job_id, None, status="ready", assets=[asset])
        except Exception as exc:
            self._fail(job_id, None, exc)


def _title(params: dict[str, Any], fallback: str) -> str:
    text = " ".join(str(params.get("prompt") or "").split())
    return (text[:24] + ("…" if len(text) > 24 else "")) if text else fallback


def _image_suffix(data: bytes) -> str:
    try:
        with Image.open(io.BytesIO(data)) as image:
            fmt = (image.format or "PNG").lower()
    except Exception:
        return "png"
    return {"jpeg": "jpg", "png": "png", "webp": "webp"}.get(fmt, "png")


_LOCK = threading.Lock()


def get_engine(application: Any) -> GenEngine:
    """The process-wide engine; created (and started) on first use."""
    engine: GenEngine | None = getattr(application.state, "gen_engine", None)
    if engine is None:
        with _LOCK:
            engine = getattr(application.state, "gen_engine", None)
            if engine is None:
                engine = GenEngine(
                    application.state.session_factory, application.state.settings
                )
                application.state.gen_engine = engine
                engine.start()
    return engine
