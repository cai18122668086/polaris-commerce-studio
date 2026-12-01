"""Paint the presenter's crop, two heading lines and timed caption overlays."""

from bisect import bisect_right
from functools import lru_cache
from itertools import groupby

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from .panel import slide_panels, split_panels


WHITE = (255, 255, 255)
YELLOW = (255, 224, 51)
CAPTION_GOLD = (255, 215, 72)
LEFT_ENTRY = (-635, -503, -388, -289, -209, -149, -104, -70, -45, -26, -14, -5, -1, 0)
RIGHT_ENTRY = (510, 321, 195, 113, 61, 29, 10, 1, 0)
POP_ENTRY = (0.65, 0.87, 1.08, 1.04, 1.0)
TRANSITIONS = {"split": split_panels, "slide": slide_panels}


@lru_cache(maxsize=192)
def font(path, size):
    return ImageFont.truetype(path, size)


@lru_cache(maxsize=160)
def tile(path, text, point, width, spans=(), color=WHITE, stroke=5, stretch=1.0, tracking=0, weight=2):
    face = font(path, point)
    spacing = max(0, len(text) - 1) * tracking
    while face.getlength(text) + spacing > width and point > 20:
        point -= 1
        face = font(path, point)
    if face.getlength(text) + spacing > width:
        raise ValueError("Caption exceeds the safe text width")
    left, upper, right, lower = face.getbbox(text, anchor="ls", stroke_width=stroke)
    margin = stroke + 12
    size = (right - left + spacing + margin * 2, lower - upper + margin * 2)
    anchor = (margin - left, margin - upper)
    shadow = Image.new("RGBA", size)
    glyphs = Image.new("RGBA", size)
    shadow_pen = ImageDraw.Draw(shadow)
    pen = ImageDraw.Draw(glyphs)
    emphasized = {index for start, end in spans for index in range(start, end)}
    pieces = enumerate(text) if tracking or spans else [(0, text)]
    for index, fragment in pieces:
        x = anchor[0] + face.getlength(text[:index]) + index * tracking
        y = anchor[1]
        fill = (*(CAPTION_GOLD if index in emphasized else color), 255)
        shadow_pen.text((x + 3, y + 5), fragment, font=face, anchor="ls",
                        fill=(0, 0, 0, 220), stroke_width=stroke + 3, stroke_fill=(0, 0, 0, 220))
        pen.text((x, y), fragment, font=face, anchor="ls", fill=fill,
                 stroke_width=stroke, stroke_fill=(10, 9, 8, 255))
        pen.text((x, y), fragment, font=face, anchor="ls", fill=fill,
                 stroke_width=weight, stroke_fill=fill)
    ink = shadow.filter(ImageFilter.GaussianBlur(3))
    ink.alpha_composite(glyphs)
    ink = ink.crop(ink.getbbox())
    if stretch != 1:
        ink = ink.resize((ink.width, round(ink.height * stretch)), Image.Resampling.BICUBIC)
    return ink


@lru_cache(maxsize=128)
def badge(path, text, spans):
    point = 60
    face = font(path, point)
    while face.getlength(text) > 820 and point > 20:
        point -= 1
        face = font(path, point)
    left, top, right, bottom = face.getbbox(text, anchor="ls")
    plate = Image.new("RGBA", (min(950, right - left + 35), bottom - top + 29), (10, 10, 10, 225))
    drawing = ImageDraw.Draw(plate)
    anchor = (17-left, 13-top)
    drawing.text(anchor, text, fill=WHITE, font=face, anchor="ls")
    for begin, end in spans:
        x = anchor[0] + face.getlength(text[:begin])
        drawing.text((x, anchor[1]), text[begin:end], fill=CAPTION_GOLD, font=face, anchor="ls")
    return plate


def overlay(canvas, image, x, y, *, opacity=1.0):
    if opacity <= 0:
        return
    left = round(x - image.width / 2)
    top = round(y - image.height / 2)
    if opacity < 1:
        alpha = image.getchannel("A").point(lambda a: round(a * opacity))
        image = image.copy()
        image.putalpha(alpha)
    canvas.paste(image, (left, top), image)


@lru_cache(maxsize=12)
def material_picture(path):
    with Image.open(path) as source:
        return ImageOps.contain(ImageOps.exif_transpose(source).convert("RGBA"), (926, 730),
                                Image.Resampling.LANCZOS)


@lru_cache(maxsize=1)
def inset_mask():
    mask = Image.new("L", (228, 228))
    ImageDraw.Draw(mask).ellipse((2, 2, 225, 225), fill=255)
    return mask.filter(ImageFilter.GaussianBlur(1.4))


def showcase(frame, material):
    canvas = Image.new("RGB", (1080, 1920), (12, 12, 12))
    pen = ImageDraw.Draw(canvas)
    pen.rounded_rectangle((63, 375, 1017, 1129), radius=25, fill=(24, 24, 24))
    overlay(canvas, material_picture(material["path"]), 540, 752)
    original, _ = presenter(frame, "plain")
    inset = original.crop((294, 315, 1014, 1035)).resize((228, 228), Image.Resampling.LANCZOS)
    pen.ellipse((761, 1068, 999, 1306), fill=YELLOW)
    canvas.paste(inset, (766, 1073), inset_mask())
    return canvas


def progress(time, duration):
    x = min(1.0, max(0.0, time / duration))
    return x * x * (3 - 2 * x)


def entry_offset(time, points):
    position = min(len(points) - 1, max(0, time * 30))
    left = int(position)
    right = min(left + 1, len(points) - 1)
    return points[left] + (position - left) * (points[right] - points[left])


def cover(frame, width, height):
    source_h, source_w = frame.shape[:2]
    factor = max(width / source_w, height / source_h)
    scaled_w, scaled_h = round(source_w * factor), round(source_h * factor)
    scaled = cv2.resize(frame, (scaled_w, scaled_h), interpolation=cv2.INTER_LINEAR)
    x, y = (scaled_w - width) // 2, (scaled_h - height) // 2
    return scaled[y:y + height, x:x + width]


@lru_cache(maxsize=1)
def circle_mask():
    yy, xx = np.ogrid[:1920, :1080]
    radius = np.hypot(xx - 674, yy - 698)
    return np.round(np.clip((447 - radius) / 44, 0, 1) * 255).astype(np.uint8)


def presenter(frame, mode, zoom=1.0):
    """Return the picture layer and its actual spatial coverage."""
    width, height = 1080, 1920
    source_h, source_w = frame.shape[:2]
    fitted = min(width / source_w, height / source_h)
    scale = fitted * zoom
    fitted_w, fitted_h = round(source_w * scale), round(source_h * scale)
    x, y = (width - fitted_w) // 2, (height - fitted_h) // 2
    foreground = cv2.resize(frame, (fitted_w, fitted_h), interpolation=cv2.INTER_LINEAR)
    x0, y0, x1, y1 = max(0, x), max(0, y), min(width, x + fitted_w), min(height, y + fitted_h)
    picture = foreground[y0-y:y1-y, x0-x:x1-x]
    if mode == "circle":
        backing = cover(frame, width, height).copy()
        backing[y0:y1, x0:x1] = picture
    elif x > 0 or y > 0:
        backing = cv2.copyMakeBorder(picture, y0, height-y1, x0, width-x1, cv2.BORDER_REFLECT_101)
        if y0:
            backing[:y0] = cv2.GaussianBlur(backing[:y0], (0, 0), 12)
        if y1 < height:
            reflected = backing[y1:]
            soft = cv2.GaussianBlur(reflected, (0, 0), 16)
            mix = np.linspace(.12, .94, height - y1, dtype=np.float32)[:, None, None]
            reflected[:] = (reflected * (1 - mix) + soft * mix).astype(np.uint8)
    else:
        backing = picture
    alpha = circle_mask() if mode == "circle" else None
    image = Image.fromarray(cv2.cvtColor(backing, cv2.COLOR_BGR2RGB))
    if alpha is None:
        return image, [x0, y0, x1, y1]
    result = Image.new("RGB", (width, height))
    mask = Image.fromarray(alpha)
    result.paste(image, (0, 0), mask)
    return result, list(mask.getbbox())


class Composition:
    def __init__(self, config):
        self.config = config
        self.captions = config["captions"]
        self.starts = [cue["start"] for cue in self.captions]
        self.shots = config["shots"]
        self.cuts = [shot["start"] for shot in self.shots]
        self.transition_key = None
        self.tail_frame = None
        self.headings = []
        self.underline = None
        settings = [
            ("title", WHITE, 151, 121, 0.97, 2, 0),
            ("subtitle", YELLOW, 280, 121, 1.10, 3, 1),
        ]
        for text, (role, color, y, point, stretch, spacing, weight) in zip(config["heading"], settings, strict=True):
            if text:
                heading = tile(config["fonts"].get(role, config["fonts"]["title"]), text,
                               point, 870, color=color, stroke=8, stretch=stretch, tracking=spacing, weight=weight)
                self.headings.append((heading, y))
                if color == YELLOW:
                    left, _, right, _ = heading.getbbox()
                    half = (right - left) / 2 - 13
                    self.underline = (round(540 - half), 361, round(540 + half), 361)

    def shot_at(self, time):
        index = bisect_right(self.cuts, time) - 1
        if index >= 0:
            shot = self.shots[index]
            if time < shot["end"]:
                return shot
        return None

    def caption_layers(self, time):
        index = bisect_right(self.starts, time) - 1
        if index < 0:
            return []
        cue = self.captions[index]
        if time >= cue["end"]:
            return []
        rows = cue["lines"]
        relay = cue["style"] == "relay"
        stagger = cue["style"] == "stagger"
        fade_window = min(.4, max(.04, (cue["end"] - rows[-1]["start"]) * .46))
        exit_amount = min(1, max(0, (time - cue["end"] + fade_window) / fade_window))
        relay_amount = min(1, max(0, (time - rows[-1]["start"]) / .5))
        layers = []
        for i, row in enumerate(rows):
            if time < row["start"]:
                continue
            color = CAPTION_GOLD if relay and i == 1 else WHITE
            spans = tuple(tuple(span) for span in row["spans"])
            look = row.get("variant")
            if look == "badge":
                image = badge(self.config["fonts"].get("label", self.config["fonts"]["caption"]),
                              row["text"], spans)
            else:
                image = tile(self.config["fonts"]["caption"], row["text"], 120 if relay else 112,
                             900 if look == "pop" else 820 if stagger else 930, spans, color,
                             stroke=6, stretch=1.17 if relay else 1.15,
                             tracking=5 if relay else 4, weight=0)
                if look == "pop":
                    scale = entry_offset(time - row["start"], POP_ENTRY)
                    if scale != 1:
                        image = image.resize((round(image.width * scale), round(image.height * scale)),
                                             Image.Resampling.BICUBIC)
            opacity = 1.0
            if relay:
                x, y = 542, (1378, 1471)[i]
                if i == 0:
                    opacity -= .655 * relay_amount
            elif stagger:
                half = image.width / 2
                x = min(1030 - half, max(50 + half, (421, 653)[i]))
                distance = (x + half) / 635 if i == 0 else (1080 - x + half) / 510
                x += entry_offset(time - row["start"], (LEFT_ENTRY, RIGHT_ENTRY)[i]) * max(1, distance)
                y = (1355, 1496)[i] + (68, -83)[i] * exit_amount
                opacity -= exit_amount ** 1.45
            else:
                x, y = 540, (1378, 1500)[i] if len(rows) == 2 else 1425
                if "center" in row:
                    x, y = row["center"]
            layers.append((image, x, y, opacity))
        return layers

    def render(self, frame, time, with_geometry=False, material=None):
        shot = self.shot_at(time)
        mode = shot["mode"] if shot else "plain"
        zoom = 1.0
        if mode == "zoom":
            first = shot.get("fromZoom", 1.0)
            zoom = first + (1.25 - first) * progress(time - shot["start"], 0.5)
        elif mode == "slide":
            zoom = shot.get("toZoom", 1.0)
        image, bounds = presenter(frame, mode, zoom)
        if mode in TRANSITIONS:
            if self.transition_key != shot["start"]:
                self.transition_key = shot["start"]
            phase = (time - shot["start"]) / (shot["end"] - shot["start"])
            current = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
            image = TRANSITIONS[mode](current, phase, previous=self.tail_frame)
            bounds = [0, 0, 1080, 1920]
        else:
            following = self.shot_at(time + 1 / self.config["fps"])
            if following and following["mode"] in TRANSITIONS:
                self.tail_frame = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
            elif self.transition_key is not None:
                self.tail_frame = None
                self.transition_key = None
        if material:
            image = showcase(frame, material)
        for graphic, y in self.headings:
            overlay(image, graphic, 540, y)
        if self.underline:
            pen = ImageDraw.Draw(image)
            pen.line(self.underline, fill=(13, 12, 8), width=12)
            pen.line(self.underline, fill=YELLOW, width=5)
        caption_layers = self.caption_layers(time)
        for graphic, x, y, opacity in caption_layers:
            overlay(image, graphic, x, y, opacity=opacity)
        if with_geometry:
            return image, bounds, bool(caption_layers)
        return image
