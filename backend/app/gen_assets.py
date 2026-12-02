"""资产文件：存放位置、媒体信息、缩略图、首帧画幅处理（合同 2）。

Files live in ``<video_media_dir>/gen-assets/<workspace_id>/<asset_id>.<ext>``
and thumbnails next to them as ``<asset_id>.thumb.jpg``.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image, ImageFilter, ImageOps, ImageStat

from . import ecom_video_provider as legacy
from .config import Settings
from .gen_catalog import ASPECTS

logger = logging.getLogger(__name__)

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm"}
AUDIO_SUFFIXES = {".mp3", ".wav", ".m4a", ".aac", ".ogg"}
UPLOAD_LIMITS = {
    "image": 20 * 1024 * 1024,
    "video": 200 * 1024 * 1024,
    "audio": 30 * 1024 * 1024,
}
LIMIT_LABELS = {
    "image": "图片最大 20 MB。",
    "video": "视频最大 200 MB。",
    "audio": "音频最大 30 MB。",
}
MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
}
THUMB_EDGE = 480


def kind_of(suffix: str) -> str | None:
    suffix = suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix in VIDEO_SUFFIXES:
        return "video"
    if suffix in AUDIO_SUFFIXES:
        return "audio"
    return None


def asset_dir(settings: Settings, workspace_id: str) -> Path:
    return settings.video_media_dir / "gen-assets" / workspace_id


def work_dir(settings: Settings, job_id: str) -> Path:
    """Scratch files of one job (the prepared first frame); removed when done."""
    return settings.video_media_dir / "gen-work" / job_id


def thumb_path(file: Path) -> Path:
    return file.with_name(file.stem + ".thumb.jpg")


# ------------------------------------------------------------------ 媒体信息


def _ffprobe(settings: Settings, path: Path) -> dict[str, Any] | None:
    try:
        result = subprocess.run(
            [
                settings.video_editing_ffprobe,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout or b"{}")
    except ValueError:
        return None
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    try:
        seconds = float((data.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        seconds = 0.0
    return {
        "width": int(video["width"]) if video and video.get("width") else None,
        "height": int(video["height"]) if video and video.get("height") else None,
        "seconds": round(seconds, 3) if seconds else None,
        "has_audio": audio is not None,
        "has_video": video is not None,
    }


_DURATION = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_SIZE = re.compile(r"Stream #\S+.*?Video:.*?(\d{2,5})x(\d{2,5})")


def _ffmpeg_probe(settings: Settings, path: Path) -> dict[str, Any] | None:
    """Fallback when ffprobe is missing: read ``ffmpeg -i`` diagnostics."""
    try:
        result = subprocess.run(
            [settings.video_editing_ffmpeg, "-hide_banner", "-i", str(path)],
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = result.stderr.decode("utf-8", "replace")
    duration = _DURATION.search(text)
    size = _SIZE.search(text)
    if not duration and not size:
        return None
    seconds = (
        int(duration[1]) * 3600 + int(duration[2]) * 60 + float(duration[3])
        if duration
        else 0.0
    )
    return {
        "width": int(size[1]) if size else None,
        "height": int(size[2]) if size else None,
        "seconds": round(seconds, 3) if seconds else None,
        "has_audio": bool(re.search(r"Stream #\S+.*?Audio:", text)),
        "has_video": bool(re.search(r"Stream #\S+.*?Video:", text)),
    }


def probe_media(settings: Settings, path: Path) -> dict[str, Any] | None:
    return _ffprobe(settings, path) or _ffmpeg_probe(settings, path)


def fix_image_suffix(path: Path) -> Path:
    """Rename a stored image whose suffix is not its content; returns the path."""
    actual = legacy.media_type(path)
    suffix = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}.get(
        actual
    )
    if suffix is None or MEDIA_TYPES.get(path.suffix.lower()) == actual:
        return path
    target = path.with_suffix(suffix)
    path.replace(target)
    return target


def image_meta(path: Path) -> dict[str, Any]:
    with Image.open(path) as image:
        image.verify()
    with Image.open(path) as image:
        width, height = ImageOps.exif_transpose(image).size
    return {"width": width, "height": height}


def media_meta(settings: Settings, kind: str, path: Path) -> dict[str, Any]:
    """``meta`` for a new asset; raises ``ValueError`` when the file is unreadable."""
    size = path.stat().st_size
    if kind == "image":
        try:
            meta = image_meta(path)
        except Exception as exc:
            raise ValueError("image") from exc
        return {**meta, "bytes": size}
    info = probe_media(settings, path)
    if kind == "video":
        if not info or not info.get("has_video"):
            raise ValueError("video")
        return {
            "width": info["width"],
            "height": info["height"],
            "seconds": info["seconds"],
            "has_audio": bool(info["has_audio"]),
            "bytes": size,
        }
    if not info or not info.get("has_audio"):
        raise ValueError("audio")
    return {"seconds": info["seconds"], "has_audio": True, "bytes": size}


# ------------------------------------------------------------------ 缩略图


def make_thumb(settings: Settings, kind: str, file: Path) -> Path | None:
    """Write (or reuse) the JPEG thumbnail; video takes its first frame."""
    target = thumb_path(file)
    if target.is_file():
        return target
    try:
        if kind == "image":
            with Image.open(file) as image:
                frame = ImageOps.exif_transpose(image).convert("RGB")
        elif kind == "video":
            raw = target.with_suffix(".frame.jpg")
            subprocess.run(
                [
                    settings.video_editing_ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(file),
                    "-frames:v",
                    "1",
                    "-q:v",
                    "3",
                    str(raw),
                ],
                capture_output=True,
                timeout=60,
                check=False,
            )
            if not raw.is_file():
                return None
            with Image.open(raw) as image:
                frame = image.convert("RGB")
            raw.unlink(missing_ok=True)
        else:
            return None
        frame.thumbnail((THUMB_EDGE, THUMB_EDGE))
        partial = target.with_suffix(".part")
        frame.save(partial, "JPEG", quality=82)
        partial.replace(target)
        return target
    except Exception:
        logger.warning("gen thumb failed file=%s", file.name, exc_info=True)
        return None


# ------------------------------------------------------------------ 首帧画幅

CROP_TOLERANCE = 0.15  # 比例差在这个范围内直接居中裁；更大就补边，不裁掉商品


def fit_first_frame(source: Path, aspect: str, target: Path) -> Path:
    """Make the first frame exactly the output aspect before submitting.

    Muse changes its output size when the first frame is not the target aspect
    (a 2:3 image gave 648×1152), so the frame is centre-cropped when close and
    padded otherwise: a flat border colour (white-background product shots)
    is extended, anything else gets a blurred fill.
    """
    spec = ASPECTS.get(aspect) or ASPECTS["9:16"]
    size = (int(spec["width"]), int(spec["height"]))
    with Image.open(source) as opened:
        image = ImageOps.exif_transpose(opened).convert("RGB")
    ratio = image.width / image.height
    wanted = size[0] / size[1]
    if abs(ratio - wanted) / wanted <= CROP_TOLERANCE:
        out = ImageOps.fit(image, size, Image.Resampling.LANCZOS)
    else:
        fore = ImageOps.contain(image, size, Image.Resampling.LANCZOS)
        flat = _flat_border(image)
        if flat is not None:
            out = Image.new("RGB", size, flat)
        else:
            out = ImageOps.fit(image, size, Image.Resampling.BILINEAR).filter(
                ImageFilter.GaussianBlur(36)
            )
        out.paste(fore, ((size[0] - fore.width) // 2, (size[1] - fore.height) // 2))
    target.parent.mkdir(parents=True, exist_ok=True)
    out.save(target, "JPEG", quality=92)
    return target


def _flat_border(image: Image.Image) -> tuple[int, int, int] | None:
    small = image.resize((64, 64))
    edge = 4
    strips = [
        small.crop((0, 0, 64, edge)),
        small.crop((0, 64 - edge, 64, 64)),
        small.crop((0, 0, edge, 64)),
        small.crop((64 - edge, 0, 64, 64)),
    ]
    stats = [ImageStat.Stat(strip) for strip in strips]
    if max(max(s.stddev) for s in stats) > 10:
        return None
    means = [s.mean for s in stats]
    color = tuple(int(sum(m[i] for m in means) / len(means)) for i in range(3))
    if max(abs(m[i] - color[i]) for m in means for i in range(3)) > 12:
        return None
    return (color[0], color[1], color[2])


def same_aspect(path: Path, aspect: str) -> bool:
    spec = ASPECTS.get(aspect)
    if spec is None:
        return False
    try:
        with Image.open(path) as image:
            width, height = ImageOps.exif_transpose(image).size
    except Exception:
        return False
    return abs(width / height - spec["width"] / spec["height"]) < 0.01


def strip_audio(settings: Settings, file: Path) -> bool:
    """Drop the audio track in place (the user asked for a silent clip)."""
    partial = file.with_name(file.stem + ".silent" + file.suffix)
    result = subprocess.run(
        [
            settings.video_editing_ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(file),
            "-map",
            "0:v",
            "-c",
            "copy",
            "-an",
            str(partial),
        ],
        capture_output=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0 or not partial.is_file():
        partial.unlink(missing_ok=True)
        return False
    partial.replace(file)
    return True
