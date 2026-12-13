"""Native caption capacity for bundles that reject an over-long cue (12-12).

12-13: also the six bundles that draw at most three wrapped lines (THREE_LINES).

bihuo-34 (M-7 黄白口播) draws each cue in at most three 1000 px lines at 113 px
and raises when a planned caption needs more, after paid planning (dev
12-12: 核桃油 failed with ``M7 cue exceeds three native reading lines``).
A caption that does not fit is shown as consecutive captions instead, cut
between recorded words (clause marks first, never inside a highlighted
phrase), each appearing on its first word: every spoken word stays on screen
in order and the bundle stays byte-identical. The tail highlight that the
bundle turns into its header stays together in the last piece.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

VERSION = "bihuo-caption-capacity/3"
# Pieces of a caption that needs splitting: two native lines.
PIECE_CHARS = {
    "bihuo-34-v1": 16,
    "bihuo-11-v1": 20,
    "bihuo-16-v1": 20,
    "bihuo-19-v1": 28,
    "bihuo-26-v1": 30,
    "bihuo-33-v1": 24,
    "bihuo-40-v1": 20,
    # 13 glyphs at 74 px stay one line under 970 px: no in-bundle wrap at all.
    "bihuo-10-v1": 13,
}
# 12-13: bundles whose renderer wraps a cue character by character and raises
# past three lines (prod 12-13: bihuo-33 failed after 40 minutes on a 39-char
# cue). (largest glyph size, narrowest wrap width) as the renderer draws them.
THREE_LINES = {
    "bihuo-11-v1": (90, 1000),
    "bihuo-16-v1": (76, 1000),
    "bihuo-19-v1": (64, 1000),
    "bihuo-26-v1": (62, 1000),
    "bihuo-33-v1": (76, 940),
    "bihuo-40-v1": (90, 1000),
}


# 12-13 dev: bihuo-16's adaptive (milkblue) caption draws a long cue in at most
# two 1000 px rows from 76 down to 60 px and refuses more (adaptive_layout).
TWO_ROWS = {"bihuo-16-v1": (1000, (76, 72, 68, 64, 60))}

# 12-13 production: bihuo-10 (paper) cuts each planned line wider than 970 px
# at 74 px once (at the highlight end nearest the middle, else the middle),
# refuses past three lines at compile and draws no line wider than 970 px.
PAPER_LINES = {"bihuo-10-v1": (74, 970)}


def _paper_fits(row: dict[str, Any], path: str, size: int, width: int) -> bool:
    from PIL import ImageFont

    face = ImageFont.truetype(path, size)
    text = row.get("text", "")
    lines = row.get("lines") or [{"text": text, "emphasis_spans": []}]
    wrapped: list[str] = []
    for line in lines:
        if not isinstance(line, dict):
            return False
        value = line.get("text", "")
        if face.getlength(value) <= width:
            wrapped.append(value)
            continue
        ends = [
            int(b) for a, b in line.get("emphasis_spans", []) if 1 < b < len(value) - 1
        ]
        cut = (
            min(ends, key=lambda x: abs(x - len(value) / 2))
            if ends
            else len(value) // 2
        )
        wrapped += [value[:cut], value[cut:]]
    return len(wrapped) <= 3 and all(face.getlength(v) <= width for v in wrapped)


def _two_rows(text: str, path: str, width: int, sizes: tuple[int, ...]) -> bool:
    from .adaptive_layout import fit

    try:
        fit(text, path, width, sizes, 2)
    except ValueError:
        return False
    return True


def _three_lines(text: str, path: str, size: int, width: int) -> bool:
    from PIL import ImageFont

    face = ImageFont.truetype(path, size)
    rows, current = 1, 0.0
    for ch in text:
        glyph = float(face.getlength(ch))
        if current and current + glyph > width:
            rows, current = rows + 1, 0.0
        current += glyph
    return rows <= 3


def applies(template_id: str) -> bool:
    return template_id in PIECE_CHARS


def _emphasis(row: dict[str, Any]) -> list[tuple[int, int]]:
    """Highlighted ranges in the caption text, as the M7 bundle reads them."""
    text, cursor = row["text"], 0
    ranges: list[tuple[int, int]] = []
    for line in row.get("lines") or []:
        pos = text.find(line.get("text", ""), cursor)
        if pos >= 0:
            ranges.extend((pos + a, pos + b) for a, b in line.get("emphasis_spans", []))
            cursor = pos + len(line.get("text", ""))
    return ranges


def fit_captions(
    template_id: str, module: Any, resolved: dict[str, Any], fonts: dict[str, str]
) -> dict[str, Any]:
    """``resolved`` with over-long captions split for this bundle's capacity."""
    limit = PIECE_CHARS.get(template_id)
    captions = resolved.get("captions") or []
    tokens = resolved.get("tokens") or []
    if limit is None or not captions or not tokens:
        return resolved
    from ..video_editing_captioning import text_boundaries
    from .kaipai.runtime import _pieces, key

    path = next(
        (fonts[k] for k in ["body", "caption_bold", "main", "caption"] if fonts.get(k)),
        str(Path(module.__file__).parent / "fonts/body.otf"),
    )

    def fits(text: str, row: dict[str, Any]) -> bool:
        if template_id in PAPER_LINES:
            size, width = PAPER_LINES[template_id]
            return _paper_fits(row, path, size, width)
        if template_id in TWO_ROWS:
            wide, sizes = TWO_ROWS[template_id]
            if not _two_rows(text.strip(), path, wide, sizes):
                return False
        if template_id in THREE_LINES:
            size, width = THREE_LINES[template_id]
            return _three_lines(text.strip(), path, size, width)
        try:
            module.wrapped(text.strip().rstrip("，。！？；：、,.!?;: "), path, 113)
        except ValueError:
            return False
        return True

    positions = {word["id"]: i for i, word in enumerate(tokens)}
    output, split = [], []
    for index, row in enumerate(captions):
        text = row.get("text", "")
        first, last = (positions.get(value or "") for value in key(row))
        words = (
            tokens[first : last + 1] if first is not None and last is not None else []
        )
        if fits(text, row) or not words or "".join(w["text"] for w in words) != text:
            output.append(row)
            continue
        ends = [0]
        for word in words:
            ends.append(ends[-1] + len(word["text"]))
        safe, preferred = text_boundaries(text)
        ranges = _emphasis(row)
        # The header reads the last cue's final two highlights: keep both in
        # the last piece if they fit, else the final one, else cut freely.
        tails: list[list[tuple[int, int]]] = [[]]
        if index == len(captions) - 1 and ranges:
            tails = [
                [(min(a for a, _ in ranges[-2:]), len(text))],
                [(ranges[-1][0], len(text))],
                [],
            ]
        pieces = None
        for tail in tails:
            for strict in (True, False):
                pieces = _pieces(
                    len(words),
                    ends,
                    limit,
                    safe if strict else None,
                    preferred,
                    [*ranges, *tail],
                )
                if pieces:
                    break
            if pieces:
                break
        if not pieces or len(pieces) == 1:
            output.append(row)  # the bundle reports it as before
            continue
        start, end = row["time"]
        for n, (lo, hi) in enumerate(pieces):
            begin = start if n == 0 else max(start, words[lo]["start_ms"] / 1000)
            finish = (
                end
                if n == len(pieces) - 1
                else max(begin + 0.04, words[pieces[n + 1][0]]["start_ms"] / 1000)
            )
            a, b = ends[lo], ends[hi]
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
                                [x - a, y - a] for x, y in ranges if a <= x < y <= b
                            ],
                        }
                    ],
                }
            )
        split.append(text)
    if not split:
        return resolved
    return {
        **resolved,
        "captions": output,
        "caption_capacity": {"version": VERSION, "split": split},
    }
