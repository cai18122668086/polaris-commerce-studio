"""One optional Renderful job for each approved Aurora replica film."""

import hashlib
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import SubprocessError
from tempfile import TemporaryDirectory
from typing import Any, Literal, cast
from uuid import uuid4

import httpx
from sqlalchemy import or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session, sessionmaker

from . import ecom_video_pipeline as pipeline
from . import ecom_video_provider as provider
from . import video_replica_delivery as delivery
from . import video_replica_upscale_media as media
from .config import Settings
from .ecom_video_models import EcomVideoProjectRecord
from .errors import ApiError
from .models import utc_now
from .video_providers import VideoProviders
from .video_replica_models import VIDEO_REPLICA_MODE, VideoReplicaUpscaleRecord

Resolution = Literal["1080p", "2k", "4k"]
OutputResolution = Literal["720p", "1080p", "2k", "4k"]
RESOLUTIONS: dict[Resolution, int] = {"1080p": 1080, "2k": 1440, "4k": 2160}
MODEL = "bytedance-video-upscaler"
API = "https://api.renderful.ai/api/v1/generations"
POLL = timedelta(seconds=15)
SUBMIT_LEASE = timedelta(minutes=3)
WORK_LEASE = timedelta(minutes=16)
RESULT_WAIT = timedelta(hours=1)
UNKNOWN = "超分任务待核对，请先下载原分辨率成片。"


def _key(settings: Settings) -> str:
    try:
        key = provider._secret(
            settings.video_replica_renderful_api_key,
            settings.video_replica_renderful_api_key_file,
        )
    except UnicodeError:
        return ""
    return key if key.isascii() and not any(char.isspace() for char in key) else ""


def configured(settings: Settings) -> bool:
    if not _key(settings):
        return False
    try:
        delivery.connection(settings)
    except provider.EcomVideoError:
        return False
    return True


def choose(
    session: Session,
    settings: Settings,
    version_id: str,
    resolution: OutputResolution | None,
    *,
    can_create: bool = True,
) -> None:
    """Called while locking the owned replica project, alongside production."""
    if resolution is None:
        return
    current = session.get(VideoReplicaUpscaleRecord, version_id)
    if current is not None:
        if current.resolution != resolution:
            raise ApiError(
                409, "REPLICA_RESOLUTION_CONFIRMED", "这个版本已确定成片分辨率。"
            )
        return
    if resolution == "720p":
        return
    if not can_create:
        raise ApiError(
            409, "REPLICA_RESOLUTION_LOCKED", "请在开始制作前选择成片分辨率。"
        )
    if not configured(settings):
        raise ApiError(
            503,
            "REPLICA_RESOLUTION_UNAVAILABLE",
            "所选分辨率暂不可用，请换一个分辨率。",
        )
    session.add(
        VideoReplicaUpscaleRecord(
            version_id=version_id,
            resolution=resolution,
            status="waiting",
            next_check_at=utc_now(),
        )
    )


def _claim(
    factory: sessionmaker[Session],
) -> tuple[VideoReplicaUpscaleRecord, str | None, datetime] | None:
    now = utc_now()
    job, project = VideoReplicaUpscaleRecord, EcomVideoProjectRecord
    with factory.begin() as session:
        session.execute(
            update(job)
            .where(job.status == "submitting", job.next_check_at <= now)
            .values(status="reconciliation", error=UNKNOWN)
        )
        row = session.execute(
            select(job, project.final_file)
            .join(project, project.id == job.version_id)
            .where(
                project.mode == VIDEO_REPLICA_MODE,
                job.next_check_at <= now,
                or_(
                    job.status == "processing",
                    (job.status == "waiting") & (project.final_status == "ready"),
                ),
            )
            .order_by(job.next_check_at, job.version_id)
            .limit(1)
            .with_for_update(of=job, skip_locked=True)
        ).first()
        if row is None:
            return None
        leased, source_name = row
        lease = now + WORK_LEASE
        leased.next_check_at = lease
        return leased, source_name, lease


def _write(
    factory: sessionmaker[Session],
    version_id: str,
    lease: datetime,
    expected: str,
    **values: Any,
) -> bool:
    job = VideoReplicaUpscaleRecord
    with factory.begin() as session:
        result = session.execute(
            update(job)
            .where(
                job.version_id == version_id,
                job.next_check_at == lease,
                job.status == expected,
            )
            .values(**values)
        )
        return cast(CursorResult[Any], result).rowcount == 1


def _source(settings: Settings, version_id: str, name: str | None) -> Path:
    if not name or not re.fullmatch(r"[a-zA-Z0-9_-]+\.mp4", name):
        raise ValueError("Invalid full-film source")
    path = pipeline.project_dir(settings, version_id) / name
    if (
        path.is_symlink()
        or not path.is_file()
        or not 0 < path.stat().st_size <= delivery.MAX_BYTES
    ):
        raise ValueError("Unavailable full-film source")
    return path


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _request(key: str, method: str, url: str, **kwargs: Any) -> httpx.Response:
    with httpx.Client(timeout=httpx.Timeout(30, connect=8), trust_env=False) as client:
        return client.request(
            method, url, headers={"Authorization": f"Bearer {key}"}, **kwargs
        )


def _start(
    factory: sessionmaker[Session],
    settings: Settings,
    job: VideoReplicaUpscaleRecord,
    source_name: str | None,
    lease: datetime,
    key: str,
) -> None:
    ident = job.version_id
    short_side = RESOLUTIONS[cast(Resolution, job.resolution)]
    try:
        source = _source(settings, ident, source_name)
        width, height = media.dimensions(settings, source)
        digest = _digest(source)
    except (OSError, ValueError, KeyError, TypeError, SubprocessError):
        _write(
            factory,
            ident,
            lease,
            "waiting",
            status="failed",
            error="原分辨率成片无法用于超分。",
        )
        return
    if min(width, height) >= short_side:
        _write(
            factory,
            ident,
            lease,
            "waiting",
            status="original",
            width=width,
            height=height,
        )
        return
    try:
        public_url = delivery.publish(settings, source)
    except provider.EcomVideoError:
        # The existing request is safe to resume because no supplier POST occurred.
        _write(
            factory, ident, lease, "waiting", error="限时素材暂不可用，正在等待重试。"
        )
        return
    now = utc_now()
    submit_lease = now + SUBMIT_LEASE
    if not _write(
        factory,
        ident,
        lease,
        "waiting",
        status="submitting",
        next_check_at=submit_lease,
        source_file=source.name,
        source_sha256=digest,
        submitted_at=now,
        error=None,
    ):
        return
    try:
        response = _request(
            key,
            "POST",
            API,
            json={
                "type": "video-to-video",
                "model": MODEL,
                "video_url": public_url,
                "target_resolution": job.resolution,
                "resolution": job.resolution,
                "num_outputs": 1,
            },
        )
        if response.status_code in {400, 401, 402, 403, 404, 422, 429}:
            _write(
                factory,
                ident,
                submit_lease,
                "submitting",
                status="failed",
                error="高清超分暂不可用。",
            )
            return
        response.raise_for_status()
        data = response.json()
        task_id = data.get("id") if isinstance(data, dict) else None
        if not isinstance(task_id, str) or not re.fullmatch(
            r"[a-zA-Z0-9_-]{1,100}", task_id
        ):
            raise ValueError("Missing provider task id")
    except (httpx.HTTPError, ValueError):
        _write(
            factory,
            ident,
            submit_lease,
            "submitting",
            status="reconciliation",
            error=UNKNOWN,
        )
        return
    _write(
        factory,
        ident,
        submit_lease,
        "submitting",
        status="processing",
        provider_id=task_id,
        next_check_at=utc_now() + POLL,
    )


def _poll(
    factory: sessionmaker[Session],
    settings: Settings,
    job: VideoReplicaUpscaleRecord,
    lease: datetime,
    key: str,
) -> None:
    ident, submitted = job.version_id, job.submitted_at
    if (
        not job.provider_id
        or submitted is None
        or utc_now() >= submitted.replace(tzinfo=UTC) + RESULT_WAIT
    ):
        _write(
            factory, ident, lease, "processing", status="reconciliation", error=UNKNOWN
        )
        return
    try:
        response = _request(key, "GET", f"{API}/{job.provider_id}")
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError):
        return
    if (
        not isinstance(data, dict)
        or data.get("id") != job.provider_id
        or data.get("model") != MODEL
    ):
        return
    state = data.get("status")
    if state in ("failed", "cancelled", "canceled"):
        _write(
            factory,
            ident,
            lease,
            "processing",
            status="failed",
            error="超分失败，可下载原分辨率成片。",
        )
        return
    if state != "completed":
        return
    outputs = data.get("outputs")
    url = (
        outputs[0]
        if isinstance(outputs, list) and len(outputs) == 1
        else data.get("output")
    )
    if isinstance(url, dict):
        url = url.get("url")
    try:
        if not isinstance(url, str):
            raise ValueError("Missing enhanced video")
        source = _source(settings, ident, job.source_file)
        if _digest(source) != job.source_sha256:
            raise ValueError("The original film changed")
        target = source.with_name(f"upscale-{job.resolution}-{uuid4().hex[:8]}.mp4")
        with TemporaryDirectory(dir=source.parent, prefix=".upscale-") as scratch:
            enhanced, output = (
                Path(scratch) / name for name in ("enhanced.mp4", "delivery.mp4")
            )
            VideoProviders(settings).download(url, enhanced, vendor="renderful")
            width, height = media.prepare(
                settings,
                source,
                enhanced,
                output,
                RESOLUTIONS[cast(Resolution, job.resolution)],
            )
            output.replace(target)
        if not _write(
            factory,
            ident,
            lease,
            "processing",
            status="ready",
            file=target.name,
            width=width,
            height=height,
        ):
            target.unlink(missing_ok=True)
    except ApiError as exc:
        if exc.code == "VIDEO_MEDIA_DOWNLOAD_FAILED":
            return  # Try collecting the same job on the next poll.
        _write(
            factory,
            ident,
            lease,
            "processing",
            status="failed",
            error="超分成片暂不可用。",
        )
    except (OSError, ValueError, KeyError, TypeError, SubprocessError):
        _write(
            factory,
            ident,
            lease,
            "processing",
            status="failed",
            error="超分结果未通过画面、时长或音轨校验。",
        )


def run_due(factory: sessionmaker[Session], settings: Settings) -> None:
    key = _key(settings)
    if not key:
        return
    claimed = _claim(factory)
    if claimed is None:
        return
    job, source_name, lease = claimed
    try:
        if job.status == "waiting":
            _start(factory, settings, job, source_name, lease, key)
        else:
            _poll(factory, settings, job, lease, key)
    finally:
        _write(
            factory, job.version_id, lease, job.status, next_check_at=utc_now() + POLL
        )
