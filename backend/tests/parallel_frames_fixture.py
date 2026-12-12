"""A pure stand-in runtime for the parallel frame tests (loaded by workers)."""

import os

from PIL import Image


def render_frame(cfg, n):
    if cfg.get("die_at") == n and os.environ.get("POLARIS_BIHUO_WORKER"):
        os._exit(9)  # a worker killed mid-render (out of memory)
    if cfg.get("fail_at") == n:
        raise ValueError("fixture frame refused")
    rgb = Image.new("RGB", (8, 8), (n % 256, (n * 7) % 256, cfg.get("blue", 3)))
    card = Image.new("RGBA", (8, 8), (0, 0, n % 256, 128))
    return rgb, {"card": card}, {"n": n}
