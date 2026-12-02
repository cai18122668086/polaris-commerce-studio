"""Combination templates: verified members, four open fonts, editorial prompt."""

import pytest

from app.video_editing_combo_templates import (
    _FONT_MAP,
    COMBO_DEFINITIONS,
    COMBO_EDITORIAL_PROMPT,
    COMBO_FONTS,
    apply_combo_fonts,
)
from app.video_editing_cut_scenes import CUT_TEMPLATE_ID
from app.video_editing_first_groups import (
    COMBO_TEMPLATE_IDS,
    FIRST_MOTION_GROUPS,
    KNOWLEDGE_GROUP_ID,
    PRODUCT_GROUP_ID,
)
from app.video_editing_overlay_templates import (
    AUTOMATIC_TEMPLATE_DEPENDENCIES,
    overlay_template,
    overlay_templates,
)
from app.video_editing_template_audio import TEMPLATE_TRACKS
from app.video_editing_template_styles import (
    COHESIVE_MEMBERS,
    PUBLIC_TEMPLATE_IDS,
    STYLES,
    style_policy,
)
from app.video_editing_unified_scenes import UNIFIED_TEMPLATES


def test_combo_templates_are_public_cohesive_members_of_the_editorial_family():
    assert set(COMBO_DEFINITIONS) == COMBO_TEMPLATE_IDS
    listed = {t["id"] for t in overlay_templates()}
    for template_id, (name, signature, members) in COMBO_DEFINITIONS.items():
        assert template_id in FIRST_MOTION_GROUPS and template_id in UNIFIED_TEMPLATES
        assert template_id in PUBLIC_TEMPLATE_IDS and template_id in listed
        assert STYLES[template_id]["name"] == name
        assert STYLES[template_id]["signature_group_ids"] == list(signature)
        assert set(signature) <= set(members) and len(set(members)) == len(members)
        assert COHESIVE_MEMBERS[template_id].split() == list(members)
        policy = style_policy(overlay_template(template_id), cohesive=True)
        assert policy["allowed_group_ids"] == list(members)
        assert style_policy(overlay_template(template_id)) is None
        assert TEMPLATE_TRACKS[template_id] == TEMPLATE_TRACKS[PRODUCT_GROUP_ID]


def test_combo_slots_reuse_the_verified_editorial_slots_verbatim():
    knowledge = {
        s["group_id"]: s for s in overlay_template(KNOWLEDGE_GROUP_ID)["slots"]
    }
    product = {s["group_id"]: s for s in overlay_template(PRODUCT_GROUP_ID)["slots"]}
    cut = {s["group_id"]: s for s in overlay_template(CUT_TEMPLATE_ID)["slots"]}
    for source in ("unified-live-chapters-v1", "unified-argument-v2"):
        for slot in overlay_template(source)["slots"]:
            cut.setdefault(slot["group_id"], slot)
    for template_id, (_, _, members) in COMBO_DEFINITIONS.items():
        slots = overlay_template(template_id)["slots"]
        assert [s["group_id"] for s in slots] == list(members)
        for slot in slots:
            group = slot["group_id"]
            assert slot == knowledge.get(group, product.get(group, cut.get(group)))


def test_combo_members_need_no_registered_external_font():
    for _, _, members in COMBO_DEFINITIONS.values():
        for group in members:
            assert not any(
                dep.startswith("font-")
                for dep in AUTOMATIC_TEMPLATE_DEPENDENCIES.get(group, ())
            ), group


def test_combo_fonts_are_exactly_four_bundled_open_fonts():
    assert len(set(COMBO_FONTS)) == 4
    assert set(_FONT_MAP.values()) == set(COMBO_FONTS)
    assert all(path.startswith("pkg://assets/fonts/") for path in _FONT_MAP)


def test_apply_combo_fonts_maps_roles_and_refuses_external_fonts():
    template_id = sorted(COMBO_TEMPLATE_IDS)[0]
    config = {
        "fonts": {
            "prefix": {
                "path": "pkg://assets/fonts/荆南麦圆体-Regular--94ea78c51086.ttf"
            },
            "keyword": {"path": "pkg://assets/fonts/思源宋体_Bold--706b8c0de2de.otf"},
            "serif": "pkg://assets/fonts/Source_Han_Serif_SC_Heavy--152bc1c4535b.ttf",
        }
    }
    changed = apply_combo_fonts(template_id, config)
    assert set(changed) == {"/fonts/prefix/path", "/fonts/serif"}
    assert config["fonts"]["prefix"]["path"] == COMBO_FONTS[3]
    assert config["fonts"]["keyword"]["path"] == COMBO_FONTS[1]
    assert config["fonts"]["serif"] == COMBO_FONTS[1]
    assert apply_combo_fonts(PRODUCT_GROUP_ID, {"fonts": {"a": "x"}}) == {}
    with pytest.raises(ValueError):
        apply_combo_fonts(template_id, {"fonts": {"a": {"path": "input://font-x"}}})
    with pytest.raises(ValueError):
        apply_combo_fonts(template_id, {"fonts": {"a": {"path": "pkg://other.ttf"}}})


def test_combo_editorial_prompt_carries_the_method_rules():
    for rule in ("句群", "观众", "最多用两次", "不为凑多样性", "保留否定", "情境展示"):
        assert rule in COMBO_EDITORIAL_PROMPT


def test_unlicensed_library_cues_map_to_own_mechanical_sounds():
    from app.video_editing_sfx_rights import REPLACEMENTS, own_assets, own_sound_for

    assert own_sound_for("sfx-d1025b83b675b651") == REPLACEMENTS["sfx-d1025b83b675b651"]
    assert own_sound_for("x", "咔嚓，拍照声5") == "own-shutter"
    assert own_sound_for("x", "打字机键盘敲击声2") == "own-typing"
    assert own_sound_for("x", "回答正确") == "own-success"
    assert own_sound_for("x", "人群欢呼鼓掌声1") is None
    assert own_sound_for("x", "土拨鼠尖叫") is None
    assert own_sound_for("x", "instance-1d6a.wav") is None
    assert {"own-shutter", "own-boom", "own-film"} <= set(own_assets())


def test_own_sound_filter_graph_delays_and_levels_each_cue():
    from app.video_editing_combo_sound import filter_graph

    graph = filter_graph(
        [
            {"anchor_seconds": 1.25, "target_peak_dbfs": -26.0},
            {"anchor_seconds": 0.0, "target_peak_dbfs": -20.0},
        ]
    )
    assert "[1:a]" in graph and "adelay=1250|1250[c1]" in graph
    assert "adelay=0|0[c2]" in graph
    assert "[0:a][c1][c2]amix=inputs=3:duration=first:normalize=0" in graph
    assert graph.endswith("loudnorm=I=-16.0:TP=-1.5:LRA=11[mix]")
    assert filter_graph([]) == "[0:a]loudnorm=I=-16.0:TP=-1.5:LRA=11[mix]"


def test_combo_cut_beats_with_ordered_items_are_relabelled_as_sequence():
    from app.video_editing_combo_templates import normalize_combo_cut_relations

    template = overlay_template(sorted(COMBO_TEMPLATE_IDS)[0])
    raw = {
        "beats": [
            {
                "id": "b1",
                "group_id": "Z-M06",
                "relation": "explanation",
                "relation_items": [{}, {}, {}],
            },
            {
                "id": "b2",
                "group_id": "Z-M06",
                "relation": "explanation",
                "relation_items": [{}],
            },
            {
                "id": "b3",
                "group_id": "Z-M04",
                "relation": "explanation",
                "relation_items": [{}, {}, {}],
            },
            {
                "id": "b4",
                "group_id": "W-R10",
                "relation": "parallel",
                "relation_items": [{}, {}, {}],
            },
        ]
    }
    changed, repairs = normalize_combo_cut_relations(raw, template)
    assert [b["relation"] for b in changed["beats"]] == [
        "sequence",
        "explanation",
        "explanation",
        "parallel",
    ]
    assert repairs == [
        {
            "kind": "combo_cut_relation_sequence",
            "beat_id": "b1",
            "group_id": "Z-M06",
            "from": "explanation",
        }
    ]
    assert raw["beats"][0]["relation"] == "explanation"
    assert normalize_combo_cut_relations(raw, overlay_template(PRODUCT_GROUP_ID)) == (
        raw,
        [],
    )


def test_combo_captions_are_single_line_without_clause_punctuation():
    from app.video_editing_caption_presentation import (
        readable_caption_rows,
        strip_caption_punctuation,
    )
    from app.video_editing_combo_templates import COMBO_CAPTION_CHARS

    assert strip_caption_punctuation("价格是3.5元，打8.5折！") == "价格是3.5元打8.5折"
    assert strip_caption_punctuation("“清爽”不黏腻。") == "清爽不黏腻"
    assert strip_caption_punctuation("Wi-Fi 6E：99%好评") == "Wi-Fi 6E99%好评"
    words = (
        "开店第三年，我才明白冬天最该备的是护手霜。客人做完指甲，我都会顺手给她抹一点。"
    )
    from types import SimpleNamespace

    tokens = [
        SimpleNamespace(id=f"t{i}", text=ch, start_ms=i * 200, end_ms=i * 200 + 180)
        for i, ch in enumerate(words)
    ]
    transcript = SimpleNamespace(tokens=tokens, duration_ms=len(words) * 200)
    rows = readable_caption_rows(
        transcript, max_chars=COMBO_CAPTION_CHARS, single_line=True
    )
    assert rows and all(len(r["text"]) <= COMBO_CAPTION_CHARS for r in rows)
    assert not any(ch in r["text"] for r in rows for ch in "，。！？、")
    assert "".join(r["text"] for r in rows) == strip_caption_punctuation(words)


def test_subtitle_effect_beats_start_on_their_first_shown_word():
    from app.video_editing_combo_templates import trim_combo_subtitle_leads

    template = overlay_template(sorted(COMBO_TEMPLATE_IDS)[0])
    tokens = [f"t{i}" for i in range(10)]
    presenter = {"path": "/media/presenter/path", "asset_id": "source"}
    raw = {
        "beats": [
            {
                "id": "a",
                "group_id": "Z-M00",
                "first_token_id": "t0",
                "last_token_id": "t3",
                "relation": "explanation",
                "reason": "r",
                "native_media": [presenter],
            },
            {
                "id": "b",
                "group_id": "AHG-S02",
                "first_token_id": "t4",
                "last_token_id": "t9",
                "relation": "explanation",
                "reason": "r",
                "emphasis_token_ids": ["t5", "t8"],
                "native_text": [
                    {
                        "path": "/content/prefix",
                        "first_token_id": "t7",
                        "last_token_id": "t8",
                    },
                    {
                        "path": "/content/keyword",
                        "first_token_id": "t9",
                        "last_token_id": "t9",
                    },
                ],
                "native_events": [
                    {"path": "/events/mark/0", "token_id": "t7", "edge": "start"}
                ],
            },
        ]
    }
    changed, repairs = trim_combo_subtitle_leads(raw, template, tokens)
    beats = changed["beats"]
    assert [b["group_id"] for b in beats] == ["Z-M00", "Z-M00", "AHG-S02"]
    assert (beats[1]["first_token_id"], beats[1]["last_token_id"]) == ("t4", "t6")
    assert beats[1]["native_media"] == [presenter]
    assert beats[2]["first_token_id"] == "t7"
    assert beats[2]["emphasis_token_ids"] == ["t8"]
    assert repairs[0]["moved_tokens"] == 3
    assert trim_combo_subtitle_leads(
        raw, overlay_template(PRODUCT_GROUP_ID), tokens
    ) == (raw, [])
    on_time = {"beats": [raw["beats"][0], {**raw["beats"][1], "first_token_id": "t7"}]}
    assert trim_combo_subtitle_leads(on_time, template, tokens) == (on_time, [])


def test_main_caption_steps_aside_while_a_scene_shows_its_own_caption():
    from app.video_editing_combo_templates import hide_captions_under_native_text

    episode = {
        "shots": [
            {
                "group_id": "Z-M02",
                "start_seconds": 7.0,
                "end_seconds": 10.5,
                "config": {
                    "content": {
                        "captions": [
                            {"text": "清爽不黏腻", "start": 0.0, "end": 0.9},
                            {"text": "抹完就能玩手机", "start": 2.1, "end": 3.3},
                        ]
                    }
                },
            },
            {
                "group_id": "AHG-S02",
                "layer": "subtitle",
                "start_seconds": 13.6,
                "end_seconds": 15.0,
                "config": {"content": {"prefix": "x"}},
            },
        ],
        "captions": [
            {"text": "我都会顺手给她抹一点", "start_seconds": 5.5, "end_seconds": 7.4},
            {"text": "清爽不黏腻", "start_seconds": 7.4, "end_seconds": 8.6},
            {"text": "抹完就能玩手机", "start_seconds": 9.5, "end_seconds": 11.0},
            {
                "text": "很多人问我用的是哪款",
                "start_seconds": 11.0,
                "end_seconds": 12.6,
            },
        ],
    }
    removed = hide_captions_under_native_text(episode)
    assert [
        (c["text"], c["start_seconds"], c["end_seconds"]) for c in episode["captions"]
    ] == [
        ("我都会顺手给她抹一点", 5.5, 7.0),
        ("抹完就能玩手机", 10.3, 11.0),
        ("很多人问我用的是哪款", 11.0, 12.6),
    ]
    assert {r["group_id"] for r in removed} == {"Z-M02"} and len(removed) == 3
    episode["captions"].append(
        {"text": "的小熊暖暖护手霜", "start_seconds": 13.6, "end_seconds": 15.0}
    )
    removed = hide_captions_under_native_text(episode)
    assert episode["captions"][-1]["text"] == "很多人问我用的是哪款"
    assert removed[-1]["group_id"] == "AHG-S02"


def test_combo_native_short_captions_must_fit_one_line():
    from types import SimpleNamespace

    from app.video_editing_combo_templates import validate_combo_plan

    words = "打开降噪键盘声和空调声都安静了。"
    tokens = [SimpleNamespace(id=f"t{i}", text=ch) for i, ch in enumerate(words)]
    transcript = SimpleNamespace(tokens=tokens)

    def plan(last: int) -> SimpleNamespace:
        anchor = SimpleNamespace(
            path="/content/captions/1/text",
            first_token_id="t0",
            last_token_id=f"t{last}",
        )
        title = SimpleNamespace(
            path="/content/title", first_token_id="t0", last_token_id="t15"
        )
        return SimpleNamespace(
            beats=[
                SimpleNamespace(group_id="Z-M00", native_text=[anchor]),
                SimpleNamespace(group_id="Z-M06", native_text=[anchor, title]),
            ]
        )

    template_id = sorted(COMBO_TEMPLATE_IDS)[0]
    validate_combo_plan(plan(10), transcript, template_id)  # 11 字
    with pytest.raises(ValueError, match="单行"):
        validate_combo_plan(plan(14), transcript, template_id)  # 15 字
    validate_combo_plan(plan(14), transcript, PRODUCT_GROUP_ID)


def _material_case():
    from types import SimpleNamespace

    sentences = ["这款白色头戴耳机我用了一个月。", "折起来放进手提包，通勤也方便。"]
    tokens, utterances, i = [], [], 0
    for n, text in enumerate(sentences):
        ids = []
        for ch in text:
            tokens.append(
                SimpleNamespace(
                    id=f"t{i}", text=ch, start_ms=i * 200, end_ms=i * 200 + 180
                )
            )
            ids.append(f"t{i}")
            i += 1
        utterances.append(SimpleNamespace(id=f"u{n}", text=text, token_ids=ids))
    transcript = SimpleNamespace(
        tokens=tokens, utterances=utterances, source_sha256="0" * 64
    )
    cards = [
        {
            "id": "m-bag",
            "kind": "image",
            "sha256": "1" * 64,
            "scope": "owner description",
            "viewed_identity": "手提包里的耳机",
            "semantic_use": "折起来放进手提包，通勤也方便。",
        },
        {"id": "source", "kind": "original_video", "sha256": "0" * 64},
    ]
    return transcript, cards


def test_images_tied_to_a_sentence_must_be_shown_on_it():
    from types import SimpleNamespace

    from app.video_editing_combo_templates import (
        combo_material_requirements,
        validate_combo_materials,
    )

    transcript, cards = _material_case()
    needs = combo_material_requirements(transcript, cards)
    assert [n["material_id"] for n in needs] == ["m-bag"]
    first = needs[0]["first_token_id"]
    plain = SimpleNamespace(
        beats=[
            SimpleNamespace(
                group_id="Z-M00",
                first_token_id=first,
                last_token_id=needs[0]["last_token_id"],
                asset_ids=["source", "m-bag"],
                native_media=[],
            )
        ]
    )
    with pytest.raises(ValueError):
        validate_combo_materials(plain, transcript, cards)
    picture = SimpleNamespace(path="/media/shots/1/path", asset_id="m-bag")
    shown = SimpleNamespace(
        beats=[
            SimpleNamespace(
                group_id="Z-M06",
                first_token_id=first,
                last_token_id=needs[0]["last_token_id"],
                asset_ids=["source", "m-bag"],
                native_media=[picture],
            )
        ]
    )
    validate_combo_materials(shown, transcript, cards)
    elsewhere = SimpleNamespace(
        beats=[
            SimpleNamespace(
                group_id="Z-M06",
                first_token_id="t0",
                last_token_id="t3",
                asset_ids=["m-bag"],
                native_media=[picture],
            )
        ]
    )
    with pytest.raises(ValueError, match="说到哪样东西就出它的图"):
        validate_combo_materials(elsewhere, transcript, cards)


def test_goods_template_requires_one_merchant_photo():
    from app.video_editing_combo_templates import owner_image_blocker
    from app.video_editing_first_groups import COMBO_GOODS_TEMPLATE_ID

    _, cards = _material_case()
    snapshot = {
        "template_id": COMBO_GOODS_TEMPLATE_ID,
        "asset_cards": cards,
        "source_sha256": "0" * 64,
    }
    assert owner_image_blocker(snapshot) is None
    stock = [{**cards[0], "scope": "free stock illustration; not product"}, cards[1]]
    assert "商品图" in owner_image_blocker({**snapshot, "asset_cards": stock})
    assert owner_image_blocker({**snapshot, "asset_cards": [cards[1]]})
    assert (
        owner_image_blocker(
            {**snapshot, "template_id": PRODUCT_GROUP_ID, "asset_cards": []}
        )
        is None
    )
    # Native templates keep the id in the frozen style policy, not template_id.
    frozen = {
        "template_id": None,
        "planning_runtime": {
            "template_style": {"template_id": COMBO_GOODS_TEMPLATE_ID}
        },
        "asset_cards": [cards[1]],
        "source_sha256": "0" * 64,
    }
    assert owner_image_blocker(frozen)


def test_unshown_pictures_are_inserted_where_the_thing_is_said():
    from types import SimpleNamespace

    from app.video_editing_combo_sound import picture_graph
    from app.video_editing_combo_templates import picture_inserts

    transcript, cards = _material_case()
    transcript.duration_ms = len(transcript.tokens) * 200
    plain = SimpleNamespace(beats=[])
    rows = picture_inserts(plain, transcript, cards)
    assert len(rows) == 1 and rows[0]["material_id"] == "m-bag"
    sentence_start = (
        next(t.start_ms for t in transcript.tokens if t.text == "折") / 1000
    )
    assert sentence_start - 0.1 <= rows[0]["start_seconds"] + 1e-6
    assert 1.4 - 1e-6 <= rows[0]["end_seconds"] - rows[0]["start_seconds"] <= 3.5
    graph = picture_graph([{"start_seconds": 1.0, "end_seconds": 2.5}], 3, 1080, 1920)
    assert "[3:v]scale=" in graph and "between(t,1.000,2.500)" in graph
    assert graph.endswith("null[vout]")
    assert picture_graph([], 1, 1080, 1920) == "[0:v]null[vout]"


def test_each_combo_template_has_its_own_prompt_and_goods_prompt_is_unchanged():
    from app.video_editing_combo_templates import (
        COMBO_EDITORIAL_PROMPTS,
        combo_editorial_prompt,
    )
    from app.video_editing_first_groups import (
        COMBO_GANHUO_TEMPLATE_ID,
        COMBO_GOODS_TEMPLATE_ID,
    )

    assert set(COMBO_EDITORIAL_PROMPTS) == COMBO_TEMPLATE_IDS
    assert combo_editorial_prompt(COMBO_GOODS_TEMPLATE_ID) is COMBO_EDITORIAL_PROMPT
    ganhuo = combo_editorial_prompt(COMBO_GANHUO_TEMPLATE_ID)
    for rule in ("句群", "观众", "最多用两次", "保留否定", "证据", "讲框架"):
        assert rule in ganhuo
    _, signature, members = COMBO_DEFINITIONS[COMBO_GANHUO_TEMPLATE_ID]
    for group in signature:
        assert group in ganhuo
    # The prompt never offers a group the template cannot use.
    import re

    named = set(re.findall(r"[A-Z]{1,3}-[A-Z]?\d{2}", ganhuo)) - {"Z-M00"}
    assert named <= set(members), named - set(members)
    assert combo_editorial_prompt("knowledge-talk-v1") == ""


def test_single_line_captions_page_each_script_line_on_its_own(monkeypatch):
    from types import SimpleNamespace

    from app import video_editing_caption_presentation as presentation

    class Token(SimpleNamespace):
        def model_copy(self, update):
            return Token(**{**self.__dict__, **update})

    class Script(SimpleNamespace):
        def model_copy(self, update):
            return Script(**{**self.__dict__, **update})

    words = ["得先把标准", "想清楚\n", "第一条，", "品质要过得去\n", "板材"]
    tokens = [
        Token(id=f"t{i}", text=w, start_ms=i * 1000, end_ms=i * 1000 + 800)
        for i, w in enumerate(words)
    ]

    def fake_rows(part, **kwargs):
        # The pager never sees a line break and never sees two script lines.
        assert all("\n" not in tok.text for tok in part.tokens)
        return [
            {
                "text": "".join(tok.text for tok in part.tokens),
                "start_seconds": part.tokens[0].start_ms / 1000,
                "end_seconds": part.tokens[-1].end_ms / 1000,
                "token_ids": [tok.id for tok in part.tokens],
            }
        ]

    monkeypatch.setattr(presentation, "measured_caption_rows", fake_rows)
    out = presentation.readable_caption_rows(
        Script(duration_ms=6_000, tokens=tokens), max_chars=12, single_line=True
    )
    assert [r["text"] for r in out] == [
        "得先把标准想清楚",
        "第一条品质要过得去",
        "板材",
    ]
    assert [r["token_ids"] for r in out] == [["t0", "t1"], ["t2", "t3"], ["t4"]]


def test_single_line_captions_keep_a_short_tail_on_its_page(monkeypatch):
    from types import SimpleNamespace

    from app import video_editing_caption_presentation as presentation

    rows = [
        {
            "text": "样子也得看得",
            "start_seconds": 1.0,
            "end_seconds": 2.0,
            "token_ids": ["a"],
        },
        {"text": "上", "start_seconds": 3.2, "end_seconds": 3.5, "token_ids": ["b"]},
        {
            "text": "放在家里每天看",
            "start_seconds": 3.6,
            "end_seconds": 5.0,
            "token_ids": ["c"],
        },
    ]
    monkeypatch.setattr(presentation, "measured_caption_rows", lambda *a, **k: rows)
    tokens = [SimpleNamespace(id=i, text=i) for i in "abc"]
    out = presentation.readable_caption_rows(
        SimpleNamespace(duration_ms=6_000, tokens=tokens),
        max_chars=12,
        single_line=True,
    )
    assert [r["text"] for r in out] == ["样子也得看得上", "放在家里每天看"]
    assert out[0]["token_ids"] == ["a", "b"]


def test_ganhuo_prompt_states_the_slot_limits_the_compiler_enforces():
    from app.video_editing_combo_templates import combo_editorial_prompt
    from app.video_editing_first_groups import COMBO_GANHUO_TEMPLATE_ID
    from app.video_editing_unified_scenes import _TEXT_LIMITS

    prompt = combo_editorial_prompt(COMBO_GANHUO_TEMPLATE_ID)
    assert _TEXT_LIMITS["Z-M10"] == (1, 6, 13) and "action 一到六字" in prompt
    assert _TEXT_LIMITS["Z-M03"] == (12, 5, 5, 5, 7) and "summary 一到七字" in prompt
    assert _TEXT_LIMITS["Z-M01"] == _TEXT_LIMITS["Z-M04"] == (9, 9)
    assert "各一到九字" in prompt and "不跨行" in prompt


def test_ganhuo_pictures_come_on_screen_through_library_picture_groups_only(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace

    from app import video_editing_combo_templates as combo
    from app.video_editing_first_groups import (
        COMBO_GANHUO_TEMPLATE_ID,
        COMBO_GOODS_TEMPLATE_ID,
    )

    needs = [
        {
            "material_id": "m1",
            "name": "客厅",
            "first_token_id": "a",
            "last_token_id": "b",
            "text": "放在家里每天看",
            "terms": [],
        }
    ]
    monkeypatch.setattr(combo, "combo_material_requirements", lambda *a, **k: needs)
    transcript = SimpleNamespace(
        tokens=[SimpleNamespace(id="a", text="放"), SimpleNamespace(id="b", text="看")]
    )

    def plan(group, asset):
        media = [SimpleNamespace(asset_id=asset, path="/media/x")] if asset else []
        return SimpleNamespace(
            beats=[
                SimpleNamespace(
                    group_id=group,
                    native_text=[],
                    native_media=media,
                    first_token_id="a",
                    last_token_id="b",
                )
            ]
        )

    cards = [{"id": "m1", "kind": "image"}]
    with pytest.raises(ValueError, match="放素材组上屏"):
        combo.validate_combo_plan(
            plan("AHG-S02", None), transcript, COMBO_GANHUO_TEMPLATE_ID, cards
        )
    # A plain presenter beat or a text scene listing the image shows nothing.
    with pytest.raises(ValueError):
        combo.validate_combo_plan(
            plan("Z-M01", "m1"), transcript, COMBO_GANHUO_TEMPLATE_ID, cards
        )
    combo.validate_combo_plan(
        plan("Z-M06", "m1"), transcript, COMBO_GANHUO_TEMPLATE_ID, cards
    )
    # 好物种草 keeps its fail-open behaviour.
    combo.validate_combo_plan(
        plan("AHG-S02", None), transcript, COMBO_GOODS_TEMPLATE_ID, cards
    )

    called = []
    monkeypatch.setattr(
        combo,
        "picture_inserts",
        lambda plan, transcript, cards: called.append(cards) or [],
    )
    files = {"m1": {"path": str(tmp_path / "a.jpg"), "sha256": "x", "kind": "image"}}
    combo.write_picture_inserts(
        tmp_path, {"shots": []}, None, transcript, files, COMBO_GANHUO_TEMPLATE_ID
    )
    combo.write_picture_inserts(
        tmp_path, {"shots": []}, None, transcript, files, COMBO_GOODS_TEMPLATE_ID
    )
    assert called[0] == [] and len(called[1]) == 1


def test_the_same_picture_imported_twice_is_asked_for_once(monkeypatch):
    from app import video_editing_combo_templates as combo
    from app import video_editing_material_alignment as alignment

    def row(mid, text):
        return {
            "material_id": mid,
            "name": mid,
            "kind": "image",
            "status": "candidate",
            "candidates": [{"first_token_id": "a", "last_token_id": "b", "text": text}],
        }

    monkeypatch.setattr(
        alignment,
        "alignment_input",
        lambda transcript, cards: {
            "materials": [
                row("m1", "放在家里每天看"),
                row("m2", "沙发坐感偏软"),
                row("m3", "先量好尺寸"),
            ]
        },
    )
    cards = [
        {"id": "m1", "sha256": "same"},
        {"id": "m2", "sha256": "same"},
        {"id": "m3", "sha256": "other"},
    ]
    assert [
        n["material_id"] for n in combo.combo_material_requirements(None, cards)
    ] == ["m1", "m3"]


def test_ganhuo_places_every_matched_picture_into_the_library_relay(monkeypatch):
    from types import SimpleNamespace

    import app.video_editing_combo_templates as combo
    from app.video_editing_contracts import SemanticBeat

    words = [
        "店里，",
        "货全，",
        "餐桌",
        "是实木的，",
        "边角",
        "磨圆了\n",
        "床架稳\n",
        "到店看看\n",
    ]
    tokens = [
        SimpleNamespace(id=f"t{i}", text=w, start_ms=i * 800, end_ms=i * 800 + 700)
        for i, w in enumerate(words)
    ]
    transcript = SimpleNamespace(tokens=tokens, source_sha256="live")
    cards = [
        {"id": "source", "kind": "original_video", "sha256": "live"},
        {"id": "table", "kind": "image", "sha256": "a"},
    ]
    need = {
        "material_id": "table",
        "name": "餐桌",
        "first_token_id": "t2",
        "last_token_id": "t5",
        "text": "餐桌是实木的，边角磨圆了",
        "terms": ["餐桌"],
    }
    monkeypatch.setattr(combo, "combo_material_requirements", lambda *a, **k: [need])
    template = {"id": combo.COMBO_GANHUO_TEMPLATE_ID}

    def beat(i, group, first, last):
        return {
            "id": f"b{i}",
            "group_id": group,
            "first_token_id": first,
            "last_token_id": last,
            "relation": "explanation",
            "reason": "r",
        }

    raw = {
        "beats": [
            beat(0, "Z-M00", "t0", "t1"),
            beat(1, "AHG-S02", "t2", "t5"),
            beat(2, "Z-M00", "t6", "t7"),
        ]
    }
    changed, repairs = combo.place_library_pictures(raw, transcript, template, cards)
    assert [(b["id"], b["group_id"]) for b in changed["beats"]] == [
        ("b0", "Z-M00"),
        ("b1-picture", "Z-M06"),
        ("b2", "Z-M00"),
    ]
    first, picture, last = changed["beats"]
    # 前一句的最后一个短句、这句话、后一句的第一个短句
    assert (first["first_token_id"], first["last_token_id"]) == ("t0", "t0")
    assert (picture["first_token_id"], picture["last_token_id"]) == ("t1", "t6")
    assert (last["first_token_id"], last["last_token_id"]) == ("t7", "t7")
    assert [m["asset_id"] for m in picture["native_media"]] == [
        "source",
        "table",
        "source",
    ]
    cuts = [
        e["token_id"]
        for e in picture["native_events"]
        if e["path"].startswith("/timing/events/cuts/")
    ]
    assert cuts == ["t1", "t2", "t6"]
    assert [
        (t["first_token_id"], t["last_token_id"]) for t in picture["native_text"]
    ] == [
        ("t1", "t1"),
        ("t2", "t5"),
        ("t6", "t6"),
    ]
    assert repairs == [
        {
            "kind": "library_picture_placed",
            "beat_id": "b1-picture",
            "group_id": "Z-M06",
            "material_id": "table",
            "from_group": "AHG-S02",
        }
    ]
    for row in changed["beats"]:
        SemanticBeat.model_validate(row)
    # 已经放过的图不再放；别的模板不动；场景组不让位
    assert combo.place_library_pictures(changed, transcript, template, cards) == (
        changed,
        [],
    )
    assert combo.place_library_pictures(
        raw, transcript, {"id": combo.COMBO_GOODS_TEMPLATE_ID}, cards
    ) == (raw, [])
    scene = {"beats": [raw["beats"][0], beat(1, "Z-M03", "t2", "t5"), raw["beats"][2]]}
    kept, notes = combo.place_library_pictures(scene, transcript, template, cards)
    assert kept == scene
    assert notes[0]["reason"] == "scene_keeps_its_words:Z-M03"
