"""Editable portrait motion templates. Render against a time-coded narration plan."""

import json
import subprocess
from bisect import bisect_right
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageFont

from . import motion_v2

HERE = Path(__file__).resolve().parent
RECIPES = {
    item["n"]: item for item in json.loads((HERE / "recipes.json").read_text("utf-8"))
}
RESAMPLE = Image.Resampling.BICUBIC


def crop(frame, width, height, zoom=1):
    h, w = frame.shape[:2]
    scale = max(width / w, height / h) * zoom
    w2, h2 = round(w * scale), round(h * scale)
    frame = cv2.resize(
        frame, (w2, h2), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
    )
    x, y = (w2 - width) // 2, (h2 - height) // 2
    return frame[y : y + height, x : x + width]


@lru_cache(maxsize=32)
def font(path, size):
    return ImageFont.truetype(path, size)


class Layers:
    def __init__(self, width, height, fonts):
        self.w = width
        self.h = height
        self.scale = width / 540
        self.fonts = fonts
        self.ink = lru_cache(maxsize=96)(self.ink)

    def units(self, number):
        return round(number * self.scale)

    def ink(self, text, family, px, tone, max_width=0.9):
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
        size = (right - left + 2 * margin, bottom - top + 2 * margin)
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
        img,
        layer,
        x,
        y,
        *,
        align="center",
        scale=1,
        opacity=1,
        shear=0,
        stretch=(1, 1),
        angle=0,
        clip=None,
    ):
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
            round(y * self.h - h * 0.5),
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

    def text(self, img, text, family, px, tone, x, y, *, max_width=0.9, **motion):
        if text:
            self.sprite(
                img, self.ink(text, family, px, tone, max_width), x, y, **motion
            )

    def line(
        self,
        img,
        text,
        family,
        px,
        tone,
        x,
        y,
        *,
        align="center",
        visible=None,
        opacity=1,
        emphasis="",
        emphasis_fill="",
        stretch=(1, 1),
        max_width=0.9,
    ):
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

        def edge(position):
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
        img,
        text,
        family,
        px,
        x,
        y,
        fill,
        ink,
        *,
        align="center",
        max_width=0.82,
        padding=(12, 7),
        weight=0,
    ):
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
    def __init__(self, w, h):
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

    def inset(self, frame, kind):
        green = kind == "chapter"
        background = (self.green if green else self.grid).copy()
        ratio, top = (0.654, 0.074) if green else (0.842, 0.078)
        width, height = round(self.w * ratio), round(self.h * ratio)
        x, y = (self.w - width) // 2, round(self.h * top)
        background[y : y + height, x : x + width] = crop(frame, width, height)
        return background

    def apply(self, frame, visual, presenter_focus_y):
        if visual in {"green", "grid"}:
            return self.inset(frame, "chapter" if visual == "green" else "grid")
        image = crop(frame, self.w, self.h, 1.14 if visual == "punch" else 1)
        if visual == "circle":
            if presenter_focus_y is not None:
                offset = self.h * (0.428 - presenter_focus_y)
                image = cv2.warpAffine(
                    image,
                    np.array(((1, 0, 0), (0, 1, offset)), dtype=np.float32),
                    (self.w, self.h),
                    borderMode=cv2.BORDER_REFLECT,
                )
            return (image * self.circle).astype(np.uint8)
        if visual == "spot":
            return (image * self.spot).astype(np.uint8)
        return image


def validate_plan(plan):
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


def read_frame(stream, size):
    frame = stream.read(size)
    if len(frame) != size:
        raise RuntimeError("Source ended before the final requested frame")
    return frame


def render(recipe, plan, source, output, ffmpeg, width, fps, fonts):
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
    captions = plan["captions"]
    times = [item["start"] for item in captions]
    try:
        with (
            subprocess.Popen(decoder_args, stdout=subprocess.PIPE) as decoder,
            subprocess.Popen(encoder_args, stdin=subprocess.PIPE) as encoder,
        ):
            try:
                for frame_number in range(frame_count):
                    frame = np.frombuffer(
                        read_frame(decoder.stdout, dw * dh * 3), np.uint8
                    ).reshape(dh, dw, 3)
                    clock = start + frame_number / fps
                    cue_index = bisect_right(times, clock) - 1
                    cue = (
                        captions[cue_index]
                        if cue_index >= 0 and captions[cue_index]["end"] > clock
                        else {}
                    )
                    visual = motion_v2.scene(style, cue, clock)
                    base = portrait.apply(frame, visual, plan.get("presenterFocusY"))
                    img = Image.fromarray(cv2.cvtColor(base, cv2.COLOR_BGR2RGBA))
                    motion_v2.title(img, paint, style, plan, cue, clock)
                    motion_v2.caption(img, paint, style, cue, clock, visual)
                    encoder.stdin.write(img.tobytes())
                encoder.stdin.close()
                if decoder.wait() != 0 or encoder.wait() != 0:
                    raise RuntimeError("FFmpeg reported an encoding error")
            except BaseException:
                decoder.kill()
                encoder.kill()
                raise
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    return frame_count
