"""E3 (route A decision 5): only CC0 / platform-own sound effects are published."""

import hashlib
import importlib.util
import json
import wave
from pathlib import Path

import numpy as np

from app import video_editing_tutorial_sound as tutorial
from app.video_editing_sfx_rights import (
    LIBRARY_CC0,
    OWN_DIR,
    REPLACEMENTS,
    native_allowed,
    own_assets,
    own_file,
    playable,
)
from app.video_editing_sound_palettes import PALETTES
from app.video_editing_template_audio import SCREEN_CLICK

GENERATOR = Path(__file__).resolve().parents[1] / "scripts" / "generate_own_sfx.py"


def test_own_sounds_are_cc0_and_reproduced_by_the_generator():
    manifest = json.loads((OWN_DIR / "manifest.json").read_text("utf-8"))
    assert manifest["license"] == "CC0-1.0"
    assert (
        manifest["generator_sha256"]
        == hashlib.sha256(GENERATOR.read_bytes()).hexdigest()
    )
    spec = importlib.util.spec_from_file_location("generate_own_sfx", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for asset_id, (build, _, _) in module.SOUNDS.items():
        data = module._wav(build())
        assert hashlib.sha256(data).hexdigest() == own_assets()[asset_id]["sha256"]
        assert own_file(asset_id).read_bytes() == data


def test_suite_palettes_play_only_cc0_or_own_sounds():
    library = {
        cue[0]
        for actions in PALETTES.values()
        for rows in actions.values()
        for cue in rows
    }
    assert library <= set(REPLACEMENTS) | LIBRARY_CC0
    assert set(REPLACEMENTS.values()) <= set(own_assets())
    for asset_id in library:
        played = playable((asset_id, 0.3, 0.2, -25))
        assert played is not None and (
            played[0] in own_assets() or played[0] in LIBRARY_CC0
        )
        assert played[3] == -25  # loudness target kept
    assert playable(SCREEN_CLICK)[0] == "own-click"


def test_unknown_licence_and_tutorial_cuts_stay_silent():
    assert playable(("sfx-0000000000000000", 0, 0.2, -25)) is None
    kenney = ("sfx-9048ee833a92969a", 0.0, 0.16, -25)
    assert playable(kenney) == kenney
    assert native_allowed("sfx-9048ee833a92969a")
    assert not native_allowed("sfx-888e8f34bf30f1c0")  # 打字（教程截段）
    assert not native_allowed("own-click")  # native mixes read the library only


def test_cue_track_decodes_only_publishable_sounds(tmp_path, monkeypatch):
    decoded = []

    def fake_wave(cue, root, settings, guard):
        decoded.append(cue[0])
        return np.full(480, 0.5, dtype=np.float32)

    monkeypatch.setattr(tutorial, "_cue_wave", fake_wave)
    events = [
        (0, ("sfx-5389fdd416f97c14", 0, 0.44, -26)),  # replaced by own-ding
        (100, ("sfx-0000000000000000", 0, 0.2, -25)),  # unknown → silent
        (200, ("sfx-d13852fa1f425fda", 0, 0.19, -28)),  # Kenney CC0
    ]
    out = tmp_path / "fx.wav"
    tutorial.write_cue_track(out, 1000, events, None, lambda: None)
    assert decoded == ["own-ding", "sfx-d13852fa1f425fda"]
    with wave.open(str(out)) as reader:
        assert reader.getnframes() == 48_000


def test_own_sound_decodes_from_the_repository(tmp_path, monkeypatch):
    seen = {}

    def fake_run(command, root, settings, guard, name):
        seen["source"] = command[command.index("-i") + 1]
        Path(command[-1]).write_bytes(np.full(4800, 0.3, dtype="<f4").tobytes())

    monkeypatch.setattr(tutorial, "run", fake_run)

    class Settings:
        video_editing_ffmpeg = "ffmpeg"
        video_editing_library_dir = tmp_path / "missing"

    samples = tutorial._cue_wave(
        ("own-ding", 0.0, 0.6, -26), tmp_path, Settings, lambda: None
    )
    assert Path(seen["source"]) == own_file("own-ding") and len(samples) > 0


def test_library_cc0_evidence_matches_the_allowlist():
    evidence = json.loads((OWN_DIR.parent / "sfx-library-cc0.json").read_text("utf-8"))
    assert {row["id"] for row in evidence["assets"]} == LIBRARY_CC0
    assert all(row["rights"]["license"] == "CC0-1.0" for row in evidence["assets"])
