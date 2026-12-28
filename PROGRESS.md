# IKRLS 4.0 — Phase 1/3 Progress Checkpoint

## Completed Tasks
- **Task 1 — Complete Document-Processing Engine** (`core/ocr.py`, `core/extractors.py`, `core/storage.py`, `core/text_tools.py`, `core/engine.py`)
- **Task 2 — Complete AI Intelligence & RAG Engine** (`core/retriever.py`, `core/tutor.py`, `core/study_ai.py`, `backend/api.py`, minimal `frontend/src/main.jsx` wiring)

## Root Causes Identified
1. Hard OCR caps (`ocr_count >= 4` in public mode, `12` local) and tight deadlines (30s/90s, max 6s/page) blocked 33-page handwritten PDFs like `CN UNIT-I Notes_2141.pdf`.
2. `core/extractors.py` rejected >50-page PDFs in guest mode, accepted any 1-char/CID-garbled native text layer without quality checks, and raised a fatal error when zero pages succeeded instead of supporting partial indexing.
3. `core/ocr.py` relied solely on Tesseract with `MedianFilter(size=3)` (destructive to thin handwritten strokes) and piped the full PDF over stdin to `pdftoppm` on every page.
4. No Gemini multimodal extraction fallback existed for handwritten notes, diagrams, and tables.
5. `core/tutor.py` forced a strict JSON citation schema even for general questions with no documents attached, discarded entire responses on minor quote whitespace drift, and lacked classified provider errors / retry-backoff.
6. `core/retriever.py` lacked remote semantic embeddings, SQLite embedding caching, Reciprocal Rank Fusion (RRF), and heading-aware metadata reranking.

## Architecture & Changes
- **Layered PDF & Document Extraction**: validation & magic-byte check → format detection → native extraction → `assess_text_quality()` (detects empty, ultra-short, CID-encoded, replacement-char text layers) → per-workspace SQLite `extraction_cache` → opt-in Gemini multimodal batching (native `generateContent` PDF or image batches) → local Tesseract OCR fallback with handwriting-safe preprocessing (no MedianFilter, gentle upscale, PSM 6) → partial indexing (`status="partial"`, `failed_pages`).
- **Expanded Formats**: PDF, DOCX, DOC, PPTX, PPT, XLSX, XLS, CSV, TSV, TXT, MD (heading-aware), HTML, HTM, JSON, XML (XXE entity guard), YAML, YML, RTF, ODT, ODS, ODP, EPUB, PNG, JPG, JPEG, WEBP, TIFF, BMP, and common source-code files.
- **Security**: Magic-byte validation, archive zip-bomb/encryption/path-traversal checks, XML entity rejection, strict workspace isolation for DB/extraction_cache/embedding_cache/consent, secret-safe `provider_status()`.
- **Gemini Model Verification**: Confirmed via official Google AI Studio docs that `gemini-3.5-flash-lite` is current and valid (replacement for deprecated `gemini-2.5-flash` as of Dec 1, 2026) and `gemini-embedding-001` is the GA free-tier text embedding model.
- **RAG Engine**: BM25 + Word TF-IDF (1–2 n-gram) + Char TF-IDF (3–5 n-gram) + opt-in real semantic embeddings (`gemini-embedding-001` via `batchEmbedContents` or local `SentenceTransformer`) cached in SQLite `embedding_cache` → Reciprocal Rank Fusion (RRF) → lightweight heading/coverage/confidence reranking.
- **AI Tutor**: Genuine Markdown general AI chat (`answer_type="general_ai"`) when no documents are attached; grounded RAG tutor with whitespace-normalized quote repair and per-claim drop (no forged IDs/quotes); token-budget-aware history selection; `ProviderError` classification with exponential backoff & `Retry-After`; SSE streaming helper `stream_model_messages()`.
- **Minimal Frontend Wiring**: Persistent workspace consent via `GET/POST /api/settings/consent` restored from `/api/capabilities`; upload passes `?allow_external_ai=` and reports partial indexing status and failed-page counts.

## Environment Variables (Configurable Safeguards)
- Existing: `IKRLS_LLM_API_KEY`, `IKRLS_LLM_BASE_URL`, `IKRLS_LLM_MODEL`
- Optional new:
  - `IKRLS_ENABLE_REMOTE_EMBEDDINGS` (`0` default; set `1` to enable `gemini-embedding-001` semantic vectors)
  - `IKRLS_EMBEDDING_MODEL` (default `gemini-embedding-001`)
  - `IKRLS_EMBEDDING_MODEL_PATH` (optional local CPU SentenceTransformer path)
  - `IKRLS_AI_REQUESTS_PER_HOUR` (default `120`), `IKRLS_LLM_TIMEOUT_SEC` (default `35`)
  - `IKRLS_MAX_FILE_MB` (`50`), `IKRLS_GUEST_MAX_FILE_MB` (`5`), `IKRLS_GUEST_MAX_DOCS` (`5`)
  - `IKRLS_MAX_PDF_PAGES` (`500`), `IKRLS_GUEST_MAX_PDF_PAGES` (`150`)
  - `IKRLS_MAX_OCR_PAGES` (`100`), `IKRLS_GUEST_MAX_OCR_PAGES` (`40`)
  - `IKRLS_OCR_DEADLINE_SEC` (`180`), `IKRLS_GUEST_OCR_DEADLINE_SEC` (`90`), `IKRLS_OCR_PAGE_TIMEOUT_SEC` (`15`)
  - `IKRLS_MULTIMODAL_BATCH_SIZE` (`5` local / `4` guest)

## Dependencies Added
- **None** (zero new pip or npm dependencies; reuses `pypdf`, `pillow`, `scikit-learn`, `numpy`, `python-docx`, `python-pptx`, `openpyxl`, and Python stdlib `urllib`).

## Test Results & Benchmark
- `python3 -m unittest tests/test_guest_sessions.py tests/test_tutor.py tests/test_phase4.py -v`: **26 ran, OK** (1 skipped: `tesseract` / `pdftoppm` not installed in devbox VM).
- `PYTHONPATH=. python3 tests/test_phase1.py`: **ALL PASSED**.
- `PYTHONPATH=. python3 tests/test_e2e.py`: **ALL PASSED**.
- Frontend build (`npm run build`): **built cleanly in 871ms**.
- Retrieval benchmark (`evaluation/run.py`, 15 cases, lexical mode without live Gemini key):
  - Baseline (`HEAD`): `precision@3 = 0.900`, `recall@3 = 0.933`, `full_evidence_coverage = 14/15`, `mean_query_ms = 2.321 ms`, `fit_ms = 8.843 ms`.
  - Improved: `precision@3 = 0.900`, `recall@3 = 1.000`, `full_evidence_coverage = 15/15`, `mean_query_ms = 2.495 ms`, `fit_ms = 10.787 ms`.

## Known Limitations / Unverified in Sandbox
- `CN UNIT-I Notes_2141.pdf` was not present in the workspace or VM; tested with representative 3-page handwritten fixture (mocked Gemini multimodal) and 55-page native PDF fixture.
- Live Gemini API credentials (`IKRLS_LLM_API_KEY`) are not present in this sandbox; live generation/multimodal/embedding calls remain to be verified against the Render environment or with a local key.
- `tesseract` / `pdftoppm` are not installed in this devbox VM (`test_scanned_pdf_ocr_with_page` skipped here); both are installed in `Dockerfile` and `packages.txt` for Render.

## Remaining Work for Phase 2
- Full ChatGPT-style UI/UX redesign, compact composer, streaming SSE chat UI.
- Durable background upload/OCR job queue & resumable uploads for very large documents.
- Multi-user authentication & persistent cloud storage.
- Live end-to-end verification with `CN UNIT-I Notes_2141.pdf` and `IKRLS_ENABLE_REMOTE_EMBEDDINGS=1`.


## Emergency Production Hotfix — 2026-12-21
- Verified that Render served commit e58b9ee but returned HTTP 429 for GET /api/capabilities and POST /api/conversations.
- Root cause: render_app.py counted every GET against the write rate limit; all API endpoints used the same two-worker semaphore and per-guest lock; three concurrent initial requests hit the 429 guard.
- Updated middleware: GET requests no longer consume the write rate counter; basic routes bypass the OCR/AI worker gate; upload/document mutation uses a narrow per-guest lock; concurrent session capacity is configurable and exceeded capacity returns 503 plus Retry-After.
- Removed hardcoded 11 MiB multipart body cap and 20-second full-upload deadline. Configured body budget now accounts for guest file size, batch size and multipart framing. Request bodies spool to disk after 1 MiB. Timeout is per idle receive chunk.
- Removed frontend's obsolete 3-file/5-MiB/10-MiB client-side block. Backend remains the authority for configured safety limits.
- Remaining: full durable async upload queue, true streaming ingestion, load testing, and live handwritten-PDF/Gemini validation. Free-tier resource ceilings still apply.

- Added targeted middleware regression tests (`tests/test_render_hotfix.py`) for read/write rate separation, upload body sizing, worker classification and spool replay. These are committed but were not executed in the current connector environment; production deploy and functional verification remain required.

## 2026-12-22 — IKRLS 4.0 release candidate: background ingestion and AI reliability

Based on remote main b07a3eb9526c7df744507e2583de15312d1d8f8a. Direct public HTTP checks returned Render 502/no-deploy or timed out before changes, even though Render reported the prior build live. This is distinct from earlier application 429s; no unsupported claim about external routing cause is made.

Confirmed code defects: synchronous OCR/index fitting in upload HTTP request; one shared expensive-work lane; global chat loading state during upload; old hardcoded guest limit text; no job recovery/progress; remote embeddings could transmit document chunks with no workspace consent; retriever mutated in place; low CPU budget spent on Tesseract multi-threading; remote OCR could consume the whole extraction deadline.

Changes: bounded disk-staged upload jobs with workspace-owned status and cancellation; independent chat lane and lightweight-request reserve; safe transfer and size bounds; immutable index snapshot; configurable document-count and storage controls; default 25 MiB/file, 150 PDF/OCR pages, 300s extraction deadline; one-thread OCR; multimodal fallback time reservation; strict page mapping and provider hostname; consent-gated semantic vectors and bounded fit calls; general AI mode, classified provider failure, visible consent, progress and compact chat UI. Existing RAG, citation checks and study tools preserved.

Evidence:
- Original private CN UNIT-I Notes_2141.pdf: 33 image-only pages, 3.5 MiB. Local real Tesseract/Poppler extraction all 33/33, no failed pages, 24,069 characters, 49.07s. New API job accepted HTTP 202 in 0.074s, completed in 48.25s, 35 chunks and 4,276 words. Search returned 3 page-cited hits; conversation creation HTTP 200 during processing; independent guest saw zero docs. No external provider used for this file and it is not committed.
- 34 automated unit/integration tests passed, including real scanned PDF OCR and >12 MiB multipart job, concurrent guests, cancellation/retry, provider classification and no remote embeddings without consent. Legacy test_phase1, test_phase2, test_phase3, test_e2e scripts passed. Frontend build succeeded. Lexical evaluation 15 cases: precision@3 0.900, recall@3 1.000, full evidence 15/15, mean query 0.735ms, fit 4.264ms.
- Browser smoke test blocked by missing Chromium binary in this sandbox. Live Gemini (actual model/key, handwritten quality, semantic vectors) and live Render end-to-end require external verification. OCR text extraction is not perfect handwriting transcription. No paid infrastructure or secrets added.

Remaining: perform build/deployment and direct production checks, verify live Gemini with non-sensitive prompts, confirm browser layout, and verify legacy Office conversion on hosting. No claim of unlimited resources, durable persistence, or all six tasks fully completed.

### Production verification — deployment 5b2fc8e
Render deployment dep-dcl7o9avcj2c738ukksg reached live on 2026-12-22. Public capabilities API confirms the new background jobs, Tesseract/Poppler, configured Gemini gemini-3.5-flash-lite and remote embeddings. Genuine general AI answer verified independently in the browser and API (not mocked). Normal PDF, real synthetic scanned PDF with Tesseract, and 55-page native PDF completed production ingestion. Browser scanned upload with explicit provider consent produced exact BROWSER-482 identifier, readable document preview and a grounded, quoted AI citation. Independent guest job access correctly returned 404; chat creation during processing returned 200. Actual retrieval mode: hybrid_gemini_semantic (gemini-embedding-001). One native-PDF RAG request failed exact quote validation and correctly presented a labeled evidence preview; browser scanned-PDF RAG passed. Live Gemini enabled but original private academic file tested without provider transmission.

Release follow-up: explicit page metadata in AI prompt/UI, quote candidates + one bounded citation-repair attempt (same strict verifier), normalized typographic punctuation, central upload policy aligning transport/storage/memory, and increased OCR processing allowance for measured free-tier CPU. Render metrics measured 0.15 CPU limit, 512 MiB RAM; while processing, CPU peaked near 0.148 and memory was about 169 MB. The deployed file maximum was configured to 1000 MiB but transport was capped at 256 MiB and workspace at 100 MiB. Effective limit is now a truthful, configurable 50 MiB processing ceiling within the configured storage and transfer limits. No provider credentials changed. Browser verified desktop chat layout; mobile still requires a real device/browser sizing check. Legacy Office conversion unavailable on Render (LibreOffice absent; convert locally to modern Office formats). The CI workflow template remains in docs if Actions workflow permission is unavailable.

Original CN UNIT-I Notes_2141.pdf production test on 5b2fc8e (AI consent disabled): HTTP 202, completed with explicit partial status, 24/33 pages indexed, 9 pages unavailable within first release OCR budget. Both guest sessions remained isolated and conversation creation worked during OCR. Test workspace cleanup returned HTTP 200. This is not a full live handwritten success; follow-up increases actual free-tier OCR time/page budget, and the local 33/33 result remains verified. Follow-up regression: 36 tests passed, frontend build succeeded, targeted cancellation/limit tests 9 passed. Real provider general chat and semantic embeddings were verified on live, with one RAG fallback and one successful grounded browser response.

### Final production verification — deployment eff9919

Render deploy dep-dcl7th61egvs73ct3mi0 reached live on 2026-12-22. GitHub Actions IKRLS quality run 51072824811 succeeded (backend 36 regression tests plus phase/e2e scripts and retrieval benchmark; frontend production build). Live capabilities confirmed effective 50 MiB files, 252 MiB request, 100 MiB workspace, 600-second OCR budget and 25-second page allowance. A synthetic 12,801,542-byte PDF was accepted HTTP 202 and indexed 1/1 pages, native extraction. Live Gemini generated a grounded answer citing the exact synthetic codename LUMEN-42, with validated quotation and explicit page 1 metadata. The real original CN UNIT-I Notes_2141.pdf (33 scanned pages, 3.6 MB) was accepted HTTP 202 and completed successfully with Tesseract, **33/33 pages indexed, no reported extraction failures**, approximately 439.5 seconds from the start of polling. Remote AI consent was disabled for the original private file, so it was not transmitted to Gemini. A second guest could create conversations (HTTP 200) and could not access the first guest's job (HTTP 404); documents remained isolated. Both temporary test workspaces were cleared. The original is not committed. Full page indexing does not guarantee character-perfect handwriting recognition. Production code revision remains eff9919; this final follow-up is documentation only.

Remaining: free hosting still has finite CPU/memory/provider quotas and ephemeral storage; cancellation is cooperative at file boundaries, not instantaneous during an OCR page. Persistent restart recovery, resumable transfer, full streaming chat UI, exhaustive cross-device/accessibility verification, and legacy Office conversion on this deployment remain unverified or incomplete. No paid resources were enabled.


---

## IKRLS 2.0 — Reconstructed Phases 1–3 Foundations (branch: `feature/ikrls-2.0`)

Added on top of the existing document-RAG workspace without modifying `main` or deploying:

- **Versioned Migrations (`core/migrations.py`)**: Idempotent `schema_migrations` runner (`v001_identity_and_workspaces`, `v002_syllabus_intelligence`, `v003_persistent_learning_engine`).
- **Phase 1 — Identity & Workspaces (`core/auth.py`)**: scrypt password hashing, SHA-256 token hashing, single-use expiring email verification & password reset tokens, server-side sessions with revocation, rate limiting, persistent `guest_workspaces` / `learning_workspaces`, and transactional idempotent `guest_migrations`.
- **Phase 2 — Syllabus Intelligence (`core/syllabus.py`)**: Deterministic fallback parser + optional validated Gemini JSON extraction, confidence scores, warnings, `Syllabus -> Subject -> Unit -> Chapter -> Topic` hierarchy editing, confirmation, and deletion.
- **Phase 3 — Persistent AI Learning Engine (`core/learning.py`)**: Topic-scoped RAG Q&A with insufficient-context detection, persistent `study_materials` with classification (`uploaded_source`, `ai_supplementary`, `mixed`) and caching, pure-Python multi-page PDF export, persistent `quizzes` (answer keys hidden pre-submission), server-side grading, and duplicate submission protection.
- **API Router (`backend/learning_routes.py`)**: Mounted on `backend/api.py`.
- **Frontend (`frontend/src/LearningHub.jsx`)**: Account/migration, My Syllabus, and Topic Learning UI component.
- **Tests (`tests/test_ikrls2_foundations.py`)**: 5/5 passed.


---

## IKRLS 2.0 — Phase 4: Learning Progress & Intelligence (branch: `feature/ikrls-2.0`)

- **Migration (`core/migrations.py`)**: Added idempotent `v004_learning_progress_and_intelligence` (`topic_progress`, `learning_activity`, `study_recommendations`).
- **Service (`core/progress.py`)**:
  - Topic progress tracking (`not_started`, `in_progress`, `completed`) with `completion_source` (`student`, `system_confirmed`), timestamps, and safe reopening.
  - Learning activity tracking with server-generated timestamps, `dedupe_key` deduplication, explicit study-session duration cap (4 hours), and zero auto-completion.
  - Backend-computed overall, subject, unit, and topic analytics plus empty-syllabus safety.
  - Quiz performance analytics (total attempts, avg/best/latest, trend, weak topics `< 60%`).
  - Evidence-based study recommendations and separate completion recommendations requiring explicit student confirmation.
- **API Router (`backend/progress_routes.py`)**: Mounted on `backend/api.py` under `/api/progress/*` with strict workspace ownership checks.
- **Frontend (`frontend/src/ProgressDashboard.jsx`, `frontend/src/LearningHub.jsx`)**: Connected `My Progress` tab with loading, empty, and error states.
- **Tests (`tests/test_phase4_progress.py`)**: 5/5 passed; combined Phase 1–4 suite 10/10 passed; `npm run build` passed.


---

## IKRLS 2.0 — Phase 5: Automated Reminders & Notifications (branch: `feature/ikrls-2.0`)

- **Migration (`core/migrations.py`)**: Added idempotent `v005_automated_reminders_and_notifications` (`notification_preferences`, `push_subscriptions`, `reminder_cycles`, `notification_deliveries`).
- **Service (`core/notifications.py`)**:
  - Configurable reminder preferences (default 12h frequency, timezone via `ZoneInfo`, overnight-aware quiet hours, post-study cooldown).
  - Study-aware suppression (suppresses during active study sessions and cooldown windows).
  - DB-backed idempotent `reminder_cycles` (`UNIQUE(workspace_id, window_key)`).
  - SMTP email sender hook (env-configured: `IKRLS_SMTP_HOST`, `IKRLS_SMTP_PORT`, `IKRLS_SMTP_USER`, `IKRLS_SMTP_PASSWORD`, `IKRLS_SMTP_FROM`).
  - Push subscription persistence, removal, cross-workspace hijack protection, and expiry marking on `410`/expired errors.
- **API Router (`backend/notification_routes.py`)**: Mounted on `backend/api.py` under `/api/notifications/*`.
- **Frontend (`frontend/public/sw.js`, `frontend/src/NotificationSettings.jsx`, `frontend/src/LearningHub.jsx`)**: Service worker + `Reminders` tab UI.
- **Tests (`tests/test_phase5_notifications.py`)**: 4/4 passed; combined Phase 1–5 suite 14/14 passed; `npm run build` passed.
