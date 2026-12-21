# IKRLS 3.0 engineering audit and verification

Audit target: prior GitHub main commit `2a0621d708ce2ddb162cd2a5d2ed4bb2dd7e275a`. Current changes preserve the React/FastAPI/SQLite architecture. This is a bounded, tested release, not a claim of production certification.

## A. Prioritized repository audit

| Severity | Finding/root cause | Implementation |
|---|---|---|
| Critical | Original "AI tutor" copied ranked sentences, used no generative model; learning styles merely changed template headings. | Added optional real chat-completions integration, explicit mode instructions, evidence-only fallback, output schema/citation validation. Live model quality requires credentials. |
| Critical | npm audit found Vite remote-code-execution advisory and other development-server advisories. | Upgraded Vite to 8.4.5, pinned frontend versions; resolved nested vulnerable KaTeX with package override. Final npm audit reports zero known advisories. |
| High | Chat history ignored by retrieval, empty attachment list meant all workspace documents. | Prior-user-turn contextualization, explicit scoped searches, attachment change context reset, validation, regeneration, atomic message-pair persistence. |
| High | Keyword overlap rewarded stopwords; irrelevant citations and typo misses. | Filtered question words, word + character TF-IDF, BM25-style scoring, optional local semantic channel, ranking threshold and exact duplicate filter. |
| High | Scanned PDF extraction failed; PPTX and XLSX imports lacked deployed Python dependencies. | Per-page Poppler/Tesseract OCR with bounds and warnings; explicit encrypted-PDF error; pinned pptx/xlsx dependencies. |
| High | Guest privacy needed preservation; user data might be sent externally without consent if adding a model. | Kept per-guest database/index and signed cookies, opted-in provider requests, request caps, no redirects, no credentials in frontend, CSP, reset endpoint. |
| High | Answer evaluation based on overlapping terms and could be represented as a grade. | Clearly labeled lexical overlap against closest excerpt, question-aware retrieval, optional grounded model feedback with uncertainty. |
| Medium | SQLite connection context committed but did not explicitly close; same-name replacement could change an existing conversation's source. | Explicit connection closing and transactions, indexes, duplicate detection, collision rejection, detach deleted docs from chats. |
| Medium | Office sheet iteration unbounded; worksheet metadata flattened; some image OCR errors not visible. | Office archive limits, XLSX bounded read-only rows/sheet metadata, PDF OCR warnings, image limits. |
| Medium | No markdown renderer, no quiz score, no answer-evaluation UI, no true/false practice. | Safe lazy-loaded Markdown/math, source disclosures, knowledge modes, consent, quiz scoring, answer feedback, interactive study controls. |
| Medium | Runtime deps loose and frontend lockfile contained vulnerable versions. | Exact tested direct pins and runtime constraints, reproducible npm ci, Docker build with OCR utilities. |
| Medium | Original automated discovery only ran four guest tests; phase scripts had to be called separately. | Expanded unittest suite, documented legacy test execution, repeatable retrieval lab and browser smoke test. |
| Low | Visual consistency, mobile density, progress/error messaging. | Distinct green/slate theme, more legible chat, drag/drop, mobile controls, focus styles, meaningful status messages. |

## B. Implementation and data flow

`core/extractors.py` and `core/ocr.py` parse bounded uploads into metadata-preserving sections. `core/engine.py` hashes, deduplicates, chunks and indexes. `core/storage.py` owns isolated SQLite transactions. `core/retriever.py` returns scoped evidence. `core/tutor.py` contextualizes questions, limits prompt size, calls a configured model only with consent, and validates citation IDs and supporting exact quotations. `core/study_ai.py` checks structured learning outputs and citation references. `backend/api.py` validates payloads and routes; `render_app.py` enforces public guest boundaries. `frontend/src/main.jsx`, `StudyAnswer.jsx` and styles expose controls and safe content rendering. Local Streamlit is legacy, not part of the maintained public workflow.

## C. Retrieval and reasoning evaluation

Synthetic dataset: 9 passages across four sample subject areas, 15 questions covering facts, causal/process, comparisons, multi-page connections, hypothetical, typo, out-of-document, document restrictions, ambiguous, follow-up and misleading questions. Scores use macro averaging of precision/recall over supplied evidence IDs; an empty expected set scores 1 only when the output is empty. Top 3, not a general benchmark.

| Metric | Original | Improved |
|---|---:|---:|
| Macro precision@3 | 0.500 | 0.967 |
| Macro recall@3 | 0.733 | 1.000 |
| Full evidence coverage | 11/15 | 15/15 |
| Mean retrieval latency, small test | 0.297 ms | 0.546 ms |
| Index fit, small test | 0.672 ms | 5.242 ms |

A hypothetical query still retrieved an irrelevant extra chunk. These results were measured on the same synthetic corpus, and the hybrid index costs extra memory/time. All timings are environment-specific and not a large-corpus benchmark. The test set was used during development, so a held-out benchmark is still required. See `evaluation/cases.json` and `evaluation/run.py`; use `--baseline` with a copy of the original retriever to reproduce comparison.

Citation validation checks exact IDs and quotation membership; it does not prove that all generated claims logically follow. Genuine answer correctness, faithfulness, hallucination rates, adaptive reasoning quality, contradiction handling, and semantic embedding benefits are **not measured** without a live model and independent human evaluation. The fallback is labeled rather than presented as new AI reasoning.

## D. Tests performed

- Original baseline: four guest unittest cases and all four legacy phase/E2E scripts passed. Baseline OCR wrapper reported unavailable.
- Final unittest discovery: **16 passed**, including 4 original guest tests, 12 new regressions. Real scanned PDF OCR, encrypted PDF, missing AI credentials, forged citations, provider opt-in, follow-up scope, invalid payloads, regeneration, workspace reset and structured quiz output tested.
- All four legacy scripts passed unchanged: nine-formats, duplicate, citation metadata, OCR, learning modes, answer evaluation, chat isolation, persistence and API smoke checks.
- Actual Chromium browser through a local HTTPS guest server: scanned synthetic PDF upload, two contextual answers, source disclosure, regenerate, quiz, score, answer evaluation, independent guest, 390px mobile width; no page exceptions. Screenshots in `docs/screenshots`. Script: `tests/browser_smoke.py`.
- npm ci and production Vite build passed. npm audit initially found five advisories, including one critical Vite advisory; after fixes, zero known advisories. pip-audit of 27 installed runtime packages (including transitive closure) reported no known vulnerabilities. This is not a penetration test.
- Provider responses were simulated in contract tests; no live external account was configured in the existing Render service. No actual model answer-quality score claimed.
- No Docker daemon test or high-load test was performed locally; Render deployment verification is reported separately after the commit.

## E. Security and privacy

Retained secure guest cookie and origin checking, scoped database, session limits, no-store API responses and upload body limits. Added CSP, explicit provider consent, schema/size constraints, capped provider request rate, restricted configured HTTPS endpoints, no redirects, sanitized parse errors, bounded OCR, and full workspace reset. No secrets, databases, node_modules or local test assets committed. Screenshots use synthetic content.

Remaining risks: untrusted complex PDF/Office parsing is not an independently sandboxed service; public guests can exhaust limited slots, and process limits reset on restart. No persistent user auth, enterprise audit/compliance, per-user provider billing, durable quotas or adversarial model security certification. Provider-side data retention and terms must be separately assessed. Local backend is single user only. Past chat quotations persist until the chat/workspace is cleared. Deployment uses one ephemeral instance.

## F. Performance

Retrieval benchmark shows quality gains at small additional latency/index-building cost. Actual production build initial JS is ~260 KB, gzip ~81 KB (old ~251 KB, gzip ~78 KB). Markdown/math rendering is split into a lazily loaded ~439 KB chunk (gzip ~130 KB), so the homepage is not forced to load it. No claim of production latency, memory improvement, load capacity or semantic-vector throughput; measure those in realistic workloads.

## G. Deployment

Existing Render service `ikrls-learning`: Docker, free plan, Singapore, main branch, health path `/api/health`, start override `uvicorn render_app:app --host 0.0.0.0 --port 8000`. The previous live version was `2a0621d`. Docker now includes Poppler, Tesseract and pinned Python/Node dependencies. No paid resources added or changed. Provider configuration names are `IKRLS_LLM_BASE_URL`, `IKRLS_LLM_MODEL`, `IKRLS_LLM_API_KEY`, optional `IKRLS_AI_REQUESTS_PER_HOUR` and optional local `IKRLS_EMBEDDING_MODEL_PATH`. No provider key was configured at audit time. Local Docker default preserves single-user local behavior; public Render start override is required. Data is disposable, not a persistent learning-account service.

## H. Provisional quality assessment

Scores below are engineering judgments on the tested demo, not objective model ratings or a certification.

| Dimension | Assessment |
|---|---|
| AI answer intelligence / doubt solving | Not rateable without live model; generation contract and contextual retrieval implemented |
| RAG retrieval | 0.967 precision@3, 1.0 recall@3 on small synthetic set only |
| Citation accuracy | Contract checks passed; semantic correctness not independently established |
| Learning experience | 7/10; functional practice and optional AI, not a complete LMS |
| UI/UX | 8/10 subjective; desktop and mobile smoke checked |
| Frontend | 8/10; successful production build, browser smoke and safe rendering |
| Backend | 8/10; validated APIs and transactional scoped storage |
| Security | 7/10; isolated guests, bounded uploads, clean advisory scans; no pentest |
| Performance | 7/10; small corpus measured, no load qualification |
| Reliability | 7/10; regressions pass; ephemeral service and model fallbacks |
| Testing | 8/10 for implemented paths; no full cross-browser/live-model evaluation |
| Deployment | Pending post-commit verification |
| Documentation | 8/10; setup, model configuration, privacy, diagram, screenshots, and limits |

Deferred: persistent accounts, cross-device progress, production-scale indexing, verified general-knowledge model choice, online model quality lab, multi-user abuse/load tests, streaming cancellation, durable spaced repetition, full UI accessibility and cross-browser testing. No placeholder features are claimed as implemented.
