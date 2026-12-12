# IKRLS Phase 1 — Universal Multimodal Document Intelligence Report

## 1. Supported Formats & Tools Used
- **Documents**:
  - `.pdf`: Text-based extraction via `pypdf` (per-page text & page number preservation). Scanned PDFs are detected and reported.
  - `.docx`: Paragraphs, headings, and tables via `python-docx`.
  - `.odt`: XML content extraction via Python `zipfile` + `xml.etree.ElementTree`.
  - `.rtf`: Plain-text extraction via RTF control-word stripping.
  - `.txt`: UTF-8 text extraction.
  - `.doc`: Documented conversion strategy via LibreOffice (`soffice --headless --convert-to docx`) when installed.
- **Presentations**:
  - `.pptx`: Slide text, tables, **speaker notes**, and **embedded image OCR** via `python-pptx` + `core/ocr.py`.
  - `.ppt`: Documented conversion strategy via LibreOffice (`soffice --headless --convert-to pptx`) when installed.
- **Spreadsheets**:
  - `.xlsx`: Multi-sheet extraction (sheet names, cell values, formulas) via `openpyxl`.
  - `.csv`: Table extraction via Python `csv`.
  - `.xls`: Documented conversion strategy via LibreOffice (`soffice --headless --convert-to xlsx`) when installed.
- **Images & OCR**:
  - `.png`, `.jpg`, `.jpeg`, `.webp`, `.tiff`, `.bmp`: Image preprocessing (EXIF rotation correction, grayscale, autocontrast, median denoise) via `Pillow`, with OCR & confidence scoring via `pytesseract`.
- **Additional**:
  - `.md` (Markdown), `.html` / `.htm` (via `html.parser`), `.json` (via `json`).

## 2. Architecture & Indexing Upgrades
- **Persistent Storage (`core/storage.py`)**: SQLite (`data/ikrls.db`) storing `doc_id` (SHA-256 hash), `page`, `section`, and `content_type` per chunk.
- **Duplicate Detection (`core/engine.py`)**: SHA-256 content hashing prevents duplicate indexing of identical files.
- **Hybrid Retrieval (`core/retriever.py`)**: Combines TF-IDF cosine similarity (0.7 weight), keyword term overlap (0.3 weight), and section-heading boost (0.1) with a minimum relevance threshold (`0.03`).
- **Re-indexing (`POST /api/reindex`)**: Rebuilds the hybrid index from persisted SQLite chunks.

## 3. Actual Test Results (`tests/test_phase1.py` & `npm run build`)
- `npm run build`: **PASS** (2.68s, `dist/assets/index-LZQ8zZQZ.js`).
- Multi-format upload (9 formats: DOCX, PPTX, XLSX, CSV, MD, HTML, JSON, ODT, RTF): **PASS**.
- Duplicate detection (SHA-256): **PASS**.
- PPTX speaker notes & `content_type` citation: **PASS**.
- Multi-sheet XLSX extraction & sheet citation: **PASS**.
- Image preprocessing (`Pillow`): **PASS** (OCR status reported as `unavailable` because Tesseract binary is not installed on host).
- Re-indexing endpoint (`POST /api/reindex`): **PASS**.

## 4. Missing External Dependencies & Limitations
- **Tesseract OCR binary**: `pytesseract` is installed, but the external Tesseract executable is not on the host `PATH`, so image OCR and scanned PDF OCR report `unavailable` rather than failing silently.
- **LibreOffice (`soffice`)**: Not installed on the host, so legacy `.doc`, `.ppt`, `.xls` files return a clear conversion-requirement error.

## 5. Modified & Created Files
- `core/ocr.py` (Created)
- `core/extractors.py` (Modified)
- `core/text_tools.py` (Modified)
- `core/storage.py` (Modified)
- `core/retriever.py` (Modified)
- `core/engine.py` (Modified)
- `backend/api.py` (Modified)
- `frontend/src/main.jsx` (Modified)
- `tests/test_phase1.py` (Created)
- `IKRLS_PHASE1_REPORT.md` (Created)
