"""电商视频一条片子实际用掉的东西（出了几张图、被拒几次、重配了几句），核成本用。

出图在几个线程里同时进行，所以不往项目行里写：每件事往项目目录的
``usage.jsonl`` 追加一行；合成成片时把合计写进项目的 ``analysis.usage``，
项目详情的 ``produce.usage`` 返回它。记不上不影响出片。
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

FILE = "usage.jsonl"
# 合计里的各项：
# images 通道实际出回来的首帧图张数（含核对没过重出的、被拒后重发成功的）
# image_refused 生图被通道拒绝或不可用的次数
# frame_redraws 首帧核对没过而重出的张数（已含在 images 里）
# frame_checks 看图模型核对首帧的次数
# respoken_lines 换声音时按片段里的人声重配的句数（不另收积分）
# tempo_lines 换音色时为贴合镜头做了小幅变速的句数
# video_resubmits 镜头视频自动重提的次数（网关拒、文字回复式拒绝、超时等，不另收积分）
# voice_retries 配音失败后自动重配的次数
# compose_retries 合成失败后自动重合的次数
# image_fallbacks 主通道出不了、改走备用线路出的首帧图张数（已含在 images 里）
# clip_checks 视频抽帧核对的次数（稳定性 full）；clip_redos 核对没过、自动重出的
# 视频段数（已含在 video_resubmits 里），clip_redo_seconds 重出的视频秒数（平台成本，
# 不另收积分）；clip_minors 核对出小变（浮雕图案、小字、光影、部件角度）、算过只记
# 一笔的段数；clip_redo_capped 大变但重出上限放不下、直接标记的次数；clip_redo_cap
# 这条片重出秒数的上限（合成时写，原计划视频秒数的一半）；clip_redo_fallbacks 重出那次
# 通道失败、用原片收尾的段数
KEYS = (
    "images",
    "image_refused",
    "frame_redraws",
    "frame_checks",
    "respoken_lines",
    "tempo_lines",
    "video_resubmits",
    "voice_retries",
    "compose_retries",
    "image_fallbacks",
    "clip_checks",
    "clip_redos",
    "clip_redo_seconds",
    "clip_minors",
    "clip_redo_capped",
    "clip_redo_cap",
    "clip_redo_fallbacks",
    "action_fixes",
)


def note(directory: Path, kind: str, **fields: Any) -> None:
    """记一件事。``kind``：image / image_refused / frame_check / respeak / tempo /
    video_resubmit / voice_retry / compose_retry / clip_check / clip_redo /
    clip_minor / clip_redo_capped / clip_redo_failed。"""
    row = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "kind": kind}
    try:
        with (directory / FILE).open("a", encoding="utf-8") as out:
            out.write(json.dumps({**row, **fields}, ensure_ascii=False) + "\n")
    except OSError:
        logger.warning("ecom talk usage not recorded dir=%s kind=%s", directory, kind)


def totals(directory: Path) -> dict[str, int]:
    """这个项目到现在为止的合计（重出、重做、换音色都累计在内）。"""
    result = dict.fromkeys(KEYS, 0)
    try:
        text = (directory / FILE).read_text("utf-8")
    except OSError:
        return result
    for raw in text.splitlines():
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        kind = row.get("kind") if isinstance(row, dict) else None
        if kind == "image":
            result["images"] += 1
            if row.get("why") == "redraw":
                result["frame_redraws"] += 1
            if row.get("route") == "fallback":
                result["image_fallbacks"] += 1
        elif kind == "image_refused":
            result["image_refused"] += 1
        elif kind == "frame_check":
            result["frame_checks"] += 1
        elif kind == "respeak":
            result["respoken_lines"] += 1
        elif kind == "tempo":
            result["tempo_lines"] += int(row.get("lines") or 0)
        elif kind == "video_resubmit":
            result["video_resubmits"] += 1
        elif kind == "voice_retry":
            result["voice_retries"] += 1
        elif kind == "compose_retry":
            result["compose_retries"] += 1
        elif kind == "clip_check":
            result["clip_checks"] += 1
        elif kind == "clip_redo":
            result["clip_redos"] += 1
            result["clip_redo_seconds"] += int(row.get("seconds") or 0)
        elif kind == "clip_minor":
            result["clip_minors"] += 1
        elif kind == "clip_redo_failed":
            result["clip_redo_fallbacks"] += 1
        elif kind == "action_fix":
            result["action_fixes"] += int(row.get("lines") or 0)
        elif kind == "clip_redo_capped":
            result["clip_redo_capped"] += 1
            result["clip_redo_cap"] = max(
                result["clip_redo_cap"], int(row.get("cap") or 0)
            )
    return result
