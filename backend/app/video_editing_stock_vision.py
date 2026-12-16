"""Look at every stock candidate before it is offered (素材匹配规则 v1, rule 5).

Tags and titles are written by uploaders and can be wrong; a search for
「耳罩很软」 once returned a kitten tagged "soft". Each candidate thumbnail is
shown to the vision-capable script model with the sentence's visual subject
(e.g. 「耳机耳罩」). Only candidates where the subject is clearly visible are
kept, and what the model actually saw is kept with the candidate so the
editor plans with the real picture content, not the sentence text.

Results are cached per (candidate, subject). When no model is configured the
candidates pass through unchanged and are marked unverified.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from .config import Settings
from .video_editing_stock_sources import Candidate

logger = logging.getLogger(__name__)

VISION_VERSION = "stock-vision/1"
LookFn = Callable[[bytes, str], dict[str, Any]]

VISION_SYSTEM = (
    "你是短视频素材审核员。用户给出一张素材缩略图和要找的画面主体。"
    "判断图里是否清楚出现这个主体（作为画面主要内容，不是角落里的小物件）。"
    "主体写的是商品部件时（如「耳机耳罩」），图里必须看得出是这件商品的这个部件；"
    "动物、无关人物、无关物件替代主体一律不算。"
    "按下面的格式输出一个 JSON 对象，不要输出别的文字："
    '{"match":true|false,"seen":"图里实际看到的主要东西，中文不超过20字",'
    '"reason":"不超过30字"}'
)


# 12-13: AI pictures are drawn from a long scene description (「油瓶旁展示国家
# 一级标准标识，对比更优标准」). The stock rule — the subject must be the main,
# clearly visible content — rejected about half of them for labels or details
# the image model cannot draw exactly. A generated picture only fails when its
# main content is plainly something else.
GENERATED_SYSTEM = (
    "你是短视频配图审核员。用户给出一张 AI 按描述生成的配图和这段画面描述。"
    "只判断画面的主要内容是否属于描述里的核心东西或场景（如核桃、油瓶、实验仪器、宝宝）。"
    "描述里的文字、标识、数字、对比关系、细节画得不准或缺一两项，都不算不符；"
    "只有主要内容明显是别的东西（无关物品、动物、人物）、空白或乱码画面才判不符。"
    "按下面的格式输出一个 JSON 对象，不要输出别的文字："
    '{"match":true|false,"seen":"图里实际看到的主要东西，中文不超过20字",'
    '"reason":"不超过30字"}'
)


def model_look(settings: Settings, system: str = VISION_SYSTEM) -> LookFn | None:
    from .video_assistance_provider import VideoAssistanceProvider, planner_configured
    from .video_planner_policy import json_planning_options

    if not planner_configured(settings):
        return None

    def look(image: bytes, subject: str) -> dict[str, Any]:
        encoded = base64.b64encode(image).decode("ascii")
        data = VideoAssistanceProvider(settings).request(
            "planner",
            "POST",
            "/v1/chat/completions",
            json={
                "model": settings.video_script_model,
                **json_planning_options(settings.video_script_model),
                "stream": False,
                "max_tokens": 300,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": f"画面主体：{subject}"},
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/jpeg;base64,{encoded}",
                                    "detail": "low",
                                },
                            },
                        ],
                    },
                ],
            },
        )
        content = str(data["choices"][0]["message"]["content"]).strip()
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content)
        return json.loads(content)

    return look


def look_image(
    settings: Settings, image: bytes, subject: str, *, look: LookFn | None = None
) -> dict[str, Any] | None:
    """One verdict for an AI picture already in hand. None: no model."""
    look = look or model_look(settings, GENERATED_SYSTEM)
    if look is None or not subject:
        return None
    try:
        raw = look(image, subject)
    except Exception:  # noqa: BLE001 — model cannot look: unverified, not a mismatch
        logger.warning("image_vision_failed", exc_info=True)
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("match"), bool):
        return None
    return {
        "match": raw["match"],
        "seen": str(raw.get("seen") or "").strip()[:30],
        "reason": str(raw.get("reason") or "").strip()[:60],
    }


def _cache_file(settings: Settings, candidate: Candidate, subject: str) -> Any:
    from .video_editing_stock_fetch import cache_root

    digest = hashlib.sha256(
        f"{VISION_VERSION}|{candidate.key}|{subject}".encode()
    ).hexdigest()
    return cache_root(settings) / "vision" / digest[:2] / f"{digest}.json"


def verdict(
    settings: Settings,
    candidate: Candidate,
    subject: str,
    thumb: Callable[[Candidate], bytes],
    look: LookFn,
) -> dict[str, Any] | None:
    path = _cache_file(settings, candidate, subject)
    if path.is_file():
        try:
            return json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            pass
    try:
        raw = look(thumb(candidate), subject)
    except Exception:  # noqa: BLE001 — a failed look never offers the image
        logger.warning("stock_vision_failed", exc_info=True)
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("match"), bool):
        return None
    result = {
        "match": raw["match"],
        "seen": str(raw.get("seen") or "").strip()[:30],
        "reason": str(raw.get("reason") or "").strip()[:60],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False), "utf-8")
    return result


def verify_candidates(
    settings: Settings,
    subject: str,
    candidates: list[Candidate],
    *,
    limit: int,
    thumb: Callable[[Candidate], bytes] | None = None,
    look: LookFn | None = None,
) -> list[Candidate]:
    """Up to ``limit`` candidates whose picture clearly shows ``subject``."""
    look = look or model_look(settings)
    if look is None or not subject:
        return candidates[:limit]
    if thumb is None:
        from .video_editing_stock_fetch import fetch_thumb

        def thumb(candidate: Candidate) -> bytes:
            return fetch_thumb(settings, candidate.provider, candidate.thumb_url)

    kept: list[Candidate] = []
    unverified: list[Candidate] = []
    for candidate in candidates:
        result = verdict(settings, candidate, subject, thumb, look)
        if result is None:
            # The model could not look (error / no image support): keep the
            # tag-screened candidate, unmarked; combination templates skip it.
            unverified.append(candidate)
        elif result["match"]:
            kept.append(replace(candidate, seen=result["seen"] or subject))
        if len(kept) >= limit:
            break
    return (kept + unverified)[:limit] if kept or unverified else []
