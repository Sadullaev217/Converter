"""Tests for OCR and for which routes are rate limited.

The OCR tests need Tesseract's English data; they are skipped when it is
missing (typical on a dev machine) and always run in CI.
"""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("RATE_LIMITS", "")

import docx
import fitz

import app as app_module
import ocr
import pdf_tools


def _scan_png(text="Invoice number 4821"):
    with fitz.open() as doc:
        doc.new_page(width=400, height=200).insert_text((30, 90), text, fontsize=26)
        return doc[0].get_pixmap(dpi=200).tobytes("png")


def _scanned_pdf(path, pages=1):
    with fitz.open() as doc:
        for i in range(pages):
            page = doc.new_page(width=400, height=200)
            page.insert_image(page.rect, stream=_scan_png(f"Invoice number {4821 + i}"))
        doc.save(str(path))
    return path


class TempDirTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)


class PdfHandlingTest(TempDirTest):
    def test_scan_is_detected_and_text_pdf_is_not(self):
        self.assertTrue(ocr.is_scanned_pdf(_scanned_pdf(self.tmp / "s.pdf")))
        with fitz.open() as doc:
            doc.new_page().insert_text((72, 72), "a page of real, selectable text")
            doc.save(str(self.tmp / "t.pdf"))
        self.assertFalse(ocr.is_scanned_pdf(self.tmp / "t.pdf"))

    def test_encrypted_pdf_gives_a_readable_error(self):
        with fitz.open() as doc:
            doc.new_page()
            doc.save(str(self.tmp / "e.pdf"), encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
        with self.assertRaisesRegex(ValueError, "password"):
            pdf_tools.rotate_pdf(self.tmp / "e.pdf", self.tmp / "o.pdf", 90)

    def test_compress_shrinks_an_image_heavy_pdf(self):
        noise = fitz.Pixmap(fitz.csRGB, 1200, 1200, os.urandom(1200 * 1200 * 3), False)
        with fitz.open() as doc:
            doc.new_page(width=300, height=300).insert_image((0, 0, 300, 300), pixmap=noise)
            doc.save(str(self.tmp / "big.pdf"))
        out, before, after = pdf_tools.compress_pdf(self.tmp / "big.pdf", self.tmp / "small.pdf")
        self.assertLess(after, before / 2)
        with fitz.open(out) as doc:
            self.assertEqual(len(doc[0].get_images()), 1)


@unittest.skipUnless(ocr.available(), "Tesseract language data not installed; runs in CI")
class OcrTest(TempDirTest):
    def test_pdf_and_image_to_text(self):
        self.assertIn("4821", ocr.pdf_page_texts(_scanned_pdf(self.tmp / "s.pdf"))[0])
        (self.tmp / "i.png").write_bytes(_scan_png())
        self.assertIn("4821", ocr.image_to_text(self.tmp / "i.png"))

    def test_scanned_pdf_becomes_editable_docx_through_the_api(self):
        client = app_module.app.test_client()
        r = client.post("/api/convert", content_type="multipart/form-data", data={
            "file": (io.BytesIO(_scanned_pdf(self.tmp / "s.pdf", 2).read_bytes()), "s.pdf"),
            "target_format": "docx",
        })
        self.assertEqual(r.status_code, 200, r.get_json())
        got = client.get(r.get_json()["download_url"])
        self.addCleanup(got.close)
        text = " ".join(p.text for p in docx.Document(io.BytesIO(got.data)).paragraphs)
        self.assertIn("4821", text)
        self.assertIn("4822", text)

    def test_page_cap(self):
        self.addCleanup(setattr, ocr, "MAX_PAGES", ocr.MAX_PAGES)
        ocr.MAX_PAGES = 1
        with self.assertRaisesRegex(ValueError, "limited to 1"):
            ocr.pdf_page_texts(_scanned_pdf(self.tmp / "s.pdf", 2))


class RateLimitTest(unittest.TestCase):
    """Limits are fixed at import time, so probe them in a fresh interpreter."""

    PROBE = """
import json, app
c = app.app.test_client()
post = lambda ip: c.post("/api/convert", headers={"CF-Connecting-IP": ip}).status_code
print(json.dumps({
    "health": sorted({c.get("/api/formats").status_code for _ in range(30)}),
    "first_ip": [post("1.1.1.1") for _ in range(4)],
    "second_ip": post("2.2.2.2"),
    "body": c.post("/api/convert", headers={"CF-Connecting-IP": "1.1.1.1"}).get_json(),
}))
"""

    def probe(self, **env):
        run = subprocess.run([sys.executable, "-c", self.PROBE], capture_output=True, text=True, timeout=60,
                             cwd=Path(__file__).parent, env={**os.environ, "RATE_LIMITS": "3 per minute", **env})
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def test_health_check_is_never_limited_and_visitors_are_separate(self):
        got = self.probe(RENDER="true")
        self.assertEqual(got["health"], [200])
        self.assertEqual(got["first_ip"], [400, 400, 400, 429])  # 400: no file attached
        self.assertEqual(got["second_ip"], 400)
        self.assertIn("Too many", got["body"]["error"])

    def test_forged_header_is_ignored_off_render(self):
        self.assertEqual(self.probe(RENDER="")["second_ip"], 429)


if __name__ == "__main__":
    unittest.main()
