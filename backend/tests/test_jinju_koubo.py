import wave
from pathlib import Path

from app.bihuo_suite import registry
from app.bihuo_suite.jinju import runtime


def _tokens(lines):
    rows, clock = [], 400
    for line in lines:
        for i, char in enumerate(line):
            mark = "\n" if i == len(line) - 1 else ""
            rows.append(
                {
                    "id": f"t{len(rows)}",
                    "text": char + mark,
                    "start_ms": clock,
                    "end_ms": clock + 180,
                }
            )
            clock += 200
        clock += 500
    return rows


def test_jinju_bundle_is_installed_and_offered():
    assert registry.available("jinju-01")
    card = next(c for c in registry.cards() if c["id"] == "jinju-01")
    assert card["name"] == "金句口播"
    assert "music" not in card["capabilities"]
    module = registry.runtime("jinju-01")
    assert callable(module.compile_request) and callable(module.render_mp4)


def test_jinju_compiles_captions_emphasis_points_and_framing(tmp_path, monkeypatch):
    lines = [
        "家具不是天天买但是你要天天用",
        "第一条品质要过得去",
        "到店慢慢挑看中了再说",
    ]
    tokens = _tokens(lines)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"x")
    sounds = tmp_path / "sounds"
    sounds.mkdir()
    for name, _ in runtime._SFX.values():
        with wave.open(str(sounds / name), "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(8000)
            stream.writeframes(b"\x00\x40" * 800)
    monkeypatch.setattr(runtime, "_SOUNDS", sounds)
    monkeypatch.setattr(
        runtime, "_face", lambda _: {"x": 0.5, "y": 0.36, "w": 0.3, "h": 0.2}
    )

    def span(first, last):
        return {
            "text": "".join(t["text"] for t in tokens[first : last + 1]).strip(),
            "start": tokens[first]["start_ms"] / 1000,
            "end": tokens[last]["end_ms"] / 1000,
        }

    bounds, begin = [], 0
    for line in lines:
        bounds.append((begin, begin + len(line) - 1))
        begin += len(line)
    duration = tokens[-1]["end_ms"] / 1000 + 0.4
    resolved = {
        "tokens": tokens,
        "duration": duration,
        "title": "挑家具先想清楚两条标准",
        "subtitle": "品质和样子",
        "opening_end": 3.0,
        "captions": [
            {
                "first_token_id": tokens[a]["id"],
                "last_token_id": tokens[b]["id"],
                "emphasis": "天天用" if a == 0 else "",
            }
            for a, b in bounds
        ],
        "points": [span(bounds[1][0] + 3, bounds[1][1])],
        "features": [],
        "emphasis": [],
        "chapters": [],
        "materials": [],
        "conclusion": None,
    }
    config = runtime.compile_request(
        resolved, source_path=source, fonts={}, creative_options={}
    )
    captions = config["inputs"]["captions"]
    assert all(len(c["text"]) <= runtime.MAX_LINE for c in captions)
    assert "".join(c["text"] for c in captions) == "".join(lines)
    assert all(
        a["end"] <= b["start"] + 1e-6
        for a, b in zip(captions, captions[1:], strict=False)
    )
    assert any(
        c.get("emphasis") == {"text": "天天用", "tone": "gold"} for c in captions
    )
    kinds = [e["component"] for e in config["inputs"]["events"]]
    assert kinds == ["hook_block", "numbered_point"]
    point = config["inputs"]["events"][1]
    assert (point["index"], point["text"]) == (1, "品质要过得去")
    assert config["inputs"]["events"][0]["end"] <= point["start"]
    shots = config["shots"]
    assert shots[0]["start_frame"] == 0
    assert shots[-1]["end_frame"] == config["total_frames"] == round(duration * 25)
    assert all(
        a["end_frame"] == b["start_frame"]
        for a, b in zip(shots, shots[1:], strict=False)
    )
    assert {s["kind"] for s in config["sfx"]} >= {"enter-big", "land"}
    assert Path(config["source"]) == source
