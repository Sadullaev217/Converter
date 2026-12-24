"""Unit tests for the PDF toolkit engines (pdf_tools.py).

Run:  py -m unittest backend.test_pdf_tools   (from repo root)
      py -m unittest test_pdf_tools            (from backend/)
Needs PyMuPDF (already a project dependency); no network or Flask.
"""

import tempfile
import unittest
import zipfile
from pathlib import Path

import fitz

import pdf_tools


def _make_pdf(path, pages, label="P"):
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page()
        page.insert_text((72, 72), f"{label} page {i + 1}")
    doc.save(str(path))
    doc.close()


class PdfToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pdftools-test-"))
        self.a = self.tmp / "a.pdf"
        self.b = self.tmp / "b.pdf"
        _make_pdf(self.a, 3, "A")
        _make_pdf(self.b, 2, "B")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_merge_concatenates_page_counts(self):
        out = pdf_tools.merge_pdfs([self.a, self.b], self.tmp / "m.pdf")
        with fitz.open(out) as doc:
            self.assertEqual(doc.page_count, 5)

    def test_merge_rejects_single_file(self):
        with self.assertRaises(ValueError):
            pdf_tools.merge_pdfs([self.a], self.tmp / "m.pdf")

    def test_split_per_page(self):
        out = pdf_tools.split_pdf(self.a, self.tmp / "s.zip")
        names = zipfile.ZipFile(out).namelist()
        self.assertEqual(len(names), 3)
        self.assertIn("page_1.pdf", names)

    def test_split_with_ranges(self):
        out = pdf_tools.split_pdf(self.a, self.tmp / "s.zip", ranges=[(1, 2), (3, 3)])
        names = zipfile.ZipFile(out).namelist()
        self.assertEqual(names, ["pages_1-2.pdf", "page_3.pdf"])

    def test_split_clamps_out_of_range(self):
        # end beyond the document is clamped to the last page
        out = pdf_tools.split_pdf(self.a, self.tmp / "s.zip", ranges=[(2, 99)])
        names = zipfile.ZipFile(out).namelist()
        self.assertEqual(names, ["pages_2-3.pdf"])

    def test_split_rejects_all_invalid_ranges(self):
        with self.assertRaises(ValueError):
            pdf_tools.split_pdf(self.a, self.tmp / "s.zip", ranges=[(10, 20)])

    def test_rotate_sets_page_rotation(self):
        out = pdf_tools.rotate_pdf(self.a, self.tmp / "r.pdf", 90)
        with fitz.open(out) as doc:
            self.assertEqual(doc[0].rotation, 90)

    def test_rotate_rejects_non_multiple_of_90(self):
        with self.assertRaises(ValueError):
            pdf_tools.rotate_pdf(self.a, self.tmp / "r.pdf", 45)

    def test_compress_returns_sizes_and_valid_pdf(self):
        merged = pdf_tools.merge_pdfs([self.a, self.b], self.tmp / "m.pdf")
        out, before, after = pdf_tools.compress_pdf(merged, self.tmp / "c.pdf")
        self.assertGreater(before, 0)
        self.assertGreater(after, 0)
        with fitz.open(out) as doc:  # still a readable PDF
            self.assertEqual(doc.page_count, 5)


if __name__ == "__main__":
    unittest.main()
