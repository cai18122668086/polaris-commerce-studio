"""Editable portrait motion templates. Render against a time-coded narration plan."""

import json
import subprocess
from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import IO, Any, cast

import cv2
import numpy as np
from numpy.typing import NDArray
from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageFont, ImageOps

from . import motion_v2

HERE = Path(__file__).resolve().parent
RECIPES = {
    item["n"]: item for item in json.loads((HERE / "recipes.json").read_text("utf-8"))
}
RESAMPLE = Image.Resampling.BICUBIC
FPS = 30


def crop(
    frame: NDArray[np.uint8], width: int, height: int, zoom: float = 1
) -> NDArray[np.uint8]:
    h, w = frame.shape[:2]
    scale = max(width / w, height / h) * zoom
    w2, h2 = round(w * scale), round(h * scale)
    resized = cv2.resize(
        frame, (w2, h2), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
    )
    x, y = (w2 - width) // 2, (h2 - height) // 2
    return cast(NDArray[np.uint8], resized[y : y + height, x : x + width])


@lru_cache(maxsize=32)
def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


# 12-13: motion for the plain sentences, which had none (only planned step /
# accent / summary cues had scene changes). Adapted from the commercial
# talking-head library on the server: 商业口播_动效总库 Z-M00 (adjacent shot
# sizes jump-cut per sentence; push in on the presenter for a stressed line)
# and 字幕动效_可编辑库 AH-S01 (subtitle rolls in with a small overshoot).
ENTRANCE = 0.24
JUMP_ZOOM = 0.07
PUSH_ZOOM = 0.05
PUSH_SECONDS = 0.45
STRESSED = frozenset({"step", "accent", "summary"})


def picture_zoom(cue: dict[str, Any], clock: float) -> float:
    """Shot size of a full-frame presenter shot at ``clock``."""
    if not cue:
        return 1.0
    zoom = 1.0 + JUMP_ZOOM * (cue.get("shot", 0) % 2)
    if cue.get("role") in STRESSED:
        zoom += PUSH_ZOOM * motion_v2.out((clock - cue["start"]) / PUSH_SECONDS)
    return zoom


def caption_entrance(img: Image.Image, layer: Image.Image, life: float) -> None:
    """Composite a freshly drawn subtitle layer with its entry move."""
    box = layer.getbbox()
    if box is None:
        return
    scale = motion_v2.keys(
        life, ((0, 0.82), (0.10, 1.05), (0.17, 0.99), (ENTRANCE, 1.0))
    )
    opacity = motion_v2.clamp(life / 0.10)
    rise = (1 - motion_v2.out(life / ENTRANCE)) * 22 * img.width / 1080
    piece = layer.crop(box)
    if abs(scale - 1) > 1e-3:
        piece = piece.resize(
            (max(1, round(piece.width * scale)), max(1, round(piece.height * scale))),
            RESAMPLE,
        )
    if opacity < 1:
        piece.putalpha(piece.getchannel("A").point(lambda a: round(a * opacity)))
    x = round((box[0] + box[2]) / 2 - piece.width / 2)
    y = round((box[1] + box[3]) / 2 + rise - piece.height / 2)
    left, top = max(0, -x), max(0, -y)
    right = min(piece.width, img.width - x)
    bottom = min(piece.height, img.height - y)
    if right > left and bottom > top:
        img.alpha_composite(piece.crop((left, top, right, bottom)), (x + left, y + top))


class Layers:
    def __init__(self, width: int, height: int, fonts: dict[str, str]) -> None:
        self.w = width
        self.h = height
        self.scale = width / 540
        self.offset_y = 0
        self.fonts = fonts
        self.ink = lru_cache(maxsize=96)(self._ink)

    def units(self, number: float) -> int:
        return round(number * self.scale)

    def _ink(
        self,
        text: str,
        family: str,
        px: float,
        tone: motion_v2.Tone,
        max_width: float = 0.9,
    ) -> Image.Image:
        requested = self.units(px)
        face = font(self.fonts[family], requested)
        stroke = self.units(tone.stroke)
        weight = self.units(tone.weight)
        margin = (
            max(self.units(10), self.units(tone.shadow + tone.softness * 3))
            + stroke
            + weight
            + 2
        )
        left, top, right, bottom = face.getbbox(text, stroke_width=stroke + weight)
        allowed = round(self.w * max_width) - 2 * margin
        if right - left > allowed:
            face = font(
                self.fonts[family],
                max(self.units(11), int(requested * allowed / (right - left))),
            )
            left, top, right, bottom = face.getbbox(text, stroke_width=stroke + weight)
        size = (int(right - left) + 2 * margin, int(bottom - top) + 2 * margin)
        anchor = (margin - left, margin - top)
        shape = Image.new("RGBA", size)
        if tone.shadow:
            shadow = Image.new("RGBA", size)
            offset = self.units(tone.shadow)
            ImageDraw.Draw(shadow).text(
                (anchor[0] + offset, anchor[1] + offset),
                text,
                font=face,
                fill=tone.shadow_fill,
                stroke_width=stroke + weight,
                stroke_fill=tone.shadow_fill,
            )
            if tone.softness:
                shadow = shadow.filter(
                    ImageFilter.GaussianBlur(tone.softness * self.scale)
                )
            shape.alpha_composite(shadow)
        if tone.solid_outline:
            fill_alpha = Image.new("L", size)
            ImageDraw.Draw(fill_alpha).text(
                anchor, text, font=face, fill=255, stroke_width=weight, stroke_fill=255
            )
            diameter = 2 * stroke + 1
            disk = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (diameter, diameter))
            outline = Image.new("RGBA", size, tone.edge)
            outline.putalpha(Image.fromarray(cv2.dilate(np.asarray(fill_alpha), disk)))
            foreground = Image.new("RGBA", size, tone.fill)
            foreground.putalpha(fill_alpha)
            shape.alpha_composite(outline)
            shape.alpha_composite(foreground)
            return shape
        draw = ImageDraw.Draw(shape)
        if tone.highlight:
            draw.text(
                (
                    anchor[0] - max(1, self.units(0.7)),
                    anchor[1] - max(1, self.units(1.0)),
                ),
                text,
                font=face,
                fill=tone.highlight,
                stroke_width=stroke + weight,
                stroke_fill=tone.highlight,
            )
        draw.text(
            anchor,
            text,
            font=face,
            fill=tone.fill,
            stroke_width=stroke + weight,
            stroke_fill=tone.edge,
        )
        if weight:
            draw.text(
                anchor,
                text,
                font=face,
                fill=tone.fill,
                stroke_width=weight,
                stroke_fill=tone.fill,
            )
        return shape

    def sprite(
        self,
        img: Image.Image,
        layer: Image.Image,
        x: float,
        y: float,
        *,
        align: str = "center",
        scale: float = 1,
        opacity: float = 1,
        shear: float = 0,
        stretch: tuple[float, float] = (1, 1),
        angle: float = 0,
        clip: Callable[[int, int], tuple[int, int, int, int, float, float]]
        | None = None,
    ) -> None:
        if opacity <= 0:
            return
        if shear:
            extra = round(abs(shear) * layer.height)
            layer = layer.transform(
                (layer.width + extra, layer.height),
                Image.Transform.AFFINE,
                (1, shear, -max(0, round(shear * layer.height)), 0, 1, 0),
                RESAMPLE,
            )
        sx, sy = stretch
        if (sx * scale, sy * scale) != (1, 1):
            layer = layer.resize(
                (
                    max(1, round(layer.width * scale * sx)),
                    max(1, round(layer.height * scale * sy)),
                ),
                RESAMPLE,
            )
        if angle:
            layer = layer.rotate(angle, resample=RESAMPLE, expand=True)
        w, h = layer.size
        origin = (
            round(x * self.w - {"left": 0, "center": w * 0.5, "right": w}[align]),
            round(y * self.h - h * 0.5) + self.offset_y,
        )
        if clip:
            x0, y0, x1, y1, dx, dy = clip(w, h)
            layer = layer.crop((x0, y0, x1, y1))
            origin = (
                origin[0] + x0 + round(dx * self.scale),
                origin[1] + y0 + round(dy * self.scale),
            )
        if opacity < 1:
            layer = layer.copy()
            layer.putalpha(layer.getchannel("A").point(lambda a: round(a * opacity)))
        img.alpha_composite(layer, origin)

    def text(
        self,
        img: Image.Image,
        text: str,
        family: str,
        px: float,
        tone: motion_v2.Tone,
        x: float,
        y: float,
        *,
        max_width: float = 0.9,
        **motion: Any,
    ) -> None:
        if text:
            self.sprite(
                img, self.ink(text, family, px, tone, max_width), x, y, **motion
            )

    def line(
        self,
        img: Image.Image,
        text: str,
        family: str,
        px: float,
        tone: motion_v2.Tone,
        x: float,
        y: float,
        *,
        align: str = "center",
        visible: int | None = None,
        opacity: float = 1,
        emphasis: str | list[str] = "",
        emphasis_fill: str = "",
        stretch: tuple[float, float] = (1, 1),
        max_width: float = 0.9,
    ) -> None:
        if not text or visible is not None and visible <= 0:
            return
        sprite = self.ink(text, family, px, tone, max_width)
        letter = font(self.fonts[family], self.units(px))
        total = letter.getlength(text)
        if not total:
            return
        padding = (
            max(self.units(10), self.units(tone.shadow + tone.softness * 3))
            + self.units(tone.stroke)
            + self.units(tone.weight)
            + 2
        )
        available = sprite.width - 2 * padding

        def edge(position: int) -> int:
            return round(
                padding + available * letter.getlength(text[:position]) / total
            )

        if emphasis and emphasis_fill:
            colored = self.ink(
                text, family, px, replace(tone, fill=emphasis_fill), max_width
            )
            sprite = sprite.copy()
            for phrase in [emphasis] if isinstance(emphasis, str) else emphasis:
                start = text.find(phrase)
                if start >= 0:
                    a = max(0, edge(start) - 1)
                    b = min(sprite.width, edge(start + len(phrase)) + 1)
                    sprite.paste(colored.crop((a, 0, b, sprite.height)), (a, 0))
        if visible is not None and visible < len(text):
            stop = edge(visible) + 2
            sprite = sprite.copy()
            sprite.paste((0, 0, 0, 0), (stop, 0, sprite.width, sprite.height))
        self.sprite(img, sprite, x, y, align=align, opacity=opacity, stretch=stretch)

    def badge(
        self,
        img: Image.Image,
        text: str,
        family: str,
        px: float,
        x: float,
        y: float,
        fill: str,
        ink: str,
        *,
        align: str = "center",
        max_width: float = 0.82,
        padding: tuple[float, float] = (12, 7),
        weight: float = 0,
    ) -> None:
        if not text:
            return
        layer = self.ink(
            text, family, px, motion_v2.Tone(ink, ink, 0, 0, weight), max_width
        )
        box = layer.getchannel("A").getbbox()
        if not box:
            return
        layer = layer.crop(box)
        pad_x, pad_y = map(self.units, padding)
        label = Image.new(
            "RGBA", (layer.width + 2 * pad_x, layer.height + 2 * pad_y), fill
        )
        label.alpha_composite(layer, (pad_x, pad_y))
        self.sprite(img, label, x, y, align=align)


class Portrait:
    def __init__(self, w: int, h: int) -> None:
        self.w, self.h = w, h
        self.green = np.full(
            (h, w, 3), ImageColor.getrgb("#97ad88")[::-1], dtype=np.uint8
        )
        self.grid = np.full((h, w, 3), 23, dtype=np.uint8)
        step = max(6, round(w / 24))
        self.grid[::step, :, :] = (33, 35, 35)
        self.grid[:, ::step, :] = (33, 35, 35)
        yy, xx = np.ogrid[:h, :w]
        circular = np.hypot((xx - w * 0.50) / w, (yy - h * 0.495) / w)
        spot = np.hypot((xx - w * 0.52) / (w * 0.73), (yy - h * 0.47) / (h * 0.49))
        self.circle = np.clip((0.423 - circular) / 0.057, 0, 1)[..., None].astype(
            np.float32
        )
        self.spot = (1 - np.clip((spot - 0.23) / 0.80, 0, 1) ** 1.8)[..., None].astype(
            np.float32
        )

    def inset(self, frame: NDArray[np.uint8], kind: str) -> NDArray[np.uint8]:
        green = kind == "chapter"
        background = (self.green if green else self.grid).copy()
        ratio, top = (0.654, 0.074) if green else (0.842, 0.078)
        width, height = round(self.w * ratio), round(self.h * ratio)
        x, y = (self.w - width) // 2, round(self.h * top)
        background[y : y + height, x : x + width] = crop(frame, width, height)
        return background

    def apply(
        self, frame: NDArray[np.uint8], visual: str, presenter_focus_y: float | None
    ) -> NDArray[np.uint8]:
        if visual in {"green", "grid"}:
            return self.inset(frame, "chapter" if visual == "green" else "grid")
        image = crop(frame, self.w, self.h, 1.14 if visual == "punch" else 1)
        if visual == "circle":
            if presenter_focus_y is not None:
                offset = self.h * (0.428 - presenter_focus_y)
                image = cast(
                    NDArray[np.uint8],
                    cv2.warpAffine(
                        image,
                        np.array(((1, 0, 0), (0, 1, offset)), dtype=np.float32),
                        (self.w, self.h),
                        borderMode=cv2.BORDER_REFLECT,
                    ),
                )
            return (image * self.circle).astype(np.uint8)
        if visual == "spot":
            return (image * self.spot).astype(np.uint8)
        return image


class MaterialScene:
    """Build a separate template scene while the selected material is active."""

    def __init__(
        self,
        rows: list[dict[str, Any]],
        portrait: Portrait,
        fps: int,
        ffmpeg: str,
        layout: dict[str, Any],
    ) -> None:
        self.rows = iter(rows)
        self.row = next(self.rows, None)
        width, height = portrait.w, portrait.h
        x0, y0, x1, y1 = self.box(layout["media"], width, height)
        self.size = ((x1 - x0) // 2 * 2, (y1 - y0) // 2 * 2)
        self.x, self.y = x0, y0
        self.layout = layout
        self.caption_offset = round(layout["caption_shift"] * height)
        self.present = (
            self.box(layout["presenter"], width, height)
            if "presenter" in layout
            else None
        )
        self.mask: Image.Image | None = None
        if self.present and layout.get("presenter_shape") == "circle":
            px0, py0, px1, py1 = self.present
            self.mask = Image.new("L", (px1 - px0, py1 - py0))
            ImageDraw.Draw(self.mask).ellipse(
                (0, 0, self.mask.width - 1, self.mask.height - 1), fill=255
            )
        background = Image.new("RGBA", (width, height), layout["background"])
        if layout.get("backdrop") == "grid":
            background = Image.fromarray(
                cv2.cvtColor(portrait.grid, cv2.COLOR_BGR2RGBA)
            )
        elif layout.get("backdrop") == "spot":
            background = Image.fromarray(
                (np.asarray(background.convert("RGB")) * portrait.spot).astype(np.uint8)
            ).convert("RGBA")
        self.background = background
        self.fps, self.ffmpeg = fps, ffmpeg
        self.decoder: subprocess.Popen[bytes] | None = None
        self.tile: Image.Image | None = None

    @staticmethod
    def box(
        region: Sequence[float], width: int, height: int
    ) -> tuple[int, int, int, int]:
        x0, y0, x1, y1 = region
        return (
            round(x0 * width),
            round(y0 * height),
            round(x1 * width),
            round(y1 * height),
        )

    def open(self, row: dict[str, Any]) -> None:
        width, height = self.size
        matte = self.layout["matte"]
        if row["kind"] == "image":
            with Image.open(row["path"]) as source:
                image = ImageOps.exif_transpose(source).convert("RGBA")
                tile = ImageOps.contain(image, self.size, Image.Resampling.LANCZOS)
            self.tile = Image.new("RGBA", self.size, matte)
            self.tile.alpha_composite(
                tile, ((width - tile.width) // 2, (height - tile.height) // 2)
            )
            return
        geometry = (
            f"fps={self.fps},scale={width}:{height}:force_original_aspect_ratio=decrease:"
            f"force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:0x{matte[1:]}"
        )
        count = row["end_frame"] - row["start_frame"]
        self.decoder = subprocess.Popen(
            [
                self.ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-filter_threads",
                "1",
                "-threads",
                "1",
                "-i",
                row["path"],
                "-map",
                "0:v:0",
                "-an",
                "-vf",
                geometry,
                "-frames:v",
                str(count),
                "-c:v",
                "rawvideo",
                "-threads",
                "1",
                "-pix_fmt",
                "rgb24",
                "-f",
                "rawvideo",
                "pipe:1",
            ],
            stdout=subprocess.PIPE,
        )

    def frame(
        self, presenter: NDArray[np.uint8], n: int, focus: float | None
    ) -> Image.Image | None:
        if self.row and n >= self.row["end_frame"]:
            self.finish()
            self.row = next(self.rows, None)
        row = self.row
        if row is None or n < row["start_frame"]:
            return None
        if n == row["start_frame"]:
            self.open(row)
        width, height = self.size
        if self.decoder is not None:
            assert self.decoder.stdout is not None
            expected = width * height * 3
            data = self.decoder.stdout.read(expected)
            if len(data) == expected:
                self.tile = Image.frombytes("RGB", self.size, data)
            elif data or self.tile is None or n != row["end_frame"] - 1:
                raise RuntimeError(f"素材视频无法读到约定时长：{row['label']}")
        assert self.tile is not None
        image = self.background.copy()
        image.paste(self.tile, (self.x, self.y))
        border = self.layout["border"]
        draw = ImageDraw.Draw(image)
        draw.rectangle(
            (self.x - 2, self.y - 2, self.x + width + 1, self.y + height + 1),
            outline=border,
            width=3,
        )
        if self.present:
            x0, y0, x1, y1 = self.present
            if self.mask is not None:
                side = min(presenter.shape[:2])
                center = (focus if focus is not None else 0.30) * presenter.shape[0]
                top = max(0, min(presenter.shape[0] - side, round(center - side / 2)))
                presenter = presenter[top : top + side]
            picture = crop(presenter, x1 - x0, y1 - y0)
            image.paste(
                Image.fromarray(cv2.cvtColor(picture, cv2.COLOR_BGR2RGBA)),
                (x0, y0),
                self.mask,
            )
            outline = draw.ellipse if self.mask else draw.rectangle
            outline((x0, y0, x1 - 1, y1 - 1), outline=border, width=3)
        return image

    def finish(self) -> None:
        if self.decoder is not None:
            try:
                assert self.decoder.stdout is not None
                self.decoder.stdout.close()
                if self.decoder.wait(timeout=10):
                    raise RuntimeError("素材视频解码失败。")
            finally:
                self.abort()
        self.tile = None

    def abort(self) -> None:
        if self.decoder is not None:
            if self.decoder.poll() is None:
                self.decoder.kill()
            self.decoder.wait()
            assert self.decoder.stdout is not None
            self.decoder.stdout.close()
            self.decoder = None


def validate_plan(plan: dict[str, Any]) -> tuple[float, float]:
    start, end = float(plan["start"]), float(plan["end"])
    if not 0 <= start < end:
        raise ValueError("Expected 0 <= start < end")
    focus = plan.get("presenterFocusY")
    if focus is not None and not 0.10 <= focus <= 0.65:
        raise ValueError("presenterFocusY must be between .10 and .65")
    previous = start
    for cue in plan["captions"]:
        if (
            not previous <= cue["start"] < cue["end"] <= end + 0.001
            or not cue["text"].strip()
        ):
            raise ValueError(f"Invalid time-coded subtitle: {cue}")
        previous = cue["end"]
    if not plan["captions"]:
        raise ValueError("Plan requires at least one caption")
    return start, end


def read_frame(stream: IO[bytes], size: int) -> bytes:
    frame = stream.read(size)
    if len(frame) != size:
        raise RuntimeError("Source ended before the final requested frame")
    return frame


def render(
    recipe: dict[str, Any],
    plan: dict[str, Any],
    source: Path,
    output: Path,
    ffmpeg: str,
    width: int,
    fps: int,
    fonts: dict[str, str],
) -> int:
    style = recipe["n"]
    captions = []
    for item in plan["captions"]:
        cue = {**item, **item.get("byStyle", {}).get(str(style), {})}
        if not cue.get("drop"):
            captions.append(cue)
    plan = {**plan, "captions": captions}
    start, end = validate_plan(plan)
    height = width * 16 // 9
    if width <= 0 or width % 18 or not 12 <= fps <= 60:
        raise ValueError(
            "Width must be a positive multiple of 18, fps must be between 12 and 60"
        )
    frame_count = round((end - start) * fps)
    if not frame_count:
        raise ValueError("Plan is shorter than one frame")
    placements = plan.get("materials", [])
    previous = 0
    for row in placements:
        if (
            row["kind"] not in {"image", "video"}
            or not previous <= row["start_frame"] < row["end_frame"] <= frame_count
        ):
            raise ValueError("素材区间超出成片或相互重叠。")
        previous = row["end_frame"]
    output.parent.mkdir(parents=True, exist_ok=True)
    capture = cv2.VideoCapture(str(source), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 1])
    if not capture.isOpened():
        raise RuntimeError("Could not read source video")
    source_w = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    source_h = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    capture.release()
    dw, dh = source_w, source_h
    if source_w > width or source_h > height:
        fit = min(width / source_w, height / source_h)
        dw, dh = max(2, round(source_w * fit)), max(2, round(source_h * fit))
    decoder_args = [
        ffmpeg,
        "-nostdin",
        "-v",
        "error",
        "-threads",
        "1",
        "-ss",
        str(start),
        "-i",
        str(source),
        "-filter_threads",
        "1",
        "-vf",
        f"fps={fps},scale={dw}:{dh},tpad=stop_mode=clone:stop_duration=0.08",
        "-frames:v",
        str(frame_count),
        "-an",
        "-f",
        "rawvideo",
        "-threads",
        "1",
        "-pix_fmt",
        "bgr24",
        "pipe:1",
    ]
    temporary = output.with_name(output.stem + ".partial.mp4")
    encoder_args = [
        ffmpeg,
        "-nostdin",
        "-loglevel",
        "error",
        "-y",
        "-filter_threads",
        "1",
        "-f",
        "rawvideo",
        "-pixel_format",
        "rgba",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "pipe:0",
    ]
    audio = []
    if not plan.get("mute"):
        encoder_args.extend(["-ss", str(start), "-i", str(source)])
        audio = ["-map", "1:a:0", "-c:a", "aac", "-b:a", "160k"]
    encoder_args.extend(
        [
            "-map",
            "0:v:0",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-crf",
            "19",
            *audio,
            "-t",
            str(frame_count / fps),
            "-movflags",
            "+faststart",
            str(temporary),
        ]
    )
    paint = Layers(width, height, fonts)
    portrait = Portrait(width, height)
    material_scene = (
        MaterialScene(placements, portrait, fps, ffmpeg, recipe["material_scene"])
        if placements
        else None
    )
    focus = plan.get("presenterFocusY")
    captions = plan["captions"]
    times = [item["start"] for item in captions]
    try:
        with (
            subprocess.Popen(decoder_args, stdout=subprocess.PIPE) as decoder,
            subprocess.Popen(encoder_args, stdin=subprocess.PIPE) as encoder,
        ):
            source_pipe, output_pipe = decoder.stdout, encoder.stdin
            assert source_pipe is not None and output_pipe is not None
            try:
                for frame_number in range(frame_count):
                    frame = np.frombuffer(
                        read_frame(source_pipe, dw * dh * 3), np.uint8
                    ).reshape(dh, dw, 3)
                    clock = start + frame_number / fps
                    cue_index = bisect_right(times, clock) - 1
                    cue = (
                        captions[cue_index]
                        if cue_index >= 0 and captions[cue_index]["end"] > clock
                        else {}
                    )
                    visual = motion_v2.scene(style, cue, clock)
                    media_image = (
                        material_scene.frame(frame, frame_number, focus)
                        if material_scene
                        else None
                    )
                    if media_image is None:
                        base = (
                            crop(frame, width, height, picture_zoom(cue, clock))
                            if visual == "full"
                            else portrait.apply(frame, visual, focus)
                        )
                        img = Image.fromarray(cv2.cvtColor(base, cv2.COLOR_BGR2RGBA))
                    else:
                        img = media_image
                    motion_v2.title(img, paint, style, plan, cue, clock)
                    if media_image is not None and material_scene is not None:
                        paint.offset_y = material_scene.caption_offset
                        visual = material_scene.layout.get("caption_view", visual)
                        if cue.get("rays"):
                            cue = {**cue, "rays": False}
                    life = clock - cue["start"] if cue else ENTRANCE
                    if cue and cue.get("role") is None and life < ENTRANCE:
                        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
                        motion_v2.caption(layer, paint, style, cue, clock, visual)
                        caption_entrance(img, layer, life)
                    else:
                        motion_v2.caption(img, paint, style, cue, clock, visual)
                    paint.offset_y = 0
                    output_pipe.write(img.tobytes())
                if material_scene is not None:
                    material_scene.finish()
                output_pipe.close()
                if decoder.wait() != 0 or encoder.wait() != 0:
                    raise RuntimeError("FFmpeg reported an encoding error")
            except BaseException:
                decoder.kill()
                encoder.kill()
                raise
        temporary.replace(output)
    finally:
        if material_scene is not None:
            material_scene.abort()
        temporary.unlink(missing_ok=True)
    return frame_count
