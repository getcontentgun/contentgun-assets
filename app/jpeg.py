from io import BytesIO

from PIL import Image

QUALITY = 95


def as_jpeg(png: bytes) -> bytes:
    """A PNG as a JPEG of the same size, white where it is transparent. subsampling=0 keeps the
    colors in full resolution, or colored text blurs at its edges."""
    with Image.open(BytesIO(png), formats=["PNG"]) as image:
        picture = image.convert("RGBA")
    page = Image.new("RGBA", picture.size, "white")
    page.alpha_composite(picture)
    buffer = BytesIO()
    page.convert("RGB").save(buffer, "JPEG", quality=QUALITY, subsampling=0)
    return buffer.getvalue()
