"""Image conversion: common raster formats, plus HEIC photos, SVG and ICO.

HEIC/HEIF and SVG are read only. SVG is drawn with resvg, everything else goes
through Pillow.
"""

import io
import re
from pathlib import Path
from xml.etree import ElementTree

import pillow_heif
import resvg_py
from PIL import Image, ImageOps

pillow_heif.register_heif_opener()

OUTPUT_FORMATS = {"png", "jpg", "jpeg", "webp", "bmp", "gif", "tiff", "ico"}
INPUT_FORMATS = OUTPUT_FORMATS | {"heic", "heif", "svg"}
PHOTO_FORMATS = INPUT_FORMATS - {"svg", "ico"}  # worth running OCR on

Image.MAX_IMAGE_PIXELS = 40_000_000  # Pillow refuses images over twice this, which would not fit in memory
LOSSY_SOURCES = {"JPEG", "HEIF", "WEBP"}
ICO_SIDE = 256  # the largest an .ico can hold
SVG_SIDES = (1024, 4000)  # px; an SVG has no pixels of its own, so its long side is kept in this range


def open_upright(path) -> Image.Image:
    """Opens an image the way viewers show it: cameras store rotation as a tag that most conversions drop."""
    try:
        img = Image.open(path)
        source = img.format
        img = ImageOps.exif_transpose(img)
    except Image.DecompressionBombError:
        raise ValueError("This image has too many pixels to convert here") from None
    img.format = source
    return img


def convert(src_path: Path, source_ext: str, target: str, out_path: Path) -> None:
    img = _draw_svg(src_path) if source_ext == "svg" else open_upright(src_path)
    save_format = "JPEG" if target in ("jpg", "jpeg") else target.upper()
    options = {}
    if img.info.get("icc_profile") and img.mode != "CMYK":
        options["icc_profile"] = img.info["icc_profile"]

    if img.mode.startswith("I;16"):
        img = img.point(lambda v: v / 256).convert("L")
    if img.mode == "CMYK" and save_format not in ("JPEG", "TIFF"):
        source, img = img.format, img.convert("RGB")
        img.format = source

    if save_format == "JPEG":
        img = _on_white(img)
        options.update(quality=95, subsampling=0)
    elif save_format == "WEBP":
        options.update(quality=95, lossless=img.format not in LOSSY_SOURCES)
    elif save_format == "ICO":
        img = _icon(img)
        options = {"sizes": [(s, s) for s in (16, 32, 48, 64, 128, 256) if s <= img.width] or [img.size]}
    img.save(out_path, format=save_format, **options)


def _on_white(img):
    """JPEG has no transparency, and dropping it would show whatever colour lies underneath, usually black."""
    if img.mode in ("L", "RGB", "CMYK"):
        return img
    rgba = img.convert("RGBA")
    page = Image.new("RGB", img.size, "white")
    page.paste(rgba, mask=rgba.getchannel("A"))
    return page


def _icon(img):
    """Scales to at most 256 px and centres on a transparent square."""
    img = img.convert("RGBA")
    img.thumbnail((ICO_SIDE, ICO_SIDE))
    side = max(img.size)
    square = Image.new("RGBA", (side, side))
    square.paste(img, ((side - img.width) // 2, (side - img.height) // 2))
    return square


def _svg_size(svg: str):
    """(width, height) from the root element. Only the ratio and rough size matter."""
    for _, root in ElementTree.iterparse(io.StringIO(svg), events=("start",)):
        box = re.findall(r"-?[\d.]+(?:e-?\d+)?", root.get("viewBox", ""))
        sizes = [re.match(r"\s*([\d.]+)\s*(?:px|pt|mm|cm|in)?\s*$", root.get(k, "")) for k in ("width", "height")]
        if all(sizes):
            return tuple(float(m[1]) for m in sizes)
        if len(box) == 4:
            return float(box[2]), float(box[3])
        break
    return 1.0, 1.0


def _draw_svg(path: Path) -> Image.Image:
    svg = path.read_text(encoding="utf-8", errors="replace")
    # An SVG can point at files on the server, so only links inside the document and embedded data stay.
    svg = re.sub(r"""((?:xlink:)?href\s*=\s*)(["'])(?!\s*(?:#|data:)).*?\2""", r'\1""', svg, flags=re.S | re.I)
    try:
        width, height = _svg_size(svg)
    except ElementTree.ParseError:
        raise ValueError("This SVG file is not valid") from None
    if width <= 0 or height <= 0 or max(width, height) / min(width, height) > 100:
        raise ValueError("This SVG has unusual dimensions")
    low, high = SVG_SIDES
    scale = min(max(max(width, height), low), high) / max(width, height)
    png = resvg_py.svg_to_bytes(svg_string=svg, width=max(1, round(width * scale)))
    img = Image.open(io.BytesIO(bytes(png)))
    img.load()
    return img
