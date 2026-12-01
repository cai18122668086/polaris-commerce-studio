"""Measured two-rectangle transitions, with no captions in the picture layer."""

import cv2
import numpy as np
from PIL import Image


WIDTH, HEIGHT = 1080, 1920
PANEL_DURATION = 37 / 30
SLIDE_DURATION = 11 / 30

# Rectangle scales measured at 30 fps. Panel edges stay attached to opposing
# corners, so the exposed gap has the geometry of the original movement.
OUTGOING_SCALES = (
    1.000, .999, .998, .997, .995, .992, .988, .984, .978, .973,
    .966, .958, .949, .939, .928, .916, .902, .887, .869, .851,
    .830, .806, .780, .751, .719, .683, .643, .598, .549, .493,
    .432, .368, .302, .234, .166, .101, .043, 0.000,
)
INCOMING_SCALES = (
    .000, .002, .004, .007, .011, .016, .022, .030, .039, .050,
    .064, .079, .096, .115, .137, .160, .174, .189, .216, .246,
    .280, .318, .361, .409, .463, .523, .589, .659, .728, .793,
    .849, .895, .930, .957, .976, .989, .996, 1.000,
)
SLIDE_DISTANCES = (0, .022, .082, .173, .285, .411, .542, .670, .788, .887, .960, 1)


def _sample(knots, phase):
    position = min(1.0, max(0.0, phase)) * (len(knots) - 1)
    start = int(position)
    end = min(start + 1, len(knots) - 1)
    return knots[start] + (knots[end] - knots[start]) * (position - start)


def _canvas(frame):
    height, width = frame.shape[:2]
    if (width, height) == (WIDTH, HEIGHT):
        return frame
    factor = max(WIDTH / width, HEIGHT / height)
    image = cv2.resize(frame, (round(width * factor), round(height * factor)))
    top = (image.shape[0] - HEIGHT) // 2
    left = (image.shape[1] - WIDTH) // 2
    return image[top:top + HEIGHT, left:left + WIDTH]


def _paint(target, frame, width, height, x, y):
    left, right = max(x, 0), min(x + width, WIDTH)
    top, bottom = max(y, 0), min(y + height, HEIGHT)
    if left >= right or top >= bottom:
        return
    if (width, height) != (WIDTH, HEIGHT):
        frame = cv2.resize(frame, (width, height), interpolation=cv2.INTER_LINEAR)
    target[top:bottom, left:right] = frame[top-y:bottom-y, left-x:right-x]


def _image(frame):
    return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))


def split_panels(frame: np.ndarray, phase: float, *, previous: np.ndarray | None = None) -> Image.Image:
    """Scale the lower-left outgoing and upper-right incoming frames over black.

    Pass BGR frames already composed to the template's full framing. Passing a
    previous frame gives the outgoing rectangle its own texture. An arbitrary
    source size is center-covered when used independently.
    """
    outgoing = _canvas(previous if previous is not None else frame)
    incoming = _canvas(frame)
    if phase <= 0:
        return _image(outgoing)
    if phase >= 1:
        return _image(incoming)

    result = np.zeros_like(incoming)
    scale = _sample(OUTGOING_SCALES, phase)
    width, height = round(WIDTH * scale), round(HEIGHT * scale)
    _paint(result, outgoing, width, height, 0, HEIGHT - height)
    scale = _sample(INCOMING_SCALES, phase)
    width, height = round(WIDTH * scale), round(HEIGHT * scale)
    _paint(result, incoming, width, height, WIDTH - width, 0)
    return _image(result)


def slide_panels(
    frame: np.ndarray,
    phase: float,
    *,
    previous: np.ndarray | None = None,
    zoom: float = 1.0,
) -> Image.Image:
    """Push a continuous seam leftward, using the reference ease-in/out curve."""
    outgoing = _canvas(previous if previous is not None else frame)
    incoming = _canvas(frame)
    zoom = max(1.0, zoom)
    width, height = round(WIDTH * zoom), round(HEIGHT * zoom)
    x, y = (WIDTH - width) // 2, (HEIGHT - height) // 2
    travel = round(width * _sample(SLIDE_DISTANCES, phase))
    result = np.empty_like(incoming)
    _paint(result, outgoing, width, height, x - travel, y)
    _paint(result, incoming, width, height, x + width - travel, y)
    return _image(result)
