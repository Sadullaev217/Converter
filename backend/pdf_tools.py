"""PDF toolkit engines: merge, split, rotate, compress.

All built on PyMuPDF (fitz), which the app already depends on - no extra
install. Each function takes concrete paths and returns the output path, so
they're easy to unit-test without the Flask layer.
"""

import shutil
import zipfile
from pathlib import Path

import fitz  # PyMuPDF


def _open(path):
    doc = fitz.open(path)
    if doc.needs_pass:
        doc.close()
        raise ValueError("PDF is password-protected; remove the password first")
    return doc


def merge_pdfs(src_paths, out_path: Path) -> Path:
    """Concatenate several PDFs into one, in the order given."""
    if len(src_paths) < 2:
        raise ValueError("Merge needs at least 2 PDF files")
    out = fitz.open()
    try:
        for p in src_paths:
            with _open(p) as src:
                out.insert_pdf(src)
        out.save(str(out_path), garbage=4, deflate=True)
    finally:
        out.close()
    return out_path


def split_pdf(src_path: Path, out_path: Path, ranges=None) -> Path:
    """Split a PDF into parts, zipped. `ranges` is a list of (start, end) 1-based
    inclusive page ranges; without it, every page becomes its own file."""
    with _open(src_path) as doc:
        page_count = doc.page_count
        if page_count == 0:
            raise ValueError("PDF has no pages")
        parts = _resolve_ranges(ranges, page_count)
        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for idx, (start, end) in enumerate(parts, 1):
                part = fitz.open()
                try:
                    part.insert_pdf(doc, from_page=start - 1, to_page=end - 1)
                    name = f"pages_{start}-{end}.pdf" if end > start else f"page_{start}.pdf"
                    zf.writestr(name, part.tobytes(garbage=4, deflate=True))
                finally:
                    part.close()
    return out_path


def _resolve_ranges(ranges, page_count):
    """Validate/clamp ranges, or default to one file per page."""
    if not ranges:
        return [(i, i) for i in range(1, page_count + 1)]
    cleaned = []
    for start, end in ranges:
        start = max(1, int(start))
        end = min(page_count, int(end))
        if start <= end:
            cleaned.append((start, end))
    if not cleaned:
        raise ValueError("No valid page ranges for this document")
    return cleaned


def rotate_pdf(src_path: Path, out_path: Path, angle: int) -> Path:
    """Rotate every page by angle (must be a multiple of 90)."""
    if angle % 90 != 0:
        raise ValueError("Rotation angle must be a multiple of 90")
    with _open(src_path) as doc:
        for page in doc:
            page.set_rotation((page.rotation + angle) % 360)
        doc.save(str(out_path), garbage=4, deflate=True)
    return out_path


def compress_pdf(src_path: Path, out_path: Path):
    """Shrink a PDF: downsample images above 150 dpi, re-encode them as JPEG and
    drop unused objects. Keeps the original when that would make it bigger.
    Returns (out_path, before_bytes, after_bytes)."""
    before = src_path.stat().st_size
    with _open(src_path) as doc:
        doc.rewrite_images(dpi_threshold=160, dpi_target=150, quality=75)
        doc.save(str(out_path), garbage=4, deflate=True, deflate_fonts=True, use_objstms=1)
    if out_path.stat().st_size >= before:
        shutil.copyfile(src_path, out_path)
    return out_path, before, out_path.stat().st_size
