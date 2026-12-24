# Upgrade plan

Goal: close the feature gap with Smallpdf / iLovePDF / CloudConvert while keeping
the app runnable on a free host.

Remaining gaps vs competitors: no audio or video, no accounts.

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

## Phase 2: done, except audio and video

- Word, PowerPoint, Excel and OpenDocument to PDF with LibreOffice. It was
  planned for a paid host only, but tests with 512 MB of memory and a tenth of a
  CPU showed a peak of about 230 MB and 10 seconds per document.
- PDF to PowerPoint and Excel. PDF to OpenDocument was left out: Word files open
  in the same programs.
- HEIC, SVG and ICO images.

Audio and video are not started. Video conversion needs far more CPU than a free
instance has, so it only makes sense on a paid host.

---

## Phase 3: background jobs done

- Conversions run as jobs (`backend/jobs.py`) on threads inside the server, and
  the page shows progress and survives a reload. Redis was not needed for one
  server process.
- API reference: done in Phase 1.

Accounts and stored history are not started. They need a database, password
handling and paid storage, and the page already keeps a list of recent downloads
in the browser. They only make sense if this becomes more than a portfolio piece.
