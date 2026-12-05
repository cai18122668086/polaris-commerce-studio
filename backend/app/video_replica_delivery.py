"""Short-lived, unlisted HTTPS references for the Aurora replica workbench."""

import asyncio
import hashlib
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from secrets import compare_digest, token_hex
from time import time
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse

from . import ecom_video_provider as provider
from .config import Settings

DELIVERY_PATH = "/api/v1/ecom-video/replica-media"
UPLOAD_PATH = DELIVERY_PATH + "/uploads"
MAX_BYTES = 50 * 1024 * 1024
SUFFIXES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "video/mp4": "mp4",
}
MIME_TYPES = {suffix: mime for mime, suffix in SUFFIXES.items()}
TICKET = re.compile(r"([0-9]{10})-[0-9a-f]{48}\.(jpg|png|webp|mp4)")


def connection(settings: Settings) -> tuple[str, str, str]:
    origin = settings.video_replica_delivery_origin.strip().rstrip("/")
    upload_origin = (
        settings.video_replica_delivery_upload_origin.strip().rstrip("/") or origin
    )
    key = provider._secret(
        settings.video_replica_delivery_key, settings.video_replica_delivery_key_file
    )
    try:
        parsed = urlsplit(origin)
        valid_origin = (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and parsed.netloc == parsed.hostname
            and not (parsed.path or parsed.query or parsed.fragment)
        )
        # When both components share a host, keep the publisher key off the
        # public tunnel and use HTTPS only for the actual download probe.
        valid_upload = upload_origin == origin or bool(
            re.fullmatch(r"http://127\.0\.0\.1:[1-9]\d{0,4}", upload_origin)
        )
    except ValueError:
        valid_origin = False
        valid_upload = False
    if not valid_origin or not valid_upload or not key:
        raise provider.EcomVideoError(
            "REPLICA_DELIVERY_NOT_CONFIGURED", "极光的限时素材交付服务尚未配置。"
        )
    return origin, upload_origin, key


def publish(settings: Settings, path: Path) -> str:
    """Publish and fetch the exact frozen asset before paying for a video request."""
    origin, upload_origin, key = connection(settings)
    mime = provider.media_type(path)
    try:
        size = path.stat().st_size
        if mime not in SUFFIXES or not 0 < size <= MAX_BYTES:
            raise ValueError("unsupported delivery asset")
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
            source.seek(0)
            with httpx.Client(timeout=httpx.Timeout(45, connect=10)) as client:
                response = client.post(
                    upload_origin + UPLOAD_PATH,
                    content=source,
                    headers={
                        "Authorization": f"Bearer {key}",
                        "Content-Type": mime,
                        "Content-Length": str(size),
                    },
                )
                response.raise_for_status()
                lease = response.json()
                name = lease["name"]
                match = TICKET.fullmatch(name)
                if (
                    not match
                    or match[2] != SUFFIXES[mime]
                    or int(match[1]) <= time() + 60
                    or lease["size"] != size
                    or lease["sha256"] != digest
                ):
                    raise ValueError("invalid delivery receipt")
                url = f"{origin}{DELIVERY_PATH}/{name}"
                fetched = hashlib.sha256()
                count = 0
                with client.stream("GET", url) as media:
                    media.raise_for_status()
                    if media.headers.get("content-type", "").split(";")[0] != mime:
                        raise ValueError("unexpected delivery media type")
                    for chunk in media.iter_bytes():
                        count += len(chunk)
                        if count > size:
                            raise ValueError("unexpected delivery media size")
                        fetched.update(chunk)
                if count != size or fetched.hexdigest() != digest:
                    raise ValueError("delivery content did not match")
                return url
    except (httpx.HTTPError, OSError, ValueError, TypeError, KeyError):
        raise provider.EcomVideoError(
            "REPLICA_DELIVERY_UNAVAILABLE",
            "限时素材地址暂不可下载，请稍后重试。",
        ) from None


def _purge_expired(storage: Path) -> None:
    now = int(time())
    for path in storage.iterdir():
        match = TICKET.fullmatch(path.name.removeprefix(".").removesuffix(".part"))
        if match and int(match[1]) <= now and path.is_file():
            path.unlink(missing_ok=True)


def media_router(settings: Settings) -> APIRouter:
    _, _, key = connection(settings)
    configured_root = settings.video_replica_delivery_storage_dir
    if configured_root is None:
        raise ValueError("A dedicated replica delivery storage directory is required")
    root = configured_root.resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    ttl = settings.video_replica_delivery_ttl_seconds

    async def purge_loop() -> None:
        while True:
            await asyncio.to_thread(_purge_expired, root)
            await asyncio.sleep(120)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(purge_loop())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    router = APIRouter(prefix=DELIVERY_PATH, lifespan=lifespan, include_in_schema=False)

    @router.post("/uploads", status_code=201)
    async def upload(request: Request) -> dict[str, str | int]:
        authorization = request.headers.get("authorization", "")
        if not compare_digest(authorization.encode(), f"Bearer {key}".encode()):
            raise HTTPException(status_code=401)
        mime = request.headers.get("content-type", "").split(";")[0]
        suffix = SUFFIXES.get(mime)
        if suffix is None:
            raise HTTPException(status_code=415)
        length = request.headers.get("content-length", "")
        if not length.isdigit() or not 0 < int(length) <= MAX_BYTES:
            raise HTTPException(status_code=413)
        size = int(length)
        name = f"{int(time()) + ttl:010d}-{token_hex(24)}.{suffix}"
        scratch = root / f".{name}.part"
        digest = hashlib.sha256()
        count = 0
        head = b""
        try:
            with scratch.open("xb") as stream:
                async for chunk in request.stream():
                    count += len(chunk)
                    if count > size:
                        raise HTTPException(status_code=413)
                    head = (head + chunk[:32])[:32]
                    digest.update(chunk)
                    stream.write(chunk)
            valid_media = (
                head[4:8] == b"ftyp"
                if mime == "video/mp4"
                else provider.image_type(head) == mime
            )
            if count != size or not valid_media:
                raise HTTPException(status_code=400)
            scratch.replace(root / name)
        finally:
            scratch.unlink(missing_ok=True)
        return {"name": name, "size": count, "sha256": digest.hexdigest()}

    @router.api_route("/{name}", methods=["GET", "HEAD"])
    async def download(name: str) -> FileResponse:
        match = TICKET.fullmatch(name)
        if not match or int(match[1]) <= time():
            raise HTTPException(status_code=404)
        asset = root / name
        if asset.is_symlink() or not asset.is_file():
            raise HTTPException(status_code=404)
        return FileResponse(
            asset,
            media_type=MIME_TYPES[match[2]],
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    return router


def create_app() -> FastAPI:
    """Expose only the media endpoints on a standalone HTTPS origin."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(media_router(Settings()))
    return app
