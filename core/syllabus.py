"""Phase 2: Syllabus intelligence — extraction, validation, review, and persistence."""
from __future__ import annotations

import json
import re
import uuid
from typing import Any, Callable, Dict, List, Optional

from core.storage import Storage

SUBJECT_RE = re.compile(r"^(?:subject|course)\s*(?:\d+|[IVX]+)?\s*[:\-–.]\s*(.+)$", re.IGNORECASE)
UNIT_RE = re.compile(r"^(?:unit|module)\s*(?:\d+|[IVX]+)?\s*[:\-–.]?\s*(.*)$", re.IGNORECASE)
CHAPTER_RE = re.compile(r"^(?:chapter|section|week)\s*(?:\d+|[IVX]+)?\s*[:\-–.]?\s*(.*)$", re.IGNORECASE)
BULLET_RE = re.compile(r"^(?:[-*•]|\d+[.)])\s+(.+)$")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def parse_syllabus_deterministic(raw_text: str, default_title: str = "Untitled Syllabus") -> Dict[str, Any]:
    """Deterministic fallback parser for syllabus text into Subject->Unit->Chapter->Topic."""
    lines = [ln.strip() for ln in (raw_text or "").splitlines() if ln.strip()]
    warnings: List[str] = []
    subjects: List[Dict[str, Any]] = []
    cur_subject: Optional[Dict[str, Any]] = None
    cur_unit: Optional[Dict[str, Any]] = None
    cur_chapter: Optional[Dict[str, Any]] = None

    def ensure_subject(name: str | None = None) -> Dict[str, Any]:
        nonlocal cur_subject, cur_unit, cur_chapter
        if cur_subject is None or name is not None:
            cur_subject = {
                "id": _new_id("sub"),
                "name": (name or default_title).strip()[:160],
                "confidence": 0.85 if name else 0.6,
                "units": [],
                "topics": [],
            }
            subjects.append(cur_subject)
            cur_unit = None
            cur_chapter = None
        return cur_subject

    def ensure_unit(name: str) -> Dict[str, Any]:
        nonlocal cur_unit, cur_chapter
        subj = ensure_subject()
        cur_unit = {
            "id": _new_id("unit"),
            "name": name.strip()[:160] or "General Unit",
            "confidence": 0.8,
            "chapters": [],
            "topics": [],
        }
        subj["units"].append(cur_unit)
        cur_chapter = None
        return cur_unit

    def ensure_chapter(name: str) -> Dict[str, Any]:
        nonlocal cur_chapter
        if cur_unit is None:
            ensure_unit("General Unit")
        cur_chapter = {
            "id": _new_id("chap"),
            "name": name.strip()[:160] or "General Chapter",
            "confidence": 0.78,
            "topics": [],
        }
        cur_unit["chapters"].append(cur_chapter)
        return cur_chapter

    for line in lines:
        m_sub = SUBJECT_RE.match(line)
        if m_sub:
            ensure_subject(m_sub.group(1))
            continue

        m_unit = UNIT_RE.match(line)
        if m_unit and len(line) < 180:
            unit_name = m_unit.group(1).strip() or line
            ensure_unit(unit_name)
            continue

        m_chap = CHAPTER_RE.match(line)
        if m_chap and len(line) < 180:
            chap_name = m_chap.group(1).strip() or line
            ensure_chapter(chap_name)
            continue

        m_bul = BULLET_RE.match(line)
        topic_text = m_bul.group(1).strip() if m_bul else line
        # Split comma/semicolon-separated short topic lists on a single line.
        parts = [p.strip(" .;:") for p in re.split(r"[;,]", topic_text) if p.strip(" .;:")] if len(topic_text) < 220 else [topic_text[:160]]
        for part in parts:
            if len(part) < 2:
                continue
            topic = {"id": _new_id("top"), "name": part[:160], "confidence": 0.72}
            if cur_chapter is not None:
                cur_chapter["topics"].append(topic)
            elif cur_unit is not None:
                cur_unit["topics"].append(topic)
            else:
                ensure_subject()["topics"].append(topic)

    if not subjects:
        warnings.append("No structured subjects or topics could be detected from the uploaded content.")
        confidence = 0.0
    else:
        total_topics = sum(
            len(s.get("topics", []))
            + sum(len(u.get("topics", [])) + sum(len(c.get("topics", [])) for c in u.get("chapters", [])) for u in s.get("units", []))
            for s in subjects
        )
        if total_topics == 0:
            warnings.append("Subjects were found, but no topics were extracted.")
        confidence = 0.76 if total_topics > 0 else 0.4

    return {
        "title": default_title.strip()[:160] or "Untitled Syllabus",
        "extraction_method": "deterministic",
        "confidence": round(confidence, 2),
        "warnings": warnings,
        "subjects": subjects,
    }


def validate_syllabus_payload(data: Any) -> Dict[str, Any]:
    """Strict schema validation for AI-extracted or user-edited syllabus JSON."""
    if not isinstance(data, dict):
        raise ValueError("Syllabus structure must be a JSON object.")
    raw_subjects = data.get("subjects")
    if not isinstance(raw_subjects, list):
        raise ValueError("Syllabus JSON must contain a 'subjects' list.")

    subjects: List[Dict[str, Any]] = []
    for s in raw_subjects:
        if not isinstance(s, dict) or not str(s.get("name", "")).strip():
            raise ValueError("Each subject must be an object with a non-empty 'name'.")
        units: List[Dict[str, Any]] = []
        for u in s.get("units", []) or []:
            if not isinstance(u, dict) or not str(u.get("name", "")).strip():
                raise ValueError("Each unit must have a non-empty 'name'.")
            chapters: List[Dict[str, Any]] = []
            for c in u.get("chapters", []) or []:
                if not isinstance(c, dict) or not str(c.get("name", "")).strip():
                    raise ValueError("Each chapter must have a non-empty 'name'.")
                c_topics = _normalize_topics(c.get("topics", []) or [])
                chapters.append(
                    {
                        "id": str(c.get("id") or _new_id("chap")),
                        "name": str(c["name"]).strip()[:160],
                        "confidence": _clamp_conf(c.get("confidence", 0.9)),
                        "topics": c_topics,
                    }
                )
            u_topics = _normalize_topics(u.get("topics", []) or [])
            units.append(
                {
                    "id": str(u.get("id") or _new_id("unit")),
                    "name": str(u["name"]).strip()[:160],
                    "confidence": _clamp_conf(u.get("confidence", 0.9)),
                    "chapters": chapters,
                    "topics": u_topics,
                }
            )
        s_topics = _normalize_topics(s.get("topics", []) or [])
        subjects.append(
            {
                "id": str(s.get("id") or _new_id("sub")),
                "name": str(s["name"]).strip()[:160],
                "confidence": _clamp_conf(s.get("confidence", 0.9)),
                "units": units,
                "topics": s_topics,
            }
        )

    warnings = data.get("warnings", [])
    if not isinstance(warnings, list):
        warnings = [str(warnings)]
    return {
        "title": str(data.get("title") or "Untitled Syllabus").strip()[:160],
        "confidence": _clamp_conf(data.get("confidence", 0.85)),
        "warnings": [str(w)[:300] for w in warnings[:20]],
        "subjects": subjects,
    }


def _normalize_topics(raw_topics: list) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for t in raw_topics:
        if isinstance(t, str) and t.strip():
            out.append({"id": _new_id("top"), "name": t.strip()[:160], "confidence": 0.85})
        elif isinstance(t, dict) and str(t.get("name", "")).strip():
            out.append(
                {
                    "id": str(t.get("id") or _new_id("top")),
                    "name": str(t["name"]).strip()[:160],
                    "confidence": _clamp_conf(t.get("confidence", 0.85)),
                }
            )
    return out


def _clamp_conf(val: Any) -> float:
    try:
        return round(max(0.0, min(1.0, float(val))), 2)
    except Exception:
        return 0.7


def extract_syllabus(
    raw_text: str,
    title: str,
    *,
    ai_extractor: Optional[Callable[[str], str]] = None,
    max_retries: int = 2,
) -> Dict[str, Any]:
    """Extract syllabus using optional AI extractor with strict validation and deterministic fallback."""
    if ai_extractor is not None:
        warnings: List[str] = []
        for attempt in range(max_retries):
            try:
                raw_json = ai_extractor(raw_text)
                parsed = json.loads(raw_json)
                validated = validate_syllabus_payload(parsed)
                validated["extraction_method"] = "gemini"
                validated["warnings"] = warnings + validated["warnings"]
                return validated
            except Exception as exc:
                warnings.append(f"AI extraction attempt {attempt + 1} failed: {type(exc).__name__}")
        fallback = parse_syllabus_deterministic(raw_text, default_title=title)
        fallback["warnings"] = warnings + ["Fell back to deterministic syllabus parser."] + fallback["warnings"]
        return fallback
    return parse_syllabus_deterministic(raw_text, default_title=title)


class SyllabusService:
    """Workspace-scoped persistence and editing for extracted syllabi."""

    def __init__(self, storage: Storage):
        self.storage = storage

    def create_from_text(
        self,
        workspace_id: str,
        title: str,
        raw_text: str,
        *,
        source_filename: str = "",
        ai_extractor: Optional[Callable[[str], str]] = None,
    ) -> Dict[str, Any]:
        extracted = extract_syllabus(raw_text, title=title, ai_extractor=ai_extractor)
        syl_id = _new_id("syl")
        with self.storage._connect() as conn:
            conn.execute(
                """
                INSERT INTO syllabi (id, workspace_id, title, source_filename, raw_text, status, extraction_method, confidence, warnings_json)
                VALUES (?, ?, ?, ?, ?, 'draft', ?, ?, ?)
                """,
                (
                    syl_id,
                    workspace_id,
                    extracted["title"],
                    source_filename[:255],
                    raw_text[:200_000],
                    extracted["extraction_method"],
                    extracted["confidence"],
                    json.dumps(extracted["warnings"], ensure_ascii=False),
                ),
            )
            self._persist_hierarchy(conn, workspace_id, syl_id, extracted["subjects"])
        return self.get_syllabus(workspace_id, syl_id)

    def _persist_hierarchy(self, conn, workspace_id: str, syllabus_id: str, subjects: List[Dict[str, Any]]) -> None:
        # Clear existing hierarchy rows for this syllabus (called inside a transaction).
        conn.execute("DELETE FROM syllabus_topics WHERE syllabus_id = ? AND workspace_id = ?", (syllabus_id, workspace_id))
        conn.execute("DELETE FROM subjects WHERE syllabus_id = ? AND workspace_id = ?", (syllabus_id, workspace_id))

        for s_idx, s in enumerate(subjects):
            sub_id = str(s.get("id") or _new_id("sub"))
            conn.execute(
                """
                INSERT INTO subjects (id, workspace_id, syllabus_id, name, position, confidence)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (sub_id, workspace_id, syllabus_id, s["name"], s_idx, float(s.get("confidence", 0.9))),
            )
            for t_idx, t in enumerate(s.get("topics", []) or []):
                conn.execute(
                    """
                    INSERT INTO syllabus_topics (id, workspace_id, syllabus_id, subject_id, unit_id, chapter_id, name, position, confidence)
                    VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, ?)
                    """,
                    (str(t.get("id") or _new_id("top")), workspace_id, syllabus_id, sub_id, t["name"], t_idx, float(t.get("confidence", 0.85))),
                )
            for u_idx, u in enumerate(s.get("units", []) or []):
                unit_id = str(u.get("id") or _new_id("unit"))
                conn.execute(
                    """
                    INSERT INTO syllabus_units (id, workspace_id, subject_id, name, position, confidence)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (unit_id, workspace_id, sub_id, u["name"], u_idx, float(u.get("confidence", 0.9))),
                )
                for t_idx, t in enumerate(u.get("topics", []) or []):
                    conn.execute(
                        """
                        INSERT INTO syllabus_topics (id, workspace_id, syllabus_id, subject_id, unit_id, chapter_id, name, position, confidence)
                        VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?)
                        """,
                        (str(t.get("id") or _new_id("top")), workspace_id, syllabus_id, sub_id, unit_id, t["name"], t_idx, float(t.get("confidence", 0.85))),
                    )
                for c_idx, c in enumerate(u.get("chapters", []) or []):
                    chap_id = str(c.get("id") or _new_id("chap"))
                    conn.execute(
                        """
                        INSERT INTO syllabus_chapters (id, workspace_id, unit_id, name, position, confidence)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (chap_id, workspace_id, unit_id, c["name"], c_idx, float(c.get("confidence", 0.9))),
                    )
                    for t_idx, t in enumerate(c.get("topics", []) or []):
                        conn.execute(
                            """
                            INSERT INTO syllabus_topics (id, workspace_id, syllabus_id, subject_id, unit_id, chapter_id, name, position, confidence)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (str(t.get("id") or _new_id("top")), workspace_id, syllabus_id, sub_id, unit_id, chap_id, t["name"], t_idx, float(t.get("confidence", 0.85))),
                        )

    def list_syllabi(self, workspace_id: str) -> List[Dict[str, Any]]:
        with self.storage._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, title, source_filename, status, extraction_method, confidence, warnings_json, created_at, updated_at, confirmed_at
                FROM syllabi
                WHERE workspace_id = ?
                ORDER BY created_at DESC
                """,
                (workspace_id,),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "title": r["title"],
                "source_filename": r["source_filename"],
                "status": r["status"],
                "extraction_method": r["extraction_method"],
                "confidence": r["confidence"],
                "warnings": json.loads(r["warnings_json"] or "[]"),
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
                "confirmed_at": r["confirmed_at"],
            }
            for r in rows
        ]

    def get_syllabus(self, workspace_id: str, syllabus_id: str) -> Optional[Dict[str, Any]]:
        with self.storage._connect() as conn:
            syl = conn.execute(
                """
                SELECT id, workspace_id, title, source_filename, status, extraction_method, confidence, warnings_json, created_at, updated_at, confirmed_at
                FROM syllabi
                WHERE id = ? AND workspace_id = ?
                """,
                (syllabus_id, workspace_id),
            ).fetchone()
            if not syl:
                return None

            sub_rows = conn.execute(
                "SELECT id, name, position, confidence FROM subjects WHERE syllabus_id = ? AND workspace_id = ? ORDER BY position ASC",
                (syllabus_id, workspace_id),
            ).fetchall()
            unit_rows = conn.execute(
                """
                SELECT u.id, u.subject_id, u.name, u.position, u.confidence
                FROM syllabus_units u
                JOIN subjects s ON s.id = u.subject_id
                WHERE s.syllabus_id = ? AND u.workspace_id = ?
                ORDER BY u.position ASC
                """,
                (syllabus_id, workspace_id),
            ).fetchall()
            chap_rows = conn.execute(
                """
                SELECT c.id, c.unit_id, c.name, c.position, c.confidence
                FROM syllabus_chapters c
                JOIN syllabus_units u ON u.id = c.unit_id
                JOIN subjects s ON s.id = u.subject_id
                WHERE s.syllabus_id = ? AND c.workspace_id = ?
                ORDER BY c.position ASC
                """,
                (syllabus_id, workspace_id),
            ).fetchall()
            topic_rows = conn.execute(
                """
                SELECT id, subject_id, unit_id, chapter_id, name, position, confidence
                FROM syllabus_topics
                WHERE syllabus_id = ? AND workspace_id = ?
                ORDER BY position ASC
                """,
                (syllabus_id, workspace_id),
            ).fetchall()

        chapters_by_unit: Dict[str, List[Dict[str, Any]]] = {}
        chap_map: Dict[str, Dict[str, Any]] = {}
        for c in chap_rows:
            obj = {"id": c["id"], "name": c["name"], "position": c["position"], "confidence": c["confidence"], "topics": []}
            chap_map[c["id"]] = obj
            chapters_by_unit.setdefault(c["unit_id"], []).append(obj)

        units_by_sub: Dict[str, List[Dict[str, Any]]] = {}
        unit_map: Dict[str, Dict[str, Any]] = {}
        for u in unit_rows:
            obj = {
                "id": u["id"],
                "name": u["name"],
                "position": u["position"],
                "confidence": u["confidence"],
                "chapters": chapters_by_unit.get(u["id"], []),
                "topics": [],
            }
            unit_map[u["id"]] = obj
            units_by_sub.setdefault(u["subject_id"], []).append(obj)

        sub_map: Dict[str, Dict[str, Any]] = {}
        subjects: List[Dict[str, Any]] = []
        for s in sub_rows:
            obj = {
                "id": s["id"],
                "name": s["name"],
                "position": s["position"],
                "confidence": s["confidence"],
                "units": units_by_sub.get(s["id"], []),
                "topics": [],
            }
            sub_map[s["id"]] = obj
            subjects.append(obj)

        for t in topic_rows:
            tobj = {"id": t["id"], "name": t["name"], "position": t["position"], "confidence": t["confidence"]}
            if t["chapter_id"] and t["chapter_id"] in chap_map:
                chap_map[t["chapter_id"]]["topics"].append(tobj)
            elif t["unit_id"] and t["unit_id"] in unit_map:
                unit_map[t["unit_id"]]["topics"].append(tobj)
            elif t["subject_id"] in sub_map:
                sub_map[t["subject_id"]]["topics"].append(tobj)

        return {
            "id": syl["id"],
            "title": syl["title"],
            "source_filename": syl["source_filename"],
            "status": syl["status"],
            "extraction_method": syl["extraction_method"],
            "confidence": syl["confidence"],
            "warnings": json.loads(syl["warnings_json"] or "[]"),
            "created_at": syl["created_at"],
            "updated_at": syl["updated_at"],
            "confirmed_at": syl["confirmed_at"],
            "subjects": subjects,
        }

    def update_hierarchy(self, workspace_id: str, syllabus_id: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        validated = validate_syllabus_payload(payload)
        with self.storage._connect() as conn:
            exists = conn.execute(
                "SELECT id FROM syllabi WHERE id = ? AND workspace_id = ?",
                (syllabus_id, workspace_id),
            ).fetchone()
            if not exists:
                return None
            conn.execute(
                """
                UPDATE syllabi
                SET title = ?, updated_at = datetime('now')
                WHERE id = ? AND workspace_id = ?
                """,
                (validated["title"], syllabus_id, workspace_id),
            )
            self._persist_hierarchy(conn, workspace_id, syllabus_id, validated["subjects"])
        return self.get_syllabus(workspace_id, syllabus_id)

    def confirm_syllabus(self, workspace_id: str, syllabus_id: str) -> Optional[Dict[str, Any]]:
        with self.storage._connect() as conn:
            cur = conn.execute(
                """
                UPDATE syllabi
                SET status = 'confirmed', confirmed_at = datetime('now'), updated_at = datetime('now')
                WHERE id = ? AND workspace_id = ?
                """,
                (syllabus_id, workspace_id),
            )
            if cur.rowcount == 0:
                return None
        return self.get_syllabus(workspace_id, syllabus_id)

    def delete_syllabus(self, workspace_id: str, syllabus_id: str) -> bool:
        with self.storage._connect() as conn:
            cur = conn.execute(
                "DELETE FROM syllabi WHERE id = ? AND workspace_id = ?",
                (syllabus_id, workspace_id),
            )
            return cur.rowcount > 0

    def get_topic(self, workspace_id: str, topic_id: str) -> Optional[Dict[str, Any]]:
        with self.storage._connect() as conn:
            row = conn.execute(
                """
                SELECT t.id, t.workspace_id, t.syllabus_id, t.subject_id, t.unit_id, t.chapter_id, t.name,
                       s.name AS subject_name, u.name AS unit_name, c.name AS chapter_name
                FROM syllabus_topics t
                JOIN subjects s ON s.id = t.subject_id
                LEFT JOIN syllabus_units u ON u.id = t.unit_id
                LEFT JOIN syllabus_chapters c ON c.id = t.chapter_id
                WHERE t.id = ? AND t.workspace_id = ?
                """,
                (topic_id, workspace_id),
            ).fetchone()
        if not row:
            return None
        return dict(row)
