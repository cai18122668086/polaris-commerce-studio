"""12-12: full-canvas caption filters are reused only for identical pixels."""

from PIL import Image, ImageDraw, ImageFilter

from app.bihuo_suite import filter_cache


def mask(text_x: int) -> Image.Image:
    image = Image.new("L", (400, 300))
    ImageDraw.Draw(image).rectangle((text_x, 120, text_x + 90, 160), fill=255)
    return image


def test_cached_filters_are_the_same_pixels_and_safe_to_change():
    plain = [
        mask(x).filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(2))
        for x in (40, 40, 41, 40)
    ]
    with filter_cache.execution() as cache:
        got = []
        for x in (40, 40, 41, 40):
            image = mask(x).filter(ImageFilter.MaxFilter(5))
            image = image.filter(ImageFilter.GaussianBlur(2))
            got.append(image.tobytes())
            image.paste(0, (0, 0, 400, 300))  # a caller changing its result
    assert got == [image.tobytes() for image in plain]
    assert (cache.hits, cache.misses) == (4, 4)


def test_other_filters_and_small_images_are_not_cached():
    small = Image.new("L", (32, 32), 9)
    with filter_cache.execution() as cache:
        mask(10).filter(ImageFilter.SHARPEN)
        small.filter(ImageFilter.MaxFilter(3))
        small.filter(ImageFilter.MaxFilter(3))
    assert (cache.hits, cache.misses) == (0, 0)


def test_the_original_filter_is_restored():
    original = Image.Image.filter
    with filter_cache.execution():
        assert Image.Image.filter is not original
    assert Image.Image.filter is original
