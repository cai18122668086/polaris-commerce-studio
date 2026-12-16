import pytest

from app import video_editing_caption_retry as retry


def _world():
    words = [
        "今天",
        "我们",
        "来聊",
        "一聊",
        "宝宝",
        "核桃油",
        "到底",
        "怎么",
        "挑选",
        "才对",
    ]
    tokens = [
        {"id": f"w{i}", "text": t, "start_ms": i * 500, "end_ms": i * 500 + 450}
        for i, t in enumerate(words)
    ]
    text = "".join(words)
    caption = {
        "text": text,
        "time": [0.0, 5.0],
        "first_token_id": "w0",
        "last_token_id": "w9",
        "lines": [
            {"text": text[:10], "emphasis_spans": [[6, 9]]},
            {"text": text[10:], "emphasis_spans": []},
        ],
    }
    return {"captions": [caption], "tokens": tokens}, text


def test_shorten_keeps_every_word_in_order_on_word_boundaries():
    resolved, text = _world()
    out = retry.shorten(resolved, 10)
    pieces = out["captions"]
    assert len(pieces) >= 2
    assert "".join(p["text"] for p in pieces) == text
    assert all(len(p["text"]) <= 12 for p in pieces)
    assert pieces[0]["time"][0] == 0.0 and pieces[-1]["time"][1] == 5.0
    for a, b in zip(pieces, pieces[1:], strict=False):
        assert a["time"][1] <= b["time"][0] + 1e-9
    # The highlighted word 核桃油 stays highlighted where it lands.
    marked = [
        p["text"][x:y] for p in pieces for x, y in p["lines"][0]["emphasis_spans"]
    ]
    assert "".join(marked) == text[6:9]
    assert retry.shorten(out, 20) is out  # nothing long left


def test_retry_only_for_caption_refusals_and_only_until_it_fits():
    resolved, _ = _world()
    seen = []

    def compile_(template_id, value, **kwargs):
        seen.append(max(len(c["text"]) for c in value["captions"]))
        if seen[-1] > 14:
            raise ValueError("Caption needs semantic replanning beyond3 natural lines")
        return {"ok": True}

    assert retry.shortening(compile_)("bihuo-10-v1", resolved) == {"ok": True}
    assert seen[0] == 21 and seen[-1] <= 14

    def title_refusal(template_id, value, **kwargs):
        raise ValueError("Opening title exceeds two lines")

    with pytest.raises(ValueError, match="Opening title"):
        retry.shortening(title_refusal)("bihuo-10-v1", resolved)


def test_paper_rule_matches_the_bihuo10_bundle():
    from pathlib import Path

    from app.bihuo_suite import caption_capacity as cc

    font = str(
        Path(cc.__file__).parent / "templates/fk-1017-share-paper/fonts/caption.ttf"
    )
    short = {"text": "宝宝核桃油怎么挑", "lines": [{"text": "宝宝核桃油怎么挑"}]}
    assert cc._paper_fits(short, font, 74, 970)
    long_line = "看得眼花缭乱研究这些差点把我搞崩溃自己吃什么随便"
    # One wide line cut at a highlight end near the start: a half stays too wide.
    row = {
        "text": long_line,
        "lines": [{"text": long_line, "emphasis_spans": [[0, 2]]}],
    }
    assert not cc._paper_fits(row, font, 74, 970)
    two = {"text": long_line * 2, "lines": [{"text": long_line}, {"text": long_line}]}
    assert not cc._paper_fits(two, font, 74, 970)  # four lines
    assert cc.PIECE_CHARS["bihuo-10-v1"] * 74 <= 970
