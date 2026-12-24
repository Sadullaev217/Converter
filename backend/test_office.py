"""Tests for office.py. Run from backend/:  py -m unittest test_office

Converting to PDF needs LibreOffice; those tests are skipped without it and
always run in CI.
"""

import http.server
import io
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import docx
import fitz
import openpyxl
from pptx import Presentation

import office


class TempDirTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)


class ExcelTest(TempDirTest):
    def sheets(self, *tables):
        document = docx.Document()
        for title, rows in tables:
            document.add_heading(title, 1)
            table = document.add_table(len(rows), len(rows[0]))
            for r, row in enumerate(rows):
                for c, text in enumerate(row):
                    table.cell(r, c).text = text
        document.save(self.tmp / "in.docx")
        office.tables_to_xlsx(self.tmp / "in.docx", self.tmp / "out.xlsx")
        return openpyxl.load_workbook(self.tmp / "out.xlsx")

    def test_each_table_gets_a_sheet_named_after_its_heading(self):
        rows = [["A", "B"], ["x", "y"]]
        book = self.sheets(("Prices", rows), ("Prices", rows), ("Q1/Q2: a very long heading that does not fit", rows))
        self.assertEqual(book.sheetnames[:2], ["Prices", "Prices 2"])
        self.assertEqual(book.sheetnames[2], "Q1 Q2 a very long heading that")
        self.assertEqual([c.value for c in book["Prices"][2]], ["x", "y"])

    def test_numbers_are_numbers_and_keep_their_look(self):
        texts = ["42", "1.50", "1,234,567", "-0.5", "007", "2 GB", "1.2.3", "12345678901234567890"]
        sheet = self.sheets(("T", [["Value", "Kind"]] + [[t, "k"] for t in texts])).active
        got = [(sheet.cell(i, 1).value, sheet.cell(i, 1).number_format) for i in range(2, 10)]
        self.assertEqual(got[:4], [(42, "0"), (1.5, "0.00"), (1234567, "#,##0"), (-0.5, "0.0")])
        self.assertEqual([value for value, _ in got[4:]], texts[4:])

    def test_text_that_looks_like_a_formula_stays_text(self):
        sheet = self.sheets(("T", [["A", "B"], ['=HYPERLINK("http://evil")', "x"]])).active
        self.assertEqual(sheet["A2"].data_type, "s")

    def test_document_without_tables_is_explained(self):
        with self.assertRaisesRegex(ValueError, "No tables"):
            self.sheets()


class PowerPointTest(TempDirTest):
    def slides(self, *draw):
        with fitz.open() as pdf:
            for one in draw:
                one(pdf.new_page(width=720, height=405))
            pdf.save(self.tmp / "in.pdf")
        office.pdf_to_pptx(self.tmp / "in.pdf", self.tmp / "out.pptx")
        return Presentation(str(self.tmp / "out.pptx"))

    def test_text_is_editable_and_keeps_its_place_and_look(self):
        deck = self.slides(lambda p: p.insert_text((100, 200), "Quarterly results", fontname="hebo", fontsize=32, color=(1, 0, 0)))
        self.assertEqual((deck.slide_width.pt, deck.slide_height.pt), (720, 405))
        [box] = deck.slides[0].shapes
        [run] = box.text_frame.paragraphs[0].runs
        self.assertEqual((run.text, run.font.name, run.font.size.pt, run.font.bold), ("Quarterly results", "Arial", 32, True))
        self.assertEqual(str(run.font.color.rgb), "FF0000")
        self.assertAlmostEqual(box.left.pt, 100, delta=3)
        self.assertAlmostEqual(box.top.pt + 0.93 * 32, 200, delta=1)

    def test_lines_of_a_paragraph_share_one_box(self):
        deck = self.slides(lambda p: p.insert_text((100, 100), ["First line", "second line", "third line"], fontsize=20))
        [box] = deck.slides[0].shapes
        self.assertEqual(box.text_frame.text, "First line\vsecond line\vthird line")

    def test_bullet_and_its_text_keep_their_distance(self):
        def draw(page):
            page.insert_text((100, 100), "-", fontsize=20)
            page.insert_text((130, 100), ["Item that wraps", "onto a second line"], fontsize=20)
        marker, item = self.slides(draw).slides[0].shapes
        self.assertEqual((marker.text_frame.text, item.text_frame.text), ("-", "Item that wraps\vonto a second line"))
        self.assertAlmostEqual(item.left.pt, 130, delta=2)

    def test_background_keeps_shapes_but_not_the_text(self):
        def draw(page):
            page.draw_rect((0, 0, 720, 405), color=(0, 0, 0.5), fill=(0, 0, 0.5))
            page.insert_text((100, 200), "On blue", fontsize=60, color=(1, 1, 1))
        picture, box = self.slides(draw).slides[0].shapes
        self.assertEqual(box.text_frame.text, "On blue")
        from PIL import Image
        colours = Image.open(io.BytesIO(picture.image.blob)).convert("RGB").getcolors()
        self.assertEqual(len(colours), 1, "the white text must not be left on the picture")

    def test_every_page_becomes_a_slide_even_when_sizes_differ(self):
        with fitz.open() as pdf:
            pdf.new_page(width=720, height=405).insert_text((50, 50), "one")
            pdf.new_page(width=405, height=720).insert_text((50, 50), "two")
            pdf.save(self.tmp / "in.pdf")
        office.pdf_to_pptx(self.tmp / "in.pdf", self.tmp / "out.pptx")
        slides = Presentation(str(self.tmp / "out.pptx")).slides
        self.assertEqual([s.shapes[0].text_frame.text for s in slides], ["one", "two"])
        self.assertGreater(slides[1].shapes[0].left.pt, 200)


class WrongFilesTest(TempDirTest):
    def test_files_that_are_not_what_they_claim_are_refused(self):
        (self.tmp / "junk.docx").write_text("junk")
        docx.Document().save(self.tmp / "word.docx")
        (self.tmp / "word.docx").rename(self.tmp / "word.xlsx")
        for name in ("junk.docx", "word.xlsx"):
            with self.assertRaisesRegex(ValueError, "not really of this type"):
                office.to_pdf(self.tmp / name, self.tmp / "out.pdf")

    def test_document_that_unpacks_to_a_huge_size_is_refused(self):
        with zipfile.ZipFile(self.tmp / "bomb.docx", "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("word/document.xml", b"0" * 2_000_000)
        with mock.patch.object(office, "MAX_UNPACKED_BYTES", 1_000_000), self.assertRaisesRegex(ValueError, "too large"):
            office.to_pdf(self.tmp / "bomb.docx", self.tmp / "out.pdf")


class TimeoutTest(TempDirTest):
    def test_a_program_that_hangs_is_stopped_with_everything_it_started(self):
        child = "import sys, time; open(sys.argv[1], 'w').close(); time.sleep(3); open(sys.argv[2], 'w').close()"
        parent = "import subprocess, sys; subprocess.run([sys.executable, '-c', *sys.argv[1:]])"
        started, survived = self.tmp / "started", self.tmp / "survived"
        with mock.patch.object(office, "TIMEOUT_SECONDS", 1.5), self.assertRaisesRegex(ValueError, "too long"):
            office._run([sys.executable, "-c", parent, child, str(started), str(survived)])
        time.sleep(2.5)
        self.assertTrue(started.exists())
        self.assertFalse(survived.exists())


@unittest.skipUnless(office.available(), "LibreOffice is not installed; runs in CI")
class ToPdfTest(TempDirTest):
    def pdf_text(self, name):
        office.to_pdf(self.tmp / name, self.tmp / "out.pdf")
        with fitz.open(self.tmp / "out.pdf") as pdf:
            return pdf.page_count, " ".join(page.get_text() for page in pdf)

    def test_word_powerpoint_and_excel(self):
        document = docx.Document()
        document.add_heading("Report title", 1)
        document.save(self.tmp / "a.docx")
        deck = Presentation()
        for title in ("Slide one", "Slide two"):
            deck.slides.add_slide(deck.slide_layouts[5]).shapes.title.text = title
        deck.save(self.tmp / "b.pptx")
        book = openpyxl.Workbook()
        book.active.append(["Item", 42])
        book.save(self.tmp / "c.xlsx")

        self.assertIn("Report title", self.pdf_text("a.docx")[1])
        pages, text = self.pdf_text("b.pptx")
        self.assertEqual(pages, 2)
        self.assertIn("Slide two", text)
        self.assertRegex(self.pdf_text("c.xlsx")[1], r"Item\s+42")

    def test_linked_web_images_are_not_fetched(self):
        hits = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_error(404)
            do_HEAD = do_OPTIONS = do_GET
            log_message = lambda *args: None

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        content = f"""<?xml version="1.0"?><office:document-content office:version="1.2"
            xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
            xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" xmlns:xlink="http://www.w3.org/1999/xlink"
            xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0"><office:body><office:text><text:p>Visible text
            <draw:frame svg:width="2cm" svg:height="2cm" text:anchor-type="as-char"><draw:image xlink:type="simple"
            xlink:href="http://127.0.0.1:{server.server_port}/track.png"/></draw:frame></text:p></office:text></office:body></office:document-content>"""
        with zipfile.ZipFile(self.tmp / "a.odt", "w") as z:
            z.writestr("mimetype", "application/vnd.oasis.opendocument.text")
            z.writestr("content.xml", content)
            z.writestr("META-INF/manifest.xml", """<?xml version="1.0"?><manifest:manifest
                xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"><manifest:file-entry manifest:full-path="/"
                manifest:media-type="application/vnd.oasis.opendocument.text"/><manifest:file-entry manifest:full-path="content.xml"
                manifest:media-type="text/xml"/></manifest:manifest>""")
        self.assertIn("Visible text", self.pdf_text("a.odt")[1])
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
