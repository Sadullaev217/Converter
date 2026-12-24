# Upgrade plan

Goal: close the feature gap with Smallpdf / iLovePDF / CloudConvert while keeping
the app runnable on a free host. Work in three phases; Phase 1 needs no paid RAM.

Current state: Flask backend + static JS frontend. Routes via a `(src_ext,
target_ext)` table. Engines: Pillow (images), PyMuPDF (pdf→txt/png), LibreOffice
(docx↔pdf, pdf→docx when enabled) with Node-rebuild / reflow fallbacks, reportlab
(txt→pdf). Optional Gemini fallback (off). Deployed lightweight on Render free.

Gaps vs competitors: no OCR, no batch, no PDF toolkit (merge/split/compress/
rotate), narrow format set, undocumented API, no history.

---

## Phase 1 — free-tier wins (no LibreOffice needed)

### 1. OCR for scanned PDFs and images
- Dep: `pytesseract` (pip) + `tesseract-ocr` (apt in Dockerfile; winget locally).
- Backend: `ocr.py` with `ocr_available()` + `ocr_image(img) -> str`.
- `_pdf_to_text`: if a page yields almost no text, rasterise it (PyMuPDF
  `get_pixmap`) and OCR it. Add routes `(png|jpg|jpeg|tiff|bmp, txt)` → image OCR.
- Graceful: if Tesseract absent, keep today's behaviour (warn, no OCR).
- Test: a scanned-style PDF (text rendered as image) → non-empty txt.

### 2. Batch conversion
- Backend: `POST /api/convert/batch` — many files + one `target_format`, convert
  each with the existing engines, return one `.zip`. Reuse `convert()` internals
  (extract a `run_conversion(src_path, job_id, target) -> out_path` helper first).
- Partial failures: include a `_errors.txt` in the zip, still return 200.
- Frontend: multi-file dropzone; when >1 file, call the batch endpoint.
- Test: 3 images + target png → zip with 3 outputs.

### 3. PDF toolkit (PyMuPDF + pikepdf; all lightweight)
- `POST /api/pdf/merge` — N pdfs → 1 pdf (PyMuPDF `insert_pdf`).
- `POST /api/pdf/split` — 1 pdf → zip of per-page (or per-range) pdfs.
- `POST /api/pdf/rotate` — 1 pdf + angle (90/180/270) → rotated pdf.
- `POST /api/pdf/compress` — downsample images + `pikepdf` save with
  object-stream + stream compression; report before/after size.
- Test: round-trip each; assert page counts, rotation, size drop.

### 4. Frontend/UX
- Tabs: "Convert" | "PDF tools". Multi-file support + per-file list.
- Progress text ("Converting 2 of 5…"), spinner on the button.
- Conversion history in `localStorage` (name, type, time) with re-download while
  the file still exists.
- Fix the stale `ANTHROPIC_API_KEY` label (code uses `GEMINI_API_KEY`).

Phase 1 deps added: `pytesseract`, `pikepdf`. Dockerfile adds `tesseract-ocr`
(small). Everything else uses libraries already present.

---

## Phase 2 — format breadth (office formats need the LibreOffice opt-in tier)

- `pptx↔pdf`, `xlsx↔pdf`, `odt/ods/odp↔pdf` — reuse `soffice_convert`; just add
  routes. Needs `libreoffice-impress`/`-calc` in the hi-fi image.
- More image formats: `heic/heif` (`pillow-heif`), `svg→png` (via `cairosvg` or
  resvg), `ico`. Add to `IMAGE_FORMATS` where Pillow-native.
- Audio/video: optional `ffmpeg` engine (mp4/webm/gif/mp3/wav) following the
  same routing pattern. Heavy; gate behind a build arg like LibreOffice.

## Phase 3 — product / platform

- **API docs**: document `/api/convert`, `/api/convert/batch`, `/api/pdf/*`
  (OpenAPI snippet + README section + example `curl`). Cheap, high portfolio value.
- **Async jobs**: move conversion off the request thread (RQ + Redis, or a
  thread pool + `GET /api/job/<id>`), so large files don't hit the gunicorn
  timeout. Needed before promoting heavy formats.
- **Accounts + history + storage**: optional. S3-style storage with expiry,
  per-user history. Only if this becomes more than a portfolio piece.

---

## Order of work
Phase 1 in waves, each built + tested + committed before the next:
1. PDF toolkit backend (merge/split/rotate/compress) + tests.
2. Batch endpoint (refactor `run_conversion` helper) + tests.
3. OCR engine + routes + tests.
4. Frontend: tabs, multi-file, progress, history.
5. Dockerfile deps + README + deploy.
