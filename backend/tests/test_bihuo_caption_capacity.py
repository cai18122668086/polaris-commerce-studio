"""bihuo-34 captions longer than three native lines become consecutive cues."""

from app.bihuo_suite.caption_capacity import fit_captions
from app.bihuo_suite.registry import fonts, runtime

LONG = (
    "第二点盯紧两个关键品质指标，酸价和过氧化值，说人话很好理解，酸价看油脂会不会变质。"
)
LAST = "其实选宝宝核桃油没有那么复杂，照着这几点筛选就够了，适合自家宝宝才最重要。"


def _resolved() -> dict:
    tokens, captions, clock = [], [], 0
    for text, lines in [
        ("姐妹们看过来。", []),
        (LONG, []),
        (
            LAST,
            [
                {
                    "text": LAST,
                    "emphasis_spans": [
                        [LAST.index("最重要"), LAST.index("最重要") + 3]
                    ],
                }
            ],
        ),
    ]:
        first = len(tokens)
        for char in text:
            tokens.append(
                {
                    "id": f"t{len(tokens)}",
                    "text": char,
                    "start_ms": clock,
                    "end_ms": clock + 200,
                }
            )
            clock += 200
        captions.append(
            {
                "text": text,
                "time": [tokens[first]["start_ms"] / 1000, clock / 1000],
                "first_token_id": tokens[first]["id"],
                "last_token_id": tokens[-1]["id"],
                "lines": lines,
            }
        )
        clock += 300
    return {"tokens": tokens, "captions": captions}


def test_long_m7_captions_split_and_keep_the_header_words_together():
    module = runtime("bihuo-34-v1")
    selected = fonts("bihuo-34-v1")
    resolved = _resolved()
    fitted = fit_captions("bihuo-34-v1", module, resolved, selected)
    rows = fitted["captions"]
    assert rows[0] is resolved["captions"][0]  # fits: untouched
    assert "".join(row["text"] for row in rows) == "".join(
        row["text"] for row in resolved["captions"]
    )
    assert fitted["caption_capacity"]["split"] == [LONG, LAST]
    path = selected.get("body") or next(iter(selected.values()))
    for row in rows:
        module.wrapped(row["text"].rstrip("，。"), path, 113)  # never raises
        assert len(row["text"]) <= 16
    for left, right in zip(rows, rows[1:], strict=False):
        assert left["time"][1] <= right["time"][0] + 1e-9
    last = rows[-1]
    assert last["text"].endswith("最重要。")
    assert last["lines"][0]["emphasis_spans"] == [
        [last["text"].index("最重要"), last["text"].index("最重要") + 3]
    ]


def test_other_templates_are_left_alone():
    resolved = _resolved()
    assert fit_captions("bihuo-02-v1", None, resolved, {}) is resolved


def test_last_caption_with_far_apart_highlights_keeps_the_final_one():
    """12-12 dev: 「适合…营养」 both highlighted, 35 characters apart."""
    text = "适合自家宝宝才最重要。孩子成长只有一次入口的营养，千万不能马虎小红书。"
    resolved = _resolved()
    last = resolved["captions"][-1]
    tokens = resolved["tokens"]
    first = [t["id"] for t in tokens].index(last["first_token_id"])
    clock = tokens[first]["start_ms"]
    del tokens[first:]
    for char in text:
        tokens.append(
            {
                "id": f"t{len(tokens)}",
                "text": char,
                "start_ms": clock,
                "end_ms": clock + 200,
            }
        )
        clock += 200
    at = text.index("营养")
    resolved["captions"][-1] = {
        **last,
        "text": text,
        "last_token_id": tokens[-1]["id"],
        "time": [last["time"][0], clock / 1000],
        "lines": [{"text": text, "emphasis_spans": [[0, 2], [at, at + 2]]}],
    }
    module = runtime("bihuo-34-v1")
    rows = fit_captions("bihuo-34-v1", module, resolved, fonts("bihuo-34-v1"))[
        "captions"
    ]
    tail = rows[-1]
    assert "营养" in tail["text"] and tail["text"].endswith("小红书。")
    spans = tail["lines"][0]["emphasis_spans"]
    assert [tail["text"][a:b] for a, b in spans] == ["营养"]


def test_three_line_bundles_split_a_cue_the_renderer_would_refuse():
    # prod 12-13: bihuo-33 refused a 39-character cue after 40 minutes.
    from app.bihuo_suite.caption_capacity import THREE_LINES, _three_lines

    for template_id, (size, width) in THREE_LINES.items():
        selected = fonts(template_id)
        fitted = fit_captions(template_id, runtime(template_id), _resolved(), selected)
        path = next(
            (
                selected[k]
                for k in ["body", "caption_bold", "main", "caption"]
                if selected.get(k)
            ),
            None,
        )
        assert path, template_id
        for row in fitted["captions"]:
            assert _three_lines(row["text"], path, size, width), (
                template_id,
                row["text"],
            )
        assert "".join(row["text"] for row in fitted["captions"]) == "".join(
            row["text"] for row in _resolved()["captions"]
        )


def test_milkblue_captions_fit_its_two_rows():
    # dev 12-13: bihuo-16 refused a cue that fitted three native lines.
    from app.bihuo_suite.adaptive_layout import fit

    selected = fonts("bihuo-16-v1")
    path = next(
        selected[k]
        for k in ["body", "caption_bold", "main", "caption"]
        if selected.get(k)
    )
    fitted = fit_captions("bihuo-16-v1", runtime("bihuo-16-v1"), _resolved(), selected)
    for row in fitted["captions"]:
        fit(row["text"], path, 1000, (76, 72, 68, 64, 60), 2)  # never raises
