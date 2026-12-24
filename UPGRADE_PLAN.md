# Upgrade plan

Goal: close the feature gap with Smallpdf / iLovePDF / CloudConvert while keeping
the app runnable on a free host. Work in three phases; Phase 1 needs no paid RAM.

Current state: Flask backend + static JS frontend. Routes via a `(src_ext,
target_ext)` table. Engines: Pillow (images), PyMuPDF (pdf→txt/png), LibreOffice
(docx↔pdf, pdf→docx when enabled) with Node-rebuild / reflow fallbacks, reportlab
(txt→pdf). Optional Gemini fallback (off). Deployed lightweight on Render free.

Remaining gaps vs competitors: few office and image formats, no background jobs,
no accounts.

---

## Phase 1: done

- PDF tools: merge, split, rotate, compress (`backend/pdf_tools.py`).
- Batch conversion to a zip (`POST /api/convert/batch`).
- OCR for scanned PDFs and images (`backend/ocr.py`). It uses the Tesseract
  engine inside PyMuPDF, so `pytesseract` and `pikepdf` were not needed.
- New page with PDF tools, multiple files and recent downloads.
- API reference in the README (moved up from Phase 3).

Scanned PDFs become plain paragraphs in Word. Tables and headings in a scan are
not rebuilt.

---

## Phase 2 — format breadth (office formats need the LibreOffice opt-in tier)

- `pptx↔pdf`, `xlsx↔pdf`, `odt/ods/odp↔pdf` — reuse `soffice_convert`; just add
  routes. Needs `libreoffice-impress`/`-calc` in the hi-fi image.
- More image formats: `heic/heif` (`pillow-heif`), `svg→png` (via `cairosvg` or
  resvg), `ico`. Add to `IMAGE_FORMATS` where Pillow-native.
- Audio/video: optional `ffmpeg` engine (mp4/webm/gif/mp3/wav) following the
  same routing pattern. Heavy; gate behind a build arg like LibreOffice.

## Phase 3 — product / platform

- **Async jobs**: move conversion off the request thread (RQ + Redis, or a
  thread pool + `GET /api/job/<id>`), so large files don't hit the gunicorn
  timeout. Needed before promoting heavy formats.
- **Accounts + history + storage**: optional. S3-style storage with expiry,
  per-user history. Only if this becomes more than a portfolio piece.
