"""生成底座的通道调用：在 ``ecom_video_provider`` 外面包一层，不改它的既有行为。

What is new here: the channel comes from the catalog entry (``spec.channel``),
the wuye channel can take the first frame as a multipart file (uploaded assets
have no public URL), status and download retry the gateway's 504s, text-to-image
uses ``/v1/images/generations``, and mock outputs exist for every kind.
"""

from __future__ import annotations

import base64
import io
import logging
import math
import re
import struct
import time
import wave
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from PIL import Image, ImageDraw, ImageOps

from . import ecom_video_provider as legacy
from .config import Settings
from .ecom_video_provider import EcomVideoError
from .gen_catalog import ASPECTS, ModelSpec

logger = logging.getLogger(__name__)

MOCK_PREFIX = legacy.MOCK_PREFIX
# 提交视频：建连接最多等 20 秒（连不上算没受理，可换线），出片接口总共等 180 秒
SUBMIT_TIMEOUT = httpx.Timeout(180.0, connect=legacy.SUBMIT_CONNECT_TIMEOUT)
DONE = legacy.DONE
FAILED = legacy.FAILED
# 9:16、16:9 和视频画幅同比例（见 legacy.IMAGE_SIZES）：出来的图不用再裁，公网地址
# 才留得住。3:4、4:3 只用于图片，仍按原尺寸出图再裁（没实测过对应的自定义尺寸）。
IMAGE_SIZES = {
    **legacy.IMAGE_SIZES,
    "3:4": "1024x1536",
    "4:3": "1536x1024",
    "1:1": "1024x1024",
}
LEGACY_IMAGE_SIZES = {**IMAGE_SIZES, **legacy.LEGACY_IMAGE_SIZES}


def image_size(spec: ModelSpec, aspect: str) -> str:
    """The size to ask for: exact video aspects only on the hosted routes."""
    hosted = spec.upstream in legacy.HOSTED_IMAGE_MODELS.values()
    table = IMAGE_SIZES if hosted else LEGACY_IMAGE_SIZES
    return table.get(aspect, table["9:16"])


def _gateway(settings: Settings, spec: ModelSpec) -> tuple[str, str]:
    if spec.channel == "wuye":
        base = settings.ecom_video_wuye_base_url.strip().rstrip("/")
        key = legacy._secret(
            settings.ecom_video_wuye_api_key, settings.ecom_video_wuye_api_key_file
        )
        if (
            not settings.ecom_video_enabled
            or not base.startswith("https://")
            or not key
        ):
            raise EcomVideoError(
                "GEN_CHANNEL_NOT_CONFIGURED", f"{spec.label} 这条线路尚未配置。"
            )
        return base, key
    try:
        return legacy.gateway(settings)
    except EcomVideoError:
        raise EcomVideoError(
            "GEN_CHANNEL_NOT_CONFIGURED", "生成服务尚未配置。"
        ) from None


def mock_task_id(flag: str = "") -> str:
    # 与旧通道同一格式：legacy._mock_clip / 状态查询都认；flag 追加在最后一段
    suffix = f"-{flag}" if flag else ""
    return f"{MOCK_PREFIX}{time.time():.3f}-{uuid4().hex[:10]}{suffix}"


# 模拟通道的强制失败标记（只在 ecom_video_mock=true 时生效，正式通道完全不看）：
# 提示词里带上就能在画布里测失败退回、自动重提
MOCK_FAIL = "[mock:fail]"  # 视频：通道判失败（不重提）；图片：出图失败
MOCK_TEXT_REPLY = "[mock:text_reply]"  # 视频：每次都是文字回复式拒绝 → 重提 2 次后失败
MOCK_BUSY = "[mock:busy]"  # 视频：每次提交都是网关 504 → 重提 2 次后失败


def _mock_flag(prompt: str) -> str:
    if MOCK_FAIL in prompt:
        return "fail"
    if MOCK_TEXT_REPLY in prompt:
        return "textreply"
    return ""


# ------------------------------------------------------------------ 视频


def _rejected_video_message(response: httpx.Response, key: str) -> str:
    """Keep the provider's validation reason without media URLs or credentials."""
    try:
        receipt = response.json()
    except ValueError:
        return ""
    if not isinstance(receipt, dict):
        return ""
    error = receipt.get("error") or receipt.get("message") or ""
    if isinstance(error, dict):
        error = error.get("message") or error.get("code") or ""
    if not isinstance(error, str):
        return ""
    error = error.replace(key, "[redacted]")
    return re.sub(r"""(?:https?://|data:)[^\s"'<>]+""", "[media redacted]", error)[:240]


def submit_video(
    settings: Settings,
    spec: ModelSpec,
    *,
    prompt: str,
    seconds: int,
    aspect: str,
    resolution: str,
    first_frame: Path | None,
    first_frame_url: str | None = None,
    extras: dict[str, list[tuple[Path, str | None]]] | None = None,
    reconcile_uncertain: bool = False,
) -> str:
    """Create the provider task; never retried (a timed-out POST may be billed).

    ``extras``: the other slots the job filled (``last_frame``,
    ``reference_image``, ``reference_video``, ``reference_audio``), each a list
    of (file, public URL or None). What a model may take was checked against
    its caps; how a slot travels comes from the registry (``reference`` and
    ``wire``), never from the model's name.
    """
    if settings.ecom_video_mock:
        if MOCK_BUSY in prompt:
            raise SubmitBusy("GEN_SUBMIT_BUSY", BUSY_MESSAGE, kind="gateway")
        return mock_task_id(_mock_flag(prompt))

    def own_channel() -> str:
        return _submit_own(
            settings,
            spec,
            prompt=prompt,
            seconds=seconds,
            aspect=aspect,
            resolution=resolution,
            first_frame=first_frame,
            first_frame_url=first_frame_url,
            extras=extras,
            reconcile_uncertain=reconcile_uncertain,
        )

    if reconcile_uncertain:
        return own_channel()  # 复刻工作台：固定无夜一条线，不轮换
    # 登记了备用线路的型号（muse-video）：没受理就换通道（legacy.submit_rotating）
    return legacy.submit_rotating(
        settings,
        spec,
        own_channel,
        prompt=prompt,
        seconds=seconds,
        aspect=aspect,
        first=(first_frame, first_frame_url) if first_frame is not None else None,
        extra_inputs=any(items for items in (extras or {}).values()),
        busy=("GEN_SUBMIT_BUSY", BUSY_MESSAGE),
        unavailable="GEN_MODEL_UNAVAILABLE",
    )


def _submit_own(
    settings: Settings,
    spec: ModelSpec,
    *,
    prompt: str,
    seconds: int,
    aspect: str,
    resolution: str,
    first_frame: Path | None,
    first_frame_url: str | None,
    extras: dict[str, list[tuple[Path, str | None]]] | None,
    reconcile_uncertain: bool,
) -> str:
    """One submission on ``spec``'s own channel; returns the task id."""
    base, key = _gateway(settings, spec)
    headers = {"Authorization": f"Bearer {key}"}
    try:
        if spec.channel == "wuye":
            response = _post_wuye(
                base,
                headers,
                spec,
                prompt=prompt,
                seconds=seconds,
                aspect=aspect,
                resolution=resolution,
                first=(first_frame, first_frame_url) if first_frame else None,
                extras=extras or {},
            )
        else:
            first: str | None = None
            if first_frame is not None:
                first = (
                    first_frame_url
                    if spec.reference != "data" and first_frame_url
                    else legacy.data_uri(first_frame)
                )
            refs = (extras or {}).get("reference_image") or []
            body: dict[str, Any] = legacy.main_body(
                spec,
                prompt=prompt,
                seconds=seconds,
                aspect=aspect,
                resolution=resolution,
                first=first,
                refs=[legacy.ref_value(spec, item) for item in refs],
            )
            for role, items in (extras or {}).items():
                if items and role != "reference_image":
                    body[_field(spec, role)] = [
                        link or _data_uri(path) for path, link in items
                    ]
            response = httpx.post(
                base + "/v1/videos", headers=headers, json=body, timeout=SUBMIT_TIMEOUT
            )
    except httpx.HTTPError as exc:
        # 引擎最多自动重发 1 次：超时的那次可能已经建了任务。连接都没建上的
        # （sent=False）有备用线路时立即换线
        raise legacy.SubmitBusy(
            "GEN_SUBMIT_UNAVAILABLE",
            "视频服务暂时连不上，积分已退回，请稍后重试。",
            kind="connect",
            sent=not isinstance(exc, legacy._UNREACHABLE),
        ) from None
    if reconcile_uncertain and (
        response.status_code >= 500 or response.status_code in {408, 409, 425}
    ):
        raise legacy.SubmitBusy("GEN_SUBMIT_BUSY", BUSY_MESSAGE, kind="gateway")
    if response.status_code >= 400:
        logger.warning(
            "gen video submit rejected model=%s status=%s body=%s",
            spec.id,
            response.status_code,
            _rejected_video_message(response, key)
            if reconcile_uncertain
            else response.text.replace(key, "[redacted]")[:300],
        )
        if legacy.says_quota(response.status_code, response.text):
            # 额度用完：不自动重提，立即失败、退积分
            raise quota_error(spec, "video", response.status_code)
        if legacy.says_no_channel(response.text):
            # 先于「503 繁忙」判：没有渠道，重提也一样（legacy.NO_CHANNEL_WORDS）
            raise _submit_error(spec, response.text)
        if legacy.says_busy(response.status_code, response.text):
            # 429、5xx、model_temporarily_unavailable：没受理，等一会儿自动重提
            raise legacy.SubmitBusy("GEN_SUBMIT_BUSY", BUSY_MESSAGE, kind="gateway")
        if legacy.says_text_reply(response.text):
            # 提交时就被文字回复式拒绝（比如说地区不支持）：等一会儿自动重提
            raise legacy.SubmitBusy(
                "GEN_SUBMIT_REFUSED", REFUSED_MESSAGE, kind=legacy.REFUSED
            )
        raise _submit_error(spec, response.text)
    try:
        task_id = response.json().get("id") or response.json().get("task_id")
    except Exception:
        task_id = None
    if not isinstance(task_id, str) or not task_id:
        raise EcomVideoError("GEN_SUBMIT_INVALID", "视频服务没有返回任务编号。")
    return task_id


def _field(spec: ModelSpec, role: str) -> str:
    """The channel field of a reference slot (from the registry's ``wire``)."""
    name = spec.wire.get(role)
    if not name:
        # caps 放开了但通道字段没登记：宁可不提交，也不悄悄丢掉素材
        raise EcomVideoError(
            "GEN_INPUT_UNSUPPORTED",
            f"{spec.label} 暂不支持这次带的素材，请调整后再试。",
        )
    return name


def _mime(path: Path) -> str:
    # 图片按文件头判断：后缀和内容不符时通道会以「类型不符」拒收
    return legacy.media_type(path)


def _data_uri(path: Path) -> str:
    return f"data:{_mime(path)};base64," + base64.b64encode(path.read_bytes()).decode()


def _post_wuye(
    base: str,
    headers: dict[str, str],
    spec: ModelSpec,
    *,
    prompt: str,
    seconds: int,
    aspect: str,
    resolution: str,
    first: tuple[Path, str | None] | None,
    extras: dict[str, list[tuple[Path, str | None]]],
) -> httpx.Response:
    """无夜：首帧、参考图、尾帧都进 referenceImages，提示词写明第几张作首/尾帧。

    Every item with a public URL goes as JSON; if any has none (an upload),
    all go as form files (the first-frame upload is what 无夜 accepted).
    """
    last = extras.get("last_frame", [])
    images, lead = legacy.wuye_images(
        first, extras.get("reference_image", []), last[0] if last else None
    )
    others = {
        _field(spec, role): items
        for role, items in extras.items()
        if items and role not in {"reference_image", "last_frame"}
    }
    fields: dict[str, Any] = {
        "model": spec.upstream,
        "prompt": lead + prompt,
        "duration": str(seconds),
        "ratio": aspect,
        # 固定分辨率的型号（768p、608p…）只收自己那一档
        "resolution": resolution
        if resolution in spec.resolutions or not spec.resolutions
        else spec.resolutions[0],
    }
    everything = images + [item for items in others.values() for item in items]
    if all(link for _, link in everything):
        body: dict[str, Any] = {**fields, "duration": seconds}
        if images:
            body["referenceImages"] = [link for _, link in images]
        for name, items in others.items():
            body[name] = [link for _, link in items]
        return httpx.post(base + "/v1/videos", headers=headers, json=body, timeout=120)
    # 有素材没有公网地址：全部以表单文件提交
    files = [
        ("referenceImages", (legacy.upload_name(path), path.read_bytes(), _mime(path)))
        for path, _ in images
    ]
    for name, items in others.items():
        files += [
            (name, (legacy.upload_name(path), path.read_bytes(), _mime(path)))
            for path, _ in items
        ]
    return httpx.post(
        base + "/v1/videos", headers=headers, data=fields, files=files, timeout=180
    )


def _submit_error(spec: ModelSpec, text: str) -> EcomVideoError:
    if any(
        token in text
        for token in (
            "source_fetch_failed",
            "reference_images_unreachable",
            "素材下载失败",
        )
    ):
        return EcomVideoError(
            "GEN_REFERENCE_UNREACHABLE", "首帧图的在线地址取不到了，请重新上传后再试。"
        )
    if legacy.says_no_channel(text):
        return EcomVideoError(
            "GEN_MODEL_UNAVAILABLE", f"{spec.label} 这条线路暂时不可用，请稍后再试。"
        )
    if "暂不可用" in text:
        return EcomVideoError(
            "GEN_INPUT_UNSUPPORTED",
            f"{spec.label} 暂不支持这次带的素材，请调整后再试。",
        )
    if any(token in text for token in ("sensitive", "violat", "审核", "违规")):
        return EcomVideoError(
            "GEN_CONTENT_REJECTED", "描述或素材没有通过审核，请修改后再试。"
        )
    return EcomVideoError(
        "GEN_SUBMIT_REJECTED", "视频服务没有接受这次请求，请稍后重试。"
    )


QUOTA_CODE = "GEN_CHANNEL_QUOTA"
QUOTA_MESSAGE = "生成服务暂时不可用，积分已退回，请稍后再试。"


def quota_error(spec: ModelSpec, what: str, status: int) -> legacy.ChannelQuota:
    """通道额度用完：记告警，对用户只说服务暂时不可用（任务失败时积分全部退回）。"""
    return legacy.quota_error(
        spec.channel,
        what,
        spec.id,
        status,
        code=QUOTA_CODE,
        message=QUOTA_MESSAGE,
    )


TEXT_REPLY = legacy.TEXT_REPLY
# 自由创作 / 画布和电商视频共用同一份原样重提码（含 12-06 yy 通道约 30% 出现、
# 重提可过的 upstream_session_expired），gen_engine 按它判断
SESSION_EXPIRED = legacy.SESSION_EXPIRED
RETRY_CODES = legacy.RETRY_CODES
SubmitBusy = legacy.SubmitBusy
BUSY_MESSAGE = "视频线路繁忙，这条视频没有提交成功，积分已退回，请稍后重试。"
REFUSED_MESSAGE = "视频模型连续几次没有接受这条视频，积分已退回，可以直接重试。"
VideoState = legacy.VideoState


def video_status(
    settings: Settings, spec: ModelSpec, task_id: str, *, ref: str = ""
) -> str:
    """``done`` | ``failed`` | ``pending`` (see ``video_result``)."""
    return video_result(settings, spec, task_id, ref=ref).state


def video_result(
    settings: Settings, spec: ModelSpec, task_id: str, *, ref: str = ""
) -> VideoState:
    """``done`` | ``failed`` | ``pending``; 504 and other noise count as pending.

    A 5xx is retried twice right away so one gateway hiccup does not cost a
    whole poll interval.
    """
    if task_id.startswith(MOCK_PREFIX):
        parts = task_id.split("-")
        created = float(parts[1])
        ready = time.time() - created >= settings.ecom_video_mock_seconds
        if not ready:
            return VideoState("pending")
        if parts[-1] == "fail":
            return VideoState("failed", "mock_failed", "模拟通道：强制失败")
        if parts[-1] == "textreply":
            return VideoState("failed", TEXT_REPLY, "模拟通道：这个视频我没能生成出来")
        return VideoState("done")
    channel, own_id = legacy.task_channel(task_id)
    base, key = (
        legacy.channel_gateway(settings, channel)
        if channel
        else _gateway(settings, spec)
    )
    for attempt in range(3):
        try:
            response = httpx.get(
                f"{base}/v1/videos/{own_id}",
                headers={"Authorization": f"Bearer {key}"},
                timeout=45,
            )
        except httpx.HTTPError:
            time.sleep(2 * (attempt + 1))
            continue
        if response.status_code >= 500 or response.status_code == 429:
            time.sleep(2 * (attempt + 1))
            continue
        if response.status_code >= 400:
            return VideoState("pending")
        try:
            body = response.json()
            status = str(body.get("status") or "").lower()
        except (ValueError, AttributeError):
            return VideoState("pending")
        if status in DONE:
            return VideoState("done")
        if status in FAILED:
            code, message = legacy.failure_detail(body)
            # 通道判失败：记下它返回的原因，方便排查（响应体里没有密钥）
            logger.warning(
                "gen video failed by channel ref=%s task=%s model=%s status=%s "
                "code=%s message=%s",
                ref,
                task_id,
                spec.id,
                status,
                code,
                message[:200],
            )
            return VideoState("failed", code, message)
        return VideoState("pending")
    return VideoState("pending")


def download_video(
    settings: Settings,
    spec: ModelSpec,
    task_id: str,
    target: Path,
    *,
    mock_source: Path | None = None,
    seconds: int = 5,
) -> None:
    """Stream the clip to ``target``; 504s are retried (4 tries, ~50 s)."""
    if task_id.startswith(MOCK_PREFIX):
        legacy._mock_clip(settings, mock_source, seconds, target)
        return
    channel, own_id = legacy.task_channel(task_id)
    base, key = (
        legacy.channel_gateway(settings, channel)
        if channel
        else _gateway(settings, spec)
    )
    partial = target.with_suffix(".part")
    for attempt in range(4):
        try:
            legacy.stream_to_file(
                f"{base}/v1/videos/{own_id}/content",
                {"Authorization": f"Bearer {key}"},
                partial,
            )
            if partial.stat().st_size > 10_000:
                partial.replace(target)
                if channel:
                    # 备用线路的整段（无夜 Muse 15 秒）裁回所选时长
                    legacy.trim_clip(settings, target, seconds)
                return
        except (httpx.HTTPError, OSError) as exc:
            logger.warning(
                "gen video download retry task=%s attempt=%s err=%s",
                task_id,
                attempt + 1,
                exc,
            )
        time.sleep(5 * (attempt + 1))
    partial.unlink(missing_ok=True)
    raise EcomVideoError("GEN_DOWNLOAD_FAILED", "视频已生成但下载失败，正在重试。")


# ------------------------------------------------------------------ 图片


def _crop_to(data: bytes, aspect: str) -> bytes:
    spec = ASPECTS.get(aspect)
    if spec is None:
        return data
    with Image.open(io.BytesIO(data)) as opened:
        image = ImageOps.exif_transpose(opened).convert("RGB")
    wanted = spec["width"] / spec["height"]
    if abs(image.width / image.height - wanted) < 0.01:
        return data
    if image.width / image.height > wanted:
        size = (round(image.height * wanted), image.height)
    else:
        size = (image.width, round(image.width / wanted))
    out = io.BytesIO()
    ImageOps.fit(image, size, Image.Resampling.LANCZOS).save(out, "PNG")
    return out.getvalue()


REVIEW_RETRIES = 1  # 审核类拒绝原样重发几次（和三个功能的首帧一致）


def _fetch(url: str) -> bytes:
    for attempt in range(4):
        try:
            response = httpx.get(url, timeout=120, follow_redirects=True)
            if response.status_code < 400 and response.content:
                return response.content
        except httpx.HTTPError:
            pass
        time.sleep(3 * (attempt + 1))
    raise EcomVideoError("GEN_DOWNLOAD_FAILED", "图片已生成但下载失败。")


# 主通道这几种失败可以切首帧备用线路（见 legacy.FALLBACK_CODES）
FALLBACK_CODES = frozenset({"GEN_IMAGE_UNAVAILABLE", QUOTA_CODE})


def _one_image(
    settings: Settings,
    spec: ModelSpec,
    prompt: str,
    aspect: str,
    references: list[Path],
) -> tuple[bytes, str | None]:
    """One image; on the main channel's quota/5xx/timeout/connect failures,
    with ``ecom_frame_fallback`` on, one image-to-image on the fallback route.

    The fallback image has no public URL (the job stores ``public_url=None``),
    so a model that only takes hosted frames refuses it before submitting
    (``GEN_REFERENCE_URL_REQUIRED`` in the engine, credits returned). Plain
    text-to-image (no references) has no fallback: the route is image edits.
    """
    try:
        return _main_image(settings, spec, prompt, aspect, references)
    except EcomVideoError as exc:
        if not (
            settings.ecom_frame_fallback
            and exc.code in FALLBACK_CODES
            and spec.channel == "main"
            and references
            and settings.image_base_url.startswith("https://")
            and settings.image_api_key.get_secret_value().strip()
        ):
            raise
        logger.warning(
            "gen image fallback used model=%s main_code=%s", spec.id, exc.code
        )
        try:
            data = legacy.fallback_image(
                settings,
                prompt,
                references,
                aspect,
                size=LEGACY_IMAGE_SIZES.get(aspect, LEGACY_IMAGE_SIZES["9:16"]),
                crop=False,
            )
        except EcomVideoError as fallback_exc:
            raise EcomVideoError(
                fallback_exc.code.replace("ECOM_VIDEO_", "GEN_"), fallback_exc.message
            ) from None
        return data, None


def _main_image(
    settings: Settings,
    spec: ModelSpec,
    prompt: str,
    aspect: str,
    references: list[Path],
) -> tuple[bytes, str | None]:
    base, key = _gateway(settings, spec)
    headers = {"Authorization": f"Bearer {key}"}
    size = image_size(spec, aspect)
    last = EcomVideoError("GEN_IMAGE_UNAVAILABLE", "生图服务暂时不可用，请稍后重试。")
    busy = rejected = reviewed = full = 0
    while busy < 3:
        try:
            if references:
                response = httpx.post(
                    base + "/v1/images/edits",
                    headers=headers,
                    data={
                        "model": spec.upstream,
                        "prompt": prompt,
                        "n": "1",
                        "size": size,
                    },
                    files=[
                        (
                            "image[]" if len(references) > 1 else "image",
                            (
                                legacy.upload_name(path),
                                path.read_bytes(),
                                _mime(path),
                            ),
                        )
                        for path in references
                    ],
                    timeout=300,
                )
            else:
                response = httpx.post(
                    base + "/v1/images/generations",
                    headers=headers,
                    json={
                        "model": spec.upstream,
                        "prompt": prompt,
                        "n": 1,
                        "size": size,
                    },
                    timeout=300,
                )
        except httpx.HTTPError:
            busy += 1
            time.sleep(3 * busy)
            continue
        if legacy.says_quota(response.status_code, response.text):
            raise quota_error(spec, "image", response.status_code)  # 重发也一样
        if response.status_code >= 400 and legacy.channel_full(response.text):
            # 通道忙（queue_full 排队满、image_capacity_unavailable 容量不足，按
            # 返回体 code 认）：和描述无关，等一会儿再发，不占被拒重发次数；
            # 一直忙就说通道忙
            full += 1
            logger.warning(
                "gen image busy model=%s status=%s code=%s attempt=%s",
                spec.id,
                response.status_code,
                legacy.image_error_code(response.text) or "-",
                full,
            )
            if full <= legacy.IMAGE_FULL_RETRIES:
                time.sleep(legacy.IMAGE_FULL_WAIT * full)
                continue
            raise EcomVideoError("GEN_IMAGE_BUSY", legacy.IMAGE_BUSY_MESSAGE)
        if response.status_code >= 500 or response.status_code == 429:
            busy += 1
            time.sleep(3 * busy)
            continue
        if response.status_code >= 400:
            logger.warning(
                "gen image rejected model=%s status=%s attempt=%s body=%s",
                spec.id,
                response.status_code,
                rejected + 1,
                response.text[:300],
            )
            # 偶发拒绝原样重发（同一笔预扣，不另扣积分）。回复里提到审核的（477
            # 「需要审核，请更换提示词后重试」）多数也是偶发，只原样再发 1 次，
            # 提示词一个字不改
            if legacy.rejection_is_final(response.text):
                if reviewed < REVIEW_RETRIES:
                    reviewed += 1
                    time.sleep(legacy.IMAGE_REJECT_WAIT)
                    continue
            elif rejected < legacy.IMAGE_REJECT_RETRIES:
                rejected += 1
                time.sleep(legacy.IMAGE_REJECT_WAIT)
                continue
            raise EcomVideoError(
                "GEN_IMAGE_REJECTED", "图片没有生成成功，可以改一下描述再试。"
            )
        try:
            item = response.json()["data"][0]
            if item.get("b64_json"):
                return base64.b64decode(item["b64_json"]), None
            url = item["url"]
            if not isinstance(url, str) or not url.startswith("https://"):
                raise ValueError("url")
        except Exception:
            busy += 1
            last = EcomVideoError("GEN_IMAGE_INVALID", "生图服务返回的图片读不出来。")
            continue
        return _fetch(url), url
    raise last


def generate_images(
    settings: Settings,
    spec: ModelSpec,
    *,
    prompt: str,
    aspect: str,
    references: list[Path],
    count: int,
) -> tuple[list[tuple[bytes, str | None]], EcomVideoError | None]:
    """``count`` images one by one; returns what succeeded and the last error.

    An image cropped to the exact aspect keeps no public URL (the hosted one
    is the uncropped original).
    """
    results: list[tuple[bytes, str | None]] = []
    error: EcomVideoError | None = None
    for index in range(count):
        try:
            if settings.ecom_video_mock:
                if MOCK_FAIL in prompt:
                    raise EcomVideoError(
                        "GEN_IMAGE_REJECTED", "图片没有生成成功，可以改一下描述再试。"
                    )
                data, url = _mock_image(aspect, references, index), None
            else:
                data, url = _one_image(settings, spec, prompt, aspect, references)
            cropped = _crop_to(data, aspect)
            if url and cropped is not data:
                # 托管的是没裁的那张：地址不能再用，只收地址的视频型号用不了这张图
                logger.warning(
                    "gen image off aspect, public url dropped model=%s aspect=%s",
                    spec.id,
                    aspect,
                )
            results.append((cropped, url if cropped is data else None))
        except legacy.ChannelQuota as exc:
            error = exc
            break  # 额度用完：剩下的几张也一样，不再发
        except EcomVideoError as exc:
            error = exc
        except Exception:
            logger.exception("gen image failed model=%s", spec.id)
            error = EcomVideoError("GEN_IMAGE_INVALID", "图片没有生成成功，请重试。")
    return results, error


def _mock_image(aspect: str, references: list[Path], index: int) -> bytes:
    spec = ASPECTS.get(aspect) or ASPECTS["9:16"]
    size = (int(spec["width"]), int(spec["height"]))
    if references:
        with Image.open(references[0]) as opened:
            image = ImageOps.fit(ImageOps.exif_transpose(opened).convert("RGB"), size)
    else:
        image = Image.new("RGB", size, (226, 223, 216))
    draw = ImageDraw.Draw(image)
    inset = 24 + 12 * index
    draw.rectangle(
        (inset, inset, size[0] - inset, size[1] - inset),
        outline=(138, 132, 119),
        width=6,
    )
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


# ------------------------------------------------------------------ 文本


def chat_text(
    settings: Settings, *, system: str, prompt: str, images: list[Path]
) -> str:
    if settings.ecom_video_mock:
        return f"（模拟）{prompt[:200]}"
    try:
        return legacy.chat(settings, system, prompt, images, timeout=180)
    except EcomVideoError as exc:
        raise EcomVideoError(
            exc.code.replace("ECOM_VIDEO_", "GEN_"), exc.message
        ) from None


# ------------------------------------------------------------------ 音频


def mock_audio(seconds: int, target: Path) -> None:
    """A quiet 440 Hz tone, only for integration while audio is not open."""
    rate = 16000
    frames = b"".join(
        struct.pack("<h", int(3000 * math.sin(2 * math.pi * 440 * n / rate)))
        for n in range(rate * max(1, seconds))
    )
    with wave.open(str(target), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(frames)
