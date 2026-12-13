"""Shorter captions when a suite refuses a long one at compile (12-13).

Every full suite checks its own caption capacity when it compiles the render
input, each with its own rule (rows of a width at a size, "one or two semantic
lines", ...), and refuses with a ``ValueError`` after paid planning
(production 12-13: bihuo-10 ``Caption needs semantic replanning beyond3 natural
lines`` on a two-line cue). ``caption_capacity`` mirrors a few of those rules
in advance; this is the generic safety net for all of them: when the compile
refuses a caption, every caption longer than ``LIMITS[i]`` characters is cut
into consecutive captions between its recorded words, and the compile runs
again (at most ``len(LIMITS)`` more times). Every word stays on screen, in
order, each piece appearing at its first word; the bundles are unchanged.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any

VERSION = "caption-retry/1"
LIMITS = (20, 14, 10)
# Refusals about drawn captions, not about titles, cards or lists.
_CAPTION = re.compile(r"caption|line|cue|row", re.IGNORECASE)
_OTHER = re.compile(
    r"identity|title|header|opening|information|list|gallery|card|pag|font",
    re.IGNORECASE,
)


def caption_refusal(error: BaseException) -> bool:
    text = str(error)
    return bool(_CAPTION.search(text)) and not _OTHER.search(text)


def _bare(text: str) -> str:
    from .video_editing_bare_captions import bare_text

    return bare_text(text)


def _ranges(row: dict[str, Any]) -> list[tuple[int, int]]:
    text, cursor = row.get("text", ""), 0
    found: list[tuple[int, int]] = []
    for line in row.get("lines") or []:
        if not isinstance(line, dict):
            continue
        pos = text.find(line.get("text", ""), cursor)
        if pos >= 0:
            found.extend(
                (pos + int(a), pos + int(b)) for a, b in line.get("emphasis_spans", [])
            )
            cursor = pos + len(line.get("text", ""))
    return found


def shorten(resolved: dict[str, Any], limit: int) -> dict[str, Any]:
    """``resolved`` with captions longer than ``limit`` cut between words."""
    captions = resolved.get("captions") or []
    tokens = resolved.get("tokens") or []
    positions = {word.get("id"): i for i, word in enumerate(tokens)}
    output: list[dict[str, Any]] = []
    changed = False
    for row in captions:
        text = row.get("text", "")
        first = positions.get(row.get("first_token_id"))
        last = positions.get(row.get("last_token_id"))
        if len(text) <= limit or first is None or last is None or last < first:
            output.append(row)
            continue
        words = tokens[first : last + 1]
        drawn = [w.get("text", "") for w in words]
        if "".join(drawn) != text:
            drawn = [_bare(t) for t in drawn]
        if "".join(drawn) != text or len(words) < 2:
            output.append(row)
            continue
        ends = [0]
        for piece in drawn:
            ends.append(ends[-1] + len(piece))
        count = math.ceil(len(text) / limit)
        cuts = [0]
        for k in range(1, count):
            target = len(text) * k / count
            best = min(
                range(cuts[-1] + 1, len(words)),
                key=lambda i: abs(ends[i] - target),
                default=None,
            )
            if best is None:
                break
            cuts.append(best)
        cuts = sorted(set(cuts)) + [len(words)]
        if len(cuts) < 3:
            output.append(row)
            continue
        ranges = _ranges(row)
        start, end = (float(x) for x in row["time"])
        for n in range(len(cuts) - 1):
            lo, hi = cuts[n], cuts[n + 1]
            a, b = ends[lo], ends[hi]
            begin = start if n == 0 else max(start, words[lo]["start_ms"] / 1000)
            finish = (
                end
                if hi == len(words)
                else max(begin + 0.04, words[hi]["start_ms"] / 1000)
            )
            output.append(
                {
                    **row,
                    "text": text[a:b],
                    "first_token_id": words[lo]["id"],
                    "last_token_id": words[hi - 1]["id"],
                    "time": [begin, min(end, finish)],
                    "lines": [
                        {
                            "text": text[a:b],
                            "emphasis_spans": [
                                [max(x, a) - a, min(y, b) - a]
                                for x, y in ranges
                                if max(x, a) < min(y, b)
                            ],
                        }
                    ],
                }
            )
        changed = True
    if not changed:
        return resolved
    return {**resolved, "captions": output}


def shortening(compile_: Callable[..., Any]) -> Callable[..., Any]:
    """``compile_`` that retries with shorter captions when it refuses one."""

    def call(template_id: str, resolved: dict[str, Any], **kwargs: Any) -> Any:
        try:
            return compile_(template_id, resolved, **kwargs)
        except ValueError as error:
            first = error
            if not caption_refusal(error):
                raise
        current = resolved
        for limit in LIMITS:
            shorter = shorten(current, limit)
            if shorter is current:
                continue
            current = shorter
            try:
                result = compile_(template_id, current, **kwargs)
            except ValueError as error:
                if not caption_refusal(error):
                    raise
                continue
            import logging

            logging.getLogger(__name__).warning(
                "caption_retry_shortened limit=%s refusal=%s", limit, str(first)[:120]
            )
            return result
        raise first

    return call
