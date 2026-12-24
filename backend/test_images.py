"""Tests for images.py. Run from backend/:  py -m unittest test_images"""

import io
import tempfile
import unittest
from pathlib import Path

import pillow_heif
from PIL import Image

import images

SVG = '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" {attrs}>{body}</svg>'


class ImagesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def convert(self, data, source, target):
        src, out = self.tmp / f"in.{source}", self.tmp / f"out.{target}"
        if isinstance(data, Image.Image):
            data.save(src)
        else:
            src.write_bytes(data.encode() if isinstance(data, str) else data)
        images.convert(src, source, target, out)
        with Image.open(out) as img:
            img.load()
            return img

    def test_heic_photo_becomes_jpg(self):
        photo = io.BytesIO()
        pillow_heif.from_pillow(Image.new("RGB", (64, 48), (200, 30, 30))).save(photo)
        img = self.convert(photo.getvalue(), "heic", "jpg")
        self.assertEqual((img.format, img.size), ("JPEG", (64, 48)))
        self.assertGreater(img.getpixel((5, 5))[0], 180)

    def test_sideways_photo_is_turned_upright(self):
        exif = Image.Exif()
        exif[0x0112] = 6  # stored rotated by 90 degrees
        buf = io.BytesIO()
        Image.new("RGB", (60, 40)).save(buf, "JPEG", exif=exif)
        img = self.convert(buf.getvalue(), "jpg", "png")
        self.assertEqual(img.size, (40, 60))
        self.assertNotIn(0x0112, img.getexif())

    def test_transparent_areas_turn_white_in_jpg(self):
        for mode in ("RGBA", "LA", "P"):
            source = Image.new("RGBA", (20, 20), (0, 0, 0, 0)).convert(mode)
            if mode == "P":
                source.info["transparency"] = source.getpixel((0, 0))
            buf = io.BytesIO()
            source.save(buf, "PNG")
            img = self.convert(buf.getvalue(), "png", "jpg")
            self.assertGreater(min(img.convert("RGB").getpixel((10, 10))), 250, mode)

    def test_png_to_webp_loses_nothing(self):
        noise = Image.effect_noise((40, 40), 90).convert("RGB")
        self.assertEqual(self.convert(noise, "png", "webp").convert("RGB").tobytes(), noise.tobytes())

    def test_unusual_modes_convert(self):
        for mode, source, target in (("CMYK", "tiff", "png"), ("I;16", "png", "jpg"), ("1", "png", "jpg"), ("RGBA", "png", "gif"), ("RGBA", "png", "bmp")):
            self.assertEqual(self.convert(Image.new(mode, (10, 10)), source, target).size, (10, 10), mode)

    def test_ico_is_square_and_at_most_256(self):
        img = self.convert(Image.new("RGB", (600, 300), "red"), "png", "ico")
        self.assertEqual((img.format, img.size), ("ICO", (256, 256)))
        self.assertEqual(img.convert("RGBA").getpixel((128, 2))[3], 0)
        self.assertEqual(self.convert(Image.new("RGB", (10, 10)), "png", "ico").size, (10, 10))

    def test_svg_is_drawn_sharp_with_its_proportions(self):
        body = '<rect width="24" height="12" fill="#00f"/>'
        for attrs in ('width="24" height="12"', 'viewBox="0 0 24 12"', 'width="100%" viewBox="0 0 24 12"'):
            img = self.convert(SVG.format(attrs=attrs, body=body), "svg", "png")
            self.assertEqual(img.size, (1024, 512), attrs)
            self.assertEqual(img.convert("RGB").getpixel((500, 250)), (0, 0, 255))

    def test_huge_svg_is_capped(self):
        img = self.convert(SVG.format(attrs='width="900000" height="450000"', body=""), "svg", "png")
        self.assertEqual(img.size, (4000, 2000))

    def test_svg_cannot_read_files_on_the_server(self):
        secret = self.tmp / "secret.png"
        Image.new("RGB", (10, 10), "red").save(secret)
        for link in (f'href="{secret.as_posix()}"', f"xlink:href='{secret.as_uri()}'", 'href="secret.png"'):
            body = f'<image {link} width="10" height="10"/>'
            img = self.convert(SVG.format(attrs='width="10" height="10"', body=body), "svg", "png")
            self.assertEqual(img.convert("RGBA").getextrema()[3], (0, 0), link)

    def test_embedded_picture_in_svg_is_kept(self):
        import base64
        buf = io.BytesIO()
        Image.new("RGB", (10, 10), "red").save(buf, "PNG")
        body = f'<image href="data:image/png;base64,{base64.b64encode(buf.getvalue()).decode()}" width="10" height="10"/>'
        img = self.convert(SVG.format(attrs='width="10" height="10"', body=body), "svg", "png")
        self.assertEqual(img.convert("RGB").getpixel((500, 500)), (255, 0, 0))

    def test_unusable_files_give_a_readable_error(self):
        with self.assertRaisesRegex(ValueError, "not valid"):
            self.convert("<svg", "svg", "png")
        self.addCleanup(setattr, Image, "MAX_IMAGE_PIXELS", Image.MAX_IMAGE_PIXELS)
        Image.MAX_IMAGE_PIXELS = 100
        with self.assertRaisesRegex(ValueError, "too many pixels"):
            self.convert(Image.new("RGB", (50, 50)), "png", "jpg")


if __name__ == "__main__":
    unittest.main()
