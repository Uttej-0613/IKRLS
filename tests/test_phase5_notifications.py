"""Comprehensive tests for IKRLS 2.0 Phase 5 — Automated Reminders & Notifications."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import backend.api as api_mod
from core.auth import AuthService
from core.engine import IKRLSApp
from core.migrations import run_migrations
from core.notifications import NotificationService, is_in_quiet_hours


@pytest.fixture()
def isolated_client(tmp_path):
    db_path = tmp_path / "test_phase5_notif.db"
    eng = IKRLSApp(db_path=db_path)
    tok = api_mod.request_engine.set(eng)
    try:
        with TestClient(api_mod.app) as client:
            yield client, eng
    finally:
        api_mod.request_engine.reset(tok)


def test_v5_migration_idempotent(isolated_client):
    _, eng = isolated_client
    with eng.storage._connect() as conn:
        assert run_migrations(conn) == []
        versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
    assert versions == [1, 2, 3, 4, 5]


def test_preferences_and_quiet_hours(isolated_client):
    client, _ = isolated_client
    p = client.get("/api/notifications/preferences").json()
    assert p["frequency_hours"] == 12
    assert p["enabled"] is True

    upd = client.put(
        "/api/notifications/preferences",
        json={"timezone": "Asia/Kolkata", "quiet_hours_start": "22:00", "quiet_hours_end": "07:00", "push_enabled": True},
    )
    assert upd.status_code == 200
    assert upd.json()["timezone"] == "Asia/Kolkata"

    assert client.put("/api/notifications/preferences", json={"timezone": "Invalid/Zone"}).status_code == 400
    assert client.put("/api/notifications/preferences", json={"quiet_hours_start": "25:99"}).status_code == 400

    # 18:00 UTC == 23:30 IST (inside 22:00-07:00 overnight quiet hours)
    assert is_in_quiet_hours(datetime(2026, 12, 28, 18, 0, tzinfo=timezone.utc), "Asia/Kolkata", "22:00", "07:00") is True
    # 06:00 UTC == 11:30 IST (outside quiet hours)
    assert is_in_quiet_hours(datetime(2026, 12, 28, 6, 0, tzinfo=timezone.utc), "Asia/Kolkata", "22:00", "07:00") is False


def test_reminder_suppression_dispatch_and_dedupe(isolated_client):
    client, eng = isolated_client
    notif = NotificationService(eng.storage)
    auth = AuthService(eng.storage)

    reg = client.post(
        "/api/auth/register",
        json={"email": "rem@example.com", "password": "Password123!", "display_name": "Rem"},
    ).json()
    client.post("/api/auth/verify-email", json={"token": reg["verification_token"]})
    client.post("/api/auth/login", json={"email": "rem@example.com", "password": "Password123!"})
    ws_id = client.get("/api/auth/me").json()["workspace_id"]

    # No pending topics -> suppressed
    r0 = notif.evaluate_and_dispatch(ws_id, email_sender=lambda *_a: None)
    assert r0["status"] == "suppressed"
    assert r0["reason"] == "no_pending_topics"

    # Add a pending topic
    syl = client.post(
        "/api/syllabi/extract",
        json={"title": "CS", "text": "Subject: Databases\nUnit 1: Indexing\n- B-Trees"},
    ).json()
    t_id = syl["subjects"][0]["units"][0]["topics"][0]["id"]

    # Active study session -> suppressed
    client.post("/api/progress/activity", json={"activity_type": "study_session_started", "topic_id": t_id})
    r_act = notif.evaluate_and_dispatch(ws_id, email_sender=lambda *_a: None)
    assert r_act["status"] == "suppressed"
    assert r_act["reason"] == "active_study_session"

    # End session -> cooldown suppresses immediate reminder
    client.post("/api/progress/activity", json={"activity_type": "study_session_ended", "topic_id": t_id, "duration_seconds": 600})
    r_cd = notif.evaluate_and_dispatch(ws_id, email_sender=lambda *_a: None)
    assert r_cd["status"] == "suppressed"
    assert r_cd["reason"] == "post_study_cooldown"

    # Advance 1 hour past cooldown -> email dispatches once
    sent_emails = []
    later = datetime.now(timezone.utc) + timedelta(hours=1)
    r_send = notif.evaluate_and_dispatch(
        ws_id,
        now=later,
        email_sender=lambda to, subj, body: sent_emails.append((to, subj, body)),
    )
    assert r_send["status"] == "sent"
    assert len(sent_emails) == 1
    assert sent_emails[0][0] == "rem@example.com"

    # Immediate re-run inside 12-hour window -> suppressed
    r_dup = notif.evaluate_and_dispatch(
        ws_id,
        now=later + timedelta(minutes=10),
        email_sender=lambda to, subj, body: sent_emails.append((to, subj, body)),
    )
    assert r_dup["status"] == "suppressed"
    assert len(sent_emails) == 1


def test_push_subscription_lifecycle_and_isolation(isolated_client):
    client, _ = isolated_client
    sub = client.post(
        "/api/notifications/push/subscriptions",
        json={"endpoint": "https://push.example.com/sub/123", "keys": {"p256dh": "key1", "auth": "auth1"}},
    )
    assert sub.status_code == 201
    sub_id = sub.json()["id"]
    assert len(client.get("/api/notifications/push/subscriptions").json()["subscriptions"]) == 1

    # Another user cannot hijack or delete this subscription
    reg2 = client.post(
        "/api/auth/register",
        json={"email": "other2@example.com", "password": "Password123!", "display_name": "Other2"},
    ).json()
    client.post("/api/auth/verify-email", json={"token": reg2["verification_token"]})
    client.post("/api/auth/login", json={"email": "other2@example.com", "password": "Password123!"})
    assert client.delete(f"/api/notifications/push/subscriptions/{sub_id}").status_code == 404
    hijack = client.post(
        "/api/notifications/push/subscriptions",
        json={"endpoint": "https://push.example.com/sub/123", "keys": {"p256dh": "x", "auth": "y"}},
    )
    assert hijack.status_code == 403
