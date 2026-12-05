"""Benchmark covers as style references for AI covers (负责人 11-29).

The automatic writing run already found benchmark videos per platform. Their
covers are cached on our origin (video_benchmark_covers). For a work item we
list those covers; the user may pick one, and the AI cover repaint then follows
its *style* only: palette, light, background treatment, composition mood. The
reference picture itself is never sent to the image model, so the other
creator's face, words and marks are not copied.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from . import video_benchmark_covers as covers
from .video_assistance_models import VideoAssistanceRecord
from .video_writing_models import VideoScriptLibraryEntry, VideoWritingDocument

logger = logging.getLogger(__name__)

STYLE_VERSION = "cover-style/1"
MAX_COVERS = 12

STYLE_SYSTEM = (
    "你是短视频封面设计师。看这张对标视频封面，只总结可以借鉴的视觉风格，"
    "不要描述或复述画面里的具体人物长相、文字内容、品牌和商标。输出 JSON："
    '{"palette":"主色调与对比，≤20字","light":"光线氛围，≤16字",'
    '"background":"背景处理（虚化/纯色/实景/拼贴等），≤20字",'
    '"composition":"人物或主体位置与景别，≤20字",'
    '"title_area":"大字标题所在区域与粗细，≤20字"}'
)


def _owned_run(
    session: Session, workspace_id: str, owner_id: str, run_id: str | None
) -> VideoAssistanceRecord | None:
    if not run_id:
        return None
    run = session.get(VideoAssistanceRecord, run_id)
    if (
        run is None
        or run.workspace_id != workspace_id
        or run.owner_user_id != owner_id
        or run.kind != "auto_writing"
    ):
        return None
    return run


def _search_pages(lane: Any) -> dict[str, str]:
    """platform_id -> the search page task it was found on, from a lane's lists."""
    found: dict[str, str] = {}

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            pid, task = value.get("platform_id"), value.get("search_task_id")
            if isinstance(pid, str) and isinstance(task, str) and pid not in found:
                found[pid] = task
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk({key: value for key, value in lane.items() if key != "search_task_id"})
    return found


def item_benchmark_covers(
    session: Session,
    workspace_id: str,
    owner_id: str,
    script_document_id: str | None,
    platform: str | None = None,
) -> list[dict[str, Any]]:
    """Benchmarks of the writing run behind a work item's script, own platform first."""
    if not script_document_id:
        return []
    entry = session.get(VideoScriptLibraryEntry, script_document_id)
    if (
        entry is None
        or entry.workspace_id != workspace_id
        or entry.owner_user_id != owner_id
    ):
        return []
    run = _owned_run(session, workspace_id, owner_id, entry.run_id)
    lanes = ((run.result or {}).get("lanes") or {}) if run else {}
    if not isinstance(lanes, dict):
        return []
    order = sorted(lanes, key=lambda name: (name != (platform or entry.platform), name))
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for name in order:
        lane = lanes.get(name) or {}
        pages = _search_pages(lane)
        for bench in lane.get("benchmarks") or []:
            if not isinstance(bench, dict):
                continue
            platform_id = str(bench.get("platform_id") or "")
            # The cover is cached under the search page the video appeared on.
            task_id = str(
                bench.get("search_task_id")
                or pages.get(platform_id)
                or lane.get("search_task_id")
                or ""
            )
            if not task_id or not platform_id or (task_id, platform_id) in seen:
                continue
            seen.add((task_id, platform_id))
            title = ""
            ref = (
                session.get(VideoWritingDocument, bench["reference_id"])
                if bench.get("reference_id")
                else None
            )
            if ref is not None and ref.workspace_id == workspace_id:
                title = str(
                    ((ref.body or {}).get("source_metrics") or {}).get("title") or ""
                )
            rows.append(
                {
                    "platform": name,
                    "search_task_id": task_id,
                    "platform_id": platform_id,
                    "title": title[:80],
                    "reason": str(bench.get("reason") or "")[:80],
                }
            )
            if len(rows) >= MAX_COVERS:
                return rows
    return rows


def owned_cover_file(
    session: Session,
    settings: Any,
    workspace_id: str,
    owner_id: str,
    search_task_id: str,
    platform_id: str,
) -> Path | None:
    """The cached cover file of an owned benchmark search, or None."""
    page = session.get(VideoAssistanceRecord, search_task_id)
    if (
        page is None
        or page.workspace_id != workspace_id
        or page.owner_user_id != owner_id
        or page.kind != "benchmark_search"
    ):
        return None
    hit = covers.cached(settings, search_task_id, platform_id)
    if hit is None:
        item = next(
            (
                row
                for row in (page.result or {}).get("items") or []
                if row.get("platform_id") == platform_id
            ),
            None,
        )
        if item and item.get("cover_url"):
            hit = covers.fetch(settings, search_task_id, platform_id, item["cover_url"])
    return hit[0] if hit else None


def cover_style(settings: Any, path: Path) -> str:
    """One-line style brief of a reference cover (cached by image bytes)."""
    data = path.read_bytes()
    digest = hashlib.sha256(STYLE_VERSION.encode() + data).hexdigest()
    cache = covers.cache_dir(settings) / "style" / f"{digest}.json"
    if cache.is_file():
        try:
            return str(json.loads(cache.read_text("utf-8"))["brief"])
        except (OSError, ValueError, KeyError):
            pass
    from .video_assistance_provider import planner_configured

    if not planner_configured(settings):
        return ""
    try:
        raw = _describe(settings, data)
    except Exception:  # noqa: BLE001 — a failed look just means no reference
        logger.warning("cover_style_failed", exc_info=True)
        return ""
    parts = [
        f"{label}：{str(raw.get(key) or '').strip()[:24]}"
        for key, label in (
            ("palette", "配色"),
            ("light", "光线"),
            ("background", "背景"),
            ("composition", "构图"),
            ("title_area", "标题区"),
        )
        if str(raw.get(key) or "").strip()
    ]
    brief = "；".join(parts)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(
        json.dumps({"brief": brief, "raw": raw}, ensure_ascii=False), "utf-8"
    )
    return brief


def _describe(settings: Any, image: bytes) -> dict[str, Any]:
    import base64
    import re

    from .video_assistance_provider import VideoAssistanceProvider
    from .video_planner_policy import json_planning_options

    encoded = base64.b64encode(image).decode("ascii")
    data = VideoAssistanceProvider(settings).request(
        "planner",
        "POST",
        "/v1/chat/completions",
        json={
            "model": settings.video_script_model,
            **json_planning_options(settings.video_script_model),
            "stream": False,
            "max_tokens": 400,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": STYLE_SYSTEM},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "对标封面："},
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
    value = json.loads(content)
    return value if isinstance(value, dict) else {}


def reference_prompt(brief: str) -> str:
    if not brief:
        return ""
    return (
        "\nStyle reference from a benchmark cover the user picked (follow only the "
        f"palette, light, background treatment and composition mood): {brief}. "
        "Do not copy any person, face, text, logo or brand from that cover; keep the "
        "person in the reference photo exactly as they are."
    )
