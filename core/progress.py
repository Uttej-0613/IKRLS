"""Phase 4: Learning Progress & Intelligence.

Provides:
  - Persistent topic-level progress (`not_started`, `in_progress`, `completed`)
  - Server-timestamped learning activity tracking with deduplication
  - Backend-computed overall / subject / unit / topic progress analytics
  - Persisted quiz performance analytics & weak-topic identification
  - Evidence-based, cached study recommendations & explicit completion confirmations
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.storage import Storage

VALID_STATUSES = {"not_started", "in_progress", "completed"}
VALID_COMPLETION_SOURCES = {"student", "system_confirmed"}
VALID_ACTIVITY_TYPES = {
    "topic_opened",
    "study_session_started",
    "study_session_ended",
    "material_generated",
    "material_viewed",
    "ai_question_asked",
    "quiz_started",
    "quiz_submitted",
    "topic_status_changed",
    "revision_recorded",
}
MAX_SESSION_SECONDS = 4 * 3600  # 4-hour sensible cap per explicit study session
WEAK_SCORE_THRESHOLD = 60.0
COMPLETION_READY_THRESHOLD = 80.0


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _pct(done: int, total: int) -> float:
    return round((done / total) * 100.0, 2) if total > 0 else 0.0


class ProgressService:
    """Workspace-scoped progress tracking, analytics, and recommendations."""

    def __init__(self, storage: Storage):
        self.storage = storage

    # ---------- Topic Progress ----------

    def _verify_topic(self, conn, workspace_id: str, topic_id: str):
        return conn.execute(
            "SELECT id, name, subject_id, unit_id, syllabus_id FROM syllabus_topics WHERE id = ? AND workspace_id = ?",
            (topic_id, workspace_id),
        ).fetchone()

    def get_topic_progress(self, workspace_id: str, topic_id: str) -> Optional[Dict[str, Any]]:
        with self.storage._connect() as conn:
            topic = self._verify_topic(conn, workspace_id, topic_id)
            if not topic:
                return None
            row = conn.execute(
                "SELECT * FROM topic_progress WHERE workspace_id = ? AND topic_id = ?",
                (workspace_id, topic_id),
            ).fetchone()
        if not row:
            return {
                "topic_id": topic_id,
                "topic_name": topic["name"],
                "status": "not_started",
                "completion_source": None,
                "last_studied_at": None,
                "completed_at": None,
                "updated_at": None,
            }
        return self._progress_row(row, topic["name"])

    def list_topic_progress(self, workspace_id: str) -> List[Dict[str, Any]]:
        with self.storage._connect() as conn:
            rows = conn.execute(
                """
                SELECT t.id AS topic_id, t.name AS topic_name, t.subject_id, t.unit_id,
                       p.id, p.status, p.completion_source, p.last_studied_at, p.completed_at, p.created_at, p.updated_at
                FROM syllabus_topics t
                LEFT JOIN topic_progress p ON p.topic_id = t.id AND p.workspace_id = t.workspace_id
                WHERE t.workspace_id = ?
                ORDER BY t.position ASC, t.name ASC
                """,
                (workspace_id,),
            ).fetchall()
        return [
            {
                "topic_id": r["topic_id"],
                "topic_name": r["topic_name"],
                "subject_id": r["subject_id"],
                "unit_id": r["unit_id"],
                "status": r["status"] or "not_started",
                "completion_source": r["completion_source"],
                "last_studied_at": r["last_studied_at"],
                "completed_at": r["completed_at"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    def set_topic_status(
        self,
        workspace_id: str,
        topic_id: str,
        status: str,
        *,
        user_id: Optional[str] = None,
        completion_source: str = "student",
    ) -> Dict[str, Any]:
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid status. Choose one of: {sorted(VALID_STATUSES)}")
        if completion_source not in VALID_COMPLETION_SOURCES:
            raise ValueError(f"Invalid completion_source. Choose one of: {sorted(VALID_COMPLETION_SOURCES)}")

        now_s = _now_str()
        with self.storage._connect() as conn:
            topic = self._verify_topic(conn, workspace_id, topic_id)
            if not topic:
                raise LookupError("Topic not found in this workspace.")

            existing = conn.execute(
                "SELECT id, status FROM topic_progress WHERE workspace_id = ? AND topic_id = ?",
                (workspace_id, topic_id),
            ).fetchone()
            prev_status = existing["status"] if existing else "not_started"

            completed_at = now_s if status == "completed" else None
            src = completion_source if status == "completed" else None
            last_studied = now_s if status in ("in_progress", "completed") else None

            if existing:
                conn.execute(
                    """
                    UPDATE topic_progress
                    SET status = ?, completion_source = ?, completed_at = ?,
                        last_studied_at = COALESCE(?, last_studied_at), updated_at = ?
                    WHERE id = ?
                    """,
                    (status, src, completed_at, last_studied, now_s, existing["id"]),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO topic_progress (id, workspace_id, user_id, topic_id, status, completion_source, last_studied_at, completed_at, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (_new_id("tpr"), workspace_id, user_id, topic_id, status, src, last_studied, completed_at, now_s, now_s),
                )

            # Log status transition as server-timestamped activity.
            if prev_status != status:
                conn.execute(
                    """
                    INSERT INTO learning_activity (id, workspace_id, user_id, topic_id, activity_type, metadata_json, created_at)
                    VALUES (?, ?, ?, ?, 'topic_status_changed', ?, ?)
                    """,
                    (
                        _new_id("act"),
                        workspace_id,
                        user_id,
                        topic_id,
                        json.dumps({"from": prev_status, "to": status, "completion_source": src}),
                        now_s,
                    ),
                )

            row = conn.execute(
                "SELECT * FROM topic_progress WHERE workspace_id = ? AND topic_id = ?",
                (workspace_id, topic_id),
            ).fetchone()
        return self._progress_row(row, topic["name"])

    def _progress_row(self, row, topic_name: str) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "topic_id": row["topic_id"],
            "topic_name": topic_name,
            "status": row["status"],
            "completion_source": row["completion_source"],
            "last_studied_at": row["last_studied_at"],
            "completed_at": row["completed_at"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # ---------- Learning Activity ----------

    def record_activity(
        self,
        workspace_id: str,
        activity_type: str,
        *,
        user_id: Optional[str] = None,
        topic_id: Optional[str] = None,
        dedupe_key: Optional[str] = None,
        duration_seconds: Optional[int] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if activity_type not in VALID_ACTIVITY_TYPES:
            raise ValueError(f"Invalid activity_type. Choose one of: {sorted(VALID_ACTIVITY_TYPES)}")

        clean_dedupe = (dedupe_key or "").strip()[:128] or None
        clean_dur = None
        if duration_seconds is not None:
            if int(duration_seconds) < 0:
                raise ValueError("duration_seconds cannot be negative.")
            clean_dur = min(int(duration_seconds), MAX_SESSION_SECONDS)

        now_s = _now_str()
        with self.storage._connect() as conn:
            if topic_id is not None and not self._verify_topic(conn, workspace_id, topic_id):
                raise LookupError("Referenced topic not found in this workspace.")

            if clean_dedupe:
                dup = conn.execute(
                    "SELECT * FROM learning_activity WHERE workspace_id = ? AND dedupe_key = ?",
                    (workspace_id, clean_dedupe),
                ).fetchone()
                if dup:
                    out = self._activity_row(dup)
                    out["duplicate"] = True
                    return out

            act_id = _new_id("act")
            conn.execute(
                """
                INSERT INTO learning_activity (id, workspace_id, user_id, topic_id, activity_type, dedupe_key, duration_seconds, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    act_id,
                    workspace_id,
                    user_id,
                    topic_id,
                    activity_type,
                    clean_dedupe,
                    clean_dur,
                    json.dumps(metadata or {}, ensure_ascii=False),
                    now_s,
                ),
            )
            if topic_id is not None and activity_type != "topic_status_changed":
                # Update last_studied_at without ever auto-completing the topic.
                existing = conn.execute(
                    "SELECT id FROM topic_progress WHERE workspace_id = ? AND topic_id = ?",
                    (workspace_id, topic_id),
                ).fetchone()
                if existing:
                    conn.execute(
                        "UPDATE topic_progress SET last_studied_at = ?, updated_at = ? WHERE id = ?",
                        (now_s, now_s, existing["id"]),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO topic_progress (id, workspace_id, user_id, topic_id, status, last_studied_at, created_at, updated_at)
                        VALUES (?, ?, ?, ?, 'in_progress', ?, ?, ?)
                        """,
                        (_new_id("tpr"), workspace_id, user_id, topic_id, now_s, now_s, now_s),
                    )
            row = conn.execute("SELECT * FROM learning_activity WHERE id = ?", (act_id,)).fetchone()
        out = self._activity_row(row)
        out["duplicate"] = False
        return out

    def list_activities(
        self,
        workspace_id: str,
        *,
        topic_id: Optional[str] = None,
        activity_type: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        query = "SELECT * FROM learning_activity WHERE workspace_id = ?"
        params: List[Any] = [workspace_id]
        if topic_id:
            query += " AND topic_id = ?"
            params.append(topic_id)
        if activity_type:
            query += " AND activity_type = ?"
            params.append(activity_type)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, min(200, int(limit))))
        with self.storage._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._activity_row(r) for r in rows]

    def _activity_row(self, row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "topic_id": row["topic_id"],
            "activity_type": row["activity_type"],
            "duration_seconds": row["duration_seconds"],
            "metadata": json.loads(row["metadata_json"] or "{}"),
            "created_at": row["created_at"],
        }

    # ---------- Progress Analytics ----------

    def compute_progress_overview(self, workspace_id: str, *, include_drafts: bool = True) -> Dict[str, Any]:
        with self.storage._connect() as conn:
            status_clause = "" if include_drafts else "AND sy.status = 'confirmed'"
            topics = conn.execute(
                f"""
                SELECT t.id, t.name, t.subject_id, s.name AS subject_name,
                       t.unit_id, u.name AS unit_name, sy.status AS syllabus_status,
                       COALESCE(p.status, 'not_started') AS progress_status,
                       p.last_studied_at,
                       (SELECT COUNT(*) FROM study_materials m WHERE m.topic_id = t.id AND m.workspace_id = t.workspace_id) AS material_count
                FROM syllabus_topics t
                JOIN syllabi sy ON sy.id = t.syllabus_id
                JOIN subjects s ON s.id = t.subject_id
                LEFT JOIN syllabus_units u ON u.id = t.unit_id
                LEFT JOIN topic_progress p ON p.topic_id = t.id AND p.workspace_id = t.workspace_id
                WHERE t.workspace_id = ? {status_clause}
                ORDER BY s.position ASC, COALESCE(u.position, 0) ASC, t.position ASC
                """,
                (workspace_id,),
            ).fetchall()

            last_act = conn.execute(
                "SELECT MAX(created_at) AS ts FROM learning_activity WHERE workspace_id = ?",
                (workspace_id,),
            ).fetchone()

            session_stats = conn.execute(
                """
                SELECT COUNT(*) AS sessions, COALESCE(SUM(duration_seconds), 0) AS total_seconds
                FROM learning_activity
                WHERE workspace_id = ? AND activity_type = 'study_session_ended' AND duration_seconds IS NOT NULL
                """,
                (workspace_id,),
            ).fetchone()

        total = len(topics)
        completed = sum(1 for t in topics if t["progress_status"] == "completed")
        in_progress = sum(1 for t in topics if t["progress_status"] == "in_progress")
        pending = total - completed - in_progress

        subjects_agg: Dict[str, Dict[str, Any]] = {}
        units_agg: Dict[str, Dict[str, Any]] = {}
        topics_without_materials: List[Dict[str, str]] = []
        topics_never_studied: List[Dict[str, str]] = []
        recently_studied: List[Dict[str, Any]] = []

        for t in topics:
            st = t["progress_status"]
            sub = subjects_agg.setdefault(
                t["subject_id"],
                {"subject_id": t["subject_id"], "subject_name": t["subject_name"], "total": 0, "completed": 0, "in_progress": 0, "pending": 0},
            )
            sub["total"] += 1
            sub[st if st != "not_started" else "pending"] += 1

            if t["unit_id"]:
                un = units_agg.setdefault(
                    t["unit_id"],
                    {
                        "unit_id": t["unit_id"],
                        "unit_name": t["unit_name"],
                        "subject_id": t["subject_id"],
                        "subject_name": t["subject_name"],
                        "total": 0,
                        "completed": 0,
                        "in_progress": 0,
                        "pending": 0,
                    },
                )
                un["total"] += 1
                un[st if st != "not_started" else "pending"] += 1

            if t["material_count"] == 0:
                topics_without_materials.append({"topic_id": t["id"], "topic_name": t["name"], "subject_name": t["subject_name"]})
            if not t["last_studied_at"] and st == "not_started":
                topics_never_studied.append({"topic_id": t["id"], "topic_name": t["name"], "subject_name": t["subject_name"]})
            else:
                recently_studied.append({"topic_id": t["id"], "topic_name": t["name"], "subject_name": t["subject_name"], "last_studied_at": t["last_studied_at"], "status": st})

        subject_list = [{**v, "completion_percent": _pct(v["completed"], v["total"])} for v in subjects_agg.values()]
        unit_list = [{**v, "completion_percent": _pct(v["completed"], v["total"])} for v in units_agg.values()]
        subjects_completed = sum(1 for v in subject_list if v["total"] > 0 and v["completed"] == v["total"])

        return {
            "overall_completion_percent": _pct(completed, total),
            "total_topics": total,
            "completed_topics": completed,
            "in_progress_topics": in_progress,
            "pending_topics": pending,
            "subjects_completed": subjects_completed,
            "subjects": subject_list,
            "units": unit_list,
            "topics_without_materials": topics_without_materials,
            "topics_never_studied": topics_never_studied,
            "recently_studied": sorted(
                recently_studied, key=lambda x: x["last_studied_at"] or "", reverse=True
            )[:10],
            "last_activity_at": last_act["ts"] if last_act else None,
            "study_sessions": {
                "completed_sessions": session_stats["sessions"] if session_stats else 0,
                "total_duration_seconds": session_stats["total_seconds"] if session_stats else 0,
            },
        }

    # ---------- Quiz Analytics ----------

    def compute_quiz_analytics(self, workspace_id: str) -> Dict[str, Any]:
        with self.storage._connect() as conn:
            attempts = conn.execute(
                """
                SELECT a.id, a.quiz_id, a.topic_id, a.score_percent, a.total_questions, a.correct_count, a.created_at,
                       t.name AS topic_name, t.subject_id, s.name AS subject_name, t.unit_id, u.name AS unit_name
                FROM quiz_attempts a
                JOIN syllabus_topics t ON t.id = a.topic_id
                JOIN subjects s ON s.id = t.subject_id
                LEFT JOIN syllabus_units u ON u.id = t.unit_id
                WHERE a.workspace_id = ?
                ORDER BY a.created_at ASC
                """,
                (workspace_id,),
            ).fetchall()

        if not attempts:
            return {
                "total_attempts": 0,
                "total_questions_answered": 0,
                "average_score": 0.0,
                "latest_score": None,
                "best_score": None,
                "trend": [],
                "by_subject": [],
                "by_unit": [],
                "by_topic": [],
                "weak_topics": [],
            }

        scores = [float(a["score_percent"]) for a in attempts]
        by_topic: Dict[str, Dict[str, Any]] = {}
        by_subject: Dict[str, Dict[str, Any]] = {}
        by_unit: Dict[str, Dict[str, Any]] = {}

        for a in attempts:
            s = float(a["score_percent"])
            t_ent = by_topic.setdefault(a["topic_id"], {"topic_id": a["topic_id"], "topic_name": a["topic_name"], "subject_name": a["subject_name"], "scores": []})
            t_ent["scores"].append(s)
            sub_ent = by_subject.setdefault(a["subject_id"], {"subject_id": a["subject_id"], "subject_name": a["subject_name"], "scores": []})
            sub_ent["scores"].append(s)
            if a["unit_id"]:
                u_ent = by_unit.setdefault(a["unit_id"], {"unit_id": a["unit_id"], "unit_name": a["unit_name"], "scores": []})
                u_ent["scores"].append(s)

        def summarize(entries: Dict[str, Dict[str, Any]]):
            out = []
            for v in entries.values():
                sc = v.pop("scores")
                out.append({**v, "attempts": len(sc), "average_score": round(sum(sc) / len(sc), 2), "best_score": round(max(sc), 2), "latest_score": round(sc[-1], 2)})
            return out

        topic_summary = summarize(by_topic)
        weak_topics = [t for t in topic_summary if t["average_score"] < WEAK_SCORE_THRESHOLD]

        return {
            "total_attempts": len(attempts),
            "total_questions_answered": sum(int(a["total_questions"]) for a in attempts),
            "average_score": round(sum(scores) / len(scores), 2),
            "latest_score": round(scores[-1], 2),
            "best_score": round(max(scores), 2),
            "trend": [{"attempt_id": a["id"], "topic_name": a["topic_name"], "score_percent": float(a["score_percent"]), "created_at": a["created_at"]} for a in attempts[-15:]],
            "by_subject": summarize(by_subject),
            "by_unit": summarize(by_unit),
            "by_topic": topic_summary,
            "weak_topics": weak_topics,
        }

    # ---------- Intelligent Recommendations ----------

    def get_recommendations(self, workspace_id: str, *, limit: int = 5) -> Dict[str, Any]:
        overview = self.compute_progress_overview(workspace_id)
        quiz_stats = self.compute_quiz_analytics(workspace_id)

        state_sig = hashlib.sha256(
            json.dumps(
                {
                    "c": overview["completed_topics"],
                    "i": overview["in_progress_topics"],
                    "t": overview["total_topics"],
                    "q": quiz_stats["total_attempts"],
                    "avg": quiz_stats["average_score"],
                },
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()[:24]

        with self.storage._connect() as conn:
            rejected_ids = {
                (r["topic_id"], r["kind"])
                for r in conn.execute(
                    "SELECT topic_id, kind FROM study_recommendations WHERE workspace_id = ? AND status = 'rejected'",
                    (workspace_id,),
                ).fetchall()
            }
            topics = conn.execute(
                """
                SELECT t.id, t.name, s.name AS subject_name,
                       COALESCE(p.status, 'not_started') AS progress_status
                FROM syllabus_topics t
                JOIN subjects s ON s.id = t.subject_id
                LEFT JOIN topic_progress p ON p.topic_id = t.id AND p.workspace_id = t.workspace_id
                WHERE t.workspace_id = ?
                ORDER BY s.position ASC, t.position ASC
                """,
                (workspace_id,),
            ).fetchall()

        topic_scores = {t["topic_id"]: t for t in quiz_stats["by_topic"]}
        recs: List[Dict[str, Any]] = []
        completion_recs: List[Dict[str, Any]] = []
        now_s = _now_str()

        for t in topics:
            tid = t["id"]
            st = t["progress_status"]
            qinfo = topic_scores.get(tid)

            # Separate completion recommendation (never auto-completes!).
            if st != "completed" and qinfo and qinfo["average_score"] >= COMPLETION_READY_THRESHOLD and (tid, "completion") not in rejected_ids:
                completion_recs.append(
                    {
                        "id": f"crec_{hashlib.sha256(f'{workspace_id}:{tid}:{state_sig}'.encode()).hexdigest()[:12]}",
                        "topic_id": tid,
                        "topic_name": t["name"],
                        "subject_name": t["subject_name"],
                        "kind": "completion",
                        "priority": "medium",
                        "reason": f"You scored {qinfo['average_score']}% across {qinfo['attempts']} quiz attempt(s). You appear ready to mark this topic completed.",
                        "evidence": [f"Average quiz score: {qinfo['average_score']}%", f"Current status: {st}"],
                        "next_action": "Confirm completion if you feel confident with this topic.",
                        "created_at": now_s,
                    }
                )

            if st == "completed" or (tid, "study") in rejected_ids:
                continue

            if qinfo and qinfo["average_score"] < WEAK_SCORE_THRESHOLD:
                recs.append(
                    {
                        "id": f"rec_{hashlib.sha256(f'{workspace_id}:{tid}:weak:{state_sig}'.encode()).hexdigest()[:12]}",
                        "topic_id": tid,
                        "topic_name": t["name"],
                        "subject_name": t["subject_name"],
                        "kind": "study",
                        "priority": "high",
                        "reason": "Your recent quiz performance indicates that revision may be useful.",
                        "evidence": [f"Average quiz score: {qinfo['average_score']}% (below {WEAK_SCORE_THRESHOLD}%)", f"Current status: {st}"],
                        "next_action": "Review the topic summary and attempt another practice quiz.",
                        "created_at": now_s,
                    }
                )
            elif st == "in_progress":
                recs.append(
                    {
                        "id": f"rec_{hashlib.sha256(f'{workspace_id}:{tid}:prog:{state_sig}'.encode()).hexdigest()[:12]}",
                        "topic_id": tid,
                        "topic_name": t["name"],
                        "subject_name": t["subject_name"],
                        "kind": "study",
                        "priority": "medium",
                        "reason": "This topic is currently in progress.",
                        "evidence": ["Status: in_progress"],
                        "next_action": "Continue studying your notes and take a practice quiz.",
                        "created_at": now_s,
                    }
                )
            else:
                recs.append(
                    {
                        "id": f"rec_{hashlib.sha256(f'{workspace_id}:{tid}:pend:{state_sig}'.encode()).hexdigest()[:12]}",
                        "topic_id": tid,
                        "topic_name": t["name"],
                        "subject_name": t["subject_name"],
                        "kind": "study",
                        "priority": "low",
                        "reason": "This topic has not been started yet.",
                        "evidence": ["Status: not_started"],
                        "next_action": "Open the topic and generate study notes.",
                        "created_at": now_s,
                    }
                )

        priority_order = {"high": 0, "medium": 1, "low": 2}
        recs.sort(key=lambda r: priority_order.get(r["priority"], 9))
        return {
            "cache_key": state_sig,
            "study_recommendations": recs[: max(1, min(20, int(limit)))],
            "completion_recommendations": completion_recs[:5],
        }

    def decide_recommendation(
        self,
        workspace_id: str,
        topic_id: str,
        kind: str,
        decision: str,
        *,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if kind not in ("study", "completion"):
            raise ValueError("kind must be 'study' or 'completion'.")
        if decision not in ("accepted", "rejected"):
            raise ValueError("decision must be 'accepted' or 'rejected'.")

        now_s = _now_str()
        with self.storage._connect() as conn:
            topic = self._verify_topic(conn, workspace_id, topic_id)
            if not topic:
                raise LookupError("Topic not found in this workspace.")
            conn.execute(
                """
                INSERT INTO study_recommendations (id, workspace_id, topic_id, kind, priority, reason, evidence_json, next_action, status, created_at, decided_at)
                VALUES (?, ?, ?, ?, 'medium', 'Student decision recorded', '[]', '', ?, ?, ?)
                """,
                (_new_id("dec"), workspace_id, topic_id, kind, decision, now_s, now_s),
            )

        # Only explicit student acceptance of a completion recommendation completes the topic.
        if kind == "completion" and decision == "accepted":
            progress = self.set_topic_status(
                workspace_id,
                topic_id,
                "completed",
                user_id=user_id,
                completion_source="system_confirmed",
            )
            return {"decision": decision, "kind": kind, "topic_id": topic_id, "progress": progress}

        return {"decision": decision, "kind": kind, "topic_id": topic_id}
