"""Source-calibrated typography and phase rules for the eight candidate styles."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageDraw

if TYPE_CHECKING:
    from .render import Layers

WHITE = "#fffdf4"
BLACK = "#1d1615"
WINE = "#6e151c"
YELLOW = "#ffe34e"


@dataclass(frozen=True)
class Tone:
    fill: str = WHITE
    edge: str = BLACK
    stroke: float = 1
    shadow: float = 2
    weight: float = 0
    softness: float = 1.15
    shadow_fill: str = "#241b19db"
    highlight: str = ""
    solid_outline: bool = False


def clamp(x: float) -> float:
    return min(1, max(0, x))


def out(x: float) -> float:
    return 1 - (1 - clamp(x)) ** 3


def mix(a: float, b: float, t: float) -> float:
    return a + (b - a) * clamp(t)


def keys(time: float, points: Sequence[tuple[float, float]]) -> float:
    if time <= points[0][0]:
        return points[0][1]
    for (a, x), (b, y) in zip(points, points[1:], strict=False):
        if time <= b:
            return mix(x, y, (time - a) / (b - a))
    return points[-1][1]


BILINGUAL_1 = Tone(WHITE, "#302727", 1.25, 2.0, 0, 1.0)
BILINGUAL_2 = Tone("#fffdf2", "#514942", 1.10, 2.1, 0.20, 1.40)
CHAPTER = Tone("#f6f7eb", "#415040", 1.0, 1.9, 0.24, 0.60)
BODY_SMALL = Tone("#fffef5", "#252125", 1.45, 1.4, 0, 0.70)
ITALIC = Tone("#fffcf4", "#2b2822", 1.4, 2.6, 0.32, 1.0)
INDUSTRIAL = Tone("#2ed5ef", "#134659", 1.8, 3.1, 0.10, 0.40, "#161212ee")
SPOT = Tone("#fffef4", "#211e1a", 1.5, 2.2, 0.42, 0.70)
SPLIT = Tone("#fffdf0", "#232624", 1.12, 3.2, 0.80, 0.50, "#181613e7")


def timing(cue: dict[str, Any], clock: float) -> tuple[float, float]:
    life = clock - cue["start"]
    return life, cue["end"] - cue["start"]


def stroke(
    img: Image.Image,
    paint: "Layers",
    points: Sequence[tuple[float, float]],
    fill: str | tuple[int, int, int, int],
    width: float = 2,
) -> None:
    ImageDraw.Draw(img).line(
        [(round(x * paint.w), round(y * paint.h) + paint.offset_y) for x, y in points],
        fill=fill,
        width=max(1, paint.units(width)),
        joint="curve",
    )


def burst(
    img: Image.Image, paint: "Layers", x: float, y: float, scale: float, opacity: float
) -> None:
    if opacity < 0.25:
        return
    geometry = (
        (-0.016, 0.014),
        (-0.011, 0.004),
        (-0.020, -0.002),
        (-0.011, -0.007),
        (-0.012, -0.015),
        (-0.004, -0.012),
        (0.002, -0.018),
        (0.006, -0.011),
        (0.016, -0.013),
        (0.009, -0.004),
    )
    for origin, orientation in (((x, y), 1), ((1 - x, y + 0.059), -1)):
        a, b = origin
        points = [
            (a + u * orientation * scale, b + v * orientation * scale)
            for u, v in geometry
        ]
        stroke(img, paint, points, "#2b2117", 4)
        stroke(img, paint, points, "#e88524", 2)


def label_marker(
    img: Image.Image, paint: "Layers", text: str, x: float, y: float
) -> None:
    paint.badge(
        img,
        text,
        "headline",
        37,
        x,
        y,
        "#f6f6ec",
        "#54725d",
        align="right",
        padding=(10, 6),
        weight=0.72,
    )
    if text:
        width = min(0.39, 0.046 * len(text))
        stroke(
            img,
            paint,
            [
                (x - width, y + 0.033),
                (x - width * 0.77, y + 0.027),
                (x - 0.012, y + 0.027),
                (x + 0.002, y + 0.030),
            ],
            "#587861",
            2.9,
        )


def title(
    img: Image.Image,
    paint: "Layers",
    style: int,
    plan: dict[str, Any],
    cue: dict[str, Any],
    clock: float,
) -> None:
    heading = plan.get("title", [])
    top = heading[0] if heading else ""
    bottom = heading[1] if len(heading) > 1 else ""
    local = clock - plan["start"]
    limit = plan.get(
        "introEnd",
        {1: 3.20, 2: 2.80, 3: 3.20, 4: 3.15, 5: 3.20, 6: 3.00, 7: 3.15, 8: 3.65}[style],
    )
    intro = local < limit
    if style == 3:
        if intro:
            paint.badge(
                img,
                top,
                "title",
                47,
                0.833,
                0.101,
                "#52725c",
                "#fbf9f0",
                align="right",
                padding=(19, 9),
            )
            paint.badge(
                img,
                bottom,
                "title",
                41,
                0.164,
                0.159,
                "#f8f7ef",
                "#4b6d55",
                align="left",
                padding=(12, 5),
            )
            paint.text(
                img, "”", "title", 42, Tone("#fffef7", "#fffef7", 0, 0), 0.817, 0.182
            )
            if plan.get("name"):
                paint.badge(
                    img,
                    plan["name"],
                    "body",
                    20,
                    0.115,
                    0.592,
                    "#fffef3",
                    "#4c6c55",
                    align="left",
                    padding=(6, 2),
                )
            if plan.get("nameSubtitle"):
                paint.badge(
                    img,
                    plan["nameSubtitle"],
                    "body",
                    19,
                    0.115,
                    0.627,
                    "#567a5f",
                    WHITE,
                    align="left",
                    padding=(6, 2),
                )
        elif cue.get("chapter"):
            label_marker(img, paint, cue["chapter"], 0.951, 0.095)
        return
    if style == 8:
        paint.badge(
            img,
            plan.get("banner", top),
            "title",
            48,
            0.514,
            0.096,
            "#ffe963",
            "#14130d",
            padding=(20, 14),
        )
        return
    if style == 5:
        band = Image.new("RGBA", (paint.w, round(paint.h * 0.108)), (255, 255, 250, 49))
        img.alpha_composite(band, (0, round(paint.h * 0.103)))
        tone = Tone("#fffef8", "#242220", 1.15, 3.3, 0.65, 1.2, "#171616f2", "#faf9f6")
        paint.text(img, top, "title", 53, tone, 0.504, 0.132)
        paint.text(img, bottom, "title", 51, tone, 0.502, 0.186)
        if intro and plan.get("name"):
            paint.text(
                img,
                plan["name"],
                "emphasis",
                29,
                Tone("#fff098", BLACK, 1.05, 2.6, 0.30),
                0.157,
                0.509,
                align="left",
                shear=0.21,
            )
            paint.text(
                img,
                plan.get("nameSubtitle", ""),
                "body",
                21,
                ITALIC,
                0.156,
                0.554,
                align="left",
            )
        return
    if intro:
        if style == 1:
            wine = Tone(WINE, "#fff7e7", 1.25, 0.8, 0, 0.65)
            paint.text(
                img,
                "-" + top + "-" if top else "",
                "title",
                40,
                wine,
                0.492,
                0.121,
                stretch=(0.96, 1.10),
            )
            paint.text(
                img,
                "-" + bottom + "-" if bottom else "",
                "title",
                39,
                wine,
                0.489,
                0.180,
                stretch=(0.95, 1.10),
            )
        elif style == 2:
            p = keys(local, ((0, 0), (0.21, 0), (0.29, 0.32), (0.44, 0.80), (0.51, 1)))
            washed = Tone(
                "#dadbd2", "#a8a89b", 1.6, 3.6, 0.0, 3.2, "#5f5d5470", "#ffffff"
            )
            paint.text(
                img, top, "title", 64, washed, 0.504, 0.125, opacity=p, shear=0.08
            )
            yellow = Tone(
                "#fff794", "#8b8051", 1.7, 2.5, 0.70, 1.0, "#171505ac", "#fffcbb"
            )
            paint.text(
                img,
                bottom,
                "body",
                52,
                yellow,
                0.503,
                0.180,
                opacity=out((local - 0.37) / 0.22),
                stretch=(1, 1.06),
            )
        elif style == 4:
            tone = Tone("#ffe34e", "#24160c", 3, 2.1, 0.15, 0.5, "#281d12ec", "#fff3b0")
            paint.text(img, top, "title", 53, tone, 0.496, 0.109, stretch=(1, 0.98))
            paint.badge(
                img,
                bottom,
                "title",
                32,
                0.502,
                0.168,
                "#ad3e17",
                "#fff7df",
                padding=(9, 3),
                weight=0.35,
            )
            if top:
                stroke(
                    img,
                    paint,
                    [
                        (0.605, 0.067),
                        (0.624, 0.058),
                        (0.635, 0.067),
                        (0.649, 0.062),
                        (0.670, 0.073),
                    ],
                    "#6a2c14",
                    4,
                )
        elif style == 6:
            name = plan.get("name", "")
            first = Tone("#65d4ea", "#252a30", 1.3, 2.0, 0.1, 0.5, "#202025d0")
            paint.text(
                img,
                top,
                "title",
                42,
                first,
                0.495,
                0.111,
                stretch=(0.92, 1.12),
                shear=0.09,
            )
            paint.text(
                img, bottom, "body", 33, BODY_SMALL, 0.504, 0.162, stretch=(1, 1.10)
            )
            if name:
                for i, ch in enumerate(name[:5]):
                    paint.badge(
                        img,
                        ch,
                        "title",
                        23,
                        0.199,
                        0.392 + i * 0.047,
                        "#65bad6",
                        "#fffefb",
                        padding=(4, 5),
                    )
        elif style == 7:
            paint.text(
                img,
                top,
                "title",
                74,
                Tone(
                    "#d9538a", "#421428", 2.65, 2.8, 0.25, 0.7, "#281019cf", "#f89eb5"
                ),
                0.503,
                0.126,
                stretch=(1.00, 1.03),
                max_width=0.88,
            )
            paint.text(
                img,
                "| " + bottom + " |" if bottom else "",
                "body",
                39,
                Tone("#fffbef", "#251e20", 2.15, 1.8, 0.1, 0.8),
                0.495,
                0.194,
                max_width=0.82,
            )
        return
    event = cue.get("headline")
    if not event:
        return
    life, duration = timing(cue, clock)
    anchor = cue.get("headlineAt", cue["start"])
    local = clock - anchor
    if local < 0:
        return
    length = cue.get("headlineFor", duration)
    if local >= length:
        return
    if style == 2:
        p = keys(local, ((0, 0), (0.08, 0.28), (0.16, 0.70), (0.24, 1)))
        tone = Tone("#e4e3dc", "#d7d6cf", 1.35, 8, 0, 6.4, "#4b4c42a9", "#faf9f0")
        if len(event) == 2:
            # The second character is already legible while the first is still a shadow.
            paint.text(
                img,
                event[1],
                "headline",
                168,
                tone,
                0.687,
                0.130,
                opacity=p,
                stretch=(1.06, 1.13),
            )
            paint.text(
                img,
                event[0],
                "headline",
                168,
                tone,
                0.336,
                0.130,
                opacity=keys(local, ((0, 0), (0.13, 0.1), (0.25, 0.75), (0.34, 1))),
                stretch=(1.06, 1.13),
            )
        else:
            paint.text(
                img,
                event,
                "headline",
                114,
                tone,
                0.505,
                0.130,
                opacity=p,
                stretch=(1.05, 1.10),
                max_width=0.94,
            )
    elif style == 6:
        tone = Tone("#9d2327", "#fff7e6", 1.5, 0.7, 0, 0.42, "#ba796966")
        paint.text(
            img,
            event,
            "headline",
            174 if len(event) < 3 else 106,
            tone,
            0.50,
            0.138,
            stretch=(1, 1.02),
            max_width=0.92,
        )
    elif style == 7 and (cue.get("role") != "step" or cue.get("keepAfterCircle")):
        tone = Tone("#fffdf6", "#e6e1d9", 0.4, 2.2, 1.35, 2.0, "#d0ccc86f")
        letters = list(event[:8])
        stride = min(0.213, 0.83 / len(letters))
        size = 110 if len(letters) <= 4 else 86
        if len(letters) > 5:
            size = min(size, round(540 * stride * 0.88))
        for index, letter in enumerate(letters):
            seconds = local - index * 0.013
            phase = out(seconds / 0.13)
            x = 0.503 + (index - (len(letters) - 1) / 2) * stride
            stroke_up = (index % 2) * 0.028
            paint.text(
                img,
                letter,
                "headline",
                size,
                tone,
                x,
                0.139 - stroke_up + (1 - phase) * 0.012,
                opacity=phase,
                angle=(4 if index % 2 else -3) * phase,
                stretch=(0.95, 1.11),
            )


def bilingual(
    img: Image.Image, paint: "Layers", style: int, cue: dict[str, Any], clock: float
) -> None:
    life, length = timing(cue, clock)
    text = cue.get("first", cue["text"])
    second = cue.get("second", "")
    tone = BILINGUAL_1 if style == 1 else BILINGUAL_2
    accent = cue.get("emphasis", "")
    x = 0.085 if second else 0.482
    align = "left" if second else "center"
    y = (
        (0.641 if cue.get("close") else 0.653)
        if style == 1
        else (0.66 if second else 0.681)
    )
    steps = cue.get("reveal")
    visible = 0
    if steps:
        for word in steps:
            if clock >= word["start"]:
                visible += len(word["text"])
    else:
        visible = len(text)
    entry = keys(life, ((0, 0.22), (1 / 30, 0.48), (3 / 30, 1)))
    exit_frames = cue.get("exitFrames", 2) / 30
    opacity = entry * clamp((length - life) / exit_frames) if exit_frames else entry
    color = WINE if style == 1 else "#fff18a"
    paint.line(
        img,
        text,
        "body",
        49 if style == 1 else 48,
        tone,
        x,
        y,
        align=align,
        visible=visible,
        opacity=opacity,
        emphasis=accent,
        emphasis_fill=color,
        stretch=(0.96, 1.06),
        max_width=0.82,
    )
    if visible > 0:
        paint.text(
            img,
            cue.get("en", ""),
            "latin",
            16 if style == 1 else 17,
            Tone(WHITE, BLACK, 1.12, 1.2, 0, 0.5),
            x,
            y + 0.039,
            align=align,
            opacity=opacity,
            max_width=0.80,
        )
    onset = cue.get("secondAt", cue["start"] + 0.36)
    offset = clock - onset
    if not second or offset < 0:
        return
    second_y = 0.757 if style == 1 else 0.758
    second_x = 0.900 if style == 1 else 0.082
    second_align = "right" if style == 1 else "left"
    opacity = keys(offset, ((0, 0.23), (1 / 30, 0.58), (3 / 30, 1)))
    second_reveal = cue.get("secondReveal")
    visible_second = (
        None
        if not second_reveal
        else sum(len(w["text"]) for w in second_reveal if clock >= w["start"])
    )
    paint.line(
        img,
        second,
        "body",
        49 if style == 1 else 52,
        tone,
        second_x,
        second_y,
        align=second_align,
        opacity=opacity,
        visible=visible_second,
        emphasis=cue.get("secondEmphasis", ""),
        emphasis_fill=color,
        stretch=(0.96, 1.06),
        max_width=0.80,
    )
    paint.text(
        img,
        cue.get("secondEn", ""),
        "latin",
        16 if style == 1 else 17,
        Tone(WHITE, BLACK, 1, 1, 0, 0.6),
        second_x,
        second_y + 0.038,
        align=second_align,
        opacity=opacity,
        max_width=0.82,
    )


def caption(
    img: Image.Image,
    paint: "Layers",
    style: int,
    cue: dict[str, Any],
    clock: float,
    visual: str,
) -> None:
    if not cue or cue.get("hideCaption"):
        return
    life, duration = timing(cue, clock)
    onset = cue.get("textDelay", 0)
    if style == 7 and cue.get("rays"):
        for x, y, u, v in (
            (0.194, 0.459, -0.017, -0.026),
            (0.237, 0.455, -0.006, -0.025),
            (0.277, 0.459, 0.016, -0.022),
            (0.307, 0.484, 0.024, -0.015),
            (0.328, 0.514, 0.021, -0.008),
        ):
            stroke(img, paint, [(x, y), (x + u, y + v)], "#fff79d", 4.5)
    if life < onset:
        return
    life -= onset
    text = cue.get("first", cue["text"])
    full = cue["text"]
    second = cue.get("second", "")
    emphasis = cue.get("emphasis", "")
    role = cue.get("role", "body")
    stressed = role in {"step", "accent", "summary"}
    second_life = clock - cue.get("secondAt", cue["start"] + 0.42)
    if style in (1, 2):
        bilingual(img, paint, style, cue, clock)
    elif style == 3:
        if visual == "green":
            paint.text(
                img,
                text,
                "body",
                41,
                CHAPTER,
                0.106,
                0.721,
                align="left",
                max_width=0.78,
            )
            for i, item in enumerate(
                cue.get("tags") or ([{"text": second, "delay": 0.55}] if second else [])
            ):
                if life >= item.get("delay", 0.55):
                    label = item["text"]
                    progress = clamp((life - item.get("delay", 0.55)) / 0.22)
                    visible = max(1, round(progress * len(label)))
                    dark = i % 2 == 0
                    paint.badge(
                        img,
                        label[:visible],
                        "body",
                        36,
                        0.106,
                        0.779 + i * 0.059,
                        "#5a7b63" if dark else "#f6f7ec",
                        "#fcfff7" if dark else "#5a7c63",
                        align="left",
                        padding=(7, 4),
                    )
        else:
            paint.text(
                img,
                full,
                "body",
                28,
                Tone("#fffef2", "#5b564d", 1.1, 1.35, 0.14, 0.5),
                0.5,
                0.743,
                max_width=0.79,
            )
            paint.text(
                img,
                cue.get("en", ""),
                "latin",
                13,
                Tone("#fffff6", BLACK, 0.8, 0.7),
                0.5,
                0.772,
                max_width=0.79,
            )
    elif style == 4:
        if not stressed:
            tone = Tone("#fffefb", "#241b16", 4, 0.85, 0.16, 0.55, solid_outline=True)
            lines = cue.get("lines") or [full]
            for i, line in enumerate(lines):
                paint.text(
                    img,
                    line,
                    "body",
                    33,
                    tone,
                    0.5,
                    0.65 + (i - (len(lines) - 1) / 2) * 0.030,
                    max_width=0.65,
                )
            return
        enter = keys(
            life,
            (
                (0, 0.69),
                (1 / 30, 0.84),
                (2 / 30, 1.04),
                (4 / 30, 1.07),
                (7 / 30, 1),
                (10 / 30, 1),
            ),
        )
        alpha = keys(life, ((0, 0.33), (2 / 30, 0.81), (4 / 30, 1)))
        if cue.get("outFade", 0):
            alpha *= clamp((duration - life) / cue["outFade"])
        ink = Tone(
            "#ffe043", "#281a12", 4, 1.65, 0, 0.55, "#2a1c14e8", solid_outline=True
        )
        layer = paint.ink(
            emphasis or full, "emphasis", 54 if role == "summary" else 60, ink, 0.86
        )
        paint.sprite(
            img, layer, 0.500, 0.668, scale=enter, opacity=alpha, stretch=(1, 1.04)
        )
        word_box = layer.getchannel("A").getbbox()
        half = (word_box[2] - word_box[0]) * enter / (2 * paint.w) if word_box else 0.12
        burst(img, paint, max(0.050, 0.5 - half - 0.018), 0.642, enter, alpha)
    elif style == 5:
        if not stressed:
            paint.text(img, full, "body", 35, ITALIC, 0.50, 0.751, max_width=0.82)
            return
        is_gold = role in {"accent", "summary"} or cue.get("gold")
        ink = Tone(
            "#fff487" if is_gold else WHITE,
            "#28231b",
            2.0,
            3.15,
            0.32,
            0.88,
            "#10100dea",
            "#ffffcf",
        )
        paint.text(
            img,
            text if second else emphasis or full,
            "emphasis" if is_gold else "title",
            65 if is_gold else 62,
            ink,
            0.136,
            0.677,
            align="left",
            shear=0 if is_gold else 0.19,
            stretch=(1, 0.84) if is_gold else (1, 1),
            max_width=0.82,
        )
        if second and second_life >= 0:
            paint.text(
                img,
                second,
                "body",
                57,
                ITALIC,
                0.137,
                0.752,
                align="left",
                shear=0.24,
                max_width=0.86,
            )
    elif style == 6:
        anchor = 0.087 if second else 0.504
        align = "left" if second else "center"
        if cue.get("wordColor") == "white":
            ink = Tone(WHITE, "#242523", 1.45, 3.4, 0, 0.60)
        else:
            ink = INDUSTRIAL
        steps = cue.get("reveal")
        revealed_characters = (
            None
            if not steps
            else sum(len(w["text"]) for w in steps if clock >= w["start"])
        )
        paint.line(
            img,
            text,
            "body",
            74,
            ink,
            anchor,
            0.670 if visual != "grid" else 0.661,
            align=align,
            visible=revealed_characters,
            max_width=0.85,
        )
        if second and second_life >= 0:
            paint.text(
                img,
                second,
                "body",
                69,
                Tone(WHITE, "#292525", 1.55, 3.4, 0, 0.55),
                0.295,
                0.746,
                align="left",
                max_width=0.73,
            )
    elif style == 7:
        if visual == "circle":
            paint.text(
                img,
                full if not cue.get("keepAfterCircle") else text,
                "body",
                63,
                SPOT,
                0.500,
                0.724,
                opacity=clamp(life / 0.13),
                max_width=0.88,
            )
            return
        if role == "step":
            if not cue.get("keepAfterCircle") or life < cue.get(
                "afterCircleAt", 26 / 30
            ):
                return
            text = second or text
            second = ""
        ink = (
            SPOT
            if cue.get("wordColor") == "white" or role == "accent"
            else Tone("#fff6a7", "#352b16", 1.35, 2.2, 0.27, 0.7)
        )
        paint.text(
            img,
            text,
            "body",
            59 if visual == "spot" else 36,
            ink,
            0.500,
            0.723,
            opacity=keys(life, ((0, 0.14), (2 / 30, 0.65), (5 / 30, 1))),
            max_width=0.88,
        )
        if second and second_life >= 0:
            paint.text(img, second, "body", 54, SPOT, 0.535, 0.786, max_width=0.82)
    elif style == 8:
        if role == "summary" and emphasis:
            start = cue.get("splitAt", min(0.38, duration * 0.36))
            handoff = cue.get("emphasisAt", start + 0.08)
            end = cue.get("clearAt", duration)
            if life >= end:
                return
            origin = cue.get("whiteContext", full)
            layer = paint.ink(origin, "headline", 72, SPLIT, 0.91)
            line_y = 0.733
            if life < start:
                paint.sprite(img, layer, 0.506, line_y, stretch=(0.99, 1.05))
                return
            p = 0.58 + 0.42 * out((life - start) / 0.16)
            move = 19 * p
            paint.sprite(
                img,
                layer,
                0.506,
                line_y,
                clip=lambda w, h: (0, 0, w, h // 2, -1 * p, -move),
            )
            paint.sprite(
                img,
                layer,
                0.506,
                line_y,
                clip=lambda w, h: (0, h // 2, w, h, 1 * p, move),
            )
            q = keys(
                life - handoff,
                (
                    (0, 0.24),
                    (1 / 30, 0.47),
                    (2 / 30, 0.67),
                    (4 / 30, 0.99),
                    (6 / 30, 1.04),
                    (8 / 30, 1),
                ),
            )
            if life >= handoff:
                paint.text(
                    img,
                    emphasis,
                    "headline",
                    71,
                    Tone("#ffec15", "#473b0d", 1.25, 2.8, 0.10, 0.52),
                    0.513,
                    line_y,
                    scale=q,
                    stretch=(1.02, 0.94),
                    max_width=0.82,
                )
        elif stressed:
            grow = keys(
                life,
                ((0, 0.43), (4 / 30, 0.56), (8 / 30, 0.81), (11 / 30, 1), (14 / 30, 1)),
            )
            paint.text(
                img,
                full,
                "headline",
                69,
                SPLIT,
                0.508,
                0.740,
                scale=grow,
                max_width=0.88,
                stretch=(1.0, 1.02),
            )
        else:
            paint.text(
                img,
                full,
                "body",
                38,
                Tone("#fffdf6", "#29251f", 1.55, 1.1, 0, 0.6),
                0.51,
                0.747,
                max_width=0.83,
            )


def scene(style: int, cue: dict[str, Any], clock: float) -> str:
    if not cue:
        return "full"
    if "visual" in cue:
        return cue["visual"]
    role = cue.get("role", "body")
    if style == 1 and cue.get("close"):
        return "punch"
    if style == 3 and role == "step":
        return "green"
    if style == 5 and role == "summary":
        return "spot"
    if style == 5 and role in {"step", "accent"} and cue.get("close", True):
        return "punch"
    if style == 6 and cue.get("grid", role == "step"):
        return "grid"
    if style == 7 and role == "step":
        elapsed = clock - cue["start"]
        if elapsed < cue.get("circleFor", 20 / 30):
            return "circle"
        return (
            "spot"
            if cue.get("keepAfterCircle")
            and elapsed >= cue.get("afterCircleAt", 26 / 30)
            else "full"
        )
    if style == 7 and (role in {"accent", "summary"} or cue.get("rays")):
        return "spot"
    if style == 8 and role in {"step", "accent", "summary"}:
        return "punch"
    return "full"
