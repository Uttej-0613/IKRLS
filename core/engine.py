from __future__ import annotations
import hashlib
import re
import io
import zipfile
from pathlib import Path
from .extractors import extract_document, sanitize_filename
from .retriever import TfidfRetriever
from .storage import Storage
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


class IKRLSApp:
    def __init__(self, db_path=None, public_limits=False):
        self.public_limits = public_limits
        self.storage = Storage(db_path=db_path)
        self.documents = self.storage.load_all_documents()
        self.chunks = self.storage.load_all_chunks()
        self.retriever = TfidfRetriever()
        if self.chunks:
            self.retriever.fit(self.chunks)

    def clear(self):
        self.storage.clear_all()
        self.documents.clear()
        self.chunks.clear()
        self.retriever.clear()

    def reindex(self):
        self.documents = self.storage.load_all_documents()
        self.chunks = self.storage.load_all_chunks()
        self.retriever.fit(self.chunks)
        return {"documents": len(self.documents), "chunks": len(self.chunks)}

    def delete_document(self, name: str) -> bool:
        removed = self.storage.delete_document(name)
        if not removed and name not in self.documents:
            return False
        self.documents.pop(name, None)
        self.chunks = [c for c in self.chunks if c["source"] != name]
        self.retriever.fit(self.chunks)
        return True

    def ingest_files(self, files):
        results = []
        for file in files:
            safe_name = sanitize_filename(getattr(file, "name", "document"))
            try:
                data = file.getvalue()
                if self.public_limits:
                    self._check_public_upload(safe_name, data)
                doc_id = hashlib.sha256(data).hexdigest()[:16]
                existing = self.storage.has_doc_id(doc_id)
                if existing and existing != safe_name:
                    results.append(
                        {
                            "name": safe_name,
                            "status": "duplicate",
                            "duplicate_of": existing,
                            "doc_id": doc_id,
                        }
                    )
                    continue

                info = extract_document(safe_name, data)
                text = info["text"].strip()
                if self.public_limits:
                    other_chars = sum(len(d["text"]) for name, d in self.documents.items() if name != safe_name)
                    if len(text) > 200_000 or other_chars + len(text) > 400_000:
                        raise ValueError("Guest text limit reached (200,000 characters per document; 400,000 per session).")
                if not text:
                    raise ValueError("No readable text was extracted from the file.")

                segments = info.get("segments") or [
                    {"page": 1, "section": "Document", "content_type": "text", "text": text}
                ]
                raw_chunks = chunk_segments(segments)
                doc_chunks = [
                    {
                        "source": safe_name,
                        "chunk_id": idx,
                        "page": ch["page"],
                        "section": ch["section"],
                        "content_type": ch["content_type"],
                        "text": ch["text"],
                    }
                    for idx, ch in enumerate(raw_chunks, 1)
                ]

                self.storage.save_document(
                    name=safe_name,
                    doc_id=doc_id,
                    doc_type=info.get("type", "unknown"),
                    pages=info.get("pages", 1),
                    size_bytes=len(data),
                    text=text,
                    chunks=doc_chunks,
                )

                self.documents = self.storage.load_all_documents()
                self.chunks = [c for c in self.chunks if c["source"] != safe_name] + doc_chunks
                results.append(
                    {
                        "name": safe_name,
                        "doc_id": doc_id,
                        "chunks": len(doc_chunks),
                        "pages": info.get("pages", 1),
                        "type": info.get("type", "unknown"),
                        "status": "ok",
                    }
                )
            except Exception as exc:
                results.append({"name": safe_name, "status": "error", "error": str(exc)})
        self.retriever.fit(self.chunks)
        return results

    def _check_public_upload(self, name, data):
        if len(data) > 5 * 1024 * 1024:
            raise ValueError("Guest file limit: 5 MB.")
        if name not in self.documents and len(self.documents) >= 5:
            raise ValueError("Guest limit: 5 documents. Delete one before uploading another.")
        ext = Path(name).suffix.lower()
        if ext in {".docx", ".pptx", ".xlsx", ".odt"}:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                entries = archive.infolist()
                if (len(entries) > 500 or sum(e.file_size for e in entries) > 20 * 1024 * 1024
                    or any(e.file_size > 10 * 1024 * 1024 or e.flag_bits & 1 for e in entries)):
                    raise ValueError("Office archive exceeds guest safety limits.")
        if ext == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(data))
            if len(reader.pages) > 50:
                raise ValueError("Guest PDF limit: 50 pages.")

    def search(self, query: str, k: int = 5, sources: list[str] | None = None):
        return self.retriever.search(query, k, sources=sources)

    def answer(self, question: str, k: int = 6, mode: str = "Detailed Learning", history=None, sources: list[str] | None = None):
        hits = self.search(question, k, sources=sources)
        if not hits:
            return {
                "answer": (
                    "### Insufficient Context\n"
                    "I could not find supporting information for this question in the uploaded documents. "
                    "Please upload relevant study material or rephrase your question."
                ),
                "mode": mode,
                "sources": [],
            }

        q_words = set(re.findall(r"\b[a-zA-Z]{3,}\b", question.lower()))
        candidates = []
        seen_sents = set()
        for hit in hits:
            for sentence in re.split(r"(?<=[.!?])\s+", hit["text"]):
                s_clean = sentence.strip()
                if len(s_clean) < 15 or s_clean.lower() in seen_sents:
                    continue
                seen_sents.add(s_clean.lower())
                words = set(re.findall(r"\b[a-zA-Z]{3,}\b", s_clean.lower()))
                overlap = len(q_words & words)
                candidates.append((overlap, hit["score"], s_clean))

        candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
        selected = [x[2] for x in candidates[:6]] or [hits[0]["text"]]
        core_text = " ".join(selected)
        bullets = "\n".join(f"- {s}" for s in selected[:4])
        src_list = ", ".join(sorted({f"{h['source']} (Page {h.get('page', 1)})" for h in hits[:3]}))

        m = mode.lower()
        if "simple" in m:
            formatted = (
                f"### Topic\n{question}\n\n"
                f"### Simple meaning\n{selected[0]}\n\n"
                f"### Important points\n{bullets}\n\n"
                f"### Source\n{src_list}"
            )
        elif "exam" in m:
            formatted = (
                f"### Topic\n{question}\n\n"
                f"### 2-Mark Definition\n{selected[0]}\n\n"
                f"### 5-Mark / 10-Mark Explanation\n{core_text}\n\n"
                f"### Key Points to Write\n{bullets}\n\n"
                f"### Source\n{src_list}"
            )
        elif "quick" in m or "revision" in m:
            formatted = (
                f"### Quick Revision: {question}\n\n"
                f"### Key Takeaways\n{bullets}\n\n"
                f"### Source\n{src_list}"
            )
        elif "step" in m:
            steps = "\n".join(f"{i+1}. {s}" for i, s in enumerate(selected[:5]))
            formatted = (
                f"### Step-by-Step Learning: {question}\n\n"
                f"### How it works\n{steps}\n\n"
                f"### Source\n{src_list}"
            )
        elif "compare" in m:
            formatted = (
                f"### Concept Comparison: {question}\n\n"
                f"### Key Points from Sources\n{bullets}\n\n"
                f"### Source\n{src_list}"
            )
        elif "example" in m:
            formatted = (
                f"### Example-Based Learning: {question}\n\n"
                f"### Concept\n{selected[0]}\n\n"
                f"### Grounded Context & Examples\n{core_text}\n\n"
                f"### Source\n{src_list}"
            )
        elif "doubt" in m:
            formatted = (
                f"### Doubt Clarification: {question}\n\n"
                f"### Clear Explanation\n{core_text}\n\n"
                f"### Key Facts to Remember\n{bullets}\n\n"
                f"### Source\n{src_list}"
            )
        elif "teach" in m:
            formatted = (
                f"### Mini-Lesson: {question}\n\n"
                f"### Explanation\n{core_text}\n\n"
                f"### Check Yourself\nCan you summarize the main idea of '{selected[0][:80]}...' in your own words?\n\n"
                f"### Source\n{src_list}"
            )
        else:  # Detailed Learning
            formatted = (
                f"### Topic\n{question}\n\n"
                f"### Simple meaning\n{selected[0]}\n\n"
                f"### Detailed explanation\n{core_text}\n\n"
                f"### Important points\n{bullets}\n\n"
                f"### Source\n{src_list}"
            )

        return {"answer": formatted, "mode": mode, "sources": hits}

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
