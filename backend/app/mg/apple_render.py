"""Apple-minimal render followed by the MG post-process (E3, 11-29).

Runs the unchanged ``app.apple_minimal.render`` in the same isolated process,
then overlays planned MG cues exactly like the full-suite runner does. Only
used when the task froze ``supplement.mg``; the apple bundle files (and so the
template identity) are untouched. The render receipt records the MG receipt
and, when MG was applied, the new ``final_sha256``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ..apple_minimal.render import render as apple_render
from .overlay import apply_supplement_mg
from .windows import APPLE_TEMPLATE


def render(cfg: dict, output: Path) -> Path:
    apple_render(cfg, output)
    final = output / "final.mp4"
    receipt_path = output / "render-receipt.json"
    payload = {
        "template_id": APPLE_TEMPLATE,
        "config": cfg,
        "supplement_mg": cfg.get("supplement_mg"),
    }
    supplement_mg = apply_supplement_mg(payload, output, final)
    if supplement_mg is not None:
        value = json.loads(receipt_path.read_text("utf-8"))
        value["supplement_mg"] = supplement_mg
        if supplement_mg.get("status") == "applied":
            value["final_sha256"] = supplement_mg["final_sha256"]
        receipt_path.write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + "\n", "utf-8"
        )
    return final


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    render(json.loads(args.input.read_text("utf-8")), args.output)


if __name__ == "__main__":
    main()
