"""bihuo-02: a multi-line confirmed script must not break the capsule list.

Production task 0dc09407 (12-07): the confirmed-script alignment keeps the
script's line breaks in its word text ("对款式。\\n"), because the words must
reproduce the script exactly. The last feature label ended on such a word, the
capsule runtime used it as the list's conclusion row, and capsule_list_v1._text
rejected the embedded newline (ValueError -> EDITING_INTERNAL_ERROR, identical
on every retry). Everything drawn (labels, captions, caption lines, the word
list handed to the template) now drops the script's line breaks. The saved
transcript, word ids and word clock stay exactly as recorded, and the plan is
still verified against the recorded words.
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from app import video_editing_apple_contracts as contracts
from app.bihuo_suite import planning, registry
from app.video_editing_contracts import Transcript

FIXTURE = Path(__file__).parent / "fixtures/bihuo02_single_token_feature.json"
TEMPLATE = "bihuo-02-v1"


def multiline_script() -> tuple[Transcript, dict]:
    """The saved bihuo-02 plan over a one-sentence-per-line confirmed script."""
    data = json.loads(FIXTURE.read_text("utf-8"))
    raw = deepcopy(data["transcript"])
    for token in raw["tokens"][:-1]:
        if token["text"].endswith(("。", "？")):
            token["text"] += "\n"  # as video_editing_confirmed_alignment keeps it
    transcript = Transcript.model_validate(raw)
    plan = deepcopy(data["response"])
    prefix = transcript.tokens[0].id.rsplit("-", 1)[0]
    # The last feature ends on a line-final word, like 「对款式。\n」 did.
    plan["features"] = [
        {"first_token_id": f"{prefix}-t000027", "last_token_id": f"{prefix}-t000035"}
    ]
    plan["points"] = plan["points"][:2]
    return transcript, plan


def compile_bihuo02(tmp_path: Path, transcript: Transcript, plan: dict) -> dict:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"compile-only-source")
    return planning.compile_render_input(
        plan,
        transcript,
        {},
        str(source),
        registry.fonts(TEMPLATE),
        recipe_compiler=lambda resolved, **options: registry.compile_request(
            TEMPLATE,
            resolved,
            source_path=options.get("source_path", str(source)),
            creative_options={},
        ),
        template_id=TEMPLATE,
    )


def test_fixture_reproduces_the_line_final_label():
    transcript, plan = multiline_script()
    positions = contracts._index(transcript)
    feature = plan["features"][-1]
    words = transcript.tokens[
        positions[feature["first_token_id"]] : positions[feature["last_token_id"]] + 1
    ]
    assert "".join(t.text for t in words) == "淡淡樱花香能留很久。\n"


def test_unfixed_label_reproduces_the_capsule_list_failure(tmp_path, monkeypatch):
    transcript, plan = multiline_script()
    monkeypatch.setattr(contracts, "_display", lambda text: text)
    with pytest.raises(ValueError, match="without embedded newlines"):
        compile_bihuo02(tmp_path, transcript, plan)


def test_multiline_script_compiles_with_clean_capsule_list(tmp_path):
    transcript, plan = multiline_script()
    script = "".join(t.text for t in transcript.tokens)
    result = compile_bihuo02(tmp_path, transcript, plan)
    config = result["config"]
    spec = config["_list_spec"]
    assert spec["conclusion"]["text"] == "淡淡樱花香能留很久。"
    texts = [spec["title"], spec["conclusion"]["text"]]
    texts += [row["text"] for row in spec["items"]]
    assert texts and not any("\n" in text or "\r" in text for text in texts)
    # The saved transcript is untouched; the template gets the same words,
    # ids and clock, only without the script's line breaks.
    assert "".join(t.text for t in transcript.tokens) == script
    shown = config["resolved_plan"]["tokens"]
    assert [(t["id"], t["start_ms"], t["end_ms"]) for t in shown] == [
        (t.id, t.start_ms, t.end_ms) for t in transcript.tokens
    ]
    assert [t["text"] for t in shown] == [
        t.text.replace("\n", "") for t in transcript.tokens
    ]


def test_captions_carry_no_script_line_breaks(tmp_path):
    transcript, plan = multiline_script()
    config = compile_bihuo02(tmp_path, transcript, plan)["config"]
    captions = config["captions"]
    assert len(captions) == len(plan["captions"])
    script = "".join(t.text for t in transcript.tokens)
    assert "\n" in script
    # Same words, same order, same clock; only the line breaks are gone.
    assert "".join(cue["text"] for cue in captions) == script.replace("\n", "")
    for cue in captions:
        assert "\n" not in cue["text"]
        assert "".join(line["text"] for line in cue["lines"]) == cue["text"]
        for line in cue["lines"]:
            assert "\n" not in line["text"]
            for a, b in line["emphasis_spans"]:
                assert 0 <= a < b <= len(line["text"])
    first = transcript.tokens[0]
    assert captions[0]["time"][0] == first.start_ms / 1000


def test_display_transcript_keeps_ids_and_clock():
    transcript, _plan = multiline_script()
    shown = contracts.display_transcript(transcript)
    assert [(t.id, t.start_ms, t.end_ms) for t in shown.tokens] == [
        (t.id, t.start_ms, t.end_ms) for t in transcript.tokens
    ]
    assert not any("\n" in t.text for t in shown.tokens)
    assert any("\n" in t.text for t in transcript.tokens)  # input not mutated
    plain = Transcript.model_validate(
        json.loads(FIXTURE.read_text("utf-8"))["transcript"]
    )
    assert contracts.display_transcript(plain) is plain


def test_display_drops_only_line_breaks():
    assert contracts._display("对款式。\n") == "对款式。"
    assert contracts._display("版？\r\n") == "版？"
    assert contracts._display("清爽 不黏腻，") == "清爽 不黏腻，"
