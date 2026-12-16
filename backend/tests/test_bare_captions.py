from app.video_editing_bare_captions import bare, bare_caption, bare_captions


def test_clause_marks_go_numbers_and_breaks_stay():
    assert bare("看营养，还有加工工艺。")[0] == "看营养还有加工工艺"
    assert bare("酸价≤0.5，占比30%！")[0] == "酸价≤0.5占比30%"
    assert bare("“适合”自家宝宝\n")[0] == "适合自家宝宝\n"
    assert bare("Wi-Fi 好用。")[0] == "Wi-Fi 好用"


def test_highlights_follow_their_words():
    row = {
        "text": "第一，看原料，原生核桃最好。",
        "emphasis": "原料，",
        "lines": [
            {"text": "第一，看原料，", "emphasis_spans": [[4, 6]]},
            {"text": "原生核桃最好。", "emphasis_spans": [[0, 4], [6, 7]]},
        ],
    }
    out = bare_caption(row)
    assert out["text"] == "第一看原料原生核桃最好" and out["emphasis"] == "原料"
    first, second = out["lines"]
    assert [first["text"][a:b] for a, b in first["emphasis_spans"]] == ["原料"]
    # A highlight that only covered a mark disappears.
    assert [second["text"][a:b] for a, b in second["emphasis_spans"]] == ["原生核桃"]
    assert row["text"].endswith("。")  # input untouched


def test_a_caption_of_marks_only_is_dropped():
    rows = [{"text": "……", "lines": []}, {"text": "好，", "lines": []}]
    assert [r["text"] for r in bare_captions(rows)] == ["好"]
