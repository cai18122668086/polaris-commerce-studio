"""Kaipai main captions: one native line per screen (production 12-12)."""

from app.bihuo_suite.kaipai.runtime import CAPTION_CHARS, split_long_captions


def _tokens(text: str, start_ms: int = 0, step_ms: int = 150) -> list[dict]:
    return [
        {
            "id": f"t{i:03d}",
            "text": char,
            "start_ms": start_ms + i * step_ms,
            "end_ms": start_ms + (i + 1) * step_ms,
        }
        for i, char in enumerate(text)
    ]


def test_long_sentence_becomes_consecutive_short_screens():
    text = "看得眼花缭乱，研究这些差点把我搞崩溃，自己吃什么随便凑合都可以。"
    tokens = _tokens(text)
    row = {
        "text": text,
        "time": [0.0, len(text) * 0.15],
        "first_token_id": tokens[0]["id"],
        "last_token_id": tokens[-1]["id"],
        "emphasis": "崩溃",
    }
    pieces = split_long_captions([row], tokens, 3)
    assert [piece["text"] for piece in pieces][:2] == [
        "看得眼花缭乱，",
        "研究这些差点把我搞崩溃，",
    ]
    assert "".join(piece["text"] for piece in pieces) == text
    assert all(len(piece["text"]) <= CAPTION_CHARS[3] for piece in pieces)
    # Back to back, from the sentence's first start to its last end.
    assert pieces[0]["time"][0] == 0.0
    assert pieces[-1]["time"][1] == row["time"][1]
    for left, right in zip(pieces, pieces[1:], strict=False):
        assert left["time"][1] == right["time"][0]
    assert all(
        piece["parent"] == [tokens[0]["id"], tokens[-1]["id"]] for piece in pieces
    )
    assert all(piece["sentence"]["text"] == text for piece in pieces)


def test_emphasis_is_never_cut_and_short_rows_stay_whole():
    text = "原生核桃和普通人工种植核桃营养差距不小，"
    tokens = _tokens(text)
    row = {
        "text": text,
        "time": [0.0, 3.0],
        "first_token_id": tokens[0]["id"],
        "last_token_id": tokens[-1]["id"],
        "emphasis": "人工种植核桃",
    }
    pieces = split_long_captions([row], tokens, 3)
    assert len(pieces) > 1
    assert any("人工种植核桃" in piece["text"] for piece in pieces)
    short = {**row, "text": "首先看原料，", "last_token_id": tokens[5]["id"]}
    assert split_long_captions([short], tokens, 3) == [short]


def test_rows_without_matching_words_are_left_alone():
    text = "姐妹们是不是跟我一样选奶粉的时候就已经头大到不行，"
    tokens = _tokens(text)
    row = {
        "text": text,
        "time": [0.0, 4.0],
        "first_token_id": "nope",
        "last_token_id": "nope",
    }
    assert split_long_captions([row], tokens, 3) == [row]
