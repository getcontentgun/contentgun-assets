from io import BytesIO

from PIL import Image

from app.jpeg import as_jpeg


def png_of(image: Image.Image) -> bytes:
    buffer = BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def test_the_picture_keeps_its_size_and_the_colors_of_single_pixels():
    # With colors in half resolution, as Chromium writes a JPEG, both would come out purple.
    red, blue = (255, 0, 0), (0, 0, 255)
    image = Image.new("RGB", (64, 48), red)
    for x in range(1, 64, 2):
        image.paste(blue, (x, 0, x + 1, 48))
    jpeg = Image.open(BytesIO(as_jpeg(png_of(image))))
    assert (jpeg.format, jpeg.mode, jpeg.size) == ("JPEG", "RGB", (64, 48))
    for x, color in ((20, red), (21, blue)):
        for found, wanted in zip(jpeg.getpixel((x, 20)), color, strict=True):
            assert abs(found - wanted) <= 12, (x, jpeg.getpixel((x, 20)))


def test_what_is_transparent_becomes_white():
    image = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    image.paste((0, 0, 0, 128), (16, 0, 32, 32))
    jpeg = Image.open(BytesIO(as_jpeg(png_of(image))))
    assert jpeg.getpixel((4, 4)) == (255, 255, 255)
    assert all(abs(value - 127) <= 3 for value in jpeg.getpixel((26, 16)))
