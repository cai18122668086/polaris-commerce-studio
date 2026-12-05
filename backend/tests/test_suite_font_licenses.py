"""E3 (route A decision 5): suite templates render only with open-licensed fonts."""

import hashlib
import json
from pathlib import Path

import pytest

fontTools = pytest.importorskip("fontTools.ttLib")

APP = Path(__file__).resolve().parents[1] / "app"
SUITES = APP / "bihuo_suite"
# Checked in the copyright (0), name (1/4) and licence (13/14) fields; the
# manufacturer field is not a licence (Douyin Sans is made by Founder, OFL).
CLOSED = ("microsoft", "monotype", "zhongyi", "noncommercial", "非商用")


def _names(path: Path) -> str:
    font = fontTools.TTFont(str(path), lazy=True, fontNumber=0)
    return " ".join(
        (font["name"].getDebugName(i) or "") for i in (0, 1, 4, 13, 14)
    ).lower()


def test_every_suite_font_is_open_and_inventoried():
    inventory = json.loads((SUITES / "font-licenses/fonts.json").read_text("utf-8"))
    listed = {(row["bundle"], row["file"]): row for row in inventory["fonts"]}
    catalog = json.loads((SUITES / "catalog.json").read_text("utf-8"))
    seen = 0
    for template in catalog["templates"]:
        folder = SUITES / "templates" / template["bundle"]
        manifest = json.loads((folder / "bundle.json").read_text("utf-8"))
        for relative in manifest["fonts"].values():
            path = folder / relative
            text = _names(path)
            assert not any(word in text for word in CLOSED), (template["id"], relative)
            row = listed[(template["bundle"], relative)]
            assert row["license"] == "SIL OFL 1.1"
            assert (SUITES / "font-licenses" / row["license_file"]).is_file()
            assert row["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
            seen += 1
    assert seen == len(inventory["fonts"])


def test_host_side_fonts_are_open():
    # MG, subtitles and covers use the same Source Han / Noto files.
    from app.mg.render import FONT_DIR

    for path in sorted(FONT_DIR.glob("*.otf")) + sorted(FONT_DIR.glob("*.ttf")):
        assert not any(word in _names(path) for word in CLOSED), path.name
