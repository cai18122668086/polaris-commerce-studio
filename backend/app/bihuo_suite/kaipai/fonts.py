"""Resolve exact provisioned font bytes without searching desktop caches."""

import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import TypedDict

ROOT = Path(__file__).resolve().parent


class FontRecord(TypedDict):
    file: str
    sha256: str


class FontContract(TypedDict):
    styles: dict[str, int]
    fonts: dict[str, dict[str, FontRecord]]


@lru_cache(maxsize=1)
def contract() -> FontContract:
    return json.loads((ROOT / "font-contract.json").read_text("utf-8"))


def style_number(template_id: str) -> int | None:
    return contract()["styles"].get(template_id)


@lru_cache(maxsize=192)
def fingerprint(path: Path, revision: tuple[int, int, int, int]) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def digest(path: Path) -> str:
    stat = path.stat()
    return fingerprint(
        path, (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    )


def resolve(style: int) -> dict[str, str]:
    configured = os.environ.get("POLARIS_KAIPAI_FONTS_DIR")
    if not configured:
        raise ValueError("The calibrated portrait fonts have not been provisioned")
    root = Path(configured).resolve(strict=True)
    roles = {}
    for role, font in contract()["fonts"][str(style)].items():
        path = (root / font["file"]).resolve()
        if (
            not path.is_relative_to(root)
            or not path.is_file()
            or digest(path) != font["sha256"]
        ):
            raise ValueError(
                f"Calibrated font is missing or changed: style {style}, role {role}"
            )
        roles[role] = str(path)
    return roles


def ready(template_id: str) -> bool:
    style = style_number(template_id)
    if style is None:
        return True
    try:
        manifest = json.loads(
            (ROOT.parent / "templates" / template_id / "bundle.json").read_text("utf-8")
        )
        if any(
            digest(ROOT / name) != checksum
            for name, checksum in manifest["engine_files"].items()
        ):
            return False
        resolve(style)
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False
