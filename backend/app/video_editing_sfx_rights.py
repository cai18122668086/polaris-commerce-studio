"""Only CC0 or platform-own sound effects reach a cut (route A decision 5).

The original motion library ships 126 sound effects; only three (Kenney
Match-3: tile-land / tile-match / tile-swap) carry a verified licence
(CC0-1.0, evidence recorded in the library's asset manifest). The rest are
"license unknown", private archive items or cuts from tutorial videos and must
not be published.

* Suite templates (bihuo + apple-minimal, ``write_cue_track``): each library
  sound is played as its own-made replacement (``REPLACEMENTS``, synthesised by
  ``backend/scripts/generate_own_sfx.py``, CC0) or stays silent.
* Motion-original templates (native mix): only the CC0 library sounds play;
  every other cue is removed and recorded with the reason ``license``.

Music is out of scope (decision 5 keeps the existing music library).
"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

VERSION = "tengli.sfx-rights/1"
OWN_DIR = Path(__file__).resolve().parent / "data" / "sfx-own"
OWN_PREFIX = "own-"
# Kenney Match-3 sounds: rights.license == "CC0-1.0" in the library manifest
# ("official Kenney repository", evidence assets/kenney-match3/README.md).
LIBRARY_CC0 = frozenset(
    {
        "sfx-9048ee833a92969a",  # Kenney tile-land
        "sfx-d13852fa1f425fda",  # Kenney tile-match
        "sfx-22bd40757a519c3e",  # Kenney tile-swap
    }
)
# Library sound used by a suite palette -> own-made sound of the same action.
REPLACEMENTS: dict[str, str] = {
    "sfx-8c9f8442f4185ef2": "own-hit",  # 综艺开头音效（教程截段）
    "sfx-69dba3f8f41f94e1": "own-thump",  # 哐，撞击轻响
    "sfx-bdb886c9361538ad": "own-thump",  # 嘟咚，提示音1
    "sfx-e2963eb28dfcc04b": "own-pop",  # 啵，轻气泡音3
    "sfx-fa9ac3656bfbe46f": "own-pop",  # 卡通弹跳音1
    "sfx-f99403e674396f22": "own-pop",  # 卡通弹跳音2
    "sfx-b7c8520fb352bfac": "own-tick",  # 滴，提示音
    "sfx-5389fdd416f97c14": "own-ding",  # Ding，可爱提示音
    "sfx-0e44878ef86e8a1b": "own-ding",  # 提示音
    "sfx-060726feb797f274": "own-chime",  # 叮铃～闪亮效果音2
    "sfx-aaaeb1c1239fe4a5": "own-chime",  # bling~渐进效果音
    "sfx-22f661280569e8bc": "own-swipe",  # “咻 ”3
    "sfx-b463e8e5850a4329": "own-whoosh",  # 嗖，咻（教程截段）
    "sfx-31528299b43be54e": "own-swipe",  # 咻，抛物弹簧音
    "episode-v4-54c0a24233d6cede": "own-swipe",  # 书本翻页声（私人存档）
    "episode-v4-e5b4dd6219a96b9e": "own-swipe",  # 撕开胶带声（私人存档）
    "sfx-888e8f34bf30f1c0": "own-typing",  # 打字（字幕专用，教程截段）
    "sfx-31fef1615e1ded4d": "own-typing",  # 打字声
    "sfx-d1025b83b675b651": "own-click",  # 鼠标点击声
    "sfx-dbafeebc3f7297da": "own-click",  # 鼠标单击
    "sfx-51456eadc09497d3": "own-ding",  # 叮咚（紧张，教程截段）
}
SoundCue = tuple[str, float, float, float]


@lru_cache(maxsize=1)
def own_assets() -> dict[str, dict[str, Any]]:
    manifest = json.loads((OWN_DIR / "manifest.json").read_text("utf-8"))
    if manifest.get("license") != "CC0-1.0":
        raise ValueError("Own sound manifest must be CC0")
    return {row["id"]: row for row in manifest["assets"]}


def own_file(asset_id: str) -> Path:
    row = own_assets()[asset_id]
    path = OWN_DIR / row["path"]
    if hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"]:
        raise ValueError("Own sound file changed")
    return path


def playable(cue: SoundCue) -> SoundCue | None:
    """The cue actually played, or None (silent) when it is not publishable."""
    asset_id, start, duration, peak = cue
    if asset_id in LIBRARY_CC0 or asset_id in own_assets():
        return cue
    own = REPLACEMENTS.get(asset_id)
    if own is None:
        return None
    return (own, 0.0, float(own_assets()[own]["duration_seconds"]), peak)


def native_allowed(asset_id: str) -> bool:
    """Motion-original native mixes can only use library assets: CC0 ones."""
    return asset_id in LIBRARY_CC0
