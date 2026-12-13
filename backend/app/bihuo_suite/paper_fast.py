"""Faster drawing for the paper suite (bihuo-10), outside its frozen bundle.

12-13 (user: five minutes per video; lower precision approved): bihuo-10 drew
0.62 s per frame on one core. Measured on a 93 s video, the time went to

* the title, redrawn with two cubic perspective warps on every frame although
  it only changes while it enters (0.4 s) and fades (at ``title_end``);
* the caption, redrawn on every frame although it only changes per cue and
  while the cue scales in;
* a full-frame radius-64 blur of the source behind the opening window (every
  frame until ``title_end``), and full-frame LANCZOS resizes of the presenter.

The title and caption are memoised on exactly the values they depend on
(identical pixels). The large blur runs at quarter size and the large opaque
resizes run bilinear (cv2): visually the same, not bit-identical.
POLARIS_BIHUO_PAPER_FAST=off turns it all off.
"""

from __future__ import annotations

import os
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

VERSION = "paper-fast/1"
TEMPLATES = {"bihuo-10-v1"}
BIG_PIXELS = 1_000_000
BIG_BLUR = 32  # PIL GaussianBlur radius (standard deviation) from which to shrink
SHRINK = 4
MEMO = 8


class Stats:
    def __init__(self) -> None:
        self.title_hits = 0
        self.caption_hits = 0
        self.blurs = 0
        self.resizes = 0

    def receipt(self) -> dict[str, Any]:
        return {"version": VERSION, **vars(self)}


def enabled(payload: dict[str, Any], module: Any) -> bool:
    primitives = vars(module).get("F")
    return (
        os.environ.get("POLARIS_BIHUO_PAPER_FAST") != "off"
        and payload.get("template_id") in TEMPLATES
        and all(
            callable(getattr(primitives, k, None)) for k in ("title", "caption", "out")
        )
    )


def _memo() -> OrderedDict[Any, Any]:
    return OrderedDict()


def _remember(store: OrderedDict[Any, Any], key: Any, value: Any) -> Any:
    store[key] = value
    while len(store) > MEMO:
        store.popitem(last=False)
    return value


def quarter_blur(image: Any, radius: float) -> Any:
    import cv2
    import numpy as np
    from PIL import Image

    w, h = image.size
    small = cv2.resize(
        np.asarray(image), (w // SHRINK, h // SHRINK), interpolation=cv2.INTER_AREA
    )
    small = cv2.GaussianBlur(small, (0, 0), radius / SHRINK)
    return Image.fromarray(
        cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR), image.mode
    )


def _opaque(image: Any) -> bool:
    if image.mode == "RGB":
        return True
    return image.mode == "RGBA" and image.getchannel("A").getextrema() == (255, 255)


@contextmanager
def execution(module: Any, payload: dict[str, Any]) -> Iterator[Stats | None]:
    if not enabled(payload, module):
        yield None
        return
    import cv2
    import numpy as np
    from PIL import Image, ImageFilter

    primitives = vars(module)["F"]
    title, caption, out = primitives.title, primitives.caption, primitives.out
    stats = Stats()
    titles = _memo()
    captions = _memo()

    def fast_title(t: float, cfg: dict[str, Any]) -> Any:
        n = t * 25
        at = cfg["title_end"]
        q = 1 - out(at - 0.24, at, t)
        enter = 1 if n == 0 and cfg.get("warm") else out(0.04, 0.40, t)
        key = (id(cfg), q <= 0, q, enter)
        if key in titles:
            stats.title_hits += 1
            return titles[key]
        return _remember(titles, key, title(t, cfg))

    def fast_caption(t: float, cfg: dict[str, Any]) -> Any:
        if cfg.get("warm") and t == 0:
            return caption(t, cfg)
        cue = next(
            (
                (i, c)
                for i, c in enumerate(cfg["captions"])
                if c["time"][0] <= t < c["time"][1]
            ),
            None,
        )
        if cue is None:
            key: Any = (id(cfg), None)
        else:
            a = cue[1]["time"][0]
            key = (id(cfg), cue[0], out(a - 0.04, a + 0.28, t))
        if key in captions:
            stats.caption_hits += 1
            return captions[key]
        return _remember(captions, key, caption(t, cfg))

    filter_, resize = Image.Image.filter, Image.Image.resize

    def fast_filter(self: Any, selected: Any) -> Any:
        chosen = selected() if callable(selected) else selected
        if (
            isinstance(chosen, ImageFilter.GaussianBlur)
            and isinstance(chosen.radius, (int, float))
            and chosen.radius >= BIG_BLUR
            and self.mode in {"L", "RGB", "RGBA"}
            and self.width * self.height >= BIG_PIXELS
        ):
            stats.blurs += 1
            return quarter_blur(self, float(chosen.radius))
        return filter_(self, selected)

    slow = {Image.Resampling.LANCZOS, Image.Resampling.BICUBIC}

    def fast_resize(
        self: Any, size: Any, resample: Any = None, *args: Any, **kw: Any
    ) -> Any:
        target = tuple(size)
        if (
            resample in slow
            and not args
            and not kw
            and max(self.width * self.height, target[0] * target[1]) >= BIG_PIXELS
            and target != self.size
            and _opaque(self)
        ):
            stats.resizes += 1
            shrink = target[0] * target[1] < self.width * self.height
            return Image.fromarray(
                cv2.resize(
                    np.asarray(self),
                    target,
                    interpolation=cv2.INTER_AREA if shrink else cv2.INTER_LINEAR,
                ),
                self.mode,
            )
        return resize(self, size, resample, *args, **kw)

    primitives.title, primitives.caption = fast_title, fast_caption
    Image.Image.filter = fast_filter  # type: ignore[method-assign,assignment]
    Image.Image.resize = fast_resize  # type: ignore[method-assign]
    try:
        yield stats
    finally:
        primitives.title, primitives.caption = title, caption
        Image.Image.filter = filter_  # type: ignore[method-assign]
        Image.Image.resize = resize  # type: ignore[method-assign]
