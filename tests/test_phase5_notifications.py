"""Comprehensive unittest suite for IKRLS 2.0 Phase 5 — Automated Reminders & Notifications."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

import backend.api as api_mod
from backend.reminder_runner import run_reminder_pass
from core.engine import IKRLSApp
from core.migrations import run_migrations
from core.notifications import NotificationService, is_in_quiet_hours


class Phase5NotificationsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.eng = IKRLSApp(db_path=Path(self._tmp.name) / "test_phase5_notif.db")
        self._tok = api_mod.request_engine.set(self.eng)
        self.client = TestClient(api_mod.app)

    def tearDown(self):
        self.client.close()
        api_mod.request_engine.reset(self._tok)
        self._tmp.cleanup()

    def test_v5_migration_idempotent(self):
        with self.eng.storage._connect() as conn:
            self.assertEqual(run_migrations(conn), [])
            versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
        self.assertEqual(versions, [1, 2, 3, 4, 5])

    def test_delivery_status_endpoint_is_secret_free(self):
        res = self.client.get("/api/notifications/status")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("email_smtp_configured", data)
        self.assertIn("webpush_ready", data)
        self.assertNotIn("private_key", str(data).lower())

    def test_preferences_and_quiet_hours(self):
        p = self.client.get("/api/notifications/preferences").json()
        self.assertEqual(p["frequency_hours"], 12)
        self.assertTrue(p["enabled"])

        upd = self.client.put(
            "/api/notifications/preferences",
            json={"timezone": "Asia/Kolkata", "quiet_hours_start": "22:00", "quiet_hours_end": "07:00", "push_enabled": True},
        )
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.json()["timezone"], "Asia/Kolkata")

        self.assertEqual(self.client.put("/api/notifications/preferences", json={"timezone": "Invalid/Zone"}).status_code, 400)
        self.assertEqual(self.client.put("/api/notifications/preferences", json={"quiet_hours_start": "25:99"}).status_code, 400)

        self.assertTrue(is_in_quiet_hours(datetime(2026, 12, 28, 18, 0, tzinfo=timezone.utc), "Asia/Kolkata", "22:00", "07:00"))
        self.assertFalse(is_in_quiet_hours(datetime(2026, 12, 28, 6, 0, tzinfo=timezone.utc), "Asia/Kolkata", "22:00", "07:00"))

    def test_reminder_suppression_dispatch_dedupe_and_runner(self):
        notif = NotificationService(self.eng.storage)

        reg = self.client.post(
            "/api/auth/register",
            json={"email": "rem@example.com", "password": "Password123!", "display_name": "Rem"},
        ).json()
        self.client.post("/api/auth/verify-email", json={"token": reg["verification_token"]})
        self.client.post("/api/auth/login", json={"email": "rem@example.com", "password": "Password123!"})
        ws_id = self.client.get("/api/auth/me").json()["workspace_id"]

        r0 = notif.evaluate_and_dispatch(ws_id, email_sender=lambda *_a: None)
        self.assertEqual(r0["status"], "suppressed")
        self.assertEqual(r0["reason"], "no_pending_topics")

        syl = self.client.post(
            "/api/syllabi/extract",
            json={"title": "CS", "text": "Subject: Databases\nUnit 1: Indexing\n- B-Trees"},
        ).json()
        t_id = syl["subjects"][0]["units"][0]["topics"][0]["id"]

        self.client.post("/api/progress/activity", json={"activity_type": "study_session_started", "topic_id": t_id})
        r_act = notif.evaluate_and_dispatch(ws_id, email_sender=lambda *_a: None)
        self.assertEqual(r_act["status"], "suppressed")
        self.assertEqual(r_act["reason"], "active_study_session")

        self.client.post("/api/progress/activity", json={"activity_type": "study_session_ended", "topic_id": t_id, "duration_seconds": 600})
        r_cd = notif.evaluate_and_dispatch(ws_id, email_sender=lambda *_a: None)
        self.assertEqual(r_cd["status"], "suppressed")
        self.assertEqual(r_cd["reason"], "post_study_cooldown")

        # Scheduled runner discovers workspace and dispatches once after cooldown
        sent_emails = []
        later = datetime.now(timezone.utc) + timedelta(hours=1)
        summary1 = run_reminder_pass(
            self.eng.storage,
            now=later,
            email_sender=lambda to, subj, body: sent_emails.append((to, subj, body)),
        )
        self.assertEqual(summary1["sent"], 1)
        self.assertEqual(len(sent_emails), 1)
        self.assertEqual(sent_emails[0][0], "rem@example.com")

        # Re-run within 12-hour window suppresses duplicate
        summary2 = run_reminder_pass(
            self.eng.storage,
            now=later + timedelta(minutes=10),
            email_sender=lambda to, subj, body: sent_emails.append((to, subj, body)),
        )
        self.assertEqual(summary2["sent"], 0)
        self.assertEqual(len(sent_emails), 1)

    def test_failed_email_marks_cycle_failed(self):
        notif = NotificationService(self.eng.storage)
        reg = self.client.post(
            "/api/auth/register",
            json={"email": "fail@example.com", "password": "Password123!", "display_name": "Fail"},
        ).json()
        self.client.post("/api/auth/verify-email", json={"token": reg["verification_token"]})
        self.client.post("/api/auth/login", json={"email": "fail@example.com", "password": "Password123!"})
        ws_id = self.client.get("/api/auth/me").json()["workspace_id"]
        self.client.post("/api/syllabi/extract", json={"title": "CS", "text": "Subject: OS\nUnit 1: Memory\n- Paging"})

        def boom(*_args):
            raise RuntimeError("SMTP unavailable")

        res = notif.evaluate_and_dispatch(ws_id, email_sender=boom)
        self.assertEqual(res["status"], "failed")
        self.assertIsNone(res["next_eligible_at"])

    def test_push_subscription_ssrf_and_isolation(self):
        # Reject insecure / private / loopback endpoints (SSRF protection)
        for bad_url in (
            "http://push.example.com/sub/1",
            "https://localhost/sub/1",
            "https://127.0.0.1/sub/1",
            "https://10.0.0.1/sub/1",
            "https://192.168.1.5/sub/1",
        ):
            res = self.client.post(
                "/api/notifications/push/subscriptions",
                json={"endpoint": bad_url, "keys": {"p256dh": "k", "auth": "a"}},
            )
            self.assertEqual(res.status_code, 400, f"Expected 400 for {bad_url}")

        sub = self.client.post(
            "/api/notifications/push/subscriptions",
            json={"endpoint": "https://push.example.com/sub/123", "keys": {"p256dh": "key1", "auth": "auth1"}},
        )
        self.assertEqual(sub.status_code, 201)
        sub_id = sub.json()["id"]
        self.assertEqual(len(self.client.get("/api/notifications/push/subscriptions").json()["subscriptions"]), 1)

        reg2 = self.client.post(
            "/api/auth/register",
            json={"email": "other2@example.com", "password": "Password123!", "display_name": "Other2"},
        ).json()
        self.client.post("/api/auth/verify-email", json={"token": reg2["verification_token"]})
        self.client.post("/api/auth/login", json={"email": "other2@example.com", "password": "Password123!"})
        self.assertEqual(self.client.delete(f"/api/notifications/push/subscriptions/{sub_id}").status_code, 404)
        hijack = self.client.post(
            "/api/notifications/push/subscriptions",
            json={"endpoint": "https://push.example.com/sub/123", "keys": {"p256dh": "x", "auth": "y"}},
        )
        self.assertEqual(hijack.status_code, 403)
