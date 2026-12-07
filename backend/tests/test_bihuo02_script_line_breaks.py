"""bihuo-02: a multi-line confirmed script must not break the capsule list.

Production task 0dc09407 (12-07): the confirmed-script alignment keeps the
script's line breaks in its word text ("对款式。\\n"), because the words must
reproduce the script exactly. The last feature label ended on such a word, the
capsule runtime used it as the list's conclusion row, and capsule_list_v1._text
rejected the embedded newline (ValueError -> EDITING_INTERNAL_ERROR, identical
on every retry). Display labels now drop the script's line breaks; the word
text, word clock and captions stay exactly as recorded.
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
    # The recorded words and their clock are untouched.
    assert "".join(t.text for t in transcript.tokens) == script
    assert [t["text"] for t in config["resolved_plan"]["tokens"]] == [
        t.text for t in transcript.tokens
    ]


def test_display_drops_only_line_breaks():
    assert contracts._display("对款式。\n") == "对款式。"
    assert contracts._display("版？\r\n") == "版？"
    assert contracts._display("清爽 不黏腻，") == "清爽 不黏腻，"
