"""Adapt native Tengli plans to the reviewed portrait renderer."""

import hashlib
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .fonts import digest, resolve
from .render import FPS, RECIPES, render, validate_plan


def key(row: dict[str, Any]) -> tuple[str | None, str | None]:
    return row.get("first_token_id"), row.get("last_token_id")


def word_times(
    tokens: list[dict[str, Any]], first: int, last: int, start: float, end: float
) -> list[dict[str, Any]]:
    return [
        {
            "text": token["text"],
            "start": max(start, token["start_ms"] / 1000),
            "end": min(end, token["end_ms"] / 1000),
        }
        for token in tokens[first : last + 1]
    ]


# 12-13: main subtitles carry no punctuation in any template. Number-internal
# points, percent signs and hyphens inside words stay (same rule as
# video_editing_caption_presentation.strip_caption_punctuation).
_HIDDEN_PUNCTUATION = re.compile(
    r"(?<![0-9０-９])[.．]|[.．](?![0-9０-９])|"
    r"[，,。！!？?；;：:、“”\"‘’'「」『』（）()《》〈〉【】\[\]…—～~·]"
)
_BARE_KEYS = (
    "text",
    "first",
    "second",
    "headline",
    "emphasis",
    "secondEmphasis",
    "chapter",
)


def bare(text: str) -> str:
    return _HIDDEN_PUNCTUATION.sub("", text).strip()


def bare_cue(cue: dict[str, Any]) -> dict[str, Any]:
    """The cue as drawn: subtitle words without punctuation."""
    out = dict(cue)
    for name in _BARE_KEYS:
        if isinstance(out.get(name), str):
            out[name] = bare(out[name])
    for name in ("reveal", "secondReveal"):
        if isinstance(out.get(name), list):
            out[name] = [
                {**word, "text": bare(word.get("text", ""))}
                if isinstance(word, dict)
                else word
                for word in out[name]
            ]
    if isinstance(out.get("lines"), list):
        out["lines"] = [
            bare(line) if isinstance(line, str) else line for line in out["lines"]
        ]
    if isinstance(out.get("tags"), list):
        out["tags"] = [
            {**tag, "text": bare(tag.get("text", ""))} if isinstance(tag, dict) else tag
            for tag in out["tags"]
        ]
    return out


def relay_captions(
    cues: list[dict[str, Any]], intro_end: float
) -> list[dict[str, Any]]:
    index = 0
    output = []
    while index < len(cues):
        first = cues[index]
        following = cues[index + 1] if index + 1 < len(cues) else None
        if (
            following
            and first["start"] >= intro_end
            and following["end"] - first["start"] <= 3.2
            and following["start"] - first["end"] <= 0.24
        ):
            first = {
                **first,
                "first": first["text"],
                "second": following["text"],
                "text": first["text"] + following["text"],
                "end": following["end"],
                "secondAt": following["start"],
                "secondEn": following["en"],
                "secondEmphasis": following.get("emphasis", ""),
                "secondReveal": following.get("reveal", []),
                "close": True,
            }
            index += 1
        output.append(first)
        index += 1
    return output


# Longest body caption, in characters (punctuation included), each portrait
# style shows on one line at its native size: (max_width x 540 - margins) / px
# of the style's body caption in motion_v2.caption. The planner may hand over
# a whole 20-40 character sentence; drawn as one cue it shrank to a cramped
# small line (production 12-12, kaipai-03: all 19 captions 20-40 characters).
CAPTION_CHARS = {1: 9, 2: 9, 3: 12, 4: 10, 5: 12, 6: 6, 7: 12, 8: 12}


def split_long_captions(
    rows: list[dict[str, Any]], tokens: list[dict[str, Any]], style: int
) -> list[dict[str, Any]]:
    """Consecutive on-screen pieces for a caption longer than one native line.

    Cuts fall between recorded words, preferably after a clause mark, never
    inside a word or an emphasised phrase. Each piece appears on its first
    word and stays until the next piece; the sentence keeps its first start
    and last end, so nothing else on the timeline moves. ``parent`` keeps the
    sentence span for its verified translation; ``sentence`` its text and
    time, so a scene chosen for the sentence (style 3's green window, style
    8's punch-in) still lasts the whole sentence.
    """
    from ...video_editing_captioning import text_boundaries

    limit = CAPTION_CHARS.get(style, 12)
    positions = {word["id"]: i for i, word in enumerate(tokens)}
    output: list[dict[str, Any]] = []
    for row in rows:
        text = row["text"]
        first, last = (positions.get(value or "") for value in key(row))
        words = (
            tokens[first : last + 1] if first is not None and last is not None else []
        )
        if (
            len(text) <= limit
            or not words
            or "".join(word["text"] for word in words) != text
        ):
            output.append(row)
            continue
        ends = [0]
        for word in words:
            ends.append(ends[-1] + len(word["text"]))
        safe, preferred = text_boundaries(text)
        protected = [
            (at, at + len(phrase))
            for phrase in row.get("emphasis", "").split()
            for at in [text.find(phrase)]
            if phrase and at >= 0
        ]
        pieces = None
        for strict in (True, False):
            pieces = _pieces(
                len(words), ends, limit, safe if strict else None, preferred, protected
            )
            if pieces:
                break
        if not pieces or len(pieces) == 1:
            output.append(row)
            continue
        start, end = row["time"]
        for n, (lo, hi) in enumerate(pieces):
            begin = start if n == 0 else max(start, words[lo]["start_ms"] / 1000)
            finish = (
                end
                if n == len(pieces) - 1
                else max(begin + 0.04, words[pieces[n + 1][0]]["start_ms"] / 1000)
            )
            output.append(
                {
                    **row,
                    "text": text[ends[lo] : ends[hi]],
                    "first_token_id": words[lo]["id"],
                    "last_token_id": words[hi - 1]["id"],
                    "time": [begin, min(end, finish)],
                    "parent": list(key(row)),
                    "sentence": {"text": text, "time": [start, end]},
                }
            )
    return output


def _pieces(
    count: int,
    ends: list[int],
    limit: int,
    safe: set[int] | None,
    preferred: set[int],
    protected: list[tuple[int, int]],
) -> list[tuple[int, int]] | None:
    """Fewest cuts off a clause mark (and clause marks left inside a piece),
    then fewest pieces, then the most even lengths; None if no layout fits.
    A clause read as one piece beats fewer, fuller screens that break
    mid-phrase."""
    best: dict[int, tuple[tuple[int, int, int], list[tuple[int, int]]]] = {
        0: ((0, 0, 0), [])
    }
    for hi in range(1, count + 1):
        cut = ends[hi]
        if hi < count and (
            (safe is not None and cut not in safe)
            or any(a < cut < b for a, b in protected)
        ):
            continue
        options = []
        for lo, (cost, pieces) in best.items():
            size = ends[hi] - ends[lo]
            if lo >= hi or size > limit:
                continue
            # A cut off a clause mark, or a clause mark left inside the piece.
            rough = (0 if hi == count or cut in preferred else 1) + sum(
                ends[lo] < mark < cut for mark in preferred
            )
            options.append(
                (
                    (cost[0] + rough, cost[1] + 1, cost[2] + size * size),
                    [*pieces, (lo, hi)],
                )
            )
        if options:
            best[hi] = min(options, key=lambda option: option[0])
    return best[count][1] if count in best else None


def material_slots(rows: list[dict[str, Any]], duration: float) -> list[dict[str, Any]]:
    slots = []
    frame_count = round(duration * FPS)
    for row in rows:
        start = round(row["start"] * FPS)
        spoken_end = round(row["spoken_span"]["end"] * FPS)
        end = min(
            frame_count,
            round(row["end"] * FPS),
            start + 4 * FPS,
            max(start + FPS, spoken_end + 6),
        )
        if row["kind"] == "video":
            end = min(end, start + round(row["duration"] * FPS))
        if start >= end:
            raise ValueError("素材没有可播放区间，请指定不同的口播落点。")
        slots.append(
            {
                "asset_id": row["asset_id"],
                "kind": row["kind"],
                "path": row["path"],
                "sha256": row["sha256"],
                "label": row["spoken_text"],
                "first_token_id": row["first_token_id"],
                "last_token_id": row["last_token_id"],
                "start_frame": start,
                "end_frame": end,
            }
        )
    return slots


def compile_request(
    style: int,
    resolved: dict[str, Any],
    *,
    source_path: str | Path,
    fonts: dict[str, str],
    creative_options: dict[str, Any],
    ffmpeg: str = "ffmpeg",
    size: Sequence[int] = (1080, 1920),
) -> dict[str, Any]:
    if tuple(size) != (1080, 1920) or not Path(source_path).is_file():
        raise ValueError("The portrait templates require a prepared 1080 × 1920 source")
    selected_fonts = resolve(style)
    duration = float(resolved["duration"])
    intro = min(duration, max(0.5, float(resolved["opening_end"])))
    tokens = resolved["tokens"]
    positions = {word["id"]: i for i, word in enumerate(tokens)}
    chapters = sorted(resolved.get("chapters", []), key=lambda entry: entry["time"])
    translations = {
        key(row): row["text"] for row in creative_options.get("kaipai_translations", [])
    }
    steps = [*resolved.get("points", []), *resolved.get("features", [])]
    closing = resolved.get("conclusion") or {}
    cues = []
    shot, spoken = -1, None
    for row in split_long_captions(resolved["captions"], tokens, style):
        start, end = row["time"]
        if end > duration:
            end = min(end, duration)
        first, last = key(row)
        # Pieces of one spoken sentence share a shot size; the next sentence
        # cuts to the other size (render.picture_zoom).
        sentence = tuple(row["sentence"]["time"] if "sentence" in row else row["time"])
        if sentence != spoken:
            shot, spoken = shot + 1, sentence
        cue: dict[str, Any] = {
            "text": row["text"],
            "start": start,
            "end": end,
            "shot": shot,
        }
        chapter = next(
            (entry for entry in reversed(chapters) if entry["time"] <= start + 0.02),
            None,
        )
        if chapter:
            cue["chapter"] = chapter["text"]
        start_index, end_index = positions.get(first), positions.get(last)
        if start_index is not None and end_index is not None:
            cue["reveal"] = word_times(tokens, start_index, end_index, start, end)
        # The role (and so the scene) belongs to the spoken sentence; a piece
        # of a split sentence shares it. Style 7 opens every step cue with its
        # circle, so there each piece keeps its own role.
        whole = row["sentence"] if "sentence" in row and style != 7 else row
        whole_start, whole_end = whole["time"][0], min(whole["time"][1], duration)
        whole_chapter = next(
            (
                entry
                for entry in reversed(chapters)
                if entry["time"] <= whole_start + 0.02
            ),
            None,
        )
        sentence_priority = next(
            (
                part["text"]
                for part in steps
                if whole_start <= part["start"] < whole_end
                and part["text"] in whole["text"]
            ),
            "",
        )
        priority = sentence_priority if sentence_priority in row["text"] else ""
        emphasis = next(
            (
                word
                for word in [priority, *row.get("emphasis", "").split()]
                if word and word in row["text"]
            ),
            "",
        )
        stressed = any(
            word in whole["text"] for word in row.get("emphasis", "").split() if word
        )
        phase = (
            "summary"
            if closing and closing["first"]["start"] <= whole_start + 0.05
            else "step"
            if sentence_priority
            or whole_chapter
            and abs(whole_start - whole_chapter["time"]) <= 0.22
            else "accent"
            if emphasis or stressed
            else "body"
        )
        if phase != "body":
            cue["role"] = phase
        if emphasis:
            cue.update(emphasis=emphasis, headline=emphasis)
        elif phase != "body" and len(row["text"]) <= 14 and "sentence" not in row:
            cue["headline"] = row["text"]
        if style in (1, 2):
            span = tuple(row["parent"]) if "parent" in row else key(row)
            if span not in translations:
                raise ValueError(
                    "Missing verified English subtitle for this source span"
                )
            cue["en"] = translations[span]
        if style == 7 and phase == "step" and end - start >= 1.05:
            cue["keepAfterCircle"] = True
        if start < end:
            cues.append(cue)
    if style in (1, 2):
        cues = relay_captions(cues, intro)
    cues = [cue for cue in map(bare_cue, cues) if cue["text"]]
    name = creative_options.get("name_card") or {}
    plan = {
        "start": 0,
        "end": duration,
        "introEnd": intro,
        "title": [bare(resolved["title"]), bare(resolved["subtitle"])],
        "banner": bare(resolved["title"]),
        "captions": cues,
        "materials": material_slots(resolved.get("materials", []), duration),
    }
    if name.get("enabled"):
        plan.update(name=name["name"], nameSubtitle=name["description"])
    validate_plan(plan)
    return {
        "schema": "tengli.kaipai-portrait/1",
        "style": style,
        "source": str(source_path),
        "ffmpeg": ffmpeg,
        "fonts": selected_fonts,
        "plan": plan,
    }


def render_mp4(config: dict[str, Any], output_dir: str | Path) -> Path:
    if config["schema"] != "tengli.kaipai-portrait/1" or config["fonts"] != resolve(
        config["style"]
    ):
        raise ValueError("The prepared portrait-font contract changed")
    materials = config["plan"].get("materials", [])
    for item in materials:
        if digest(Path(item["path"])) != item["sha256"]:
            raise ValueError("源素材发生变化，请重新选择并编排。")
    final = Path(output_dir) / "final.mp4"
    frames = render(
        RECIPES[config["style"]],
        config["plan"],
        Path(config["source"]),
        final,
        config["ffmpeg"],
        1080,
        FPS,
        config["fonts"],
    )
    with final.open("rb") as stream:
        final_digest = hashlib.file_digest(stream, "sha256").hexdigest()
    receipt = {
        "style": config["style"],
        "frames": frames,
        "fps": FPS,
        "size": [1080, 1920],
        "final_sha256": final_digest,
        "original_audio": True,
        "materials": [
            {
                key: item[key]
                for key in ("asset_id", "sha256", "start_frame", "end_frame")
            }
            for item in materials
        ],
    }
    (final.parent / "render-receipt.json").write_text(
        json.dumps(receipt, indent=2) + "\n", "utf-8"
    )
    return final
