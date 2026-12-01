"""Merge reviewed cover and Kaipai sample assets into an existing example mount."""

import argparse
import hashlib
import io
import json
import tempfile
from pathlib import Path

from PIL import Image


def read(path):
    return json.loads(path.read_text("utf-8"))


def digest(value):
    return hashlib.sha256(value).hexdigest()


def stage(path, contents):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(contents)
    try:
        temp.chmod(0o644)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def verified(directory, record):
    path = (directory / record["file"]).resolve(strict=True)
    if not path.is_relative_to(directory) or path == directory:
        raise ValueError("Gallery media escapes the source directory")
    source = path.read_bytes()
    if digest(source) != record["sha256"] or len(source) != record["bytes"]:
        raise ValueError(f"Reviewed gallery media changed: {path.name}")
    return source


def publish(root, template_id, kind, extension, contents):
    checksum = digest(contents)
    filename = f"{template_id}-{kind}-{checksum[:16]}{extension}"
    path = root / filename
    if not path.is_file() or digest(path.read_bytes()) != checksum:
        stage(path, contents)
    return {"file": filename, "sha256": checksum}


def install(source, output):
    source, output = source.resolve(strict=True), output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    manifest_path = output / "manifest.json"
    manifest = (
        read(manifest_path)
        if manifest_path.is_file()
        else {"version": "tengli.template-examples/1"}
    )
    covers = manifest.setdefault("covers", {})
    examples = manifest.setdefault("examples", {})
    suite = Path(__file__).resolve().parents[1] / "backend/app/bihuo_suite/catalog.json"
    registered = {row["id"] for row in read(suite)["templates"]} | {"apple-minimal-v1"}
    count = added = 0
    for row in read(source / "catalog.json")["templates"]:
        ident = row["id"]
        if ident not in registered:
            continue
        assets = row["assets"]
        cover = verified(source, assets["cover"])
        with Image.open(io.BytesIO(cover)) as image:
            if image.size != (384, 512) or image.format != "WEBP":
                raise ValueError(f"Expected a 3:4 portrait WebP cover for {ident}")
            image.load()
        covers[ident] = {"cover": publish(output, ident, "cover", ".webp", cover)}
        count += 1
        if ident.startswith("kaipai-"):
            preview = verified(source, assets["preview"])
            poster = verified(source, assets["poster"])
            with Image.open(io.BytesIO(poster)) as original:
                buffer = io.BytesIO()
                original.convert("RGB").save(buffer, "JPEG", quality=90, optimize=True)
            # Reviewed swap-person samples are the exact uploaded video bytes.
            examples[ident] = {
                "video": publish(output, ident, "preview", ".mp4", preview),
                "poster": publish(output, ident, "poster", ".jpg", buffer.getvalue()),
                "metadata": {
                    "title": row["name"] + " · 换人换稿示例",
                    "round": "operator_authored",
                    "origin": "operator_candidate",
                    "distinct_groups": 2,
                    "occurrences": 2,
                    "width": 540,
                    "height": 960,
                },
            }
            added += 1
    if added != 8:
        raise ValueError(
            "The reviewed gallery must contain each of the eight Kaipai samples"
        )
    stage(
        manifest_path,
        (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )
    print(f"Merged {count} portrait covers and {added} existing reviewed videos")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    install(args.source, args.output)
