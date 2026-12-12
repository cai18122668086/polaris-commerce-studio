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


def test_drawn_cues_carry_no_punctuation():
    """12-13: main subtitles (and their word reveal) show no punctuation."""
    from app.bihuo_suite.kaipai.runtime import bare, bare_cue

    cue = {
        "text": "看营养，还有加工工艺。",
        "first": "看营养，",
        "second": "还有加工工艺。",
        "emphasis": "营养，",
        "chapter": "关键品质指标，",
        "reveal": [{"text": "看", "start": 0}, {"text": "营养，", "start": 0.2}],
        "start": 0,
        "end": 1,
    }
    out = bare_cue(cue)
    assert out["text"] == "看营养还有加工工艺" and out["first"] == "看营养"
    assert out["emphasis"] == "营养" and out["reveal"][1]["text"] == "营养"
    assert out["chapter"] == "关键品质指标"
    assert sum(len(w["text"]) for w in out["reveal"]) == len("看营养")
    assert cue["text"].endswith("。")
    assert bare("酸价≤0.5，") == "酸价≤0.5"


def test_plain_sentences_get_shot_changes_and_a_subtitle_entrance():
    from PIL import Image

    from app.bihuo_suite.kaipai.render import (
        ENTRANCE,
        caption_entrance,
        picture_zoom,
    )

    assert picture_zoom({}, 1.0) == 1.0
    assert picture_zoom({"shot": 0, "start": 0}, 0.5) == 1.0
    assert picture_zoom({"shot": 1, "start": 0}, 0.5) > 1.05  # jump cut
    pushed = [
        picture_zoom({"shot": 0, "start": 0, "role": "accent"}, t) for t in (0, 0.2, 1)
    ]
    assert pushed[0] == 1.0 < pushed[1] < pushed[2]
    canvas = Image.new("RGBA", (200, 200), (0, 0, 0, 255))
    layer = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    layer.paste((255, 255, 255, 255), (80, 150, 120, 170))
    early = canvas.copy()
    caption_entrance(early, layer, 0.02)
    done = canvas.copy()
    caption_entrance(done, layer, ENTRANCE)
    assert early.getpixel((100, 160))[0] < 200  # still fading in
    assert done.getpixel((100, 160))[0] == 255 and done.getpixel((100, 140))[0] == 0
