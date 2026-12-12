# IKRLS Phase 3 — Ultimate Premium AI Study Workspace Report

## 1. Design Architecture
- **Three-Region Layout**: Collapsible Left Sidebar (icon-only mode + mobile drawer + multi-chat history), Main Workspace, and Split-View Document Reader.
- **Brand Identity**: IKRLS — *"Your knowledge. Your AI. Your learning journey."*

## 2. Dark & Light Mode (`frontend/src/styles.css`)
- Centralized CSS variables (`:root` for Dark Mode midnight navy `#0b1020`, `[data-theme="light"]` for warm off-white `#f8fafc`).
- Persists theme preference in `localStorage` (`ikrls_theme`) and respects `prefers-color-scheme` on first visit and `prefers-reduced-motion`.

## 3. Multi-Chat & Document-Scoped Retrieval
- **SQLite Tables (`core/storage.py`)**: `conversations` and `messages` with cascade delete, pinning, archiving, auto-titling, and per-chat `attached_docs`.
- **Zero Cross-Chat Leakage (`core/retriever.py`, `core/engine.py`)**: `TfidfRetriever.search(..., sources=attached)` restricts retrieval strictly to the active conversation's attached documents.
- **Document Split View (`GET /api/documents/{name}/content`)**: Switch between `Chat Only`, `Split View`, and `Doc Only`.

## 4. Tests Actually Performed
- `tests/test_phase3.py`: **ALL PHASE 3 TESTS PASSED** (Document content preview, document-scoped retrieval with zero cross-chat leakage, multi-chat persistence & auto-titling, conversation pin & archive).
- `npm run build`: **PASS** (2.53s, `dist/assets/index-Fyd3g-bw.js`).
