"""
Universal Document Converter - Backend Prototype
==================================================
Demonstrates the core architecture for a "convert any format to any format" app:
  1. File comes in -> we detect its category (image / document)
  2. We route it to the right conversion engine for that category
  3. Result is saved and a download link is returned

This prototype implements REAL conversions using free, open libraries:
  - Images (png/jpg/jpeg/webp/bmp/gif/tiff) -> any of those formats        [Pillow]
  - PDF -> plain text                                                      [PyMuPDF]
  - PDF -> images (one PNG per page, zipped)                               [PyMuPDF]
  - DOCX -> plain text                                                     [python-docx]
  - DOCX -> PDF (simple text reflow, not pixel-perfect layout)             [python-docx + reportlab]
  - TXT -> PDF                                                             [reportlab]
  - PDF -> DOCX (structural rebuild: headings/lists/tables/images)         [scripts/pdf-to-docx.js, docx-js]

For production-grade DOCX/PPTX/XLSX <-> PDF conversion with full fidelity
(fonts, layout, images, tables preserved exactly), swap in LibreOffice
headless (`soffice --convert-to`) as described in the README. This prototype
avoids that dependency so it runs anywhere without a heavy install.
"""

import os
import io
import re
import time
import uuid
import shutil
import zipfile
import subprocess
from pathlib import Path

import tempfile
from flask import Flask, request, send_file, jsonify, send_from_directory
from flask_cors import CORS
from PIL import Image
import fitz  # PyMuPDF
import docx
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from reportlab.lib.units import inch
from ai_fallback import ai_convert
import ocr
import pdf_tools

app = Flask(__name__, static_folder="../frontend", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = int(os.environ.get("MAX_UPLOAD_MB", 25)) * 1024 * 1024
CORS(app)

# Per-IP rate limiting, applied only to endpoints that do conversion work. It
# must not cover "/" or /api/formats: hosts poll those as a health check, and
# answering 429 there gets the service marked unhealthy.
RATE_LIMITS = os.environ.get("RATE_LIMITS", "60 per hour;10 per minute")


def client_ip():
    """Render fronts apps with a proxy, so remote_addr is the proxy's and every
    visitor would share one limit. The header is only trusted on Render, since
    anywhere else a client could forge it."""
    forwarded = request.headers.get("CF-Connecting-IP") if os.environ.get("RENDER") else None
    return forwarded or request.remote_addr or "unknown"


def rate_limited(view):
    return view


try:
    from flask_limiter import Limiter

    if RATE_LIMITS:
        limiter = Limiter(client_ip, app=app, storage_uri="memory://")
        rate_limited = limiter.shared_limit(RATE_LIMITS, scope="conversions")
except ImportError:
    app.logger.warning("flask-limiter is not installed; rate limiting is off")

UPLOAD_DIR = Path(tempfile.gettempdir()) / "converter_uploads"
OUTPUT_DIR = Path(tempfile.gettempdir()) / "converter_outputs"
UPLOAD_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)

# On ephemeral hosts (Render etc.) converted files pile up in a temp dir;
# drop anything older than this so the disk doesn't slowly fill.
MAX_BATCH_FILES = int(os.environ.get("MAX_BATCH_FILES", 20))
OUTPUT_TTL_SECONDS = int(os.environ.get("OUTPUT_TTL_SECONDS", 3600))

REPO_ROOT = Path(__file__).resolve().parent.parent

# LibreOffice (soffice) gives high-fidelity office->pdf conversion. Resolved
# once; None means it's not installed and we fall back to a basic engine.
_SOFFICE_FALLBACKS = [
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
]


def find_soffice():
    found = shutil.which("soffice") or shutil.which("soffice.exe")
    if found:
        return found
    return next((p for p in _SOFFICE_FALLBACKS if os.path.exists(p)), None)


SOFFICE = find_soffice()


def soffice_convert(src_path: Path, out_path: Path, target_ext: str, infilter: str = None) -> None:
    """Convert `src_path` to `target_ext` with headless LibreOffice, preserving
    layout/fonts/images. `infilter` forces an import filter (e.g.
    "writer_pdf_import" to open a PDF as a text document for PDF->DOCX). Each
    call uses its own LibreOffice profile so concurrent requests don't lock."""
    if not SOFFICE:
        raise RuntimeError("LibreOffice (soffice) is not installed")
    with tempfile.TemporaryDirectory() as tmp:
        profile = (Path(tmp) / "profile").as_uri()
        args = [SOFFICE, f"-env:UserInstallation={profile}", "--headless"]
        if infilter:
            args.append(f"--infilter={infilter}")
        args += ["--convert-to", target_ext, "--outdir", tmp, str(src_path)]
        result = subprocess.run(args, capture_output=True, text=True, timeout=120)
        produced = Path(tmp) / f"{src_path.stem}.{target_ext}"
        if result.returncode != 0 or not produced.exists():
            detail = (result.stderr or result.stdout or "unknown error").strip()
            raise RuntimeError(f"LibreOffice conversion failed: {detail}")
        shutil.move(str(produced), str(out_path))


def cleanup_dir(directory: Path, ttl: int = OUTPUT_TTL_SECONDS) -> None:
    """Best-effort deletion of files in `directory` older than `ttl` seconds."""
    cutoff = time.time() - ttl
    try:
        for entry in directory.iterdir():
            try:
                if entry.is_file() and entry.stat().st_mtime < cutoff:
                    entry.unlink()
            except OSError:
                pass
    except OSError:
        pass


PDF_TO_DOCX_SCRIPT = REPO_ROOT / "scripts" / "pdf-to-docx.js"

IMAGE_FORMATS = {"png", "jpg", "jpeg", "webp", "bmp", "gif", "tiff"}

# Map of (source_ext, target_ext) -> which engine handles it.
# This is the "routing table" — the heart of a multi-format converter.
SUPPORTED_ROUTES = {
    # images -> images (any combination)
    **{(s, t): "image" for s in IMAGE_FORMATS for t in IMAGE_FORMATS if s != t},
    ("pdf", "txt"): "pdf_to_text",
    ("pdf", "png"): "pdf_to_images",
    ("pdf", "docx"): "pdf_to_docx",
    ("docx", "txt"): "docx_to_text",
    ("docx", "pdf"): "docx_to_pdf",
    ("txt", "pdf"): "txt_to_pdf",
}
if ocr.available():
    SUPPORTED_ROUTES.update({(s, "txt"): "image_to_text" for s in IMAGE_FORMATS})


def ext_of(filename: str) -> str:
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


# Extensions end up in filesystem paths, so only short alphanumeric ones are accepted.
SAFE_EXT_RE = re.compile(r"^[a-z0-9]{1,8}$")


@app.errorhandler(413)
def too_large(_e):
    limit_mb = app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
    return jsonify({"error": f"File too large (limit is {limit_mb} MB)"}), 413


def error_for_user(e: Exception):
    """(message, status) for a failed conversion. ValueErrors are written for the
    user; library errors can contain server paths, so those only go to the log."""
    if isinstance(e, ValueError):
        return str(e), 400
    app.logger.error("Conversion failed", exc_info=e)
    return "This file could not be processed. It may be damaged or not really of this type.", 422


@app.errorhandler(429)
def too_many_requests(_e):
    return jsonify({"error": "Too many conversions, please wait a minute and try again"}), 429


@app.route("/", methods=["GET"])
def home():
    return app.send_static_file("index.html")


@app.route("/api/formats", methods=["GET"])
def formats():
    """Tell the frontend what conversions are currently possible."""
    routes = sorted([f"{s}->{t}" for (s, t) in SUPPORTED_ROUTES])
    ai_enabled = bool(os.environ.get("GEMINI_API_KEY"))
    return jsonify({"routes": routes, "ai_fallback_enabled": ai_enabled,
                    "ocr_enabled": ocr.available(), "max_batch_files": MAX_BATCH_FILES})


@app.route("/api/convert", methods=["POST"])
@rate_limited
def convert():
    cleanup_dir(OUTPUT_DIR)
    cleanup_dir(UPLOAD_DIR)

    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400

    file = request.files["file"]
    target_format = request.form.get("target_format", "").lower().strip()
    if not target_format:
        return jsonify({"error": "No target_format specified"}), 400

    source_ext = ext_of(file.filename or "")
    if not SAFE_EXT_RE.match(source_ext) or not SAFE_EXT_RE.match(target_format):
        return jsonify({"error": "Invalid file extension or target_format"}), 400
    route_key = (source_ext, target_format)

    job_id = str(uuid.uuid4())[:8]
    src_path = UPLOAD_DIR / f"{job_id}.{source_ext}"
    file.save(src_path)

    if route_key in SUPPORTED_ROUTES:
        try:
            out_path = run_builtin_conversion(src_path, job_id, source_ext, target_format)
        except Exception as e:
            message, status = error_for_user(e)
            return jsonify({"error": message}), status
        finally:
            src_path.unlink(missing_ok=True)

        return jsonify({
            "job_id": job_id,
            "download_url": f"/api/download/{out_path.name}",
            "method": "builtin"
        })

    # No hardcoded engine for this pair -> try the AI fallback
    if not os.environ.get("GEMINI_API_KEY"):
        src_path.unlink(missing_ok=True)
        return jsonify({
            "error": f"Conversion {source_ext} -> {target_format} not supported, and "
                     f"GEMINI_API_KEY is not set so the AI fallback is unavailable.",
        }), 400

    out_path = OUTPUT_DIR / f"{job_id}.{target_format}"
    success, message = ai_convert(src_path, source_ext, target_format, out_path)
    src_path.unlink(missing_ok=True)

    if not success:
        return jsonify({"error": f"AI fallback failed: {message}"}), 500

    return jsonify({
        "job_id": job_id,
        "download_url": f"/api/download/{out_path.name}",
        "method": "ai_fallback"
    })


@app.route("/api/convert/batch", methods=["POST"])
@rate_limited
def convert_batch():
    """Convert many files to one target format, returned as a single .zip.

    Files that can't be converted are recorded in `_errors.txt` inside the zip
    rather than failing the whole batch. Only built-in routes are used (the AI
    fallback is too slow/costly to run per-file in a batch)."""
    cleanup_dir(OUTPUT_DIR)
    cleanup_dir(UPLOAD_DIR)

    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not files:
        return jsonify({"error": "No files uploaded"}), 400
    if len(files) > MAX_BATCH_FILES:
        return jsonify({"error": f"Too many files (limit is {MAX_BATCH_FILES})"}), 400
    target_format = request.form.get("target_format", "").lower().strip()
    if not SAFE_EXT_RE.match(target_format):
        return jsonify({"error": "Invalid or missing target_format"}), 400

    batch_id = str(uuid.uuid4())[:8]
    out_path = OUTPUT_DIR / f"{batch_id}.zip"
    used_names = set()
    errors = []
    converted = 0

    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for i, f in enumerate(files):
            source_ext = ext_of(f.filename or "")
            stem = _safe_stem(f.filename, i)
            if not SAFE_EXT_RE.match(source_ext):
                errors.append(f"{f.filename}: invalid file extension")
                continue
            item_id = f"{batch_id}_{i}"
            src = UPLOAD_DIR / f"{item_id}.{source_ext}"
            f.save(src)
            try:
                produced = run_builtin_conversion(src, item_id, source_ext, target_format)
                # Use the real output suffix: pdf -> png yields a .zip of pages.
                arcname = _unique_name(f"{stem}{produced.suffix}", used_names)
                zf.write(produced, arcname)
                converted += 1
                _cleanup_paths([produced])
            except Exception as e:
                errors.append(f"{f.filename}: {error_for_user(e)[0]}")
            finally:
                src.unlink(missing_ok=True)
        if errors:
            zf.writestr("_errors.txt", "\n".join(errors))

    if converted == 0:
        out_path.unlink(missing_ok=True)
        return jsonify({"error": "No files could be converted", "details": errors}), 400

    return jsonify({
        "job_id": batch_id,
        "download_url": f"/api/download/{out_path.name}",
        "converted": converted,
        "failed": len(errors),
    })


def _safe_stem(filename: str, index: int) -> str:
    """A filesystem-safe base name for a converted file inside the zip."""
    stem = (filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    stem = stem.rsplit(".", 1)[0] if "." in stem else stem
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._")
    return stem[:80] or f"file_{index + 1}"


def _unique_name(name: str, used: set) -> str:
    if name not in used:
        used.add(name)
        return name
    stem, dot, ext = name.rpartition(".")
    n = 2
    while f"{stem}_{n}{dot}{ext}" in used:
        n += 1
    unique = f"{stem}_{n}{dot}{ext}"
    used.add(unique)
    return unique


@app.route("/api/download/<filename>", methods=["GET"])
def download(filename):
    path = OUTPUT_DIR / filename
    if not path.exists():
        return jsonify({"error": "File not found or expired"}), 404
    return send_file(path, as_attachment=True)


# ---------------- PDF toolkit ----------------

def _save_pdf_uploads(files):
    """Validate each upload is a .pdf and save it under a fresh job id.
    Returns (job_id, [saved_paths]). Raises ValueError on a bad extension."""
    for f in files:
        if ext_of(f.filename or "") != "pdf":
            raise ValueError(f"'{f.filename}' is not a .pdf file")
    job_id = str(uuid.uuid4())[:8]
    saved = []
    for i, f in enumerate(files):
        p = UPLOAD_DIR / f"{job_id}_{i}.pdf"
        f.save(p)
        saved.append(p)
    return job_id, saved


def _download_payload(out_path):
    return jsonify({"job_id": out_path.stem, "download_url": f"/api/download/{out_path.name}"})


@app.route("/api/pdf/merge", methods=["POST"])
@rate_limited
def pdf_merge():
    cleanup_dir(OUTPUT_DIR)
    cleanup_dir(UPLOAD_DIR)
    files = request.files.getlist("files")
    if len(files) < 2:
        return jsonify({"error": "Upload at least 2 PDF files to merge"}), 400
    saved = None
    try:
        job_id, saved = _save_pdf_uploads(files)
        out = pdf_tools.merge_pdfs(saved, OUTPUT_DIR / f"{job_id}.pdf")
    except Exception as e:
        message, status = error_for_user(e)
        return jsonify({"error": message}), status
    finally:
        _cleanup_paths(saved)
    return _download_payload(out)


@app.route("/api/pdf/split", methods=["POST"])
@rate_limited
def pdf_split():
    cleanup_dir(OUTPUT_DIR)
    cleanup_dir(UPLOAD_DIR)
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400
    saved = None
    try:
        ranges = _parse_ranges(request.form.get("ranges", ""))
        job_id, saved = _save_pdf_uploads([request.files["file"]])
        out = pdf_tools.split_pdf(saved[0], OUTPUT_DIR / f"{job_id}.zip", ranges)
    except Exception as e:
        message, status = error_for_user(e)
        return jsonify({"error": message}), status
    finally:
        _cleanup_paths(saved)
    return _download_payload(out)


@app.route("/api/pdf/rotate", methods=["POST"])
@rate_limited
def pdf_rotate():
    cleanup_dir(OUTPUT_DIR)
    cleanup_dir(UPLOAD_DIR)
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400
    try:
        angle = int(request.form.get("angle", 90))
    except ValueError:
        return jsonify({"error": "angle must be an integer"}), 400
    saved = None
    try:
        job_id, saved = _save_pdf_uploads([request.files["file"]])
        out = pdf_tools.rotate_pdf(saved[0], OUTPUT_DIR / f"{job_id}.pdf", angle)
    except Exception as e:
        message, status = error_for_user(e)
        return jsonify({"error": message}), status
    finally:
        _cleanup_paths(saved)
    return _download_payload(out)


@app.route("/api/pdf/compress", methods=["POST"])
@rate_limited
def pdf_compress():
    cleanup_dir(OUTPUT_DIR)
    cleanup_dir(UPLOAD_DIR)
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400
    saved = None
    try:
        job_id, saved = _save_pdf_uploads([request.files["file"]])
        out, before, after = pdf_tools.compress_pdf(saved[0], OUTPUT_DIR / f"{job_id}.pdf")
    except Exception as e:
        message, status = error_for_user(e)
        return jsonify({"error": message}), status
    finally:
        _cleanup_paths(saved)
    saved_pct = round((1 - after / before) * 100, 1) if before else 0
    return jsonify({
        "job_id": out.stem,
        "download_url": f"/api/download/{out.name}",
        "before_bytes": before,
        "after_bytes": after,
        "saved_percent": saved_pct,
    })


def _cleanup_paths(paths):
    for p in paths or []:
        try:
            Path(p).unlink(missing_ok=True)
        except OSError:
            pass


def _parse_ranges(raw):
    """Parse '1-3,5,8-10' into [(1,3),(5,5),(8,10)]; empty -> None (per-page)."""
    raw = (raw or "").strip()
    if not raw:
        return None
    ranges = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        match = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?", part)
        if not match:
            raise ValueError(f"'{part}' is not a page range; use a form like 1-3,5")
        start = int(match[1])
        ranges.append((start, int(match[2] or start)))
    return ranges or None


# ---------------- Conversion engines ----------------

def run_builtin_conversion(src_path: Path, job_id: str, source_ext: str, target_format: str) -> Path:
    """Dispatch to the right built-in engine for a (source, target) pair.
    Returns the output path. Raises ValueError for an unsupported pair and
    other exceptions on engine failure. Shared by /api/convert and the batch
    endpoint so they can't drift apart."""
    engine = SUPPORTED_ROUTES.get((source_ext, target_format))
    if engine is None:
        raise ValueError(f"Conversion {source_ext} -> {target_format} not supported")
    dispatch = {
        "image": lambda: _convert_image(src_path, job_id, target_format),
        "pdf_to_text": lambda: _pdf_to_text(src_path, job_id),
        "pdf_to_images": lambda: _pdf_to_images_zip(src_path, job_id),
        "pdf_to_docx": lambda: _pdf_to_docx(src_path, job_id),
        "docx_to_text": lambda: _docx_to_text(src_path, job_id),
        "docx_to_pdf": lambda: _docx_to_pdf(src_path, job_id),
        "txt_to_pdf": lambda: _txt_to_pdf(src_path, job_id),
        "image_to_text": lambda: _image_to_text(src_path, job_id),
    }
    fn = dispatch.get(engine)
    if fn is None:
        raise RuntimeError(f"Engine '{engine}' not implemented")
    return fn()


def _convert_image(src_path: Path, job_id: str, target_format: str) -> Path:
    img = Image.open(src_path)
    save_format = "JPEG" if target_format in ("jpg", "jpeg") else target_format.upper()
    if save_format == "JPEG" and img.mode in ("RGBA", "P"):
        img = img.convert("RGB")
    out_path = OUTPUT_DIR / f"{job_id}.{target_format}"
    img.save(out_path, format=save_format)
    return out_path


def _pdf_to_text(src_path: Path, job_id: str) -> Path:
    out_path = OUTPUT_DIR / f"{job_id}.txt"
    out_path.write_text("\n".join(ocr.pdf_page_texts(src_path)), encoding="utf-8")
    return out_path


def _image_to_text(src_path: Path, job_id: str) -> Path:
    out_path = OUTPUT_DIR / f"{job_id}.txt"
    out_path.write_text(ocr.image_to_text(src_path), encoding="utf-8")
    return out_path


def _pdf_to_images_zip(src_path: Path, job_id: str) -> Path:
    out_path = OUTPUT_DIR / f"{job_id}.zip"
    doc = fitz.open(src_path)
    with zipfile.ZipFile(out_path, "w") as zf:
        for i, page in enumerate(doc):
            pix = page.get_pixmap(dpi=150)
            img_bytes = pix.tobytes("png")
            zf.writestr(f"page_{i+1}.png", img_bytes)
    return out_path


def _pdf_to_docx(src_path: Path, job_id: str) -> Path:
    """Layout-accurate PDF -> DOCX. LibreOffice's PDF import reproduces the
    original's visual structure (positions, spacing, columns). Falls back to
    the Node structural-rebuild tool (cleaner/editable, but reflowed) when
    LibreOffice isn't installed."""
    out_path = OUTPUT_DIR / f"{job_id}.docx"
    if ocr.available() and ocr.is_scanned_pdf(src_path):
        ocr.scanned_pdf_to_docx(src_path, out_path)
        return out_path
    if SOFFICE:
        try:
            soffice_convert(src_path, out_path, "docx", infilter="writer_pdf_import")
            if out_path.exists() and out_path.stat().st_size > 0:
                return out_path
        except Exception as e:
            app.logger.warning("LibreOffice PDF import failed, falling back to rebuild: %s", e)
    # No LibreOffice, or its PDF import is unavailable/failed -> editable rebuild.
    _pdf_to_docx_rebuild(src_path, out_path)
    return out_path


def _pdf_to_docx_rebuild(src_path: Path, out_path: Path) -> None:
    """Fallback: shell out to the Node CLI (scripts/pdf-to-docx.js), which
    rebuilds the PDF as a clean, editable .docx via docx-js. Needs node +
    Poppler on PATH."""
    result = subprocess.run(
        # --no-verify: the LibreOffice render-back is a human review aid, pointless per web request.
        ["node", str(PDF_TO_DOCX_SCRIPT), str(src_path), str(out_path), "--no-verify"],
        capture_output=True, text=True, timeout=180,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "unknown error").strip()
        raise RuntimeError(f"pdf-to-docx.js failed: {detail}")


def _docx_to_text(src_path: Path, job_id: str) -> Path:
    out_path = OUTPUT_DIR / f"{job_id}.txt"
    d = docx.Document(str(src_path))
    text = "\n".join(p.text for p in d.paragraphs)
    out_path.write_text(text, encoding="utf-8")
    return out_path


def _docx_to_pdf(src_path: Path, job_id: str) -> Path:
    """High-fidelity docx -> pdf via LibreOffice (preserves layout, fonts,
    images, tables). Falls back to a basic text reflow only when LibreOffice
    isn't installed, so local dev still works without it."""
    out_path = OUTPUT_DIR / f"{job_id}.pdf"
    if SOFFICE:
        soffice_convert(src_path, out_path, "pdf")
    else:
        _docx_to_pdf_reflow(src_path, out_path)
    return out_path


def _docx_to_pdf_reflow(src_path: Path, out_path: Path) -> None:
    """Fallback: dump the document's paragraph text into a PDF. No layout,
    fonts or images - used only when LibreOffice is unavailable."""
    d = docx.Document(str(src_path))
    c = canvas.Canvas(str(out_path), pagesize=letter)
    width, height = letter
    y = height - inch
    for p in d.paragraphs:
        line = p.text
        if not line.strip():
            y -= 14
            continue
        # naive word wrap at ~95 chars
        for chunk_start in range(0, len(line), 95):
            chunk = line[chunk_start:chunk_start + 95]
            c.drawString(inch, y, chunk)
            y -= 14
            if y < inch:
                c.showPage()
                y = height - inch
    c.save()


def _txt_to_pdf(src_path: Path, job_id: str) -> Path:
    out_path = OUTPUT_DIR / f"{job_id}.pdf"
    text = src_path.read_text(encoding="utf-8", errors="ignore")
    c = canvas.Canvas(str(out_path), pagesize=letter)
    width, height = letter
    y = height - inch
    for line in text.splitlines() or [""]:
        for chunk_start in range(0, max(len(line), 1), 95):
            chunk = line[chunk_start:chunk_start + 95]
            c.drawString(inch, y, chunk)
            y -= 14
            if y < inch:
                c.showPage()
                y = height - inch
    c.save()
    return out_path


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5050))
    # Localhost-only by default: the optional AI fallback executes generated code.
    # Set HOST=0.0.0.0 deliberately if you really want it reachable on the network.
    host = os.environ.get("HOST", "127.0.0.1")
    app.run(host=host, port=port, debug=False)