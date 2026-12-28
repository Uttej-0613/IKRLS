"""Comprehensive unittest suite for IKRLS 2.0 Phase 4 — Learning Progress & Intelligence."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import backend.api as api_mod
from core.engine import IKRLSApp
from core.migrations import run_migrations
from core.progress import MAX_SESSION_SECONDS


class Phase4ProgressTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.eng = IKRLSApp(db_path=Path(self._tmp.name) / "test_phase4_progress.db")
        self._tok = api_mod.request_engine.set(self.eng)
        self.client = TestClient(api_mod.app)

    def tearDown(self):
        self.client.close()
        api_mod.request_engine.reset(self._tok)
        self._tmp.cleanup()

    def test_v4_migration_idempotent(self):
        with self.eng.storage._connect() as conn:
            self.assertEqual(run_migrations(conn), [])
            versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
        self.assertTrue({1, 2, 3, 4}.issubset(set(versions)))

    def test_empty_syllabus_analytics(self):
        ov = self.client.get("/api/progress/overview").json()
        self.assertEqual(ov["total_topics"], 0)
        self.assertEqual(ov["overall_completion_percent"], 0.0)
        self.assertEqual(ov["subjects"], [])
        qz = self.client.get("/api/progress/quizzes").json()
        self.assertEqual(qz["total_attempts"], 0)
        self.assertEqual(qz["average_score"], 0.0)

    def test_topic_progress_transitions_and_activity(self):
        syl = self.client.post(
            "/api/syllabi/extract",
            json={"title": "CS", "text": "Subject: Algorithms\nUnit 1: Graphs\n- BFS\n- DFS"},
        ).json()
        t1 = syl["subjects"][0]["units"][0]["topics"][0]["id"]
        t2 = syl["subjects"][0]["units"][0]["topics"][1]["id"]

        self.assertEqual(self.client.get(f"/api/progress/topics/{t1}").json()["status"], "not_started")

        a1 = self.client.post(
            "/api/progress/activity",
            json={"activity_type": "study_session_ended", "topic_id": t1, "duration_seconds": MAX_SESSION_SECONDS + 999, "dedupe_key": "sess-1"},
        )
        self.assertEqual(a1.status_code, 201)
        self.assertEqual(a1.json()["duration_seconds"], MAX_SESSION_SECONDS)
        self.assertEqual(self.client.get(f"/api/progress/topics/{t1}").json()["status"], "in_progress")

        a_dup = self.client.post(
            "/api/progress/activity",
            json={"activity_type": "study_session_ended", "topic_id": t1, "dedupe_key": "sess-1"},
        )
        self.assertEqual(a_dup.status_code, 201)
        self.assertTrue(a_dup.json()["duplicate"])

        self.assertEqual(self.client.post("/api/progress/activity", json={"activity_type": "topic_opened", "topic_id": "nonexistent"}).status_code, 404)

        done = self.client.put(f"/api/progress/topics/{t1}", json={"status": "completed"}).json()
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["completion_source"], "student")
        self.assertIsNotNone(done["completed_at"])

        ov = self.client.get("/api/progress/overview").json()
        self.assertEqual(ov["total_topics"], 2)
        self.assertEqual(ov["completed_topics"], 1)
        self.assertEqual(ov["overall_completion_percent"], 50.0)
        self.assertEqual(ov["study_sessions"]["completed_sessions"], 1)

        reopened = self.client.put(f"/api/progress/topics/{t1}", json={"status": "in_progress"}).json()
        self.assertEqual(reopened["status"], "in_progress")
        self.assertIsNone(reopened["completed_at"])

        reset = self.client.put(f"/api/progress/topics/{t2}", json={"status": "not_started"}).json()
        self.assertEqual(reset["status"], "not_started")

    def test_quiz_analytics_and_recommendations_flow(self):
        syl = self.client.post(
            "/api/syllabi/extract",
            json={"title": "Math", "text": "Subject: Linear Algebra\nUnit 1: Matrices\n- Eigenvalues\n- Determinants"},
        ).json()
        t_weak = syl["subjects"][0]["units"][0]["topics"][0]["id"]
        t_strong = syl["subjects"][0]["units"][0]["topics"][1]["id"]

        q1 = self.client.post(f"/api/topics/{t_weak}/quizzes", json={"question_count": 2, "difficulty": "easy"}).json()
        wrong_ans = {q["id"]: 3 for q in q1["questions"]}
        self.client.post(f"/api/quizzes/{q1['id']}/submit", json={"answers": wrong_ans, "submission_key": "w1"})

        q2 = self.client.post(f"/api/topics/{t_strong}/quizzes", json={"question_count": 2, "difficulty": "easy"}).json()
        right_ans = {q["id"]: 0 for q in q2["questions"]}
        self.client.post(f"/api/quizzes/{q2['id']}/submit", json={"answers": right_ans, "submission_key": "s1"})

        stats = self.client.get("/api/progress/quizzes").json()
        self.assertEqual(stats["total_attempts"], 2)
        self.assertEqual(stats["average_score"], 50.0)
        self.assertEqual(stats["best_score"], 100.0)
        self.assertEqual(len(stats["weak_topics"]), 1)
        self.assertEqual(stats["weak_topics"][0]["topic_id"], t_weak)

        recs = self.client.get("/api/progress/recommendations").json()
        self.assertEqual(recs["study_recommendations"][0]["topic_id"], t_weak)
        self.assertEqual(recs["study_recommendations"][0]["priority"], "high")
        self.assertEqual(len(recs["completion_recommendations"]), 1)
        self.assertEqual(recs["completion_recommendations"][0]["topic_id"], t_strong)

        self.client.post(
            "/api/progress/recommendations/decide",
            json={"topic_id": t_weak, "kind": "study", "decision": "rejected"},
        )
        recs2 = self.client.get("/api/progress/recommendations").json()
        self.assertTrue(all(r["topic_id"] != t_weak for r in recs2["study_recommendations"]))

        dec = self.client.post(
            "/api/progress/recommendations/decide",
            json={"topic_id": t_strong, "kind": "completion", "decision": "accepted"},
        ).json()
        self.assertEqual(dec["progress"]["status"], "completed")
        self.assertEqual(dec["progress"]["completion_source"], "system_confirmed")

    def test_cross_workspace_isolation(self):
        syl = self.client.post(
            "/api/syllabi/extract",
            json={"title": "Private", "text": "Subject: Security\nUnit 1: Auth\n- Tokens"},
        ).json()
        topic_id = syl["subjects"][0]["units"][0]["topics"][0]["id"]

        reg = self.client.post(
            "/api/auth/register",
            json={"email": "other@example.com", "password": "Password123!", "display_name": "Other"},
        ).json()
        self.client.post("/api/auth/verify-email", json={"token": reg["verification_token"]})
        self.client.post("/api/auth/login", json={"email": "other@example.com", "password": "Password123!"})

        self.assertEqual(self.client.get(f"/api/progress/topics/{topic_id}").status_code, 404)
        self.assertEqual(self.client.put(f"/api/progress/topics/{topic_id}", json={"status": "completed"}).status_code, 404)
        self.assertEqual(
            self.client.post(
                "/api/progress/recommendations/decide",
                json={"topic_id": topic_id, "kind": "completion", "decision": "accepted"},
            ).status_code,
            404,
        )
