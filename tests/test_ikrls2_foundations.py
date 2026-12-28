"""Focused unittest suite for reconstructed IKRLS 2.0 Phases 1-3 foundations."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import backend.api as api_mod
from core.auth import AuthService, hash_password, verify_password
from core.engine import IKRLSApp
from core.migrations import run_migrations
from core.syllabus import extract_syllabus


class IKRLS2FoundationsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.eng = IKRLSApp(db_path=Path(self._tmp.name) / "test_ikrls2.db")
        self._tok = api_mod.request_engine.set(self.eng)
        self.client = TestClient(api_mod.app)

    def tearDown(self):
        self.client.close()
        api_mod.request_engine.reset(self._tok)
        self._tmp.cleanup()

    def test_migrations_are_idempotent(self):
        with self.eng.storage._connect() as conn:
            applied_again = run_migrations(conn)
            versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
        self.assertEqual(applied_again, [])
        self.assertTrue({1, 2, 3}.issubset(set(versions)))

    def test_scrypt_password_hashing(self):
        pw = "StrongPass!123"
        h = hash_password(pw)
        self.assertTrue(h.startswith("scrypt$"))
        self.assertTrue(verify_password(pw, h))
        self.assertFalse(verify_password("wrong", h))

    def test_phase1_auth_and_guest_migration(self):
        auth = AuthService(self.eng.storage)

        guest_syl = self.client.post(
            "/api/syllabi/extract",
            json={"title": "Guest ML", "text": "Subject: ML\nUnit 1: Basics\n- Linear Regression"},
        )
        self.assertEqual(guest_syl.status_code, 201)
        guest_syl_id = guest_syl.json()["id"]

        reg = self.client.post(
            "/api/auth/register",
            json={"email": "student@example.com", "password": "Password123!", "display_name": "Alex"},
        )
        self.assertEqual(reg.status_code, 201)
        vtok = reg.json()["verification_token"]

        self.assertEqual(self.client.post("/api/auth/verify-email", json={"token": vtok}).status_code, 200)
        self.assertEqual(self.client.post("/api/auth/verify-email", json={"token": vtok}).status_code, 400)

        login = self.client.post("/api/auth/login", json={"email": "student@example.com", "password": "Password123!"})
        self.assertEqual(login.status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me").json()["owner_type"], "user")

        mig1 = self.client.post("/api/workspaces/migrate-guest", json={})
        self.assertEqual(mig1.status_code, 200)
        self.assertFalse(mig1.json()["already_migrated"])
        mig2 = self.client.post("/api/workspaces/migrate-guest", json={})
        self.assertEqual(mig2.status_code, 200)
        self.assertTrue(mig2.json()["already_migrated"])

        self.assertEqual(self.client.get(f"/api/syllabi/{guest_syl_id}").status_code, 200)

        r1 = self.client.post("/api/auth/password-reset/request", json={"email": "student@example.com"})
        r2 = self.client.post("/api/auth/password-reset/request", json={"email": "nobody@example.com"})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r1.json(), r2.json())

        raw_reset = auth.request_password_reset("student@example.com")
        self.assertIsNotNone(raw_reset)
        self.assertEqual(
            self.client.post(
                "/api/auth/password-reset/confirm",
                json={"token": raw_reset, "new_password": "NewPassword456!"},
            ).status_code,
            200,
        )
        self.assertEqual(self.client.get("/api/auth/me").json()["owner_type"], "guest")
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 200)

    def test_phase2_syllabus_extraction_fallback_and_crud(self):
        bad_ai = lambda _t: "{not valid json"
        res = extract_syllabus("Subject: DBMS\nUnit 1: SQL\n- Joins\n- Indexing", "DBMS", ai_extractor=bad_ai)
        self.assertEqual(res["extraction_method"], "deterministic")
        self.assertTrue(any("Fell back" in w for w in res["warnings"]))
        self.assertEqual(len(res["subjects"]), 1)

        good_ai = lambda _t: json.dumps({
            "title": "AI",
            "confidence": 0.92,
            "subjects": [{"name": "AI", "units": [{"name": "Search", "topics": ["BFS", "DFS"]}]}],
        })
        res2 = extract_syllabus("ignored", "AI", ai_extractor=good_ai)
        self.assertEqual(res2["extraction_method"], "gemini")
        self.assertEqual(res2["subjects"][0]["units"][0]["topics"][0]["name"], "BFS")

        created = self.client.post(
            "/api/syllabi/extract",
            json={"title": "OS", "text": "Subject: Operating Systems\nUnit 1: Processes\n- Scheduling"},
        ).json()
        self.assertEqual(created["status"], "draft")
        syl_id = created["id"]

        updated_payload = {
            "title": "OS Updated",
            "subjects": [{"name": "OS Core", "units": [{"name": "Threads", "chapters": [], "topics": ["Mutexes"]}], "topics": []}],
        }
        upd = self.client.put(f"/api/syllabi/{syl_id}", json=updated_payload)
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.json()["title"], "OS Updated")

        conf = self.client.post(f"/api/syllabi/{syl_id}/confirm")
        self.assertEqual(conf.status_code, 200)
        self.assertEqual(conf.json()["status"], "confirmed")

        self.assertEqual(self.client.delete(f"/api/syllabi/{syl_id}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/syllabi/{syl_id}").status_code, 404)

    def test_phase3_materials_pdf_and_quiz_security(self):
        syl = self.client.post(
            "/api/syllabi/extract",
            json={"title": "CS", "text": "Subject: Networks\nUnit 1: TCP\n- Congestion Control"},
        ).json()
        topic_id = syl["subjects"][0]["units"][0]["topics"][0]["id"]

        qa = self.client.post(f"/api/topics/{topic_id}/ask", json={"question": "How does slow start work?"})
        self.assertEqual(qa.status_code, 200)
        self.assertTrue(qa.json()["insufficient_context"])
        self.assertEqual(qa.json()["classification"], "ai_supplementary")

        m1 = self.client.post(f"/api/topics/{topic_id}/materials", json={"material_type": "detailed_notes"})
        self.assertEqual(m1.status_code, 201)
        self.assertFalse(m1.json()["cached"])
        mat_id = m1.json()["id"]

        m2 = self.client.post(f"/api/topics/{topic_id}/materials", json={"material_type": "detailed_notes"})
        self.assertEqual(m2.status_code, 201)
        self.assertTrue(m2.json()["cached"])
        self.assertEqual(m2.json()["id"], mat_id)

        pdf = self.client.get(f"/api/materials/{mat_id}/download")
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf.headers["content-type"], "application/pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF-1.4"))

        qz = self.client.post(f"/api/topics/{topic_id}/quizzes", json={"question_count": 3, "difficulty": "easy"})
        self.assertEqual(qz.status_code, 201)
        quiz_data = qz.json()
        quiz_id = quiz_data["id"]
        for q in quiz_data["questions"]:
            self.assertNotIn("correct_index", q)
            self.assertNotIn("explanation", q)

        answers = {q["id"]: 0 for q in quiz_data["questions"]}
        sub1 = self.client.post(f"/api/quizzes/{quiz_id}/submit", json={"answers": answers, "submission_key": "sub-1"})
        self.assertEqual(sub1.status_code, 200)
        self.assertEqual(sub1.json()["score_percent"], 100.0)
        sub_dup = self.client.post(f"/api/quizzes/{quiz_id}/submit", json={"answers": answers, "submission_key": "sub-1"})
        self.assertEqual(sub_dup.status_code, 409)

        hist = self.client.get(f"/api/quizzes/{quiz_id}/attempts")
        self.assertEqual(hist.status_code, 200)
        self.assertEqual(len(hist.json()["attempts"]), 1)
