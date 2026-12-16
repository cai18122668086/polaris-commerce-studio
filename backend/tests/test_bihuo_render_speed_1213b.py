"""12-13 afternoon: workers composite render_layers frames; paper-suite fast path."""

import importlib.util
import sys
import textwrap

import numpy as np
import pytest
from PIL import Image, ImageFilter

from app.bihuo_suite import paper_fast
from app.bihuo_suite import parallel_frames as pf


def _load(tmp_path, name, body):
    path = tmp_path / f"{name}.py"
    path.write_text(textwrap.dedent(body))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


CORE = """
def render_mp4(cfg, out):
    for n in range(cfg["frames"]):
        roles, meta = render_layers(cfg, n); rgb = composite(roles); out.append(rgb)
"""

RUNTIME = """
from PIL import Image
import {core} as core
def render_layers(cfg, n):
    a = Image.new("RGBA", (64, 64), (n, 10, 20, 255))
    b = Image.new("RGBA", (64, 64), (200, 0, 0, 0))
    b.paste((200, 0, 0, 128), (8, 8, 40, 40))
    return {{"a": a, "b": b}}, {{"frame": n}}
def _compose(roles):
    out = Image.new("RGBA", (64, 64))
    for v in roles.values():
        out.alpha_composite(v)
    return out.convert("RGB")
composite = _compose
"""

CALL_TIME = """
def render_mp4(cfg, out):
    core.render_layers = render_layers; core.composite = composite
    return core.render_mp4(cfg, out)
"""

IMPORT_TIME = """
core.render_layers = render_layers; core.composite = _compose
def render_mp4(cfg, out): return core.render_mp4(cfg, out)
"""


def _suite(tmp_path, wiring):
    core = "speed_core_" + wiring
    _load(tmp_path, core, CORE)
    tail = CALL_TIME if wiring == "call" else IMPORT_TIME
    return _load(tmp_path, "speed_runtime_" + wiring, RUNTIME.format(core=core) + tail)


@pytest.mark.parametrize("wiring", ["call", "import"])
def test_compositor_is_the_one_the_encode_loop_uses(tmp_path, wiring):
    runtime = _suite(tmp_path, wiring)
    found = pf.compositor(runtime)
    assert found is not None
    assert found[0] is runtime._compose


def test_a_worker_composited_frame_comes_back_unchanged(tmp_path):
    runtime = _suite(tmp_path, "call")
    roles, _ = runtime.render_layers({}, 7)
    real = runtime._compose(roles)
    sent = pf.Composited(frame=real.convert("RGBA"))
    # The parent pass-through, and a plain stack if it were ever bypassed.
    assert sent["frame"].convert("RGB").tobytes() == real.tobytes()
    assert runtime._compose(sent).tobytes() == real.tobytes()


def test_no_compositor_without_the_layer_loop(tmp_path):
    module = _load(tmp_path, "speed_plain", "def render_frame(cfg, n): return None\n")
    assert pf.compositor(module) is None


def test_quarter_blur_is_close_to_the_full_blur():
    rng = np.random.default_rng(3)
    low = rng.integers(0, 255, (48, 27, 3), np.uint8)
    image = Image.fromarray(low).resize((1080, 1920), Image.Resampling.BICUBIC)
    full = np.asarray(image.filter(ImageFilter.GaussianBlur(64)), np.int16)
    fast = np.asarray(paper_fast.quarter_blur(image, 64), np.int16)
    assert float(np.abs(full - fast).mean()) < 2.0


def test_paper_fast_only_for_the_paper_suite(monkeypatch):
    class Primitives:
        title = caption = out = staticmethod(lambda *a: None)

    class Module:
        F = Primitives

    assert paper_fast.enabled({"template_id": "bihuo-10-v1"}, Module)
    assert not paper_fast.enabled({"template_id": "bihuo-33-v1"}, Module)
    monkeypatch.setenv("POLARIS_BIHUO_PAPER_FAST", "off")
    assert not paper_fast.enabled({"template_id": "bihuo-10-v1"}, Module)
