"""电商视频生成的调度：镜头视频排队与并发上限，分镜/出图/合成的有界线程池。

Clips are driven entirely from the database, so nothing is lost on restart and
several API processes can share the work:

* a shot with ``video_status = running`` and no ``video_task_id`` is *queued*;
* each tick submits queued shots while fewer than ``ecom_video_max_concurrent``
  are at the provider, and polls the submitted ones about every 10 seconds;
* a step first takes a short lease on the row (conditional UPDATE), so two
  processes never submit or download the same shot.

No database session is held across a provider call.
"""

from __future__ import annotations

import importlib
import logging
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from . import ecom_talk_usage as talk_usage
from . import ecom_video_cleanup as cleanup
from . import ecom_video_pipeline as pipeline
from . import ecom_video_provider as provider
from . import gen_catalog, gen_provider, gen_retry
from . import gen_project_billing as project_billing
from . import video_replica_upscale as upscale
from . import video_replica_wuye as wuye
from .config import Settings
from .ecom_ref_make import noref_mark, replica_clip_problem, run_ref_compose
from .ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from .ecom_video_provider import EcomVideoError
from .gen_models import GenJobRecord
from .video_replica_models import REPLICA_VIDEO_MODEL, VIDEO_REPLICA_MODE
from .video_replica_runtime import claim_compositions

logger = logging.getLogger(__name__)

TICK_SECONDS = 3.0
POLL_EVERY = timedelta(seconds=10)
STEP_LEASE = timedelta(seconds=150)  # 一次提交或查询最多占用这么久
DOWNLOAD_LEASE = timedelta(minutes=12)
BATCH = 400
SWEEP_EVERY = 20  # 约 1 分钟
REPLICA_SUBMITTING = "__replica_submitting__"


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _kept(directory: Path, shot_id: str) -> Path:
    """抽帧核对没过、正在重出的镜头：记着原片文件名，重出失败时用它。"""
    return directory / f"drift-{shot_id[:8]}.keep"


def _drop_kept(directory: Path, shot_id: str, *, keep: str) -> None:
    """重出的片子回来了（不管核对过没过）：原片和它的标记都不要了。"""
    kept = _kept(directory, shot_id)
    if not kept.is_file():
        return
    name = kept.read_text(encoding="utf-8").strip()
    kept.unlink(missing_ok=True)
    if name and name != keep:
        (directory / name).unlink(missing_ok=True)
        (directory / f"{name}.drift").unlink(missing_ok=True)


class EcomVideoEngine:
    def __init__(self, factory: sessionmaker[Session], settings: Settings):
        self.factory = factory
        self.settings = settings
        # 分镜规划 / 分镜图 / 合成：有界，超出的在池里排队
        self.jobs = ThreadPoolExecutor(
            max_workers=settings.ecom_video_job_workers,
            thread_name_prefix="ecom-video-job",
        )
        # 视频提交 / 查询 / 下载
        self.net = ThreadPoolExecutor(
            max_workers=16, thread_name_prefix="ecom-video-net"
        )
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._upscale: Future[None] | None = None
        # 视频核对大变要重出时：查重出上限和记下这次重出连在一起做，几镜同时没过
        # 也不会一起挤过上限
        self._redo_lock = threading.Lock()
        # 成片文件保留与清理（默认关），按自己的间隔在兜底扫描时执行
        self.cleanup = cleanup.Scheduler(settings)

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._loop, name="ecom-video-engine", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.jobs.shutdown(wait=False, cancel_futures=True)
        self.net.shutdown(wait=False, cancel_futures=True)

    def submit_job(self, job: Callable[..., None], *args: Any) -> None:
        self.jobs.submit(self._guard, job, *args)

    @staticmethod
    def _guard(job: Callable[..., None], *args: Any) -> None:
        try:
            job(*args)
        except Exception:
            logger.exception("ecom video job crashed")

    def _loop(self) -> None:
        ticks = 0
        while not self._stop.wait(TICK_SECONDS):
            try:
                self.tick()
                if (
                    self.settings.video_replica_renderful_api_key_file is not None
                    or self.settings.video_replica_renderful_api_key.get_secret_value()
                ) and (self._upscale is None or self._upscale.done()):
                    self._upscale = self.net.submit(
                        self._guard, upscale.run_due, self.factory, self.settings
                    )
            except Exception:
                logger.exception("ecom video engine tick failed")
            ticks += 1
            if ticks % SWEEP_EVERY == 0:
                # 积分兜底：镜头删了、钩子漏了的预扣，按镜头当前状态结算或退回
                project_billing.sweep(self.factory, self.settings)
                # 手持讲解：进程重启后没人接手的项目，由编排接着往下做
                self._talk_flow("sweep")
                self._compose_replicas()
                self.cleanup.tick(self.factory)

    def _compose_replicas(self, version_id: str | None = None) -> None:
        for claimed in claim_compositions(self.factory, version_id):
            self.submit_job(run_ref_compose, self.factory, self.settings, claimed)

    def _talk_flow(self, name: str, *args: Any) -> Any:
        """Call ``ecom_talk_flow.advance`` / ``sweep`` / ``clip_problem`` (E3's
        orchestration); returns what it returns (None when it failed).

        Imported late and fully guarded: that module may not be deployed yet,
        and whatever goes wrong in it must never reach the clips of other
        projects.
        """
        module = f"{__package__}.ecom_talk_flow"
        try:
            flow = importlib.import_module(module)
        except ModuleNotFoundError as exc:
            if exc.name != module:  # 模块在，是它自己引用的东西缺了
                logger.exception("ecom talk flow could not be imported")
            return None  # 编排还没合入：引擎照常工作
        except Exception:
            logger.exception("ecom talk flow could not be imported")
            return None
        try:
            return getattr(flow, name)(self.factory, self.settings, *args)
        except Exception:
            logger.exception("ecom talk flow %s%s failed", name, args)
            return None

    # ------------------------------------------------------------ scheduling

    def tick(self) -> int:
        """Lease due shots and hand them to the network pool; returns how many."""
        now = _now()
        shot = EcomVideoShotRecord
        with self.factory() as session:
            at_provider = session.scalar(
                select(func.count())
                .select_from(shot)
                .where(shot.video_status == "running", shot.video_task_id.is_not(None))
            )
            due = session.execute(
                select(shot.id, shot.video_task_id)
                .where(
                    shot.video_status == "running",
                    or_(shot.video_lease_until.is_(None), shot.video_lease_until < now),
                )
                .order_by(shot.video_started_at, shot.id)
                .limit(BATCH)
            ).all()
            # 通道同时在途的上限是整个站共用的：自由创作、画布的视频任务也算在内
            elsewhere = session.scalar(
                select(func.count())
                .select_from(GenJobRecord)
                .where(
                    GenJobRecord.kind == "video",
                    GenJobRecord.status == "running",
                    GenJobRecord.provider_task_id.is_not(None),
                )
            )
            free = (
                self.settings.ecom_video_max_concurrent
                - int(at_provider or 0)
                - int(elsewhere or 0)
            )
            leased: list[str] = []
            for shot_id, task_id in due:
                if task_id is None:
                    if free <= 0:
                        continue  # 留在队列里，下一轮再看
                    free -= 1
                claimed = session.execute(
                    update(shot)
                    .where(
                        shot.id == shot_id,
                        shot.video_status == "running",
                        or_(
                            shot.video_lease_until.is_(None),
                            shot.video_lease_until < now,
                        ),
                    )
                    .values(video_lease_until=now + STEP_LEASE)
                    .execution_options(synchronize_session=False)
                )
                if claimed.rowcount == 1:  # type: ignore[attr-defined]
                    leased.append(shot_id)
            session.commit()
        for shot_id in leased:
            self.net.submit(self._guard, self.step, shot_id)
        return len(leased)

    # ------------------------------------------------------------ one step

    def step(self, shot_id: str) -> None:
        """Submit a queued shot, or poll (and download) a submitted one."""
        with self.factory() as session:
            shot = session.get(EcomVideoShotRecord, shot_id)
            if shot is None or shot.video_status != "running":
                return
            project = session.get(EcomVideoProjectRecord, shot.project_id)
            if project is None:
                return
            directory = pipeline.project_dir(self.settings, project.id)
            project_id = project.id
            talk = project.mode == "talk"
            replica = project.mode == VIDEO_REPLICA_MODE
            use_wuye = replica and shot.video_model == REPLICA_VIDEO_MODEL
            usage_dir = directory if talk else None
            options = dict(project.settings or {})
            task_id = shot.video_task_id
            shot_seconds = int(shot.seconds)
            started = _aware(shot.video_started_at or _now())
            image = directory / shot.image_file if shot.image_file else None
            snapshot = {
                "model": shot.video_model,
                "prompt": pipeline.clip_prompt(project, shot),
                "seconds": shot.seconds,
                "aspect": options.get("aspect", "9:16"),
                "resolution": options.get("resolution", "720p"),
                # 按角色传参：首帧；自由创作的参考图模式把上传的图全部作参考图
                "first_frame": (image, shot.image_url) if image else None,
                "reference_images": [
                    (directory / name, None)
                    for name in pipeline.free_reference_names(project)
                ],
            }
        try:
            if replica and task_id == REPLICA_SUBMITTING:
                self._reconcile_replica_submit(shot_id)
                return
            settings = (
                wuye.video_settings(self.settings, task_id=task_id)
                if use_wuye
                else self.settings
            )
            if task_id is None:
                if replica and not use_wuye:
                    raise EcomVideoError("REPLICA_MODEL_CHANGED", wuye.REPLAN_MESSAGE)
                # 型号没有这个时长时取最近一档（计价本来就按这一档）；实际提交的
                # 秒数写回镜头，后面的合成、配音都按它算
                length = provider.submit_seconds(str(snapshot["model"]), shot_seconds)
                if length != shot_seconds:
                    logger.warning(
                        "ecom video shot=%s asked %ss, submitting %ss",
                        shot_id,
                        shot_seconds,
                        length,
                    )
                snapshot["seconds"] = length
                if use_wuye:
                    prompt, first_frame_url, extras = wuye.prepare_inputs(
                        settings,
                        project,
                        shot,
                        directory,
                        image,
                        str(snapshot["prompt"]),
                    )
                if replica:
                    # Record the outbound attempt before sending it. After a restart
                    # an inconclusive request must never submit another paid task.
                    if not self._write(shot_id, None, video_task_id=REPLICA_SUBMITTING):
                        return
                    task_id = REPLICA_SUBMITTING
                try:
                    if use_wuye:
                        new_task = gen_provider.submit_video(
                            settings,
                            wuye.SPEC,
                            prompt=prompt,
                            seconds=length,
                            aspect=str(snapshot["aspect"]),
                            resolution=wuye.SPEC.resolutions[0],
                            first_frame=image,
                            first_frame_url=first_frame_url,
                            extras=extras,
                            reconcile_uncertain=True,
                        )
                    else:
                        new_task = provider.submit_video(settings, **snapshot)
                except provider.SubmitBusy as exc:
                    if replica and exc.kind in {"connect", "gateway"}:
                        self._reconcile_replica_submit(shot_id)
                        return
                    if not replica and self._auto_retry(
                        shot_id, None, kind=exc.kind, talk=usage_dir
                    ):
                        return
                    raise
                self._write(
                    shot_id,
                    task_id,
                    video_task_id=new_task,
                    seconds=length,
                    video_started_at=_now(),  # 等待上限从真正提交时算起
                    video_lease_until=_now() + POLL_EVERY,
                )
                return
            result = (
                gen_provider.video_result(settings, wuye.SPEC, task_id, ref=shot_id)
                if use_wuye
                else provider.video_result(
                    settings, task_id, str(snapshot["model"]), ref=shot_id
                )
            )
            state = result.state
            if state == "failed":
                if not replica and result.code in provider.RETRY_CODES:
                    if self._auto_retry(
                        shot_id, task_id, kind="text_reply", talk=usage_dir
                    ):
                        return
                    raise EcomVideoError(
                        "ECOM_VIDEO_GENERATION_FAILED",
                        "这个镜头连续几次没有生成成功，可以改一下画面描述（比如少一点人物动作）再试。",
                    )
                raise EcomVideoError(
                    "ECOM_VIDEO_GENERATION_FAILED",
                    "这个镜头没有生成成功，可以直接重试，或改一下画面描述再试。",
                )
            if state != "done":
                waited = (_now() - started).total_seconds()
                entry = gen_catalog.for_upstream("video", str(snapshot["model"]))
                limit = gen_retry.wait_limit(
                    self.settings, entry.slow_seconds if entry else None
                )
                if waited > limit:
                    if replica:
                        self._write(
                            shot_id,
                            task_id,
                            video_error="上游仍在处理，继续查询原任务。",
                            video_lease_until=_now() + timedelta(seconds=60),
                        )
                        return
                    # 太久没有结果：旧任务不再理会，原样重提 1 次（等待从新任务算起）
                    if self._auto_retry(
                        shot_id, task_id, kind="timeout", talk=usage_dir
                    ):
                        return
                    raise EcomVideoError(
                        "ECOM_VIDEO_GENERATION_TIMEOUT",
                        "视频排队太久，自动重新提交后还是没有出结果，"
                        "可以过一会儿再重试这个镜头。",
                    )
                self._write(shot_id, task_id, video_lease_until=_now() + POLL_EVERY)
                return
            self._write(shot_id, task_id, video_lease_until=_now() + DOWNLOAD_LEASE)
            name = f"clip-{shot_id[:8]}-{uuid4().hex[:6]}.mp4"
            try:
                if use_wuye:
                    gen_provider.download_video(
                        settings,
                        wuye.SPEC,
                        task_id,
                        directory / name,
                        mock_source=image,
                        seconds=shot_seconds,
                    )
                else:
                    provider.download_video(
                        settings,
                        task_id,
                        directory / name,
                        mock_source=image,
                        seconds=shot_seconds,
                        model=str(snapshot["model"]),
                    )
            except EcomVideoError:
                if replica:
                    self._write(
                        shot_id,
                        task_id,
                        video_error="已生成，正在取回原任务的成片。",
                        video_lease_until=_now() + timedelta(seconds=60),
                    )
                    return
                # 任务说完成了却取不到视频：和文字回复式拒绝一样原样重提
                if self._auto_retry(shot_id, task_id, kind="no_video", talk=usage_dir):
                    return
                raise
            if options.get("audio") is False:
                pipeline.strip_audio(self.settings, directory / name)
            elif replica and (options.get("ref") or {}).get("audio") != "clips":
                # 12-16：成片放配音或原片声音；视频模型自己编的话不留（镜头预览也听不到）
                pipeline.strip_audio(self.settings, directory / name)
            if use_wuye:
                if self._replica_redo(project_id, shot_id, task_id, directory, name):
                    return
                _drop_kept(directory, shot_id, keep=name)
            if talk and usage_dir is not None:
                # 桌拍 / 口播稳定性 full：抽首 / 中 / 末三帧和标准图比，商品大变就
                # 原样重提 1 次（同一笔预扣，不另收积分；整条片重出秒数有上限，
                # 见 ``ecom_talk_flow.redo_room``）；还不过、或上限放不下就留着并标记
                problem = self._talk_flow(
                    "clip_problem", project_id, shot_id, directory / name, shot_seconds
                )
                if problem:
                    mark = directory / f"{name}.drift"
                    mark.write_text(str(problem), encoding="utf-8")
                    # 留着原片的说明这已经是重出回来的那段：不再重出
                    if not _kept(directory, shot_id).is_file() and self._redo(
                        shot_id, task_id, project_id, usage_dir, shot_seconds
                    ):
                        # 原片先留着（带标记）：重出那次要是通道失败就用它，
                        # 不让这一镜白白失败
                        _kept(directory, shot_id).write_text(name, encoding="utf-8")
                        return
                _drop_kept(directory, shot_id, keep=name)
            if not self._write(
                shot_id,
                task_id,
                video_file=name,
                video_status="ready",
                video_error=None,
                video_lease_until=None,
                reset_final=True,
            ):
                (directory / name).unlink(missing_ok=True)  # 用户已重新发起
                (directory / f"{name}.drift").unlink(missing_ok=True)
                return
        except EcomVideoError as exc:
            if (
                use_wuye
                and task_id not in {None, REPLICA_SUBMITTING}
                and exc.code == "REPLICA_WUYE_NOT_CONFIGURED"
            ):
                self._write(
                    shot_id,
                    task_id,
                    video_error=exc.message,
                    video_lease_until=_now() + timedelta(seconds=60),
                )
                return
            if (
                replica
                and task_id == REPLICA_SUBMITTING
                and exc.code in {"ECOM_VIDEO_SUBMIT_INVALID", "GEN_SUBMIT_INVALID"}
            ):
                self._reconcile_replica_submit(shot_id)
                return
            if not self._fall_back(
                shot_id, task_id, directory, str(exc.message)
            ) and not self._write(
                shot_id,
                task_id,
                video_status="failed",
                video_error=exc.message,
                video_lease_until=None,
            ):
                return
        except Exception:
            logger.exception("ecom video clip failed shot=%s", shot_id)
            if replica and task_id == REPLICA_SUBMITTING:
                self._reconcile_replica_submit(shot_id)
                return
            if not self._fall_back(shot_id, task_id, directory, "error") and not (
                self._write(
                    shot_id,
                    task_id,
                    video_status="failed",
                    video_error="镜头生成失败，请重试。",
                    video_lease_until=None,
                )
            ):
                return
        # 这一镜有了结果：等着「接上一镜」的下一镜可以取尾帧开始，或随之失败
        pipeline.release_chain(self.factory, self.settings, project_id)
        if pipeline.free_compose_due(self.factory, project_id):
            # 自由创作分段出片：最后一段出好就把各段拼成成片
            self.submit_job(
                pipeline.run_compose, self.factory, self.settings, project_id
            )
        if talk:
            # 手持讲解：这一镜出了结果，由编排决定下一步（合成，或记下失败）
            self._talk_flow("advance", project_id)
        if replica:
            self._compose_replicas(project_id)

    def _reconcile_replica_submit(self, shot_id: str) -> None:
        self._write(
            shot_id,
            REPLICA_SUBMITTING,
            video_status="reconciliation",
            video_error="视频提交结果待核对。可向极光支持提供项目链接查询。",
            video_lease_until=None,
        )

    def _redo(
        self,
        shot_id: str,
        task_id: str | None,
        project_id: str,
        usage_dir: Path,
        seconds: int,
    ) -> bool:
        """视频核对大变：重出上限放得下就原样重提 1 次并记下重出秒数；放不下或这一镜
        已经重出过，返回 False（调用方标记这一镜）。"""
        with self._redo_lock:
            if self._talk_flow("redo_room", project_id, seconds) is not True:
                return False
            if not self._auto_retry(shot_id, task_id, kind="drift", talk=usage_dir):
                return False
            talk_usage.note(usage_dir, "clip_redo", shot=shot_id, seconds=seconds)
            return True

    def _replica_redo(
        self,
        project_id: str,
        shot_id: str,
        task_id: str | None,
        directory: Path,
        name: str,
    ) -> bool:
        """A replica clip that shows another product or overlaid text: submit the
        shot once more without the original clip as reference (12-13). The first
        clip is kept and used if that redo fails; the redo is not checked again.
        It costs one more upstream task; the user is not charged again."""
        mark = noref_mark(directory, shot_id)
        if mark.is_file():
            return False
        with self.factory() as session:
            project = session.get(EcomVideoProjectRecord, project_id)
            if project is None:
                return False
            problem = replica_clip_problem(
                self.settings, project, shot_id, directory / name
            )
        if not problem:
            return False
        mark.write_text(problem, encoding="utf-8")
        (directory / f"{name}.drift").write_text(problem, encoding="utf-8")
        _kept(directory, shot_id).write_text(name, encoding="utf-8")
        logger.warning(
            "ecom replica clip redo without reference shot=%s problem=%s",
            shot_id,
            problem[:160],
        )
        self._write(
            shot_id,
            task_id,
            video_task_id=None,
            video_error=None,
            video_started_at=_now(),
            video_lease_until=_now(),
        )
        return True

    def _fall_back(
        self, shot_id: str, task_id: str | None, directory: Path, why: str
    ) -> bool:
        """抽帧核对没过、重出那次又失败了：用留着的原片（带走样标记）收尾。

        原片还在才这样做；返回 False 时照常记失败。"""
        kept = _kept(directory, shot_id)
        if not kept.is_file():
            return False
        name = kept.read_text(encoding="utf-8").strip()
        kept.unlink(missing_ok=True)
        if not name or not (directory / name).is_file():
            return False
        logger.warning(
            "ecom video drift redo failed, keeping the first clip shot=%s why=%s",
            shot_id,
            why[:80],
        )
        talk_usage.note(directory, "clip_redo_failed", shot=shot_id)
        return self._write(
            shot_id,
            task_id,
            video_file=name,
            video_status="ready",
            video_error=None,
            video_lease_until=None,
            reset_final=True,
        )

    def _auto_retry(
        self,
        shot_id: str,
        task_id: str | None,
        *,
        kind: str,
        talk: Path | None = None,
    ) -> bool:
        """Resubmit the clip later, on the same hold (no new charge).

        ``kind`` and the limits and waits per kind: see ``gen_retry``. The shot
        stays ``running`` with no task, so ``release_chain`` is not triggered
        and a chained shot keeps its tail frame. False once the retries on the
        hold are used up. ``talk``: the project directory, for its usage log.
        """
        shot = EcomVideoShotRecord
        with self.factory() as session:
            bumped = project_billing.bump_retry(session, shot_id, kind)
            if bumped is None:
                return False
            attempt, wait = bumped
            lease = _now() + wait if wait else None
            same_task = (
                shot.video_task_id.is_(None)
                if task_id is None
                else shot.video_task_id == task_id
            )
            reset = session.execute(
                update(shot)
                .where(shot.id == shot_id, shot.video_status == "running", same_task)
                .values(
                    video_task_id=None,
                    video_lease_until=lease,
                    video_started_at=_now(),
                )
                .execution_options(synchronize_session=False)
            )
            if reset.rowcount != 1:  # type: ignore[attr-defined]
                session.rollback()  # 用户已取消或重新发起：什么都不做
                return True
            session.commit()
        # 应用的 INFO 日志不输出，重提要能在日志里数得出来
        logger.warning(
            "ecom video auto resubmit shot=%s task=%s reason=%s attempt=%s wait=%ss",
            shot_id,
            task_id,
            kind,
            attempt,
            int(wait.total_seconds()),
        )
        if talk is not None:
            talk_usage.note(talk, "video_resubmit", shot=shot_id, reason=kind)
        return True

    def _write(
        self,
        shot_id: str,
        task_id: str | None,
        *,
        reset_final: bool = False,
        **values: Any,
    ) -> bool:
        """Apply ``values`` only while the shot is still the run we worked on."""
        shot = EcomVideoShotRecord
        with self.factory() as session:
            condition = [shot.id == shot_id, shot.video_status == "running"]
            condition.append(
                shot.video_task_id.is_(None)
                if task_id is None
                else shot.video_task_id == task_id
            )
            result = session.execute(
                update(shot)
                .where(*condition)
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            changed = result.rowcount == 1  # type: ignore[attr-defined]
            if changed and values.get("video_status") in {"ready", "failed"}:
                # 积分：出片成功结算、失败退回；成片登记为资产（同一事务）
                done = session.get(shot, shot_id, populate_existing=True)
                if done is not None:
                    project_billing.after_change(
                        session, self.settings, done.project_id, [shot_id]
                    )
            if changed and reset_final:
                row = session.get(shot, shot_id)
                project = (
                    session.get(EcomVideoProjectRecord, row.project_id) if row else None
                )
                if project is not None and project.final_status != "running":
                    project.final_status, project.final_file = "idle", None
            session.commit()
            return changed


_LOCK = threading.Lock()


def get_engine(application: Any) -> EcomVideoEngine:
    """The process-wide engine; created (and started) on first use."""
    engine: EcomVideoEngine | None = getattr(
        application.state, "ecom_video_engine", None
    )
    if engine is None:
        with _LOCK:
            engine = getattr(application.state, "ecom_video_engine", None)
            if engine is None:
                engine = EcomVideoEngine(
                    application.state.session_factory, application.state.settings
                )
                application.state.ecom_video_engine = engine
                engine.start()
    return engine
