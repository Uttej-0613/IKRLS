from __future__ import annotations
import asyncio
import hashlib
import logging
import io
import os
import zipfile
from pathlib import Path
from .extractors import ExtractionError, extract_document, get_extraction_limits, sanitize_filename
from .retriever import TfidfRetriever
from .storage import Storage
from .resource_limits import guest_upload_limits
from .text_tools import (
    chunk_segments,
    summarize_text,
    extract_topics,
    make_quiz,
    make_flashcards,
    make_true_false,
    make_fill_blanks,
    extract_glossary,
    extract_formulas,
    make_important_questions,
    make_revision_plan,
    evaluate_student_answer,
)
from .comparison import compare_texts
from . import tutor


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except ValueError:
        return default


class IKRLSApp:
    def __init__(self, db_path=None, public_limits=False):
        self.public_limits = public_limits
        self.document_lock = asyncio.Lock()
        self.upload_jobs = {}
        self.storage = Storage(db_path=db_path)
        self._snapshot = ({}, [], TfidfRetriever(storage=self.storage))
        self._fit_index(documents=self.storage.load_all_documents(), chunks=self.storage.load_all_chunks())

    @property
    def documents(self):
        return self._snapshot[0]

    @property
    def chunks(self):
        return self._snapshot[1]

    @property
    def retriever(self):
        return self._snapshot[2]

    def _fit_index(self, allow_external_ai=None, *, documents=None, chunks=None):
        # Publish metadata, chunks and a fully fitted index as one coherent state.
        docs = self.documents if documents is None else documents
        pieces = self.chunks if chunks is None else chunks
        retriever = TfidfRetriever(storage=self.storage)
        allowed = self.get_consent() if allow_external_ai is None else bool(allow_external_ai)
        retriever.fit(pieces, allow_remote=allowed)
        self._snapshot = (docs, pieces, retriever)

    def get_consent(self) -> bool:
        return self.storage.get_setting("allow_external_ai", "no") == "yes"

    def set_consent(self, allowed: bool) -> bool:
        self.storage.set_setting("allow_external_ai", "yes" if allowed else "no")
        return allowed

    def clear(self):
        self.storage.clear_all()
        self._fit_index(False, documents={}, chunks=[])

    def reindex(self):
        self._fit_index(documents=self.storage.load_all_documents(), chunks=self.storage.load_all_chunks())
        return {"documents": len(self.documents), "chunks": len(self.chunks)}

    def delete_document(self, name: str) -> bool:
        removed = self.storage.delete_document(name)
        if not removed and name not in self.documents:
            return False
        self._fit_index(documents={k: v for k, v in self.documents.items() if k != name},
                        chunks=[c for c in self.chunks if c["source"] != name])
        return True

    def ingest_files(self, files, allow_external_ai: bool | None = None, progress_cb=None):
        use_ai = self.get_consent() if allow_external_ai is None else bool(allow_external_ai)
        results = []
        pending_documents, pending_chunks = self.documents, self.chunks
        for file in files:
            safe_name = sanitize_filename(getattr(file, "name", "document"))
            try:
                data = file.getvalue()
                if self.public_limits:
                    self._check_public_upload(safe_name, data, pending_documents)
                content_hash = hashlib.sha256(data).hexdigest()
                doc_id = content_hash[:16]
                existing = self.storage.has_doc_id(doc_id)
                if existing:
                    results.append(
                        {
                            "name": safe_name,
                            "status": "duplicate",
                            "duplicate_of": existing,
                            "doc_id": doc_id,
                        }
                    )
                    continue

                if safe_name in pending_documents:
                    raise ExtractionError(
                        "A different document already uses this filename. Rename the upload or delete the old document.",
                        error_type="duplicate_name",
                    )
                info = extract_document(
                    safe_name,
                    data,
                    public_limits=self.public_limits,
                    allow_external_ai=use_ai,
                    content_hash=content_hash,
                    cache_get=self.storage.get_cached_page,
                    cache_set=self.storage.set_cached_page,
                    progress_cb=progress_cb,
                )
                text = info["text"].strip()
                if self.public_limits:
                    max_doc_chars = _env_int("IKRLS_GUEST_MAX_DOC_CHARS", 400_000)
                    max_ws_chars = _env_int("IKRLS_GUEST_MAX_WORKSPACE_CHARS", 800_000)
                    other_chars = sum(len(d["text"]) for name, d in pending_documents.items() if name != safe_name)
                    if len(text) > max_doc_chars or other_chars + len(text) > max_ws_chars:
                        raise ExtractionError(
                            f"Guest text limit reached ({max_doc_chars:,} chars per document; {max_ws_chars:,} per session).",
                            error_type="resource_limit",
                        )
                if not text:
                    raise ExtractionError("No readable text was extracted from the file.", error_type="empty_output")

                segments = info.get("segments") or [
                    {"page": 1, "section": "Document", "heading": "Document", "content_type": "text",
                     "extraction_method": info.get("extraction_method", "native"), "confidence": 100.0, "text": text}
                ]
                raw_chunks = chunk_segments(segments)
                if self.public_limits:
                    max_chunks = _env_int("IKRLS_GUEST_MAX_CHUNKS", 3000)
                    if len(raw_chunks) > max_chunks:
                        raise ExtractionError(
                            f"Document exceeds {max_chunks:,} searchable sections; split the file.",
                            error_type="resource_limit",
                        )
                doc_chunks = [
                    {
                        "source": safe_name,
                        "chunk_id": idx,
                        "page": ch["page"],
                        "section": ch["section"],
                        "heading": ch.get("heading", ch["section"]),
                        "content_type": ch["content_type"],
                        "extraction_method": ch.get("extraction_method", "native"),
                        "confidence": float(ch.get("confidence", 100.0)),
                        "text": ch["text"],
                    }
                    for idx, ch in enumerate(raw_chunks, 1)
                ]

                doc_status = info.get("status", "ok")
                indexed_pages = info.get("indexed_pages", info.get("pages", 1))
                failed_pages = info.get("failed_pages", [])
                warnings = info.get("warnings", [])
                extraction_method = info.get("extraction_method", "native")

                self.storage.save_document(
                    name=safe_name,
                    doc_id=doc_id,
                    doc_type=info.get("type", "unknown"),
                    pages=info.get("pages", 1),
                    size_bytes=len(data),
                    text=text,
                    chunks=doc_chunks,
                    content_hash=content_hash,
                    status=doc_status,
                    indexed_pages=indexed_pages,
                    failed_pages=failed_pages,
                    warnings=warnings,
                    extraction_method=extraction_method,
                )

                pending_documents = self.storage.load_all_documents()
                pending_chunks = [c for c in pending_chunks if c["source"] != safe_name] + doc_chunks
                results.append(
                    {
                        "name": safe_name,
                        "doc_id": doc_id,
                        "chunks": len(doc_chunks),
                        "pages": info.get("pages", 1),
                        "indexed_pages": indexed_pages,
                        "failed_pages": failed_pages,
                        "extraction_method": extraction_method,
                        "type": info.get("type", "unknown"),
                        "status": doc_status,
                        "warnings": warnings,
                    }
                )
            except ExtractionError as exc:
                results.append({
                    "name": safe_name,
                    "status": "error",
                    "error": str(exc),
                    "error_type": exc.error_type,
                    "retryable": exc.retryable,
                    "failed_pages": exc.failed_pages,
                })
            except ValueError as exc:
                results.append({"name": safe_name, "status": "error", "error": str(exc), "error_type": "validation_error", "retryable": False})
            except Exception:
                logging.getLogger(__name__).exception("Document ingestion failed")
                results.append({"name": safe_name, "status": "error", "error": "Could not safely process this document.", "error_type": "internal_error", "retryable": True})
        if progress_cb:
            progress_cb({"stage": "indexing"})
        self._fit_index(use_ai and self.get_consent(), documents=pending_documents, chunks=pending_chunks)
        return results

    def _check_public_upload(self, name, data, documents):
        max_mb = guest_upload_limits()["max_file_mb"]
        max_docs = _env_int("IKRLS_GUEST_MAX_DOCS", 0, minimum=0)
        limits = get_extraction_limits(public_limits=True)
        if len(data) > max_mb * 1024 * 1024:
            raise ExtractionError(f"Guest file limit: {max_mb} MB.", error_type="resource_limit")
        if max_docs and name not in documents and len(documents) >= max_docs:
            raise ExtractionError(f"Guest limit: {max_docs} documents. Delete one before uploading another.", error_type="resource_limit")
        max_ws_mb = _env_int("IKRLS_GUEST_MAX_WORKSPACE_MB", 100)
        if sum(d.get("size_bytes", 0) for d in documents.values()) + len(data) > max_ws_mb * 1024 * 1024:
            raise ExtractionError(f"Workspace storage budget ({max_ws_mb} MB) reached. Remove an unused document.", error_type="resource_limit")
        ext = Path(name).suffix.lower()
        if ext in {".docx", ".pptx", ".xlsx", ".odt", ".ods", ".odp", ".epub"}:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                entries = archive.infolist()
                if (len(entries) > limits["max_zip_entries"] or sum(e.file_size for e in entries) > limits["max_zip_total_bytes"]
                    or any(e.file_size > limits["max_zip_entry_bytes"] or e.flag_bits & 1 for e in entries)):
                    raise ExtractionError("Office archive exceeds guest safety limits.", error_type="resource_limit")
        if ext == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(data))
            if len(reader.pages) > limits["max_pdf_pages"]:
                raise ExtractionError(f"Guest PDF limit: {limits['max_pdf_pages']} pages.", error_type="resource_limit")

    def search(self, query: str, k: int = 5, sources: list[str] | None = None):
        return self.retriever.search(query, k, sources=sources, allow_remote=self.get_consent())

    def answer(self, question: str, k: int = 6, mode: str = "Detailed Learning", history=None,
               sources: list[str] | None = None, knowledge_mode="pdf_general", allow_external_ai=False):
        if knowledge_mode == "general":
            return tutor.answer(question, question, [], mode, "pdf_general", allow_external_ai, history)
        search_query = tutor.contextual_question(question, history)
        hits = self.retriever.search(search_query, k, sources=sources, allow_remote=allow_external_ai and self.get_consent()) if (sources is None or len(sources) > 0) else []
        return tutor.answer(question, search_query, hits, mode, knowledge_mode, allow_external_ai, history)

    def summarize(self, text: str, length: str = "medium"):
        return summarize_text(text, length=length)

    def extract_topics(self, text: str):
        return extract_topics(text)

    def generate_quiz(self, text: str, n: int = 7):
        return make_quiz(text, n=n)

    def generate_flashcards(self, text: str, n: int = 8):
        return make_flashcards(text, n=n)

    def generate_true_false(self, text: str, n: int = 6):
        return make_true_false(text, n=n)

    def generate_fill_blanks(self, text: str, n: int = 6):
        return make_fill_blanks(text, n=n)

    def generate_glossary(self, text: str, n: int = 10):
        return extract_glossary(text, n=n)

    def generate_formulas(self, text: str):
        return extract_formulas(text)

    def generate_important_questions(self, text: str, n: int = 6):
        return make_important_questions(text, n=n)

    def generate_revision_plan(self, doc_names: list[str]):
        return make_revision_plan(doc_names)

    def evaluate_answer(self, user_answer: str, reference_text: str):
        return evaluate_student_answer(user_answer, reference_text)

    def compare(self, a: str, b: str):
        return compare_texts(self.documents[a]["text"], self.documents[b]["text"])
