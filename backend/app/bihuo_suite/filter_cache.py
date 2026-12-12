"""Render-local reuse of PIL neighbourhood filters on identical pixels.

Native caption painters dilate and blur a full-canvas mask on every frame
although the mask only changes when the caption does (12-12: 0.45 s of a
1.0 s bihuo-15 frame). A filter is a pure function of its input pixels and
its parameters, so an input with the same mode, size and bytes gets the same
output again. Every result handed out is a copy, so callers that change it
(``putalpha`` after a blur) cannot alter another frame.
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from PIL import Image, ImageFilter

VERSION = "pil-filter-cache/1"
# Neighbourhood filters whose output depends only on the pixels and on the
# parameters stored on the filter object.
ELIGIBLE = (
    ImageFilter.RankFilter,  # MaxFilter, MinFilter, MedianFilter
    ImageFilter.GaussianBlur,
    ImageFilter.BoxBlur,
)
MODES = {"L", "LA", "RGB", "RGBA"}
MIN_PIXELS = 128 * 128


def _parameters(selected: Any) -> tuple | None:
    values = []
    for name, value in sorted(vars(selected).items()):
        if isinstance(value, (list, tuple)):
            value = tuple(value)
        if not isinstance(value, (int, float, str, tuple)):
            return None
        values.append((name, value))
    return (type(selected).__module__, type(selected).__qualname__, tuple(values))


class FilterCache:
    def __init__(self, max_bytes: int = 64 * 1024 * 1024) -> None:
        self.max_bytes = max_bytes
        self.bytes = 0
        self.hits = 0
        self.misses = 0
        self.items: OrderedDict[Any, tuple[Image.Image, int]] = OrderedDict()

    def filter(self, original: Any, image: Image.Image, selected: Any) -> Any:
        chosen = selected() if callable(selected) else selected
        if (
            not isinstance(chosen, ELIGIBLE)
            or image.mode not in MODES
            or image.width * image.height < MIN_PIXELS
        ):
            return original(image, selected)
        parameters = _parameters(chosen)
        if parameters is None:
            return original(image, selected)
        data = image.tobytes()
        key = (
            image.mode,
            image.size,
            parameters,
            hashlib.blake2b(data, digest_size=20).digest(),
            len(data),
        )
        if key in self.items:
            value, size = self.items.pop(key)
            self.items[key] = (value, size)
            self.hits += 1
            return value.copy()
        self.misses += 1
        value = original(image, chosen)
        size = value.width * value.height * len(value.getbands())
        if size <= self.max_bytes // 4:
            self.items[key] = (value.copy(), size)
            self.bytes += size
            while self.bytes > self.max_bytes and self.items:
                _, (_, dropped) = self.items.popitem(last=False)
                self.bytes -= dropped
        return value

    def receipt(self) -> dict[str, Any]:
        return {"version": VERSION, "hits": self.hits, "misses": self.misses}


@contextmanager
def execution() -> Iterator[FilterCache]:
    """Serve ``Image.Image.filter`` from the cache for this render process."""
    original = Image.Image.filter
    cache = FilterCache()

    def filter(self: Image.Image, selected: Any) -> Any:  # noqa: A001
        return cache.filter(original, self, selected)

    filter.__doc__ = original.__doc__
    Image.Image.filter = filter  # type: ignore[method-assign,assignment]
    try:
        yield cache
    finally:
        Image.Image.filter = original  # type: ignore[method-assign]
