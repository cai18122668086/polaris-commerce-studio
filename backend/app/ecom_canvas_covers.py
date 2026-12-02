"""无限画布模板封面：按模板里的节点布局画一张缩略图（SVG）。

封面就是这个模板在画布上的样子（节点位置、类型、连线），跟着模板文件走，
改了模板不用另外做图。以后要换成实拍封面图，把图片放进
``canvas_templates/covers/``，在模板 JSON 的 ``cover`` 里写文件名即可，优先用图片。
"""

from __future__ import annotations

from typing import Any
from xml.sax.saxutils import escape, quoteattr

WIDTH, HEIGHT, PAD = 400, 300, 26
LABEL_SIZE = 8.5
INK = "#1a1a19"
MUTED = "#6a6862"
FAINT = "#a19e96"
STAGE = "#e9e7e2"
PANEL = "#ffffff"
SOFT = "#f3f2ee"
VIDEO = "#2a2926"
LINE = "rgb(30 28 24 / 16%)"
FONT = (
    "'PingFang SC','Hiragino Sans GB','Microsoft YaHei','Noto Sans CJK SC',sans-serif"
)

Box = tuple[float, float, float, float]


def _num(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _tag(name: str, text: str | None = None, /, **attrs: float | str) -> str:
    """一个 SVG 元素；属性名里的下划线换成连字符（stroke_width → stroke-width）。"""
    parts = [name]
    for key, value in attrs.items():
        shown = _num(value) if isinstance(value, float | int) else value
        parts.append(f"{key.rstrip('_').replace('_', '-')}={quoteattr(shown)}")
    head = " ".join(parts)
    return f"<{head}>{escape(text)}</{name}>" if text is not None else f"<{head}/>"


def _path(points: list[tuple[float, float]], close: bool = False) -> str:
    head, *rest = points
    out = f"M{_num(head[0])} {_num(head[1])}"
    out += "".join(f" L{_num(x)} {_num(y)}" for x, y in rest)
    return out + ("Z" if close else "")


def _text_width(text: str, size: float) -> float:
    """估算宽度：中文按一个字宽，其余按半个多字宽。"""
    return sum(size if ord(char) > 0x2E80 else size * 0.55 for char in text)


def _label_candidates(title: str) -> list[str]:
    """完整标题 → 去掉括号说明 → 「·」分段里的关键词。

    例：「镜1 · 开场钩子 · 分镜图」放不下时取「开场钩子」。
    """
    plain = title.split("（")[0].strip()
    parts = [part.strip() for part in plain.split("·") if part.strip()]
    out = [title, plain]
    if len(parts) >= 2:
        out += [parts[1], parts[-1]]
    return [item for index, item in enumerate(out) if item and item not in out[:index]]


def _glyph(kind: str, box: Box) -> str:
    x, y, w, h = box
    cx, cy = x + w / 2, y + h / 2
    unit = max(5.0, min(w, h) * 0.16)
    line: dict[str, float | str] = {
        "fill": "none",
        "stroke": FAINT,
        "stroke_width": 1.2,
    }
    if kind == "video":
        triangle = [
            (cx - unit * 0.55, cy - unit * 0.7),
            (cx + unit * 0.75, cy),
            (cx - unit * 0.55, cy + unit * 0.7),
        ]
        return _tag("path", d=_path(triangle, close=True), fill="#fff", opacity=0.92)
    if kind == "text":
        rows = []
        left, right = x + w * 0.14, x + w * 0.86
        gap = max(4.0, h * 0.13)
        for index, ratio in enumerate((1.0, 0.86, 0.94, 0.58)):
            row_y = y + h * 0.24 + gap * index
            if row_y > y + h - gap * 0.6:
                break
            rows.append(
                _tag(
                    "line",
                    x1=left,
                    y1=row_y,
                    x2=left + (right - left) * ratio,
                    y2=row_y,
                    stroke="#d9d6cf",
                    stroke_width=max(1.5, gap * 0.32),
                    stroke_linecap="round",
                )
            )
        return "".join(rows)
    if kind == "image":
        # 山和太阳：图片占位
        base = cy + unit * 0.6
        hills = [
            (cx - unit, base),
            (cx - unit * 0.25, cy - unit * 0.15),
            (cx + unit * 0.2, cy + unit * 0.25),
            (cx + unit * 0.45, cy + unit * 0.02),
            (cx + unit, base),
        ]
        sun = _tag(
            "circle", cx=cx + unit * 0.55, cy=cy - unit * 0.55, r=unit * 0.28, **line
        )
        return sun + _tag(
            "path", d=_path(hills, close=True), stroke_linejoin="round", **line
        )
    return ""


def _layout(boxes: dict[str, Box]) -> dict[str, Box]:
    """把画布坐标缩放到封面里居中；上边多留一行写标题。"""
    left = min(x for x, _, _, _ in boxes.values())
    top = min(y for _, y, _, _ in boxes.values())
    right = max(x + w for x, _, w, _ in boxes.values())
    bottom = max(y + h for _, y, _, h in boxes.values())
    label_room = 14
    scale = min(
        (WIDTH - PAD * 2) / max(1.0, right - left),
        (HEIGHT - PAD * 2 - label_room) / max(1.0, bottom - top),
    )
    offset_x = (WIDTH - (right - left) * scale) / 2
    offset_y = (HEIGHT - (bottom - top) * scale + label_room) / 2
    return {
        key: (
            offset_x + (x - left) * scale,
            offset_y + (y - top) * scale,
            w * scale,
            h * scale,
        )
        for key, (x, y, w, h) in boxes.items()
    }


def _overlaps(key: str, rect: Box, placed: dict[str, Box]) -> bool:
    lx, ly, lw, lh = rect
    if lx + lw > WIDTH - 4 or ly < 2:
        return True
    return any(
        other != key and lx < ox + ow and ox < lx + lw and ly < oy + oh and oy < ly + lh
        for other, (ox, oy, ow, oh) in placed.items()
    )


def _label(key: str, title: str, box: Box, placed: dict[str, Box]) -> str:
    """标题写在节点上方：放不下或压到别的节点就换短的，都不行就不写。"""
    x, y, w, _ = box
    for label in _label_candidates(title):
        width = _text_width(label, LABEL_SIZE)
        rect = (x, y - LABEL_SIZE - 5, width, LABEL_SIZE + 3)
        if width <= w + 10 and not _overlaps(key, rect, placed):
            return _tag(
                "text", label, x=x + 1, y=y - 4, font_size=LABEL_SIZE, fill=MUTED
            )
    return ""


def _connection(start: Box, end: Box) -> str:
    sx, sy, sw, sh = start
    ex, ey, _, eh = end
    x1, y1, x2, y2 = sx + sw, sy + sh / 2, ex, ey + eh / 2
    bend = max(12.0, (x2 - x1) * 0.5)
    curve = (
        f"M{_num(x1)} {_num(y1)} C{_num(x1 + bend)} {_num(y1)} "
        f"{_num(x2 - bend)} {_num(y2)} {_num(x2)} {_num(y2)}"
    )
    return _tag(
        "path",
        d=curve,
        fill="none",
        stroke=INK,
        stroke_opacity=0.32,
        stroke_width=1.1,
    )


def _node(kind: str, box: Box) -> str:
    x, y, w, h = box
    radius = max(4.0, min(12.0, w * 0.06))
    out = _tag(
        "rect",
        x=x,
        y=y,
        width=w,
        height=h,
        rx=radius,
        fill=VIDEO if kind == "video" else PANEL,
        stroke=LINE,
        stroke_width=1,
    )
    if kind == "image":
        inset = max(3.0, w * 0.06)
        out += _tag(
            "rect",
            x=x + inset,
            y=y + inset,
            width=w - inset * 2,
            height=h - inset * 2,
            rx=max(2.0, radius - 2),
            fill=SOFT,
        )
    return out + _glyph(kind, box)


def template_cover_svg(document: dict[str, Any]) -> str:
    nodes = [
        node
        for node in document.get("nodes") or []
        if isinstance(node, dict)
        and node.get("type") in {"image", "video", "text", "audio"}
    ]
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" '
        f'width="{WIDTH}" height="{HEIGHT}" font-family="{FONT}">',
        '<defs><pattern id="dots" width="14" height="14" '
        'patternUnits="userSpaceOnUse">'
        '<circle cx="1" cy="1" r="0.9" fill="#d3d0c8"/></pattern></defs>',
        _tag("rect", width=WIDTH, height=HEIGHT, fill=STAGE),
        _tag("rect", width=WIDTH, height=HEIGHT, fill="url(#dots)"),
    ]
    if nodes:
        boxes: dict[str, Box] = {}
        for node in nodes:
            position = node.get("position") or {}
            boxes[str(node.get("id"))] = (
                float(position.get("x", 0)),
                float(position.get("y", 0)),
                float(node.get("width") or 240),
                float(node.get("height") or 240),
            )
        placed = _layout(boxes)
        for connection in document.get("connections") or []:
            start = placed.get(str(connection.get("fromNodeId")))
            end = placed.get(str(connection.get("toNodeId")))
            if start and end:
                out.append(_connection(start, end))
        for node in nodes:
            key = str(node.get("id"))
            out.append(_node(str(node.get("type")), placed[key]))
            out.append(_label(key, str(node.get("title") or ""), placed[key], placed))
    out.append("</svg>")
    return "".join(out)
