# IKRLS — Intelligent Knowledge Retrieval and Learning System

IKRLS is a document-based learning workspace with a React/Vite interface, FastAPI, SQLite, OCR, hybrid retrieval, and an **optional, evidence-grounded generative tutor**. It runs on a regular CPU and does not require paid infrastructure for evidence-preview mode.

**Live guest demo:** https://ikrls-learning.onrender.com/

## What works

- Import and index PDF (including bounded scanned-page OCR), DOCX, PPTX, XLSX, CSV, TXT, images, Markdown, HTML, JSON, RTF and ODT.
- Multiple conversations, document attachments, follow-up retrieval, rename, pin, archive, delete, regenerate, document preview and source excerpts.
- Hybrid word TF-IDF, BM25-style scoring, character matching, source filters, and optional **local semantic embeddings**.
- Optional server-configured language model: original explanations, flexible tutor modes, general knowledge separated from document-grounded claims, references checked against exact retrieved excerpts.
- Summary, topics, quizzes, flashcards, true/false, fill-in-the-blanks, glossary, formulas, important questions, revision planning and answer feedback; optional AI generation with citation checks, otherwise labeled extractive practice.
- Real quiz results; optional browser-only quiz activity counts and in-session flashcard review intervals.
- Dark/light themes, responsive layout, drag/drop import and safe Markdown/math rendering.

Without a configured LLM, IKRLS **does not generate conceptual explanations**; it presents explicitly labeled evidence excerpts and approximate/extractive learning tools. A verified citation quote does not establish semantic entailment or guarantee a correct model answer.

## Screenshots

![IKRLS desktop workspace](docs/screenshots/workspace.png)

[Evidence preview with citations](docs/screenshots/evidence-preview.png) · [Mobile workspace](docs/screenshots/mobile.png) (synthetic test materials)

## Architecture

```mermaid
flowchart LR
 U[React workspace] -->|HTTPS, guest cookie| A[FastAPI guest isolation]
 A --> E[Bounded extraction and OCR]
 E --> S[(Per-workspace SQLite)]
 S --> R[Hybrid retrieval]
 R --> C[Scoped evidence pack]
 C --> T{External AI allowed and configured?}
 T -->|No| F[Evidence preview]
 T -->|Yes| L[Configured chat model]
 L --> V[Schema and citation validation]
 V -->|Valid| G[Grounded answer]
 V -->|Invalid or unavailable| F
 G --> U
 F --> U
```

- Each public guest has an isolated ephemeral SQLite database and search index. Document filtering precedes retrieval output. Conversation attachment changes reset contextual history; an empty attachment set does not search every document.
- Queries use prior user questions for short contextual follow-ups—not old AI answers as evidence.
- The server constructs citation IDs, validates quotes and labels their actual document/section. DOCX sections, XLSX rows, PPTX slides and PDF page markers are preserved where available.
- Provider calls are opt-in per request. Retrieved excerpts and questions are sent to the configured provider only after opt-in. There is a process-wide request budget.
- Local backend is single-user and should bind to localhost only. Do not expose it publicly.

## Run locally (Windows or Linux)

Python 3.11/3.12, Node 22+ and Git are recommended.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
uvicorn backend.api:app --host 127.0.0.1 --port 8000
```

In another terminal:

```powershell
cd frontend
npm ci
npm run dev
```

Open http://localhost:5173. The Vite development proxy routes API requests to port 8000. Local data is stored in `data/ikrls.db`; it is ignored by Git.

Install Tesseract OCR, English language data and Poppler CLI utilities and add them to PATH for scanned PDF and image processing. On Ubuntu:

```bash
sudo apt-get install tesseract-ocr tesseract-ocr-eng poppler-utils
```

Legacy DOC/PPT/XLS require local LibreOffice; convert them to current Office formats before using the public demo.

## Configure the optional tutor

IKRLS uses an operator-configured HTTPS OpenAI-compatible chat-completions endpoint, not an embedded or bundled model. Choose a provider/model you already have permission and quota to use. A free service quota is not guaranteed. Configure these **server-side**, never in Vite or GitHub source:

| Environment variable | Purpose |
| --- | --- |
| `IKRLS_LLM_BASE_URL` | HTTPS provider API base, ending at e.g. its `/v1` namespace (no `/chat/completions`) |
| `IKRLS_LLM_MODEL` | Provider's supported chat model ID |
| `IKRLS_LLM_API_KEY` | Secret API key |
| `IKRLS_AI_REQUESTS_PER_HOUR` | Process-wide provider call cap, default 120; also configure a provider-side quota |
| `IKRLS_ENABLE_REMOTE_EMBEDDINGS` | Set to 1 to enable consent-gated Gemini semantic embeddings, with a lexical fallback |
| `IKRLS_EMBEDDING_MODEL_PATH` | Optional existing local sentence-transformers model directory |

For local semantic retrieval, optionally install `sentence-transformers` and provision a model directory yourself. It is CPU-only, loads local files only, and is intentionally not installed on the free Render service. The lexical fallback is always available. Model downloads, semantic-model accuracy, external provider quality and charges are not verified by the default tests.

The UI supports General AI, Documents only, and Documents + general AI. The UI detects provider configuration through `/api/capabilities` without returning its credentials. Enable the external-AI checkbox only when you agree to share relevant excerpts and your question with that provider. Select Documents only to exclude general-knowledge output. When a grounded response fails validation, IKRLS labels an evidence preview. General chat reports provider errors instead of returning a fake answer.

## Docker and Render

```bash
docker build -t ikrls .
docker run --rm -p 127.0.0.1:8000:8000 ikrls
```

The Docker default runs the local single-user backend at http://localhost:8000. The image includes Node-built frontend assets, Python, Tesseract and Poppler. For public deployment, use the isolated guest server:

- Dockerfile: `./Dockerfile`
- Context: repository root
- Start override: `uvicorn render_app:app --host 0.0.0.0 --port 8000`
- Health check: `/api/health`
- One instance, HTTPS, no persistent disk required for a disposable demo.
- Use a free plan unless you explicitly decide to add paid resources.

The public guest cookie is signed, HttpOnly, Secure and SameSite. Guest workspaces are isolated and temporary: data normally expires after one hour of inactivity, or immediately after process restart/redeploy. Background document jobs are accepted with HTTP 202, processed in a bounded queue, and polled independently of conversation requests. Cancellation stops before the next file. In-progress files finish safely; there is no resumable transfer across a restart.

Default resource controls (all configurable through server environment variables):

| Variable | Default |
| --- | --- |
| `IKRLS_GUEST_MAX_FILE_MB` | 25 MiB/file (requested maximum) |
| `IKRLS_GUEST_PROCESSING_MAX_FILE_MB` | 50 MiB/file safety ceiling for this CPU/RAM profile |
| `IKRLS_GUEST_MAX_DOCS` | 0 (no fixed document-count cap) |
| `IKRLS_GUEST_MAX_WORKSPACE_MB` | 100 MiB cumulative uploaded file sizes |
| `IKRLS_GUEST_MAX_UPLOAD_BATCH` | 5 files per job; additional batches allowed |
| `IKRLS_GUEST_MAX_PDF_PAGES` | 150 |
| `IKRLS_GUEST_MAX_OCR_PAGES` | 150 |
| `IKRLS_GUEST_OCR_DEADLINE_SEC` | 600 seconds/document (background, not HTTP timeout) |
| `IKRLS_OCR_PAGE_TIMEOUT_SEC` | 25 seconds/page in guest workspaces |
| `IKRLS_UPLOAD_WORKERS` | 1 background extraction worker |
| `IKRLS_MAX_PENDING_UPLOAD_JOBS` | 8 queued/running jobs process-wide |
| `IKRLS_CHAT_WORKERS` | 2 independent AI/chat workers |
| `IKRLS_GUEST_IDLE_SECONDS` | 3600 seconds |
| `IKRLS_MAX_GUEST_SESSIONS` | 32 active guest workspaces |

These safeguards are necessary on finite free hosting; the service does not promise unlimited storage, provider calls or CPU. The UI reports actual configured upload size and supported file extensions. Partially extracted PDFs report warnings and failed pages. Legacy DOC/PPT/XLS require LibreOffice; modern formats and PDF use their native parsers.

Deleting a document removes current indexed data and detaches it from chat scope; previous chat text and source excerpts may still contain that data until the chat or workspace is cleared. Browser notes and optional quiz counts are stored separately in browser local storage. Avoid confidential or irreplaceable files.

## API and tests

API docs: `/docs` in the local backend (the public demo uses a stricter CSP); `/api/health` and `/api/capabilities` expose status and capabilities. Key routes: `POST /api/upload/jobs` (202 + job ID), `GET /api/upload/jobs/{id}` (progress/results), `DELETE /api/upload/jobs/{id}` (cancel), `/api/upload` (legacy synchronous API), `/api/search`, `/api/answer`, `/api/conversations`, `/api/learning`, `/api/evaluate`, and `DELETE /api/workspace`.

```bash
python -m unittest discover -s tests -v
for f in tests/test_phase1.py tests/test_phase2.py tests/test_phase3.py tests/test_e2e.py; do PYTHONPATH=. python "$f" || exit 1; done
python evaluation/run.py
cd frontend && npm ci && npm run build
```

See [engineering audit and evaluation](ENGINEERING_REPORT.md) for the measured baseline, implementation changes, remaining risks, and test results. The original supplied archive contained a Git remote at https://github.com/graghava2005/IKRLS; preserve existing contributor attribution and confirm any redistribution permissions.

## Known limitations

This is a free guest learning demo, not a certified production educational system. No live LLM credentials are included. Grounding checks validate citation identity and quotations, not full semantic entailment. Text extraction is not equation/layout-perfect; OCR can be wrong and heavy documents are constrained. Local semantic embeddings are optional and untested in the default deployment. No durable user accounts, cross-device learning record, real-time token streaming/cancel, verified grading, or production-scale load/security certification. Previous legacy Streamlit code is kept for reference; the maintained interface is React/FastAPI.
