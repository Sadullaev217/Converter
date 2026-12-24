"""Office documents: to PDF with LibreOffice, and PDF to PowerPoint and Excel."""

import io
import os
import re
import shutil
import signal
import subprocess
import tempfile
import zipfile
from pathlib import Path

import docx
import fitz  # PyMuPDF
import openpyxl
from docx.table import Table
from docx.text.paragraph import Paragraph
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_AUTO_SIZE
from pptx.util import Pt

# ---------------- LibreOffice ----------------

TO_PDF_FORMATS = {"docx", "odt", "pptx", "odp", "xlsx", "ods"}

_SOFFICE_FALLBACKS = [
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
]
TIMEOUT_SECONDS = int(os.environ.get("OFFICE_TIMEOUT_SECONDS", 240))
MAX_UNPACKED_BYTES = 300 * 1024 * 1024

# A file inside each format that shows it is what its extension says.
_MAIN_PART = {"docx": "word/", "pptx": "ppt/", "xlsx": "xl/", "odt": "content.xml", "odp": "content.xml", "ods": "content.xml"}

# Uploaded documents are untrusted: no macros, and no fetching of linked files or web addresses.
_PROFILE_SETTINGS = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop></item>
</oor:items>
"""


def _find_soffice():
    found = shutil.which("soffice") or shutil.which("soffice.exe")
    return found or next((p for p in _SOFFICE_FALLBACKS if os.path.exists(p)), None)


SOFFICE = _find_soffice()


def available() -> bool:
    return SOFFICE is not None


def _run(args) -> str:
    """Runs a program and returns its output. soffice starts a second process that
    does the work, so on a timeout the whole group has to be stopped."""
    process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               errors="replace", start_new_session=True)
    try:
        return process.communicate(timeout=TIMEOUT_SECONDS)[0]
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
        process.communicate()
        raise ValueError("This document takes too long to convert") from None


def _check_document(path: Path) -> None:
    """LibreOffice opens anything, if need be as plain text, so wrong files have to be caught here."""
    try:
        with zipfile.ZipFile(path) as z:
            parts = z.infolist()
    except zipfile.BadZipFile:
        raise ValueError("This document is damaged, password-protected, or not really of this type") from None
    if not any(p.filename.startswith(_MAIN_PART[path.suffix[1:]]) for p in parts):
        raise ValueError("This file is not really of this type")
    if sum(p.file_size for p in parts) > MAX_UNPACKED_BYTES:
        raise ValueError("This document is too large to convert here")


def to_pdf(src_path: Path, out_path: Path) -> None:
    """Converts an office document to PDF, keeping layout, fonts, images and tables.
    Takes about 200 MB, so callers go through the "office" lane in jobs.py."""
    _check_document(src_path)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        profile = Path(tmp) / "profile"
        (profile / "user").mkdir(parents=True)
        (profile / "user" / "registrymodifications.xcu").write_text(_PROFILE_SETTINGS, encoding="utf-8")
        args = [SOFFICE, f"-env:UserInstallation={profile.as_uri()}", "--headless",
                "--convert-to", "pdf", "--outdir", tmp, str(src_path)]
        output = _run(args)
        produced = Path(tmp) / f"{src_path.stem}.pdf"
        if not produced.exists():
            raise RuntimeError(f"LibreOffice failed: {output.strip()}")
        shutil.move(str(produced), str(out_path))


# ---------------- PDF -> Excel ----------------

_PLAIN_NUMBER = re.compile(r"-?(?:0|[1-9]\d{0,14})(?:\.(\d+))?")
_GROUPED_NUMBER = re.compile(r"-?[1-9]\d{0,2}(?:,\d{3})+(?:\.(\d+))?")


def tables_to_xlsx(docx_path: Path, out_path: Path) -> None:
    """Writes every table of a rebuilt Word document to its own sheet, named after the heading above it."""
    book = openpyxl.Workbook()
    book.remove(book.active)
    document = docx.Document(str(docx_path))
    heading = above = ""
    for block in document.element.body.iterchildren():
        if block.tag.endswith("}p"):
            paragraph = Paragraph(block, document)
            above = paragraph.text.strip() or above
            if paragraph.style is not None and paragraph.style.name.startswith("Heading"):
                heading = above
        elif block.tag.endswith("}tbl"):
            table = Table(block, document)
            if len(table.rows) > 1 and len(table.columns) > 1:  # a callout is a one-cell table
                _write_sheet(book, heading or above, [[cell.text for cell in row.cells] for row in table.rows])
    if not book.worksheets:
        raise ValueError("No tables were found in this PDF")
    book.save(out_path)


def _sheet_name(book, title):
    base = " ".join(re.sub(r"[\[\]:*?/\\]", " ", title).split()).strip("'")[:31].strip() or "Table"
    name, n = base, 2
    while name.lower() in (s.title.lower() for s in book.worksheets):
        name = f"{base[:31 - len(str(n)) - 1]} {n}"
        n += 1
    return name


def _write_sheet(book, title, rows):
    sheet = book.create_sheet(_sheet_name(book, title))
    for r, row in enumerate(rows, 1):
        for c, text in enumerate(row, 1):
            cell = sheet.cell(r, c)
            _set_value(cell, text)
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            if r == 1:
                cell.font = Font(bold=True)
                cell.fill = PatternFill("solid", fgColor="D9E2F3")
    for c in range(1, len(rows[0]) + 1):
        longest = max(len(row[c - 1]) for row in rows)
        sheet.column_dimensions[get_column_letter(c)].width = min(max(longest + 2, 8), 60)
    sheet.freeze_panes = "A2"


def _set_value(cell, text):
    """Numbers become real numbers that look the same. Anything else stays text, even if it starts with "="."""
    grouped = _GROUPED_NUMBER.fullmatch(text)
    plain = _PLAIN_NUMBER.fullmatch(text)
    if grouped or plain:
        decimals = (grouped or plain)[1] or ""
        cell.value = float(text.replace(",", "")) if decimals else int(text.replace(",", ""))
        whole = "#,##0" if grouped else "0"
        cell.number_format = f"{whole}.{'0' * len(decimals)}" if decimals else whole
    else:
        cell.value = text
        cell.data_type = "s"


# ---------------- PDF -> PowerPoint ----------------

BACKGROUND_DPI = 150
MAX_PNG_BYTES = 400_000
LINE_ASCENT = 0.93  # from the top of a text box to the first baseline, relative to the font size
_FONT_NAMES = {"Helvetica": "Arial", "Times": "Times New Roman", "Courier": "Courier New"}


def pdf_to_pptx(src_path: Path, out_path: Path) -> None:
    """One slide per page. The text is editable and sits where it was, on a picture of everything else."""
    with fitz.open(src_path) as pdf:
        if pdf.needs_pass:
            raise ValueError("PDF is password-protected; remove the password first")
        deck = Presentation()
        width, height = pdf[0].rect.width, pdf[0].rect.height
        deck.slide_width, deck.slide_height = Pt(width), Pt(height)
        for page in pdf:
            page.remove_rotation()
            slide = deck.slides.add_slide(deck.slide_layouts[6])
            scale = min(width / page.rect.width, height / page.rect.height)
            offset = (width - page.rect.width * scale) / 2, (height - page.rect.height * scale) / 2
            blocks = _text_blocks(page)
            background = _background(page, blocks)
            if background:
                slide.shapes.add_picture(background, Pt(offset[0]), Pt(offset[1]),
                                         Pt(page.rect.width * scale), Pt(page.rect.height * scale))
            for lines in blocks:
                _add_text(slide, lines, scale, offset)
        deck.save(str(out_path))


def _pieces(line):
    """Splits a line at wide gaps, such as between a bullet and its text, so each part keeps its position."""
    pieces = []
    for span in line["spans"]:
        blank = not span["text"].strip()
        if blank and not pieces:
            continue
        if pieces and not blank:
            end = max(s["bbox"][2] for s in pieces[-1] if s["text"].strip())
            if span["bbox"][0] - end > 0.6 * span["size"]:
                pieces.append([])
        if not pieces:
            pieces.append([])
        pieces[-1].append(span)
    return [{"spans": p, "x": p[0]["bbox"][0], "right": p[-1]["bbox"][2], "baseline": p[0]["origin"][1]} for p in pieces]


def _text_blocks(page):
    """Groups of lines that can share a text box: same left edge, one below the other. Slanted text is left out."""
    groups = []
    for block in page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)["blocks"]:
        group = []
        for line in block.get("lines", []):
            if line["dir"] != (1.0, 0.0):
                continue
            for piece in _pieces(line):
                if group and (abs(piece["x"] - group[-1]["x"]) > 1.5 or piece["baseline"] <= group[-1]["baseline"] + 1):
                    groups.append(group)
                    group = []
                group.append(piece)
        if group:
            groups.append(group)
    return groups


def _background(page, blocks):
    """A picture of the page without the text in `blocks`, or None when nothing else is on it."""
    for lines in blocks:
        for line in lines:
            for span in line["spans"]:
                page.add_redact_annot(fitz.Rect(span["bbox"]), fill=False, cross_out=False)
    page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)
    pix = page.get_pixmap(dpi=BACKGROUND_DPI)
    if pix.samples.count(255) == len(pix.samples):  # all white; pix.is_unicolor is far too slow for this
        return None
    data = pix.tobytes("png")
    if len(data) > MAX_PNG_BYTES:
        smaller = io.BytesIO()
        Image.frombytes("RGB", (pix.width, pix.height), pix.samples).save(smaller, "JPEG", quality=92, subsampling=0)
        data = min(data, smaller.getvalue(), key=len)
    return io.BytesIO(data)


def _add_text(slide, lines, scale, offset):
    size = max(s["size"] for s in lines[0]["spans"])
    left, right = lines[0]["x"], max(line["right"] for line in lines)
    top = lines[0]["baseline"] - LINE_ASCENT * size
    height = lines[-1]["baseline"] - top + 0.3 * size
    box = slide.shapes.add_textbox(Pt(offset[0] + left * scale), Pt(offset[1] + top * scale),
                                   Pt((right - left) * scale + 2), Pt(height * scale))
    frame = box.text_frame
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    frame.word_wrap = False
    frame.auto_size = MSO_AUTO_SIZE.NONE
    paragraph = frame.paragraphs[0]
    if len(lines) > 1:
        paragraph.line_spacing = Pt((lines[-1]["baseline"] - lines[0]["baseline"]) / (len(lines) - 1) * scale)
    for i, line in enumerate(lines):
        if i:
            paragraph.add_line_break()
        for span in line["spans"]:
            run = paragraph.add_run()
            run.text = re.sub(r"[\x00-\x08\x0b-\x1f]", "", span["text"])
            font = run.font
            font.name = _font_name(span["font"])
            font.size = Pt(round(span["size"] * scale, 1))
            font.bold = bool(span["flags"] & fitz.TEXT_FONT_BOLD)
            font.italic = bool(span["flags"] & fitz.TEXT_FONT_ITALIC)
            font.color.rgb = RGBColor(*span["color"].to_bytes(3, "big"))


def _font_name(pdf_name):
    base = re.sub(r"(PS)?(MT)?$", "", re.split(r"[-,]", pdf_name.split("+")[-1])[0])
    return _FONT_NAMES.get(base) or re.sub(r"([a-z])([A-Z])", r"\1 \2", base) or "Arial"
