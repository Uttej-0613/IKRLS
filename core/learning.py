"""Phase 3: Persistent AI learning engine — topic Q&A, materials, PDF export, and quizzes."""
from __future__ import annotations

import hashlib
import json
import re
import textwrap
import uuid
from typing import Any, Dict, List, Optional

from core.storage import Storage

MATERIAL_TYPES = {
    "detailed_notes": "Detailed Notes",
    "simple_explanation": "Simple Explanation",
    "quick_revision": "Quick Revision Notes",
    "exam_answers": "Exam-Oriented Answers",
    "important_questions": "Important Questions",
    "flashcards": "Flashcards",
    "glossary": "Glossary",
    "formula_sheet": "Formula Sheet",
    "revision_guide": "Revision Guide",
}

DIFFICULTIES = {"easy", "medium", "hard"}


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _compute_source_version(chunks: List[Dict[str, Any]], topic_name: str) -> str:
    sig = f"{topic_name}||" + "|".join(
        f"{c.get('source','')}:{c.get('page',1)}:{hashlib.sha256(str(c.get('text','')).encode('utf-8')).hexdigest()[:12]}"
        for c in chunks[:12]
    )
    return hashlib.sha256(sig.encode("utf-8")).hexdigest()[:24]


def _classify_sources(chunks: List[Dict[str, Any]], used_ai_supplement: bool) -> str:
    if chunks and not used_ai_supplement:
        return "uploaded_source"
    if chunks and used_ai_supplement:
        return "mixed"
    return "ai_supplementary"


def _safe_pdf_text(text: str) -> str:
    # Transliterate non-latin1 characters cleanly for Type1 Helvetica PDF output.
    cleaned = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    cleaned = cleaned.encode("latin-1", errors="replace").decode("latin-1")
    return cleaned.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def render_material_pdf(title: str, material_type: str, classification: str, content: str) -> bytes:
    """Generate a clean, multi-page PDF document using pure Python (zero binary deps)."""
    lines: List[str] = [
        title,
        f"Type: {MATERIAL_TYPES.get(material_type, material_type)} | Classification: {classification}",
        "-" * 72,
        "",
    ]
    for paragraph in (content or "").splitlines():
        if not paragraph.strip():
            lines.append("")
            continue
        lines.extend(textwrap.wrap(paragraph, width=82) or [""])

    lines_per_page = 46
    pages_lines = [lines[i : i + lines_per_page] for i in range(0, max(1, len(lines)), lines_per_page)]

    objects: List[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog_id = add_obj(b"")  # placeholder
    pages_id = add_obj(b"")    # placeholder
    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    page_ids: List[int] = []
    for p_lines in pages_lines:
        stream_cmds = ["BT", "/F1 10 Tf", "50 750 Td", "14 TL"]
        for ln in p_lines:
            stream_cmds.append(f"({_safe_pdf_text(ln)}) Tj T*")
        stream_cmds.append("ET")
        stream_bytes = "\n".join(stream_cmds).encode("latin-1", errors="replace")
        content_obj = (
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream"
        )
        content_id = add_obj(content_obj)
        page_obj = (
            f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode("ascii")
        page_ids.append(add_obj(page_obj))

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[pages_id - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
    objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("ascii")

    out = bytearray(b"%PDF-1.4\n")
    offsets: List[int] = [0]
    for idx, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(obj)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


class LearningService:
    """Topic-scoped Q&A, persistent study materials, PDF export, and server-graded quizzes."""

    def __init__(self, storage: Storage):
        self.storage = storage

    def _retrieve_topic_chunks(self, engine, topic_name: str, question: str = "", k: int = 6) -> List[Dict[str, Any]]:
        query = f"{topic_name} {question}".strip()
        try:
            hits = engine.retriever.search(query, k=k) if engine and getattr(engine, "retriever", None) else []
        except Exception:
            hits = []
        return hits or []

    def _format_sources(self, chunks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        sources: List[Dict[str, Any]] = []
        for c in chunks[:8]:
            sources.append(
                {
                    "source": c.get("source", ""),
                    "page": c.get("page", 1),
                    "section": c.get("section", ""),
                    "score": round(float(c.get("score", 0.0)), 4),
                    "snippet": str(c.get("text", ""))[:220],
                }
            )
        return sources

    def answer_topic_question(self, workspace_id: str, topic: Dict[str, Any], engine, question: str) -> Dict[str, Any]:
        chunks = self._retrieve_topic_chunks(engine, topic["name"], question=question, k=6)
        sources = self._format_sources(chunks)
        if not chunks:
            return {
                "topic_id": topic["id"],
                "topic_name": topic["name"],
                "question": question,
                "answer": (
                    f"### Insufficient Context\n\n"
                    f"No uploaded source material matched **{topic['name']}** for this question. "
                    f"Upload relevant notes or documents to receive cited, source-grounded answers."
                ),
                "classification": "ai_supplementary",
                "insufficient_context": True,
                "sources": [],
            }
        excerpts = [f"- ({c.get('source', 'doc')}, p.{c.get('page', 1)}): {str(c.get('text', '')).strip()[:260]}" for c in chunks[:4]]
        answer = (
            f"### {topic['name']} — Grounded Answer\n\n"
            f"**Question:** {question}\n\n"
            f"**Evidence from your uploaded sources:**\n" + "\n".join(excerpts)
        )
        return {
            "topic_id": topic["id"],
            "topic_name": topic["name"],
            "question": question,
            "answer": answer,
            "classification": "uploaded_source",
            "insufficient_context": False,
            "sources": sources,
        }

    def generate_material(
        self,
        workspace_id: str,
        topic: Dict[str, Any],
        engine,
        material_type: str,
        *,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        if material_type not in MATERIAL_TYPES:
            raise ValueError(f"Unsupported material_type. Choose one of: {sorted(MATERIAL_TYPES)}")

        chunks = self._retrieve_topic_chunks(engine, topic["name"], k=8)
        source_version = _compute_source_version(chunks, topic["name"])
        cache_key = hashlib.sha256(
            f"{workspace_id}:{topic['id']}:{material_type}:{source_version}".encode("utf-8")
        ).hexdigest()[:32]

        if not force_refresh:
            with self.storage._connect() as conn:
                cached = conn.execute(
                    """
                    SELECT * FROM study_materials
                    WHERE workspace_id = ? AND cache_key = ?
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    (workspace_id, cache_key),
                ).fetchone()
                if cached:
                    out = self._material_row(cached)
                    out["cached"] = True
                    return out

        label = MATERIAL_TYPES[material_type]
        sources = self._format_sources(chunks)
        if chunks:
            body_lines = [f"# {topic['name']} — {label}", "", "## Source-Grounded Points"]
            for idx, c in enumerate(chunks[:6], start=1):
                snippet = str(c.get("text", "")).strip().replace("\n", " ")[:320]
                body_lines.append(f"{idx}. [{c.get('source','source')}, p.{c.get('page',1)}] {snippet}")
            classification = _classify_sources(chunks, used_ai_supplement=False)
        else:
            body_lines = [
                f"# {topic['name']} — {label}",
                "",
                "No uploaded source material matched this topic yet.",
                "This placeholder is marked as ai_supplementary so it is never confused with uploaded source facts.",
                f"Suggested next step: Upload notes covering '{topic['name']}' and regenerate.",
            ]
            classification = _classify_sources(chunks, used_ai_supplement=True)

        mat_id = _new_id("mat")
        content = "\n".join(body_lines)
        title = f"{topic['name']} — {label}"

        with self.storage._connect() as conn:
            conn.execute(
                """
                INSERT INTO study_materials (
                    id, workspace_id, topic_id, material_type, title, content,
                    classification, sources_json, cache_key, source_version, version
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (
                    mat_id,
                    workspace_id,
                    topic["id"],
                    material_type,
                    title,
                    content,
                    classification,
                    json.dumps(sources, ensure_ascii=False),
                    cache_key,
                    source_version,
                ),
            )
            row = conn.execute("SELECT * FROM study_materials WHERE id = ?", (mat_id,)).fetchone()
        out = self._material_row(row)
        out["cached"] = False
        return out

    def list_materials(self, workspace_id: str, topic_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self.storage._connect() as conn:
            if topic_id:
                rows = conn.execute(
                    "SELECT * FROM study_materials WHERE workspace_id = ? AND topic_id = ? ORDER BY created_at DESC",
                    (workspace_id, topic_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM study_materials WHERE workspace_id = ? ORDER BY created_at DESC",
                    (workspace_id,),
                ).fetchall()
        return [self._material_row(r) for r in rows]

    def get_material(self, workspace_id: str, material_id: str) -> Optional[Dict[str, Any]]:
        with self.storage._connect() as conn:
            row = conn.execute(
                "SELECT * FROM study_materials WHERE id = ? AND workspace_id = ?",
                (material_id, workspace_id),
            ).fetchone()
        return self._material_row(row) if row else None

    def _material_row(self, row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "topic_id": row["topic_id"],
            "material_type": row["material_type"],
            "title": row["title"],
            "content": row["content"],
            "classification": row["classification"],
            "sources": json.loads(row["sources_json"] or "[]"),
            "cache_key": row["cache_key"],
            "source_version": row["source_version"],
            "version": row["version"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def generate_quiz(
        self,
        workspace_id: str,
        topic: Dict[str, Any],
        engine,
        *,
        question_count: int = 5,
        difficulty: str = "medium",
    ) -> Dict[str, Any]:
        q_count = max(1, min(15, int(question_count)))
        diff = difficulty if difficulty in DIFFICULTIES else "medium"
        chunks = self._retrieve_topic_chunks(engine, topic["name"], k=max(6, q_count))

        questions: List[Dict[str, Any]] = []
        sentences: List[str] = []
        for c in chunks:
            for s in re.split(r"(?<=[.!?])\s+", str(c.get("text", ""))):
                st = s.strip()
                if 25 <= len(st) <= 220:
                    sentences.append(st)

        for i in range(q_count):
            qid = f"q{i + 1}"
            if i < len(sentences):
                sent = sentences[i]
                words = [w.strip(".,;:()[]\"'") for w in sent.split() if len(w.strip(".,;:()[]\"'")) > 5]
                key_term = words[0] if words else topic["name"]
                prompt = f"According to your notes on {topic['name']}, which concept best matches: \"{sent.replace(key_term, '_____', 1)}\"?"
                options = [
                    key_term,
                    f"Unrelated concept {i + 1}",
                    f"Alternative term {i + 2}",
                    "None of the above",
                ]
                correct_index = 0
                explanation = f"Source evidence states: {sent}"
            else:
                prompt = f"Which statement best describes the focus of '{topic['name']}' (Question {i + 1}, {diff})?"
                options = [
                    f"Core principles and applications of {topic['name']}",
                    "Unrelated historical trivia",
                    "Random formatting guidelines",
                    "None of the above",
                ]
                correct_index = 0
                explanation = f"This question checks foundational understanding of {topic['name']}."
            questions.append(
                {
                    "id": qid,
                    "prompt": prompt,
                    "options": options,
                    "correct_index": correct_index,
                    "explanation": explanation,
                }
            )

        classification = _classify_sources(chunks, used_ai_supplement=len(sentences) < q_count)
        quiz_id = _new_id("qz")
        title = f"{topic['name']} Practice Quiz ({diff.title()})"
        with self.storage._connect() as conn:
            conn.execute(
                """
                INSERT INTO quizzes (id, workspace_id, topic_id, title, difficulty, questions_json, classification)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (quiz_id, workspace_id, topic["id"], title, diff, json.dumps(questions, ensure_ascii=False), classification),
            )
        return self.get_quiz(workspace_id, quiz_id, include_answers=False)  # type: ignore[return-value]

    def get_quiz(self, workspace_id: str, quiz_id: str, *, include_answers: bool = False) -> Optional[Dict[str, Any]]:
        with self.storage._connect() as conn:
            row = conn.execute(
                "SELECT * FROM quizzes WHERE id = ? AND workspace_id = ?",
                (quiz_id, workspace_id),
            ).fetchone()
        if not row:
            return None
        raw_qs = json.loads(row["questions_json"] or "[]")
        safe_qs = []
        for q in raw_qs:
            item = {"id": q["id"], "prompt": q["prompt"], "options": q["options"]}
            if include_answers:
                item["correct_index"] = q["correct_index"]
                item["explanation"] = q.get("explanation", "")
            safe_qs.append(item)
        return {
            "id": row["id"],
            "topic_id": row["topic_id"],
            "title": row["title"],
            "difficulty": row["difficulty"],
            "classification": row["classification"],
            "question_count": len(safe_qs),
            "questions": safe_qs,
            "created_at": row["created_at"],
        }

    def list_quizzes(self, workspace_id: str, topic_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self.storage._connect() as conn:
            if topic_id:
                rows = conn.execute(
                    "SELECT * FROM quizzes WHERE workspace_id = ? AND topic_id = ? ORDER BY created_at DESC",
                    (workspace_id, topic_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM quizzes WHERE workspace_id = ? ORDER BY created_at DESC",
                    (workspace_id,),
                ).fetchall()
        out = []
        for r in rows:
            qs = json.loads(r["questions_json"] or "[]")
            out.append(
                {
                    "id": r["id"],
                    "topic_id": r["topic_id"],
                    "title": r["title"],
                    "difficulty": r["difficulty"],
                    "classification": r["classification"],
                    "question_count": len(qs),
                    "created_at": r["created_at"],
                }
            )
        return out

    def submit_quiz(
        self,
        workspace_id: str,
        quiz_id: str,
        answers: Dict[str, int],
        *,
        submission_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_key = (submission_key or "").strip()[:128] or None
        with self.storage._connect() as conn:
            if clean_key:
                dup = conn.execute(
                    "SELECT * FROM quiz_attempts WHERE workspace_id = ? AND quiz_id = ? AND submission_key = ?",
                    (workspace_id, quiz_id, clean_key),
                ).fetchone()
                if dup:
                    raise ValueError("This quiz submission has already been recorded.")

            quiz = conn.execute(
                "SELECT * FROM quizzes WHERE id = ? AND workspace_id = ?",
                (quiz_id, workspace_id),
            ).fetchone()
            if not quiz:
                raise LookupError("Quiz not found.")

            questions = json.loads(quiz["questions_json"] or "[]")
            results: List[Dict[str, Any]] = []
            correct = 0
            for q in questions:
                submitted = answers.get(q["id"])
                is_correct = isinstance(submitted, int) and submitted == q["correct_index"]
                if is_correct:
                    correct += 1
                results.append(
                    {
                        "question_id": q["id"],
                        "submitted_index": submitted,
                        "correct_index": q["correct_index"],
                        "is_correct": is_correct,
                        "explanation": q.get("explanation", ""),
                    }
                )
            total = len(questions)
            incorrect = total - correct
            score_percent = round((correct / total) * 100.0, 2) if total > 0 else 0.0
            attempt_id = _new_id("att")
            conn.execute(
                """
                INSERT INTO quiz_attempts (
                    id, workspace_id, quiz_id, topic_id, submission_key,
                    answers_json, results_json, score_percent, correct_count, incorrect_count, total_questions
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt_id,
                    workspace_id,
                    quiz_id,
                    quiz["topic_id"],
                    clean_key,
                    json.dumps(answers),
                    json.dumps(results, ensure_ascii=False),
                    score_percent,
                    correct,
                    incorrect,
                    total,
                ),
            )
            row = conn.execute("SELECT * FROM quiz_attempts WHERE id = ?", (attempt_id,)).fetchone()
        return self._attempt_row(row)

    def list_attempts(self, workspace_id: str, quiz_id: Optional[str] = None, topic_id: Optional[str] = None) -> List[Dict[str, Any]]:
        query = "SELECT * FROM quiz_attempts WHERE workspace_id = ?"
        params: List[Any] = [workspace_id]
        if quiz_id:
            query += " AND quiz_id = ?"
            params.append(quiz_id)
        if topic_id:
            query += " AND topic_id = ?"
            params.append(topic_id)
        query += " ORDER BY created_at DESC"
        with self.storage._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._attempt_row(r) for r in rows]

    def _attempt_row(self, row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "quiz_id": row["quiz_id"],
            "topic_id": row["topic_id"],
            "answers": json.loads(row["answers_json"] or "{}"),
            "results": json.loads(row["results_json"] or "[]"),
            "score_percent": row["score_percent"],
            "correct_count": row["correct_count"],
            "incorrect_count": row["incorrect_count"],
            "total_questions": row["total_questions"],
            "created_at": row["created_at"],
        }
