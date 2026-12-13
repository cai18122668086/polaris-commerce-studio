"""电商视频生成的三类外部调用：文本/看图模型、分镜图、视频模型。

All three speak OpenAI-compatible HTTP. The video gateway is slow and returns
occasional 504s on status queries, so polling treats transport errors and 5xx
as "not yet" and only gives up at the deadline.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
import subprocess
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from PIL import Image, ImageOps

from . import gen_catalog as registry
from .config import Settings

logger = logging.getLogger(__name__)


class EcomVideoError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class SubmitBusy(EcomVideoError):
    """A submission that did not get through: worth resubmitting later.

    ``kind`` is ``gateway`` (502/503/504 from the gateway) or ``connect`` (no
    answer at all; the channel may have created the task anyway).

    ``sent``: the request may have reached the channel. False only when the
    connection itself failed (refused, DNS, connect timeout): nothing was
    created, so another channel can be tried at once.
    """

    def __init__(self, code: str, message: str, *, kind: str, sent: bool = True):
        super().__init__(code, message)
        self.kind = kind
        self.sent = sent


class ImageRejected(EcomVideoError):
    """生图被通道拒绝（4xx）。

    ``final``：通道的回复里提到了审核，``storyboard_image`` 自己没有重发过
    （别的拒绝它已经原样重发过 ``IMAGE_REJECT_RETRIES`` 次）。
    """

    def __init__(self, code: str, message: str, *, final: bool):
        super().__init__(code, message)
        self.final = final


class ChannelQuota(EcomVideoError):
    """通道账号额度用完（主通道 403 ``insufficient_user_quota``「用户额度不足」）。

    重发、重提都一样被拒，所以立即失败、不重试。对用户只说生成服务暂时不可用，
    不提通道和余额；服务端记一条 ERROR 告警（``quota_error``）。
    """


class ImageUnreachable(EcomVideoError):
    """主通道生图连不上：连接超时、连接被拒、域名解析失败。不是忙，也不是拒绝。

    只在调用方有备用线路可切（``storyboard_image(..., fail_fast=True)``）时这样
    立即报出来，不再原样重发：12-05 第四轮小样主通道整晚连不上，每张首帧要白等
    两轮约 4.5 分钟的超时才切到备用。code 仍是 ``ECOM_VIDEO_IMAGE_UNAVAILABLE``，
    ``fallback_ready`` 照样认它。
    """


QUOTA_CODE = "ECOM_VIDEO_CHANNEL_QUOTA"
QUOTA_MESSAGE = "生成服务暂时不可用，请稍后再试。"
_QUOTA_TOKENS = ("insufficient", "quota", "余额不足", "额度不足")


def says_quota(status: int, text: str) -> bool:
    """A 4xx (429 included) whose body says the channel account is out of credit."""
    if not 400 <= status < 500:
        return False
    lowered = text.lower()
    return any(token in lowered for token in _QUOTA_TOKENS)


def quota_error(
    channel: str,
    what: str,
    model: str,
    status: int,
    *,
    code: str = QUOTA_CODE,
    message: str = QUOTA_MESSAGE,
) -> ChannelQuota:
    """The error to raise for an exhausted channel, after logging the alert.

    Logged at ERROR so it stands out: every generation on this channel fails
    until it is topped up. Channel name only, never the key or base URL.
    """
    logger.error(
        "generation channel out of quota, top up needed: channel=%s what=%s "
        "model=%s status=%s",
        channel,
        what,
        model,
        status,
    )
    return ChannelQuota(code, message)


# 网关 502/503/504：通道没接下这次提交
GATEWAY_BUSY = {502, 503, 504}
BUSY_MESSAGE = "视频线路繁忙，这个镜头没有提交成功，请稍后重试。"


@dataclass(frozen=True)
class VideoModel:
    id: str
    label: str
    note: str
    seconds: tuple[int, ...]
    resolutions: tuple[str, ...]
    # 首帧图怎么传：url = 只收公网图片地址（实测 data URI 报 invalid_request），
    # data = 接受 data URI
    reference: str = "url"
    # 走哪条通道：main = ecom_video_base_url（/v1/videos，seconds/aspect_ratio/
    # input_reference），wuye = ecom_video_wuye_*（duration/ratio/referenceImages）
    channel: str = "main"


def _from_registry(spec: registry.ModelSpec) -> VideoModel:
    # 旧流程按上游 id 存镜头的模型（seedance-2.0fast极速版…），这里保持同一个 id
    return VideoModel(
        spec.upstream or spec.id,
        spec.label,
        spec.note,
        spec.seconds,
        spec.resolutions,
        "data" if spec.reference == "data" else "url",
        spec.channel,
    )


# 视频模型全部来自登记表（gen_catalog.MODELS），这里只换成旧流程用的形状。
VIDEO_MODELS: tuple[VideoModel, ...] = tuple(
    _from_registry(spec)
    for spec in registry.MODELS
    if spec.kind == "video" and spec.channel in {"main", "wuye"}
)
VIDEO_MODEL_IDS = {model.id: model for model in VIDEO_MODELS}


def enabled_video_models() -> list[VideoModel]:
    """Models the configuration enables, default first."""
    return [
        VIDEO_MODEL_IDS[registry.MODEL_IDS[item].upstream or item]
        for item in registry.enabled_video_ids()
    ]


def default_video_model() -> str:
    """Id (older flow's form) of the default video model; "" when none is on."""
    spec = registry.default_video()
    return (spec.upstream or spec.id) if spec else ""


IMAGE_MODELS: tuple[tuple[str, str], ...] = (
    ("gpt-image-2", "GPT Image 2（参考图还原最稳）"),
    ("gpt-image-2.5", "GPT Image 2.5"),
    ("nano-banana-2.1-adx3", "Nano Banana 2.1"),
    ("bytedance-seedream-v5.5-adx3", "Seedream 5.5"),
)
ASPECTS = {"9:16": (720, 1280), "16:9": (1280, 720)}
# 这些生图模型有「-r2」线路：同价，结果托管成公网地址，可直接给视频模型做首帧。
HOSTED_IMAGE_MODELS = {
    "gpt-image-2": "gpt-image-2-r2",
    "gpt-image-2.5": "gpt-image-2.5-r2",
}
# 出图尺寸和视频画幅同比例。原来竖屏要的 1024x1536 其实是 2:3：一次直出整段的
# 型号按首帧比例出片，成片比例就不对。托管线路 12-02 实测能出 864x1536，返回的
# 公网地址就是这张 9:16 的图，可以直接当首帧。
IMAGE_SIZES = {"9:16": "864x1536", "16:9": "1536x864"}
# 其他生图线路没实测过自定义尺寸，仍要原来的尺寸，由调用方裁到画幅。
LEGACY_IMAGE_SIZES = {"9:16": "1024x1536", "16:9": "1536x1024"}


def image_size(aspect: str, upstream: str) -> str:
    """The size to ask an image route for (``upstream`` is the id it is sent)."""
    hosted = upstream in HOSTED_IMAGE_MODELS.values()
    table = IMAGE_SIZES if hosted else LEGACY_IMAGE_SIZES
    return table.get(aspect, table["9:16"])


# ------------------------------------------------------------------ 文件类型

_SUFFIX_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
}
_IMAGE_SUFFIX = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


def image_type(head: bytes) -> str | None:
    """``image/jpeg`` | ``image/png`` | ``image/webp`` from the first bytes.

    Image routes answer with JPEG or WebP at times whatever was asked for, and
    the video channel refuses a file whose declared type is not its content
    (``media_content_type_mismatch``): the content decides, never the suffix.
    """
    if head[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def image_suffix(data: bytes, default: str = ".png") -> str:
    """The suffix to store image bytes under (``.jpg`` / ``.png`` / ``.webp``)."""
    return _IMAGE_SUFFIX.get(image_type(data) or "", default)


def media_type(path: Path) -> str:
    """Content type of a file to submit: images by content, the rest by suffix."""
    try:
        with path.open("rb") as file:
            sniffed = image_type(file.read(16))
    except OSError:
        sniffed = None
    return sniffed or _SUFFIX_TYPES.get(path.suffix.lower(), "application/octet-stream")


def upload_name(path: Path) -> str:
    """File name for a form upload, its suffix corrected to the content."""
    actual = media_type(path)
    suffix = _IMAGE_SUFFIX.get(actual)
    if suffix is None or _SUFFIX_TYPES.get(path.suffix.lower()) == actual:
        return path.name
    return path.stem + suffix


def _secret(value: Any, file: Path | None) -> str:
    key = value.get_secret_value().strip()
    if not key and file is not None:
        try:
            key = file.read_text("utf-8").strip()
        except OSError:
            key = ""
    return key


def gateway(settings: Settings) -> tuple[str, str]:
    base = settings.ecom_video_base_url.strip().rstrip("/")
    key = _secret(settings.ecom_video_api_key, settings.ecom_video_api_key_file)
    if not settings.ecom_video_enabled or not base.startswith("https://") or not key:
        raise EcomVideoError("ECOM_VIDEO_NOT_CONFIGURED", "视频生成服务尚未配置。")
    return base, key


def video_gateway(settings: Settings, model: str) -> tuple[str, str]:
    """Base URL and key of the channel that serves ``model``."""
    spec = VIDEO_MODEL_IDS.get(model)
    if spec is None or spec.channel == "main":
        return gateway(settings)
    return channel_gateway(settings, spec.channel, spec.label)


def channel_gateway(
    settings: Settings, channel: str, label: str = ""
) -> tuple[str, str]:
    """Base URL and key of a channel by name (``main`` | ``wuye``)."""
    if channel == "main":
        return gateway(settings)
    base = settings.ecom_video_wuye_base_url.strip().rstrip("/")
    key = _secret(
        settings.ecom_video_wuye_api_key, settings.ecom_video_wuye_api_key_file
    )
    if not settings.ecom_video_enabled or not base.startswith("https://") or not key:
        raise EcomVideoError(
            "ECOM_VIDEO_NOT_CONFIGURED",
            f"{label or '视频'} 这条线路尚未配置，请联系管理员。",
        )
    return base, key


def llm_route(settings: Settings) -> tuple[str, str, str]:
    base = settings.ecom_video_llm_base_url.strip().rstrip("/")
    key = _secret(settings.ecom_video_llm_api_key, settings.ecom_video_llm_api_key_file)
    if not settings.ecom_video_enabled or not base.startswith("https://") or not key:
        raise EcomVideoError("ECOM_VIDEO_LLM_NOT_CONFIGURED", "AI 规划服务尚未配置。")
    return base, key, settings.ecom_video_llm_model


def data_uri(path: Path) -> str:
    """An image as a data URI, typed by its content (the suffix may be wrong)."""
    raw = path.read_bytes()
    mime = image_type(raw) or _SUFFIX_TYPES.get(path.suffix.lower(), "image/jpeg")
    if not mime.startswith("image/"):
        mime = "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(raw).decode()


# ------------------------------------------------------------------ 文本/看图


def chat(
    settings: Settings,
    system: str,
    text: str,
    images: list[Path] | None = None,
    *,
    timeout: float = 240,
) -> str:
    base, key, model = llm_route(settings)
    content: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for image in images or []:
        content.append({"type": "image_url", "image_url": {"url": data_uri(image)}})
    last = EcomVideoError("ECOM_VIDEO_LLM_UNAVAILABLE", "AI 规划服务暂时不可用。")
    for attempt in range(2):
        try:
            response = httpx.post(
                base + "/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": content},
                    ],
                },
                timeout=timeout,
            )
        except httpx.HTTPError:
            time.sleep(2 * (attempt + 1))
            continue
        if response.status_code >= 500 or response.status_code == 429:
            time.sleep(2 * (attempt + 1))
            continue
        if response.status_code >= 400:
            # 12-13: keep the provider's reason (its error object, not our input)
            # so a refusal can be told from a key or model problem afterwards.
            logger.warning(
                "ecom llm rejected status=%s pictures=%s body=%s",
                response.status_code,
                len(images or []),
                response.text[:300].replace("\n", " "),
            )
            raise EcomVideoError("ECOM_VIDEO_LLM_REJECTED", "AI 没有接受这次请求。")
        try:
            answer = response.json()["choices"][0]["message"]["content"]
        except Exception:
            continue
        if isinstance(answer, str) and answer.strip():
            return answer.strip()
    raise last


def parse_json(answer: str) -> dict[str, Any]:
    """The model is asked for one JSON object; tolerate code fences and prose."""
    cleaned = re.sub(r"^```(?:json)?|```$", "", answer.strip(), flags=re.M).strip()
    for candidate in (cleaned, cleaned[cleaned.find("{") : cleaned.rfind("}") + 1]):
        try:
            value = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(value, dict):
            return value
    raise EcomVideoError("ECOM_VIDEO_LLM_INVALID", "AI 返回的分镜读不出来，请重试。")


# ------------------------------------------------------------------ 分镜图

# 生图（edits）一次带几张参考图：电商功能沿用 4 张；自由创作的图要全部用上
# （页面最多 9 张），调用时传 limit
EDIT_REFERENCES = 4
# 有备用线路时，主通道生图建连接最多等几秒：连不上就直接切备用（12-06 总控定
# ≤ 20 秒）。只管建连接，出图本身仍按 ``timeout`` 等
IMAGE_CONNECT_TIMEOUT = 20.0
# 算「连不上」的错误：连接超时、连接被拒和域名解析失败（后两种 httpx 报 ConnectError）
_UNREACHABLE = (httpx.ConnectTimeout, httpx.ConnectError)


def storyboard_image(
    settings: Settings,
    prompt: str,
    references: list[Path],
    aspect: str,
    model: str,
    *,
    timeout: float = 300,
    limit: int = EDIT_REFERENCES,
    fail_fast: bool = False,
) -> tuple[bytes, str | None]:
    """Image-to-image on the product photos so the product itself is kept.

    Returns the image bytes and, when the route hosts the result, its public URL.

    ``fail_fast``: the caller has a fallback route for this image. Connecting
    then waits at most ``IMAGE_CONNECT_TIMEOUT`` seconds, and a channel that
    cannot be reached (connect timeout, refused, DNS) raises
    ``ImageUnreachable`` at once instead of being sent again. Busy answers,
    rejections and read timeouts are handled as before.
    """
    base, key = gateway(settings)
    files = [
        (
            "image[]" if len(references) > 1 else "image",
            (upload_name(p), p.read_bytes(), media_type(p)),
        )
        for p in references[:limit]
    ]
    upstream = HOSTED_IMAGE_MODELS.get(model, model)
    last = EcomVideoError("ECOM_VIDEO_IMAGE_UNAVAILABLE", "分镜图服务暂时不可用。")
    busy = rejected = full = 0
    while busy < 2:
        try:
            response = httpx.post(
                base + "/v1/images/edits",
                headers={"Authorization": f"Bearer {key}"},
                data={
                    "model": upstream,
                    "prompt": prompt,
                    "n": "1",
                    "size": image_size(aspect, upstream),
                },
                files=files,
                timeout=(
                    httpx.Timeout(timeout, connect=IMAGE_CONNECT_TIMEOUT)
                    if fail_fast
                    else timeout
                ),
            )
        except httpx.HTTPError as exc:
            if fail_fast and isinstance(exc, _UNREACHABLE):
                logger.warning(
                    "ecom video image unreachable model=%s error=%s",
                    upstream,
                    type(exc).__name__,
                )
                raise ImageUnreachable(
                    "ECOM_VIDEO_IMAGE_UNAVAILABLE", "分镜图服务暂时不可用。"
                ) from None
            busy += 1
            time.sleep(3)
            continue
        if says_quota(response.status_code, response.text):
            # 额度用完：重发也一样，立即失败（12-03 每镜白白重发 2–3 次）
            raise quota_error("main", "image", upstream, response.status_code)
        if response.status_code >= 400 and channel_full(response.text):
            # 通道忙（488 queue_full 排队满、466 image_capacity_unavailable 容量
            # 不足）：是忙，不是拒绝（12-04 正式站 c07f169b、fa14a61b，桌拍实测、
            # dev 都碰到）。按返回体里的 code 认，不看状态码。隔 15/30/45/60 秒
            # 原样再发（在后台任务里等，一张图最多多等 150 秒），不占「被拒」的
            # 重发次数；仍然忙就提示稍后再试，不让用户去改画面描述
            full += 1
            logger.warning(
                "ecom video image busy model=%s status=%s code=%s attempt=%s",
                upstream,
                response.status_code,
                image_error_code(response.text) or "-",
                full,
            )
            if full <= IMAGE_FULL_RETRIES:
                time.sleep(IMAGE_FULL_WAIT * full)
                continue
            raise EcomVideoError("ECOM_VIDEO_IMAGE_UNAVAILABLE", IMAGE_BUSY_MESSAGE)
        if response.status_code >= 500 or response.status_code == 429:
            busy += 1
            time.sleep(3 * busy)
            continue
        if response.status_code >= 400:
            logger.warning(
                "ecom video image rejected model=%s status=%s attempt=%s body=%s",
                upstream,
                response.status_code,
                rejected + 1,
                response.text[:300],
            )
            # 偶发拒绝：同样的请求再发一次通常就过（12-02 小样 10 条里 2 次）；
            # 明说是内容审核的不重发
            final = rejection_is_final(response.text)
            if rejected < IMAGE_REJECT_RETRIES and not final:
                rejected += 1
                time.sleep(IMAGE_REJECT_WAIT)
                continue
            raise ImageRejected(
                "ECOM_VIDEO_IMAGE_REJECTED",
                IMAGE_REVIEW_MESSAGE if final else IMAGE_REFUSED_MESSAGE,
                final=final,
            )
        try:
            item = response.json()["data"][0]
            if item.get("b64_json"):
                return base64.b64decode(item["b64_json"]), None
            url = item["url"]
            if not isinstance(url, str) or not url.startswith("https://"):
                raise ValueError
            fetched = httpx.get(url, timeout=120, follow_redirects=True)
            fetched.raise_for_status()
            return fetched.content, url
        except Exception:
            busy += 1
            last = EcomVideoError(
                "ECOM_VIDEO_IMAGE_INVALID", "分镜图服务返回的图片读不出来。"
            )
    raise last


# 生图被拒（4xx）后原样重发的次数与间隔：和视频自动重提同为 2 次；仍在同一笔
# 预扣里，不另扣积分
IMAGE_REJECT_RETRIES = 2
IMAGE_REJECT_WAIT = 8.0
IMAGE_QUEUE_FULL = "queue_full"  # 通道回复里的排队满标记（488）
# 出图通道说「忙」的错误码（返回体 error.code）：排队满（488 queue_full）、
# 容量不足（466 image_capacity_unavailable「模型服务暂时不可用，请稍后重试」，
# 12-04 正式站 20 分钟 29 次）。等一会儿原样重发就能过，和画面描述无关
IMAGE_BUSY_CODES = frozenset({IMAGE_QUEUE_FULL, "image_capacity_unavailable"})
# 错误码里带这些词的也算忙（同一类容量问题，通道换个说法）
_BUSY_CODE_WORDS = ("capacity", "queue_full", "overload", "busy", "temporarily")
IMAGE_BUSY_MESSAGE = "图片服务繁忙，请稍后再试。"
# 真正被拒（不是忙）时的提示。只有回复里明说是内容审核的，才让用户换个画面说法；
# 别的拒绝多半是偶发（12-04 正式站口播 fa14a61b 同类拒绝原样重发有的能过），
# 让用户直接重试，不叫人去改描述
IMAGE_REVIEW_MESSAGE = "这张画面没有通过图片服务的内容审核，可以换一种画面说法再试。"
IMAGE_REFUSED_MESSAGE = "这张画面这次没有生成成功，可以直接重试。"
_FINAL_REJECTIONS = (
    "moderation",
    "content_policy",
    "safety",
    "sensitive",
    "violat",
    "审核",
    "违规",
    "敏感",
)


# 出图通道忙（返回体里 code=queue_full / image_capacity_unavailable 等）：不是
# 被拒，隔 15、30、45、60 秒再发；提示文案分镜图、桌拍首帧、画布生图三处共用
# IMAGE_BUSY_MESSAGE
IMAGE_FULL_RETRIES = 4
IMAGE_FULL_WAIT = 15.0


def image_error_code(text: str) -> str:
    """``error.code`` (or a top-level ``code``) of a channel reply, lowercased."""
    try:
        body = json.loads(text)
    except (ValueError, TypeError):
        return ""
    if not isinstance(body, dict):
        return ""
    error = body.get("error")
    code = error.get("code") if isinstance(error, dict) else body.get("code")
    return str(code).strip().lower() if code not in (None, "") else ""


def channel_full(text: str) -> bool:
    """The image channel says it is busy (queue full / no capacity): retry later.

    Decided by the reply's error code, not the HTTP status. A reply that names
    content review is never "busy", whatever its code says.
    """
    if rejection_is_final(text):
        return False
    code = image_error_code(text)
    if code:
        return code in IMAGE_BUSY_CODES or any(w in code for w in _BUSY_CODE_WORDS)
    # 返回体不是 JSON（或没有 code）：仍认字面的 queue_full
    return IMAGE_QUEUE_FULL in text


# ------------------------------------------------------------------ 首帧备用线路

# 主通道生图这几种失败时可以切备用线路：额度用完（ChannelQuota）、5xx/429 重发后
# 仍不行、超时、连不上（都归在 ECOM_VIDEO_IMAGE_UNAVAILABLE）。审核拒绝
# （ImageRejected）、返回的图读不出来、没配置都不切。
FALLBACK_CODES = frozenset({QUOTA_CODE, "ECOM_VIDEO_IMAGE_UNAVAILABLE"})
FALLBACK_SIZES = LEGACY_IMAGE_SIZES  # 没实测过自定义尺寸：要 1024x1536 再裁


def takes_data_frame(model: str) -> bool:
    """Whether video ``model`` takes its first frame as a data URI.

    A fallback frame has no hosted public URL (and the URL artflow may answer
    with is of the uncropped 2:3 picture), so only these models can use it;
    MiniMax-H3 takes no frame, main-channel Seedance and the wuye models only
    take public URLs.
    """
    spec = VIDEO_MODEL_IDS.get(model)
    return spec is not None and spec.reference == "data"


def fallback_on(settings: Settings) -> bool:
    """The switch is on and the route is configured."""
    return (
        bool(getattr(settings, "ecom_frame_fallback", False))
        and settings.image_base_url.startswith("https://")
        and bool(settings.image_api_key.get_secret_value().strip())
    )


def fallback_ready(settings: Settings, exc: EcomVideoError) -> bool:
    """The switch is on, the route is configured and ``exc`` is worth switching."""
    return (
        fallback_on(settings)
        and exc.code in FALLBACK_CODES
        and not isinstance(exc, ImageRejected)
    )


def fallback_possible(settings: Settings, video_model: str) -> bool:
    """A frame for ``video_model`` could switch to the fallback route: pass this
    as ``storyboard_image(fail_fast=...)``."""
    return fallback_on(settings) and takes_data_frame(video_model)


def crop_to_aspect(data: bytes, aspect: str) -> bytes:
    """Centre-crop to the video aspect (1024x1536 is 2:3, not 9:16) as PNG."""
    width, height = ASPECTS.get(aspect, ASPECTS["9:16"])
    with Image.open(io.BytesIO(data)) as opened:
        image = ImageOps.exif_transpose(opened).convert("RGB")
    ratio = width / height
    if abs(image.width / image.height - ratio) > 0.01:
        if image.width / image.height > ratio:
            box_w, box_h = round(image.height * ratio), image.height
        else:
            box_w, box_h = image.width, round(image.width / ratio)
        left = (image.width - box_w) // 2
        top = (image.height - box_h) // 2
        image = image.crop((left, top, left + box_w, top + box_h))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def fallback_image(
    settings: Settings,
    prompt: str,
    references: list[Path],
    aspect: str,
    *,
    size: str | None = None,
    crop: bool = True,
    timeout: float = 300,
) -> bytes:
    """One image-to-image on the fallback route (artflow), cropped to ``aspect``.

    ``size`` overrides the size asked for; ``crop=False`` leaves the cropping
    to the caller (the generation base crops every image itself).

    Sent once: this already is the second route, and the caller has waited out
    the main one. Never returns a URL: whatever artflow hosts is the uncropped
    picture, not the frame we keep.
    """
    base = settings.image_base_url.strip().rstrip("/")
    key = settings.image_api_key.get_secret_value().strip()
    model = settings.image_model
    unavailable = EcomVideoError(
        "ECOM_VIDEO_FALLBACK_UNAVAILABLE", "首帧图备用线路也没有出图，请稍后重试。"
    )
    files = [
        (
            "image[]" if len(references) > 1 else "image",
            (upload_name(p), p.read_bytes(), media_type(p)),
        )
        for p in references[:4]
    ]
    try:
        response = httpx.post(
            base + "/v1/images/edits",
            headers={"Authorization": f"Bearer {key}"},
            data={
                "model": model,
                "prompt": prompt,
                "n": "1",
                "size": size or FALLBACK_SIZES.get(aspect, FALLBACK_SIZES["9:16"]),
            },
            files=files,
            timeout=timeout,
        )
    except httpx.HTTPError as exc:
        logger.warning("ecom frame fallback unreachable error=%s", type(exc).__name__)
        raise unavailable from None
    if response.status_code >= 400:
        logger.warning(
            "ecom frame fallback rejected model=%s status=%s body=%s",
            model,
            response.status_code,
            response.text[:300],
        )
        if 400 <= response.status_code < 500 and rejection_is_final(response.text):
            raise ImageRejected(
                "ECOM_VIDEO_IMAGE_REJECTED",
                "分镜图没有生成成功，可以改一下画面描述再试。",
                final=True,
            )
        raise unavailable
    try:
        item = response.json()["data"][0]
        if item.get("b64_json"):
            raw = base64.b64decode(item["b64_json"])
        else:
            url = item["url"]
            if not isinstance(url, str) or not url.startswith("https://"):
                raise ValueError("url")
            fetched = httpx.get(url, timeout=120, follow_redirects=True)
            fetched.raise_for_status()
            raw = fetched.content
        if not crop:
            Image.open(io.BytesIO(raw)).verify()
            return raw
        return crop_to_aspect(raw, aspect)
    except Exception:
        raise EcomVideoError(
            "ECOM_VIDEO_IMAGE_INVALID", "分镜图服务返回的图片读不出来。"
        ) from None


def rejection_is_final(text: str) -> bool:
    """A rejection that names content review: sending it again will not help."""
    lowered = text.lower()
    return any(token in lowered for token in _FINAL_REJECTIONS)


# ------------------------------------------------------------------ 视频

MOCK_PREFIX = "mock-"
DONE = {"completed", "succeeded", "success"}
FAILED = {"failed", "error", "cancelled", "canceled"}


# 一个参考素材：本机文件 + 公网地址（没有就是 None）
Ref = tuple[Path, str | None]


def media_data_uri(path: Path) -> str:
    """data URI with the right type for images, clips and audio."""
    mime = media_type(path)
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()


def wuye_images(
    first: Ref | None, refs: Sequence[Ref], last: Ref | None
) -> tuple[list[Ref], str]:
    """无夜：首帧、参考图、尾帧依次进 referenceImages；返回 (图, 提示词前缀)。

    Only a first frame keeps the wording verified on Muse/Seedance. With two
    or more images every one is named as @图N: 无夜's docs say an array item
    without its @图N in the prompt gets the submission rejected.
    """
    images = [*([first] if first else []), *refs, *([last] if last else [])]
    if not images:
        return images, ""
    if len(images) == 1 and first is not None:
        return images, "以参考图1作为视频首帧。"
    lead = "以@图1作为视频首帧。" if first is not None else ""
    start = 2 if first is not None else 1
    if refs:
        names = "、".join(f"@图{n}" for n in range(start, start + len(refs)))
        lead += f"参考{names}。"
    if last is not None:
        lead += f"以@图{len(images)}作为视频尾帧。"
    return images, lead


def submit_seconds(model: str, seconds: float) -> int:
    """The length ``submit_video`` really sends for ``seconds`` (nearest step).

    A model only makes the lengths in its registry entry; anything else is
    snapped to the nearest one, which may be SHORTER (7 becomes 6). Callers
    that cut to a voice-over must use ``seconds_at_least`` instead and plan
    the shot with the value it returns.
    """
    entry = registry.for_upstream("video", model)
    if entry is None:
        raise EcomVideoError("ECOM_VIDEO_MODEL_UNKNOWN", "这个视频模型暂不可用。")
    return registry.nearest_seconds(entry, seconds)


def seconds_at_least(model: str, needed: float) -> int | None:
    """The shortest length the model makes that is not shorter than ``needed``.

    None when even its longest clip is too short: split the shot.
    """
    entry = registry.for_upstream("video", model)
    if entry is None:
        raise EcomVideoError("ECOM_VIDEO_MODEL_UNKNOWN", "这个视频模型暂不可用。")
    return registry.seconds_at_least(entry, needed)


# 通道不收画幅字段的型号：把画幅写在提示词开头
ASPECT_WORDS = {
    "9:16": "竖屏 9:16 画面。",
    "16:9": "横屏 16:9 画面。",
    "1:1": "方形 1:1 画面。",
}


def main_body(
    entry: registry.ModelSpec,
    *,
    prompt: str,
    seconds: int,
    aspect: str,
    resolution: str,
    first: str | None,
    refs: Sequence[str] = (),
) -> dict[str, Any]:
    """The main channel's /v1/videos body for one model.

    ``refs``: reference images (URL or data URI, already chosen by the caller)
    for the ``reference_image`` role. Where they go is the registry's
    ``wire["reference_image"]``; ``metadata.content`` means one
    ``{"type": "image_url", "role": "reference_image"}`` item each inside
    ``metadata`` (the channel merges metadata into the upstream task body).

    Where the aspect and the first frame go differs per model and comes from
    the registry (``aspect_wire`` / ``frame_wire`` / ``send_resolution``), as
    probed on 12-03: Seedance refuses a top-level ``aspect_ratio`` and wants
    ``metadata.ratio``, and only honours a first frame sent as ``images``
    (an array of public URLs); MiniMax-H3 takes no aspect field at all, so
    the orientation is written at the start of the prompt.
    """
    body: dict[str, Any] = {
        "model": entry.upstream or entry.id,
        "prompt": prompt,
        "seconds": str(seconds),
    }
    if entry.aspect_wire == "metadata.ratio":
        body["metadata"] = {"ratio": aspect}
    elif entry.aspect_wire == "prompt":
        body["prompt"] = ASPECT_WORDS.get(aspect, "") + prompt
    else:
        body["aspect_ratio"] = aspect
    if entry.send_resolution or len(entry.resolutions) > 1:
        body["resolution"] = (
            resolution
            if resolution in entry.resolutions or not entry.resolutions
            else entry.resolutions[0]
        )
    if first is not None:
        if not entry.caps.first_frame:
            # 登记为不收首帧的型号：宁可不提交，也不悄悄丢掉这张图
            raise EcomVideoError(
                "ECOM_VIDEO_INPUT_UNSUPPORTED",
                f"{entry.label} 不支持首帧图，请去掉图片或换一个模型。",
            )
        body[entry.frame_wire] = [first] if entry.frame_wire == "images" else first
        if entry.frame_mention:
            body["prompt"] = entry.frame_mention + body["prompt"]
    if refs:
        field = entry.wire.get("reference_image")
        if not field or len(refs) > entry.caps.max_ref_images:
            raise EcomVideoError(
                "ECOM_VIDEO_INPUT_UNSUPPORTED",
                f"{entry.label} 最多 {entry.caps.max_ref_images} 张参考图。"
                if field
                else f"{entry.label} 不支持参考图，请去掉后再试。",
            )
        if first is not None and not entry.caps.refs_with_frames:
            raise EcomVideoError(
                "ECOM_VIDEO_INPUT_UNSUPPORTED",
                f"{entry.label} 的首帧和参考图不能同时用。",
            )
        if field == "metadata.content":
            metadata = dict(body.get("metadata") or {})
            metadata["content"] = [
                {
                    "type": "image_url",
                    "image_url": {"url": ref},
                    "role": "reference_image",
                }
                for ref in refs
            ]
            body["metadata"] = metadata
        else:
            body[field] = list(refs)
    return body


def ref_value(entry: registry.ModelSpec, item: Ref) -> str:
    """How one reference image travels: its public URL, or a data URI when the
    registry says this model takes local pictures as references."""
    path, link = item
    how = entry.ref_reference or entry.reference
    if link and how != "data":
        return link
    return reference_data_uri(path)


REF_MAX_SIDE = 1600


def reference_data_uri(path: Path) -> str:
    """A reference picture as a JPEG data URI no larger than ``REF_MAX_SIDE``.

    Phone photos and generated PNGs run to several MB; as base64 several of them
    would make the request body huge. Pictures it cannot open go as they are.
    """
    try:
        with Image.open(path) as image:
            picture = image.convert("RGB")
            picture.thumbnail((REF_MAX_SIDE, REF_MAX_SIDE))
            buffer = io.BytesIO()
            picture.save(buffer, "JPEG", quality=90)
    except (OSError, Image.DecompressionBombError):
        return media_data_uri(path)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


@dataclass(frozen=True)
class Submitted:
    """A created clip task and the length that was really asked for."""

    task_id: str
    seconds: int


def submit_video(
    settings: Settings,
    *,
    model: str,
    prompt: str,
    seconds: int,
    aspect: str,
    resolution: str,
    first_frame: Ref | None = None,
    last_frame: Ref | None = None,
    reference_images: Sequence[Ref] = (),
    reference_videos: Sequence[Ref] = (),
    reference_audios: Sequence[Ref] = (),
) -> str:
    """``submit_clip`` for callers that only need the task id."""
    return submit_clip(
        settings,
        model=model,
        prompt=prompt,
        seconds=seconds,
        aspect=aspect,
        resolution=resolution,
        first_frame=first_frame,
        last_frame=last_frame,
        reference_images=reference_images,
        reference_videos=reference_videos,
        reference_audios=reference_audios,
    ).task_id


def submit_clip(
    settings: Settings,
    *,
    model: str,
    prompt: str,
    seconds: int,
    aspect: str,
    resolution: str,
    first_frame: Ref | None = None,
    last_frame: Ref | None = None,
    reference_images: Sequence[Ref] = (),
    reference_videos: Sequence[Ref] = (),
    reference_audios: Sequence[Ref] = (),
) -> Submitted:
    """Create the clip task; inputs go by role, like the generation base's jobs.

    The project flow fills only ``first_frame`` today. How each role travels
    comes from the registry (``reference`` for image inputs, ``wire`` for the
    others); a role the model cannot take was refused before we get here, and
    one without a registered field is an error rather than silently dropped.

    The answer carries the length really submitted (see ``submit_seconds``).
    """
    spec = VIDEO_MODEL_IDS.get(model)
    entry = registry.for_upstream("video", model)
    if spec is None or entry is None:
        raise EcomVideoError("ECOM_VIDEO_MODEL_UNKNOWN", "这个视频模型暂不可用。")
    length = registry.nearest_seconds(entry, seconds)
    if length != seconds:
        logger.warning(
            "ecom video seconds snapped model=%s asked=%s submitted=%s",
            model,
            seconds,
            length,
        )
    if settings.ecom_video_mock:
        return Submitted(f"{MOCK_PREFIX}{time.time():.3f}-{uuid4().hex[:10]}", length)

    def own_channel() -> str:
        return _submit_own(
            settings,
            spec,
            entry,
            prompt=prompt,
            length=length,
            aspect=aspect,
            resolution=resolution,
            first_frame=first_frame,
            last_frame=last_frame,
            reference_images=reference_images,
            reference_videos=reference_videos,
            reference_audios=reference_audios,
        )

    task_id = submit_rotating(
        settings,
        entry,
        own_channel,
        prompt=prompt,
        seconds=length,
        aspect=aspect,
        first=first_frame,
        extra_inputs=bool(
            last_frame or reference_images or reference_videos or reference_audios
        ),
        busy=("ECOM_VIDEO_SUBMIT_BUSY", BUSY_MESSAGE),
        unavailable="ECOM_VIDEO_MODEL_UNAVAILABLE",
    )
    return Submitted(task_id, length)


# 提交视频建连接最多等几秒：连不上就算「没受理」，有备用线路时立即换（出片本身仍按
# 总超时等）
SUBMIT_CONNECT_TIMEOUT = 20.0
SUBMIT_TIMEOUT = httpx.Timeout(120.0, connect=SUBMIT_CONNECT_TIMEOUT)


def _submit_own(
    settings: Settings,
    spec: VideoModel,
    entry: registry.ModelSpec,
    *,
    prompt: str,
    length: int,
    aspect: str,
    resolution: str,
    first_frame: Ref | None,
    last_frame: Ref | None,
    reference_images: Sequence[Ref],
    reference_videos: Sequence[Ref],
    reference_audios: Sequence[Ref],
) -> str:
    """One submission on the model's own channel; returns the task id."""
    model = spec.id
    base, key = video_gateway(settings, model)
    pictures = [first_frame, last_frame]
    if not entry.ref_reference:
        pictures += list(reference_images)  # 参考图和首帧同一种传法
    elif entry.ref_reference == "url":
        pictures += [item for item in reference_images if not item[1]]
    if spec.reference == "url" and any(
        item is not None and not item[1] for item in pictures
    ):
        raise EcomVideoError(
            "ECOM_VIDEO_REFERENCE_URL_REQUIRED",
            f"{spec.label} 需要重新出一次分镜图才能生成。",
        )
    others: dict[str, Sequence[Ref]] = {
        "reference_video": reference_videos,
        "reference_audio": reference_audios,
    }
    body: dict[str, Any]
    if spec.channel == "wuye":
        images, lead = wuye_images(first_frame, reference_images, last_frame)
        body = {
            "model": model,
            "prompt": lead + prompt,
            "duration": length,
            "ratio": aspect,
            "resolution": resolution
            if resolution in spec.resolutions
            else spec.resolutions[0],
        }
        if images:
            body["referenceImages"] = [link for _, link in images]
    else:
        first: str | None = None
        if first_frame is not None:
            path, link = first_frame
            first = link if spec.reference == "url" else data_uri(path)
        body = main_body(
            entry,
            prompt=prompt,
            seconds=length,
            aspect=aspect,
            resolution=resolution,
            first=first,
            refs=[ref_value(entry, item) for item in reference_images],
        )
        others["last_frame"] = [last_frame] if last_frame is not None else []
    for role, items in others.items():
        if not items:
            continue
        field = entry.wire.get(role)
        if not field:
            raise EcomVideoError(
                "ECOM_VIDEO_INPUT_UNSUPPORTED",
                f"{spec.label} 暂不支持这次带的素材，请调整后再试。",
            )
        body[field] = [link or media_data_uri(path) for path, link in items]
    try:
        response = httpx.post(
            base + "/v1/videos",
            headers={"Authorization": f"Bearer {key}"},
            json=body,
            timeout=SUBMIT_TIMEOUT,
        )
    except httpx.HTTPError as exc:
        # 引擎最多自动重发 1 次：超时的那次可能已经建了任务（约 ¥0.2，总控定的取舍）
        raise unreachable_error(exc) from None
    if response.status_code >= 400:
        raise submit_refusal(
            response, channel=spec.channel, model=model, label=spec.label
        )
    return task_id_of(response)


def unreachable_error(exc: httpx.HTTPError) -> SubmitBusy:
    """A submission without an answer; ``sent=False`` when it never connected."""
    return SubmitBusy(
        "ECOM_VIDEO_SUBMIT_UNAVAILABLE",
        "视频服务暂时连不上，请稍后重试。",
        kind="connect",
        sent=not isinstance(exc, _UNREACHABLE),
    )


def task_id_of(response: httpx.Response) -> str:
    try:
        body = response.json()
        task_id = body.get("id") or body.get("task_id")
    except Exception:
        task_id = None
    if not isinstance(task_id, str) or not task_id:
        raise EcomVideoError("ECOM_VIDEO_SUBMIT_INVALID", "视频服务没有返回任务编号。")
    return task_id


def submit_refusal(
    response: httpx.Response, *, channel: str, model: str, label: str
) -> EcomVideoError:
    """The error for a refused submission (status >= 400)."""
    logger.warning(
        "ecom video submit rejected channel=%s model=%s status=%s body=%s",
        channel,
        model,
        response.status_code,
        response.text[:300],
    )
    if says_quota(response.status_code, response.text):
        # 额度用完：不自动重提，立即失败（有备用线路时换线）
        return quota_error(channel, "video", model, response.status_code)
    if says_no_channel(response.text):
        # 先于「503 繁忙」判：这条线路没有渠道，重提也一样
        return EcomVideoError(
            "ECOM_VIDEO_MODEL_UNAVAILABLE",
            f"{label} 这条线路暂时不可用，请稍后再试。",
        )
    if says_busy(response.status_code, response.text):
        return SubmitBusy("ECOM_VIDEO_SUBMIT_BUSY", BUSY_MESSAGE, kind="gateway")
    if says_text_reply(response.text):
        return SubmitBusy("ECOM_VIDEO_SUBMIT_REFUSED", REFUSED_MESSAGE, kind=REFUSED)
    if (
        "source_fetch_failed" in response.text
        or "reference_images_unreachable" in response.text
        or "素材下载失败" in response.text
    ):
        return EcomVideoError(
            "ECOM_VIDEO_REFERENCE_EXPIRED",
            "分镜图的在线地址已失效，请重出这一镜的分镜图再生成。",
        )
    return EcomVideoError(
        "ECOM_VIDEO_SUBMIT_REJECTED", "视频服务没有接受这个镜头，请稍后重试。"
    )


def says_busy(status: int, text: str) -> bool:
    """The channel did not take the submission for now: 429, any 5xx, or
    ``model_temporarily_unavailable``. Quota and "no channel" are decided first."""
    return status == 429 or status >= 500 or says_resubmit(text)


# ------------------------------------------------------------------ 通道轮换
#
# 登记了备用线路（``ModelSpec.backups``）的型号，提交时按 ``ecom_video_route_order``
# 的通道顺序试：一条「没受理」就立即换下一条（不等、不算自动重提次数）。没受理 =
# 连不上（没建上连接）、429 / 5xx / 网关忙、无可用渠道、额度不足、提交时就被文字回复
# 式拒绝、线路尚未配置。已受理后失败（任务失败、超时、取不到片）照旧走引擎的自动重提，
# 重提时再按顺序从头试。读超时（请求可能已经到了通道）不换线，仍按「连不上」重发。
#
# 备用线路建的任务，任务编号前面带通道名（``wuye:task_xxx``），存在镜头 / 任务原来的
# 任务编号字段里：查询、下载都按它找通道，也方便对账。用户看到的型号、时长和积分都
# 不变：无夜 Muse 只有 15/30/60 秒整段，取不短于所需的最短一档，下载后裁回所选时长。

#
# 备用线路只发验证过的请求形状：JSON，首帧放 referenceImages（公网地址），或者不带图。
# 首帧只有本机文件（上传图、首帧备用线路出的图）时不换线：12-09 实测无夜 Muse-15秒
# 以表单文件带首帧、提示词另加「只取前 5 秒」，提交受理（3.5 秒）但 235 秒后判失败
# （video_generation_failed，积分退回）；带公网地址的首帧 + 原提示词 12-0x 出过片。
# 提示词也原样发，不加「只取前 N 秒」之类的话。

ROUTE_SEP = ":"
BACKUP_CHANNELS = frozenset({"wuye"})


def route_task(channel: str, task_id: str) -> str:
    """The stored task id of a task created on a backup channel."""
    return f"{channel}{ROUTE_SEP}{task_id}"


def task_channel(task_id: str) -> tuple[str | None, str]:
    """``(backup channel, channel's own id)``; ``(None, task_id)`` for the model's
    own channel (ids stored before rotation existed included)."""
    head, sep, rest = task_id.partition(ROUTE_SEP)
    if sep and rest and head in BACKUP_CHANNELS:
        return head, rest
    return None, task_id


def route_order(settings: Settings) -> list[str]:
    order: list[str] = []
    for item in str(getattr(settings, "ecom_video_route_order", "") or "").split(","):
        name = item.strip().lower()
        if name and name not in order:
            order.append(name)
    return order


def channel_ready(settings: Settings, channel: str) -> bool:
    try:
        channel_gateway(settings, channel)
    except EcomVideoError:
        return False
    return True


def plan_routes(
    settings: Settings,
    entry: registry.ModelSpec,
    *,
    seconds: int,
    aspect: str,
    first: Ref | None,
    extra_inputs: bool,
) -> list[registry.ModelSpec]:
    """Registry entries to try in order: ``entry`` and its usable backups.

    A backup is skipped when its channel is not configured, it lacks the
    aspect, cannot cover ``seconds``, or there is a first frame without a
    public URL (or one it cannot take). Inputs beyond the
    first frame (tail frame, references) never switch: the backups were only
    checked with a first frame.
    """
    if not entry.backups or extra_inputs:
        return [entry]
    candidates: dict[str, registry.ModelSpec] = {entry.channel: entry}
    for backup_id in entry.backups:
        backup = registry.MODEL_IDS.get(backup_id)
        if (
            backup is None
            or backup.kind != "video"
            or backup.channel in candidates
            or backup.channel not in BACKUP_CHANNELS
            or aspect not in backup.aspects
            or registry.seconds_at_least(backup, seconds) is None
            or (first is not None and not (backup.caps.first_frame and first[1]))
            or not channel_ready(settings, backup.channel)
        ):
            continue
        candidates[backup.channel] = backup  # 同一通道取最短的一档（按短到长登记）
    order = [candidates[name] for name in route_order(settings) if name in candidates]
    return order or [entry]


def not_accepted(exc: EcomVideoError) -> bool:
    """The channel did not take the submission: worth trying another channel."""
    if isinstance(exc, ChannelQuota):
        return True
    if isinstance(exc, SubmitBusy):
        return exc.kind != "connect" or not exc.sent
    return exc.code.endswith(("_MODEL_UNAVAILABLE", "_NOT_CONFIGURED"))


def submit_rotating(
    settings: Settings,
    entry: registry.ModelSpec,
    own_channel: Any,
    *,
    prompt: str,
    seconds: int,
    aspect: str,
    first: Ref | None,
    extra_inputs: bool,
    busy: tuple[str, str],
    unavailable: str,
) -> str:
    """Submit on the channels in the configured order; returns the stored task id.

    ``own_channel()`` submits on ``entry``'s channel exactly as before rotation
    existed. When every channel missed: a busy-type miss (the engine waits and
    resubmits) wins, then a quota miss of the first channel, otherwise a
    "no line available" error (code ``unavailable``).
    """
    routes = plan_routes(
        settings,
        entry,
        seconds=seconds,
        aspect=aspect,
        first=first,
        extra_inputs=extra_inputs,
    )
    if routes == [entry]:
        return str(own_channel())
    misses: list[EcomVideoError] = []
    for index, route in enumerate(routes):
        try:
            if route is entry:
                task_id = str(own_channel())
            else:
                task_id = submit_backup(
                    settings,
                    route,
                    prompt=prompt,
                    seconds=seconds,
                    aspect=aspect,
                    first=first,
                )
        except EcomVideoError as exc:
            if index == 0 and not not_accepted(exc):
                raise  # 第一条线路明确拒绝（审核、素材问题…）：换线也一样
            logger.warning(
                "video route missed model=%s channel=%s route=%s code=%s kind=%s",
                entry.id,
                route.channel,
                route.id,
                exc.code,
                getattr(exc, "kind", "-"),
            )
            misses.append(exc)
            continue
        if index:
            logger.warning(
                "video route switched model=%s channel=%s route=%s seconds=%s task=%s",
                entry.id,
                route.channel,
                route.id,
                seconds,
                task_id,
            )
        return task_id
    busy_miss = next((m for m in misses if isinstance(m, SubmitBusy)), None)
    if busy_miss is not None:
        if busy_miss is misses[0]:
            raise busy_miss
        raise SubmitBusy(busy[0], busy[1], kind=busy_miss.kind, sent=busy_miss.sent)
    if isinstance(misses[0], ChannelQuota):
        raise misses[0]
    raise EcomVideoError(
        unavailable, f"{entry.label} 的生成线路暂时都不可用，请稍后再试。"
    )


def submit_backup(
    settings: Settings,
    spec: registry.ModelSpec,
    *,
    prompt: str,
    seconds: int,
    aspect: str,
    first: Ref | None,
) -> str:
    """One submission on a backup channel (无夜 /v1/videos, JSON); returns
    ``route_task(channel, id)``.

    The length is the shortest one the backup makes that covers ``seconds``
    (the clip is cut back on download). The first frame, if any, goes as its
    public URL in ``referenceImages`` (``plan_routes`` only lets frames with
    one through); the prompt is sent as it is.
    """
    if first is not None and not first[1]:
        raise EcomVideoError(
            "ECOM_VIDEO_REFERENCE_URL_REQUIRED", f"{spec.label} 需要首帧的在线地址。"
        )
    base, key = channel_gateway(settings, spec.channel, spec.label)
    length = registry.seconds_at_least(spec, seconds) or max(spec.seconds)
    images, lead = wuye_images(first, (), None)
    model = spec.upstream or spec.id
    body: dict[str, Any] = {
        "model": model,
        "prompt": lead + prompt,
        "duration": length,
        "ratio": aspect,
        "resolution": spec.resolutions[0] if spec.resolutions else "720p",
    }
    if images:
        body["referenceImages"] = [link for _, link in images]
    try:
        response = httpx.post(
            base + "/v1/videos",
            headers={"Authorization": f"Bearer {key}"},
            json=body,
            timeout=SUBMIT_TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise unreachable_error(exc) from None
    if response.status_code >= 400:
        raise submit_refusal(
            response, channel=spec.channel, model=model, label=spec.label
        )
    return route_task(spec.channel, task_id_of(response))


def trim_clip(settings: Settings, path: Path, seconds: float) -> None:
    """Cut a backup channel's longer clip back to the length that was asked for."""
    out = path.with_name(path.stem + ".trim.mp4")
    args = [
        settings.video_editing_ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(path),
        "-t",
        f"{float(seconds):.3f}",
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        str(out),
    ]
    try:
        result = subprocess.run(args, capture_output=True, timeout=300, check=False)
        ok = result.returncode == 0 and out.is_file() and out.stat().st_size > 10_000
    except (OSError, subprocess.SubprocessError):
        ok = False
    if not ok:
        out.unlink(missing_ok=True)
        path.unlink(missing_ok=True)  # 没裁的整段不能当成这一镜用
        logger.warning("video backup clip trim failed file=%s", path.name)
        raise EcomVideoError(
            "ECOM_VIDEO_DOWNLOAD_FAILED", "视频已生成但处理失败，请重试这个镜头。"
        )
    out.replace(path)


@dataclass(frozen=True)
class VideoState:
    """One status answer; on failure ``code``/``message`` come from the channel."""

    state: str  # done | failed | pending
    code: str = ""
    message: str = ""


# 上游模型偶发用一段文字回复代替出片（同样的首帧和提示词重提通常能过）
TEXT_REPLY = "upstream_text_reply"
# 通道判失败时值得原样重提的错误码（对所有模型一样）。主通道的文字回复式拒绝；
# 其他通道有已知的同类错误码时加在这里，其余失败走通用失败
# 无夜文档：「上游该模型线路短时不可用（自动恢复中），稍等片刻重新提交即可」
WUYE_UNAVAILABLE = "model_temporarily_unavailable"
# 12-04 起主通道把同一类回复（「这个视频我现在做不了，账号所在地区不可用…」）
# 换成了这个码：任务判失败、回复是一段说明。和文字回复一样原样重提
SELECTION_REQUIRED = "upstream_selection_required"
# 12-06 23:08 起主通道（yy）muse-video 约 30% 的任务以「上游 Session 已失效」判失败，
# 同一时间其他任务照常出片、原样重提一般能过：和文字回复一样原样重提，
# 次数算在同一个重提上限里
SESSION_EXPIRED = "upstream_session_expired"
RETRY_CODES = frozenset(
    {TEXT_REPLY, SELECTION_REQUIRED, SESSION_EXPIRED, WUYE_UNAVAILABLE}
)


# 提交时就被文字回复式拒绝（上游回一段话，比如说地区不支持；同样的请求重提就过）：
# 和网关繁忙一样等一会儿自动重提，算在同一个重提次数里
REFUSED = "refused"
REFUSED_MESSAGE = "视频模型这次没有接受这个镜头，可以直接重试。"


# 这条线路没有可用渠道（12-06 新通道实测：「503 model_not_found: No available channel
# for model muse-video under group ...」）。和 503 繁忙不同，重提也一样，所以不自动
# 重提，直接告诉用户这条线路暂时不可用
NO_CHANNEL_WORDS = ("model_not_found", "no available channel", "无可用渠道")


def says_no_channel(text: str) -> bool:
    """A rejected submission whose body says the model has no channel to run on."""
    lowered = text.lower()
    return any(word in lowered for word in NO_CHANNEL_WORDS)


def says_resubmit(text: str) -> bool:
    """A rejected submission whose body says "try again shortly"."""
    return WUYE_UNAVAILABLE in text


def says_text_reply(text: str) -> bool:
    """A rejected submission that is the upstream model's text-reply refusal.

    Also an expired upstream session (``SESSION_EXPIRED``): resubmitting the
    same request usually goes through, like a text reply.
    """
    return any(
        code in text for code in (TEXT_REPLY, SELECTION_REQUIRED, SESSION_EXPIRED)
    )


def failure_detail(body: Any) -> tuple[str, str]:
    """``(code, message)`` from a failed task body, whatever shape it takes."""
    if not isinstance(body, dict):
        return "", ""
    error = body.get("error")
    if isinstance(error, dict):
        return str(error.get("code") or ""), str(error.get("message") or "")
    message = str(error or body.get("fail_reason") or body.get("message") or "")
    code = str(body.get("code") or "")
    if not code and says_resubmit(message):
        code = WUYE_UNAVAILABLE
    return code, message


def video_status(
    settings: Settings, task_id: str, model: str = "", *, ref: str = ""
) -> str:
    """``done`` | ``failed`` | ``pending`` (see ``video_result``)."""
    return video_result(settings, task_id, model, ref=ref).state


def video_result(
    settings: Settings, task_id: str, model: str = "", *, ref: str = ""
) -> VideoState:
    """One status query: ``done`` | ``failed`` | ``pending``.

    The gateway answers status queries with occasional 504s; anything that is
    not a clear verdict counts as pending and is asked again later.
    """
    if task_id.startswith(MOCK_PREFIX):
        created = float(task_id.split("-")[1])
        ready = time.time() - created >= settings.ecom_video_mock_seconds
        return VideoState("done" if ready else "pending")
    channel, own_id = task_channel(task_id)
    base, key = (
        channel_gateway(settings, channel)
        if channel
        else video_gateway(settings, model)
    )
    try:
        response = httpx.get(
            f"{base}/v1/videos/{own_id}",
            headers={"Authorization": f"Bearer {key}"},
            timeout=45,
        )
        if response.status_code >= 400:
            return VideoState("pending")
        body = response.json()
        status = str(body.get("status") or "").lower()
    except (httpx.HTTPError, ValueError, AttributeError):
        return VideoState("pending")
    if status in DONE:
        return VideoState("done")
    if status in FAILED:
        code, message = failure_detail(body)
        # 通道判失败：记下它返回的原因，方便排查（响应体里没有密钥）
        logger.warning(
            "ecom video failed by channel ref=%s task=%s model=%s status=%s "
            "code=%s message=%s",
            ref,
            task_id,
            model,
            status,
            code,
            message[:200],
        )
        return VideoState("failed", code, message)
    return VideoState("pending")


_MOCK_RENDER = threading.BoundedSemaphore(3)  # 模拟出片吃 CPU，别挤占接口


def _mock_clip(
    settings: Settings, source: Path | None, seconds: int, target: Path
) -> None:
    """模拟通道：用首帧图做一段缓慢推近的片子，只用于联调和压测。"""
    args = [settings.video_editing_ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    if source is not None and source.is_file():
        args += ["-loop", "1", "-i", str(source)]
        motion = (
            "scale=iw*1.12:ih*1.12,"
            f"crop=iw/1.12:ih/1.12:(iw-ow)/2*t/{seconds}:(ih-oh)/2*t/{seconds},"
            "scale=trunc(iw/2)*2:trunc(ih/2)*2"
        )
    else:
        args += ["-f", "lavfi", "-i", "color=c=0x8a8477:s=720x1280"]
        motion = "null"
    args += [
        "-t",
        str(seconds),
        "-vf",
        f"{motion},fps=24,format=yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "30",
        str(target),
    ]
    with _MOCK_RENDER:
        result = subprocess.run(args, capture_output=True, timeout=180, check=False)
    if result.returncode != 0 or not target.is_file():
        raise EcomVideoError("ECOM_VIDEO_DOWNLOAD_FAILED", "模拟视频没有生成成功。")


# 下载成片。通道偶尔传到一半就停住，或者只是一点一点地滴（12-03 稳定性验收里一个 6 秒的
# 片段下了 1.8MB 以后十几分钟没有动静）。正常情况几 MB 的片段几秒就下完，所以：
# 60 秒收不到数据就断开重下；一次下载最多 150 秒，到点也断开重下。
# 4 次加起来不到 11 分钟，在引擎给下载留的 12 分钟之内。
DOWNLOAD_TIMEOUT = httpx.Timeout(60.0, connect=20.0)
DOWNLOAD_ATTEMPT_SECONDS = 150.0


def stream_to_file(url: str, headers: dict[str, str], partial: Path) -> None:
    """把一个地址的内容流式写进 ``partial``；太慢或中途停住抛 ``httpx.HTTPError``。"""
    started = time.monotonic()
    with httpx.stream(
        "GET",
        url,
        headers=headers,
        timeout=DOWNLOAD_TIMEOUT,
        follow_redirects=True,
    ) as stream:
        if stream.status_code >= 400:
            raise httpx.HTTPError(f"status {stream.status_code}")
        with partial.open("wb") as out:
            for chunk in stream.iter_bytes():
                out.write(chunk)
                if time.monotonic() - started > DOWNLOAD_ATTEMPT_SECONDS:
                    raise httpx.HTTPError("download too slow")


def download_video(
    settings: Settings,
    task_id: str,
    target: Path,
    *,
    mock_source: Path | None = None,
    seconds: int = 5,
    model: str = "",
) -> None:
    if task_id.startswith(MOCK_PREFIX):
        _mock_clip(settings, mock_source, seconds, target)
        return
    channel, own_id = task_channel(task_id)
    base, key = (
        channel_gateway(settings, channel)
        if channel
        else video_gateway(settings, model)
    )
    headers = {"Authorization": f"Bearer {key}"}
    partial = target.with_suffix(".part")
    for attempt in range(4):
        try:
            stream_to_file(f"{base}/v1/videos/{own_id}/content", headers, partial)
            if partial.stat().st_size > 10_000:
                partial.replace(target)
                if channel:
                    trim_clip(settings, target, seconds)  # 备用线路的整段裁回所选时长
                return
        except (httpx.HTTPError, OSError) as exc:
            logger.warning(
                "ecom video download retry task=%s attempt=%s err=%s",
                task_id,
                attempt + 1,
                exc,
            )
        time.sleep(5 * (attempt + 1))
    partial.unlink(missing_ok=True)
    raise EcomVideoError(
        "ECOM_VIDEO_DOWNLOAD_FAILED", "视频已生成但下载失败，请重试这个镜头。"
    )
