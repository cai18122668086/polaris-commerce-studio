"""Main subtitles without punctuation (12-13, every editing template).

Clause punctuation is removed from what is drawn; number-internal points,
percent signs and hyphens inside words stay (the rule of
``video_editing_caption_presentation.strip_caption_punctuation``). Line breaks
stay. Highlight ranges are moved with the text so the same words stay marked.

Applied to the render input only, after planning: plans, transcripts and the
frozen template bundles are unchanged, so tasks keep their template identity.
"""

from __future__ import annotations

import re
from typing import Any

_HIDDEN = re.compile(
    r"(?<![0-9０-９])[.．]|[.．](?![0-9０-９])|"
    r"[，,。！!？?；;：:、“”\"‘’'「」『』（）()《》〈〉【】\[\]…—～~·]"
)
VERSION = "bare-captions/1"


def bare(text: str) -> tuple[str, list[int]]:
    """Text without punctuation, and where each old offset (0..len) now falls."""
    drop = [False] * len(text)
    for match in _HIDDEN.finditer(text):
        for i in range(match.start(), match.end()):
            drop[i] = True
    # Spaces left at a line edge by a removed mark go too.
    kept = [c for c, d in zip(text, drop, strict=True) if not d]
    out = "".join(kept)
    lead = len(out) - len(out.lstrip(" "))
    tail = len(out) - len(out.rstrip(" "))
    out = out[lead : len(out) - tail]
    offsets, position = [], 0
    for i in range(len(text) + 1):
        offsets.append(min(max(position - lead, 0), len(out)))
        if i < len(text) and not drop[i]:
            position += 1
    return out, offsets


def bare_text(text: str) -> str:
    return bare(text)[0]


def _spans(spans: Any, offsets: list[int]) -> list[list[int]]:
    result = []
    for span in spans or []:
        a, b = (offsets[min(max(int(x), 0), len(offsets) - 1)] for x in span[:2])
        if b > a:
            result.append([a, b])
    return result


def bare_caption(row: dict[str, Any]) -> dict[str, Any]:
    """A resolved suite caption: text, lines and highlight ranges."""
    out = dict(row)
    if isinstance(out.get("text"), str):
        out["text"] = bare_text(out["text"])
    if isinstance(out.get("emphasis"), str):
        out["emphasis"] = bare_text(out["emphasis"])
    lines = out.get("lines")
    if isinstance(lines, list):
        fresh: list[Any] = []
        for line in lines:
            if isinstance(line, dict) and isinstance(line.get("text"), str):
                text, offsets = bare(line["text"])
                item = {**line, "text": text}
                if "emphasis_spans" in line:
                    item["emphasis_spans"] = _spans(line["emphasis_spans"], offsets)
                fresh.append(item)
            elif isinstance(line, str):
                fresh.append(bare_text(line))
            else:
                fresh.append(line)
        out["lines"] = fresh
    return out


def bare_captions(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Captions as drawn; one left with no words (only marks) is dropped."""
    result = []
    for row in rows:
        fresh = bare_caption(row)
        if not isinstance(fresh.get("text"), str) or fresh["text"].strip():
            result.append(fresh)
    return result
