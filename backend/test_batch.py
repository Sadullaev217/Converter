"""Tests for POST /api/convert/batch, using Flask's test client.

Run from backend/:  py -m unittest test_batch
"""

import io
import os
import unittest
import zipfile

os.environ["RATE_LIMITS"] = ""  # the suite makes more requests than the per-minute limit

import fitz
from PIL import Image

import app as app_module


def _image(fmt="PNG"):
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 30, 30)).save(buf, fmt)
    return buf.getvalue()


def _pdf(pages=2):
    doc = fitz.open()
    for i in range(pages):
        doc.new_page().insert_text((72, 72), f"page {i + 1}")
    data = doc.tobytes()
    doc.close()
    return data


class BatchTest(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()

    def post(self, files, target):
        data = {"files": [(io.BytesIO(body), name) for name, body in files]}
        if target is not None:
            data["target_format"] = target
        return self.client.post("/api/convert/batch", data=data, content_type="multipart/form-data")

    def open_zip(self, response):
        got = self.client.get(response.get_json()["download_url"])
        self.addCleanup(got.close)
        return zipfile.ZipFile(io.BytesIO(got.data))

    def test_converts_every_file_into_one_zip(self):
        r = self.post([("a.png", _image()), ("b.png", _image())], "jpg")
        self.assertEqual(r.status_code, 200)
        z = self.open_zip(r)
        self.assertEqual(sorted(z.namelist()), ["a.jpg", "b.jpg"])
        self.assertEqual(Image.open(io.BytesIO(z.read("a.jpg"))).format, "JPEG")

    def test_duplicate_names_are_both_kept(self):
        r = self.post([("my.pic.png", _image()), ("my.pic.png", _image())], "jpg")
        self.assertEqual(sorted(self.open_zip(r).namelist()), ["my.pic.jpg", "my.pic_2.jpg"])

    def test_pdf_to_png_keeps_the_zip_suffix(self):
        r = self.post([("doc.pdf", _pdf())], "png")
        z = self.open_zip(r)
        self.assertEqual(z.namelist(), ["doc.zip"])
        inner = zipfile.ZipFile(io.BytesIO(z.read("doc.zip")))
        self.assertEqual(inner.namelist(), ["page_1.png", "page_2.png"])

    def test_one_bad_file_does_not_fail_the_batch(self):
        r = self.post([("ok.png", _image()), ("broken.png", b"not an image")], "jpg")
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.get_json()["converted"], r.get_json()["failed"]), (1, 1))
        z = self.open_zip(r)
        self.assertIn("broken.png", z.read("_errors.txt").decode())

    def test_all_files_failing_returns_400(self):
        r = self.post([("x.png", b"junk")], "jpg")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(len(r.get_json()["details"]), 1)

    def test_path_in_filename_cannot_escape_the_zip(self):
        r = self.post([("../../evil.png", _image())], "jpg")
        self.assertEqual(self.open_zip(r).namelist(), ["evil.jpg"])

    def test_errors_do_not_reveal_server_paths(self):
        uploads = str(app_module.UPLOAD_DIR.name)
        for url, name in (("/api/convert", "x.png"), ("/api/convert", "x.docx"), ("/api/pdf/rotate", "x.pdf")):
            r = self.client.post(
                url,
                data={"file": (io.BytesIO(b"junk"), name), "target_format": "jpg" if name == "x.png" else "txt"},
                content_type="multipart/form-data",
            )
            self.assertEqual(r.status_code, 422, url)
            self.assertNotIn(uploads, r.get_json()["error"])
        self.assertNotIn(uploads, " ".join(self.post([("x.png", b"junk")], "jpg").get_json()["details"]))

    def test_missing_files_or_target_returns_400(self):
        self.assertEqual(self.post([], "jpg").status_code, 400)
        self.assertEqual(self.post([("a.png", _image())], None).status_code, 400)

    def test_single_convert_still_works_after_refactor(self):
        r = self.client.post(
            "/api/convert",
            data={"file": (io.BytesIO(_image()), "a.png"), "target_format": "jpg"},
            content_type="multipart/form-data",
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["method"], "builtin")


if __name__ == "__main__":
    unittest.main()
