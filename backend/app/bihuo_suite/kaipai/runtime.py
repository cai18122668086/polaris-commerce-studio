"""Adapt native Tengli plans to the reviewed portrait renderer."""

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .fonts import resolve
from .render import RECIPES, render, validate_plan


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
    if resolved.get("materials"):
        raise ValueError("The portrait templates do not consume external materials")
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
    for row in resolved["captions"]:
        start, end = row["time"]
        if end > duration:
            end = min(end, duration)
        first, last = key(row)
        cue: dict[str, Any] = {"text": row["text"], "start": start, "end": end}
        chapter = next(
            (entry for entry in reversed(chapters) if entry["time"] <= start + 0.02),
            None,
        )
        if chapter:
            cue["chapter"] = chapter["text"]
        start_index, end_index = positions.get(first), positions.get(last)
        if start_index is not None and end_index is not None:
            cue["reveal"] = word_times(tokens, start_index, end_index, start, end)
        priority = next(
            (
                part["text"]
                for part in steps
                if start <= part["start"] < end and part["text"] in row["text"]
            ),
            "",
        )
        emphasis = next(
            (
                word
                for word in [priority, *row.get("emphasis", "").split()]
                if word and word in row["text"]
            ),
            "",
        )
        phase = (
            "summary"
            if closing and closing["first"]["start"] <= start + 0.05
            else "step"
            if priority or chapter and abs(start - chapter["time"]) <= 0.22
            else "accent"
            if emphasis
            else "body"
        )
        if phase != "body":
            cue["role"] = phase
        if emphasis:
            cue.update(emphasis=emphasis, headline=emphasis)
        elif phase != "body" and len(row["text"]) <= 14:
            cue["headline"] = row["text"]
        if style in (1, 2):
            if key(row) not in translations:
                raise ValueError(
                    "Missing verified English subtitle for this source span"
                )
            cue["en"] = translations[key(row)]
        if style == 7 and phase == "step" and end - start >= 1.05:
            cue["keepAfterCircle"] = True
        if start < end:
            cues.append(cue)
    if style in (1, 2):
        cues = relay_captions(cues, intro)
    name = creative_options.get("name_card") or {}
    plan = {
        "start": 0,
        "end": duration,
        "introEnd": intro,
        "title": [resolved["title"], resolved["subtitle"]],
        "banner": resolved["title"],
        "captions": cues,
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
    final = Path(output_dir) / "final.mp4"
    frames = render(
        RECIPES[config["style"]],
        config["plan"],
        Path(config["source"]),
        final,
        config["ffmpeg"],
        1080,
        30,
        config["fonts"],
    )
    with final.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    receipt = {
        "style": config["style"],
        "frames": frames,
        "fps": 30,
        "size": [1080, 1920],
        "final_sha256": digest,
        "original_audio": True,
    }
    (final.parent / "render-receipt.json").write_text(
        json.dumps(receipt, indent=2) + "\n", "utf-8"
    )
    return final
