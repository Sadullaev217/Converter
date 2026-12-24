"""OCR for scanned PDFs and images, using the Tesseract engine built into PyMuPDF.

No tesseract binary or extra pip package is needed, only its language data
(tessdata). Set TESSDATA_PREFIX to that folder, or install Tesseract and let
PyMuPDF find it. Without it, available() is False and the app skips OCR.
"""

import io
import os
from pathlib import Path

import docx
import fitz  # PyMuPDF
from PIL import Image

LANGUAGE = os.environ.get("OCR_LANGUAGE", "eng")
MAX_PAGES = int(os.environ.get("OCR_MAX_PAGES", 30))
PAGE_DPI = 200
MAX_IMAGE_SIDE = 4000  # px; larger images are scaled down to bound memory
MIN_PAGE_CHARS = 10  # a page with less text than this and an image is a scan


def _find_tessdata():
    folder = os.environ.get("TESSDATA_PREFIX")
    if not folder:
        try:
            folder = fitz.get_tessdata()
        except Exception:
            folder = None
    needed = [f"{lang}.traineddata" for lang in LANGUAGE.split("+")]
    if folder and all((Path(folder) / name).is_file() for name in needed):
        return str(folder)
    return None


TESSDATA = _find_tessdata()


def available() -> bool:
    return TESSDATA is not None


def _ocr_pixmap(pix) -> str:
    with fitz.open("pdf", pix.pdfocr_tobytes(language=LANGUAGE, tessdata=TESSDATA)) as doc:
        return doc[0].get_text().strip()


def image_to_text(src_path: Path) -> str:
    with Image.open(src_path) as img:
        img = img.convert("RGB")
        img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
        buf = io.BytesIO()
        img.save(buf, "PNG")
    return _ocr_pixmap(fitz.Pixmap(buf.getvalue()))


def _is_scanned(page) -> bool:
    return len("".join(page.get_text().split())) < MIN_PAGE_CHARS and bool(page.get_images())


def is_scanned_pdf(src_path: Path) -> bool:
    """True when most pages are pictures of text rather than text."""
    with fitz.open(src_path) as doc:
        return doc.page_count > 0 and sum(map(_is_scanned, doc)) > doc.page_count / 2


def pdf_page_texts(src_path: Path) -> list:
    """Text of every page, running OCR only on the scanned ones."""
    with fitz.open(src_path) as doc:
        scanned = {page.number for page in doc if _is_scanned(page)} if available() else set()
        if len(scanned) > MAX_PAGES:
            raise ValueError(f"{len(scanned)} scanned pages; OCR is limited to {MAX_PAGES} per file")
        return [
            _ocr_pixmap(page.get_pixmap(dpi=PAGE_DPI)) if page.number in scanned else page.get_text()
            for page in doc
        ]


def scanned_pdf_to_docx(src_path: Path, out_path: Path) -> None:
    """Editable .docx from a scan: recognised text, one page break per page."""
    out = docx.Document()
    for number, text in enumerate(pdf_page_texts(src_path)):
        if number:
            out.add_page_break()
        for line in text.splitlines():
            if line.strip():
                out.add_paragraph(line.strip())
    out.save(str(out_path))
