# Single-container image for the whole app: Flask serves the API *and* the
# static frontend, and shells out to the Node pdf-to-docx tool.
#
# System tools:
#   - Node.js   -> runs scripts/pdf-to-docx.js (PDF -> Word)
#   - Poppler   -> pdfimages / pdftotext / pdftohtml used by that tool
#   - Tesseract English data -> OCR (the engine itself ships inside PyMuPDF)
#   - LibreOffice -> Word, PowerPoint, Excel and OpenDocument to PDF. The
#     "nogui" packages leave out the desktop interface.
#   - Fonts with the same widths as Arial, Times, Courier (Liberation), Calibri
#     (Carlito) and Cambria (Caladea), so converted documents keep their line breaks
#
# CI runs this image with 512 MB of memory and a tenth of a CPU, like a free
# instance. Build with --build-arg INSTALL_LIBREOFFICE=false for a much smaller
# image without office -> PDF.
FROM python:3.12-slim-bookworm

ARG INSTALL_LIBREOFFICE=true

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates gnupg poppler-utils tesseract-ocr-eng \
         fontconfig fonts-liberation2 fonts-crosextra-carlito fonts-crosextra-caladea fonts-dejavu-core \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && if [ "$INSTALL_LIBREOFFICE" = "true" ]; then \
         apt-get install -y --no-install-recommends \
           libreoffice-writer-nogui libreoffice-calc-nogui libreoffice-impress-nogui ; \
       fi \
    && apt-get purge -y curl gnupg \
    && apt-get autoremove -y \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Node dependency (docx). Copied first so this layer caches across code edits.
COPY package.json package-lock.json ./
RUN npm ci --omit=dev

# Python dependencies.
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

# Application source.
COPY . .

# Render (and most PaaS) inject PORT; default to 5050 for local `docker run`.
ENV PORT=5050 \
    HOST=0.0.0.0 \
    TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata \
    PYTHONUNBUFFERED=1
EXPOSE 5050

# gunicorn imports backend/app.py's `app`. One worker process, so that its lock
# really allows only one LibreOffice at a time; the threads keep the page and
# health checks responsive while a conversion runs.
CMD ["sh", "-c", "exec gunicorn --chdir backend app:app --bind 0.0.0.0:${PORT:-5050} --workers ${WEB_CONCURRENCY:-1} --threads 8 --timeout 120"]
