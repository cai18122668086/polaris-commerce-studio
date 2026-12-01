from app.bihuo_suite import registry


TEMPLATE = "talking-social-v1"


def test_talking_social_catalog_uses_installed_executable_bundle():
    card = next(card for card in registry.cards() if card["id"] == TEMPLATE)
    manifest, _ = registry.installed(TEMPLATE)
    assert card["engine"] == registry.ENGINE
    assert card["version"] == manifest["version"]
    assert {"title", "subtitle", "reference_script"} <= set(card["capabilities"])
    assert "images" not in card["capabilities"]


def test_line_start_and_section_geometry_follow_recorded_times(tmp_path):
    source = tmp_path / "clean.mp4"
    source.touch()
    tokens = [
        {"id": "a", "text": "先看", "start_ms": 200, "end_ms": 650},
        {"id": "b", "text": "新素材", "start_ms": 650, "end_ms": 1300},
    ]
    first = {"text": "先看新素材", "time": [0.2, 1.3], "first_token_id": "a", "last_token_id": "b",
             "lines": [{"text": "先看"}, {"text": "新素材", "emphasis_spans": [[0, 3]]}]}
    later = [
        {"time": [start, start + .8], "text": name}
        for start, name in [(3.2, "这是第一条"), (4.2, "这是下一句"), (7.7, "这是第二条"), (11.4, "第三")]
    ]
    settings = {
        "duration": 20, "tokens": tokens, "captions": [first, *later], "opening_end": 2.8,
        "chapters": [{"time": 7.7}, {"time": 11.4}],
    }
    payload = registry.compile_request(TEMPLATE, settings, source_path=str(source),
                                       creative_options={"title": "自定标题", "subtitle": "短副题"})
    config = payload["config"]
    assert config["heading"] == ["自定标题", "短副题"]
    assert config["captions"][0]["style"] == "relay"
    assert config["captions"][0]["lines"][1]["start"] == .65
    assert config["captions"][-1]["lines"][0]["variant"] == "badge"
    assert {shot["mode"] for shot in config["shots"]} >= {"circle", "zoom", "slide", "split"}
    assert all(before["end"] <= after["start"] for before, after in zip(config["shots"], config["shots"][1:]))
