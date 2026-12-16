"""Bind the original Z-M11 typewriter to measured characters."""

from itertools import pairwise

from .video_editing_contracts import SemanticBeat, Transcript
from .video_editing_word_bindings import emphasis_text

PAPER_GROUP = "Z-M11"
PAPER_TEMPLATE_ID = "unified-paper-typewriter-v1"
_FPS = 30
ROW_GAP = 0.20  # seconds between row 0's last glyph and row 1's entrance
READING_TAIL = 0.35  # seconds of reading after the last glyph


def paper_character_times(
    beat: SemanticBeat, native: dict, transcript: Transcript
) -> list[list[float]]:
    """All glyphs from one measured token appear on that token's own start.

    Fluent speech often runs one row straight into the next ("不用盲目跟风，
    也不必…": 60 ms between the last glyph of row 0 and row 1's label) or
    ends the beat right after the last word. The original paper needs 0.20 s
    between rows and 0.35 s of reading time after the last glyph; when the
    measured words leave less, that row's typing is compressed toward its own
    entrance (glyphs land at most a few hundred ms early, still in spoken
    order) instead of rejecting the whole plan (production 12-12: every
    paper-typewriter edit failed planning on this).
    """
    tokens = {token.id: token for token in transcript.tokens}
    positions = {token_id: i for i, token_id in enumerate(tokens)}
    text = {row["path"]: row for row in native["text"]}
    events = {row["path"]: row for row in native["events"]}
    start, end = (native["clock"][key] for key in ("start_ms", "end_ms"))
    duration = round((end - start) * _FPS / 1000) / _FPS
    if beat.relation != "parallel" or len(beat.relation_items) != 2:
        raise ValueError("The paper requires two independently spoken rows")
    result = []
    for i, item in enumerate(beat.relation_items):
        label_path, body_path = (
            f"/content/rows/{i}/{key}" for key in ("label", "text")
        )
        label, body = text[label_path], text[body_path]
        event = events[f"/timing/events/row{i}"]
        pieces = [
            (emphasis_text(tokens[key].text, body["punctuation_policy"]), tokens[key])
            for key in body["token_ids"]
        ]
        values = [
            (token.start_ms - start) / 1000 for glyphs, token in pieces for _ in glyphs
        ]
        if (
            set(item.native_text_paths) != {label_path, body_path}
            or item.native_media_paths
            or item.asset_ids
            or not positions[item.first_token_id]
            <= positions[label["token_ids"][0]]
            <= positions[label["token_ids"][-1]]
            < positions[body["token_ids"][0]]
            <= positions[body["token_ids"][-1]]
            <= positions[item.last_token_id]
            or event["edge"] != "start"
            or event["token_id"] != label["token_ids"][0]
            or not 1 <= len(label["text"]) <= 3
            or not 1 <= len(body["text"]) <= 12
            or any(char.isspace() for char in label["text"] + body["text"])
            or "".join(glyphs for glyphs, _ in pieces) != body["text"]
            or not event["value"] <= values[0] <= values[-1]
        ):
            raise ValueError(
                "Paper labels and glyphs need their own measured word range"
            )
        result.append(values)
    entrances = [events[f"/timing/events/row{i}"]["value"] for i in range(2)]
    deadlines = [entrances[1] - ROW_GAP, duration - READING_TAIL]
    result = [
        _fit(row, entrance, deadline)
        for row, entrance, deadline in zip(result, entrances, deadlines, strict=True)
    ]
    if (
        positions[beat.relation_items[0].last_token_id]
        >= positions[beat.relation_items[1].first_token_id]
        or result[0][-1] + ROW_GAP > entrances[1] + 1e-9
        or result[1][-1] > duration - READING_TAIL + 1e-9
        or any(a > b for row in result for a, b in pairwise(row))
    ):
        raise ValueError("The original paper needs two ordered, readable rows")
    return result


def _fit(values: list[float], entrance: float, deadline: float) -> list[float]:
    """Keep a row's glyphs at their words, or compress them before the deadline.

    Glyphs keep their spoken order and never start before the row's entrance.
    A row whose entrance is already past the deadline cannot be read: kept as
    is so the caller rejects it.
    """
    last = values[-1]
    if last <= deadline or deadline < entrance:
        return values
    if last <= entrance:
        return [entrance for _ in values]
    scale = (deadline - entrance) / (last - entrance)
    return [round(entrance + (value - entrance) * scale, 4) for value in values]
