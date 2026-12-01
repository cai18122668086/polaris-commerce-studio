from pathlib import Path

import numpy as np
from PIL import Image

from app.bihuo_suite.kaipai.render import FPS, RECIPES, MaterialScene, Portrait


def test_kaipai_materials_use_their_own_scene(tmp_path: Path) -> None:
    width, height = 180, 320
    narrator_rgb = (0, 255, 255)
    material_rgb = (255, 0, 0)
    narrator = np.full((height, width, 3), narrator_rgb[::-1], dtype=np.uint8)
    asset = tmp_path / "material.png"
    Image.new("RGB", (80, 100), material_rgb).save(asset)
    slot = {"path": str(asset), "kind": "image", "start_frame": 1, "end_frame": 3}
    portrait = Portrait(width, height)
    for style, recipe in RECIPES.items():
        scene = MaterialScene([slot], portrait, FPS, "ffmpeg", recipe["material_scene"])
        assert scene.frame(narrator, 0, 0.30) is None
        assert bool(scene.present) == (style in {3, 6, 7})
        for frame in (1, 2):
            image = scene.frame(narrator, frame, 0.30)
            assert image is not None
            pixels = np.asarray(image)[:, :, :3]
            media_mask = (pixels == material_rgb).all(axis=2)
            narrator_mask = (pixels == narrator_rgb).all(axis=2)
            x0, y0 = scene.x, scene.y
            media_width, media_height = scene.size
            assert media_mask[y0 : y0 + media_height, x0 : x0 + media_width].any()
            media_region = np.s_[y0 : y0 + media_height, x0 : x0 + media_width]
            assert not narrator_mask[media_region].any()
            if scene.present is not None:
                x0, y0, x1, y1 = scene.present
                assert narrator_mask[y0:y1, x0:x1].any()
                assert not media_mask[y0:y1, x0:x1].any()
                narrator_mask[y0:y1, x0:x1] = False
            assert not narrator_mask.any()
        assert scene.frame(narrator, 3, 0.30) is None
