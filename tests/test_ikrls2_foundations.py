"""Focused tests for reconstructed IKRLS 2.0 Phases 1-3 foundations."""
from __future__ import annotations

import json
import pytest
from fastapi.testclient import TestClient

import backend.api as api_mod
from core.auth import AuthService, hash_password, verify_password
from core.engine import IKRLSApp
from core.migrations import run_migrations
from core.syllabus import extract_syllabus, parse_syllabus_deterministic


@pytest.fixture()
def isolated_client(tmp_path):
    db_path = tmp_path / "test_ikrls2.db"
    eng = IKRLSApp(db_path=db_path)
    tok = api_mod.request_engine.set(eng)
    try:
        with TestClient(api_mod.app) as client:
            yield client, eng
    finally:
        api_mod.request_engine.reset(tok)


def test_migrations_are_idempotent(isolated_client):
    _, eng = isolated_client
    with eng.storage._connect() as conn:
        applied_again = run_migrations(conn)
        versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
    assert applied_again == []
    assert {1, 2, 3}.issubset(set(versions))


def test_scrypt_password_hashing():
    pw = "StrongPass!123"
    h = hash_password(pw)
    assert h.startswith("scrypt$")
    assert verify_password(pw, h) is True
    assert verify_password("wrong", h) is False


def test_phase1_auth_and_guest_migration(isolated_client):
    client, eng = isolated_client
    auth = AuthService(eng.storage)

    # Create a guest syllabus first
    guest_syl = client.post(
        "/api/syllabi/extract",
        json={"title": "Guest ML", "text": "Subject: ML\nUnit 1: Basics\n- Linear Regression"},
    )
    assert guest_syl.status_code == 201
    guest_syl_id = guest_syl.json()["id"]

    # Register + verify + login
    reg = client.post(
        "/api/auth/register",
        json={"email": "student@example.com", "password": "Password123!", "display_name": "Alex"},
    )
    assert reg.status_code == 201
    vtok = reg.json()["verification_token"]

    # Single-use email verification
    assert client.post("/api/auth/verify-email", json={"token": vtok}).status_code == 200
    assert client.post("/api/auth/verify-email", json={"token": vtok}).status_code == 400

    # Login
    login = client.post("/api/auth/login", json={"email": "student@example.com", "password": "Password123!"})
    assert login.status_code == 200
    assert client.get("/api/auth/me").json()["owner_type"] == "user"

    # Migrate guest workspace (idempotent)
    mig1 = client.post("/api/workspaces/migrate-guest", json={})
    assert mig1.status_code == 200
    assert mig1.json()["already_migrated"] is False
    mig2 = client.post("/api/workspaces/migrate-guest", json={})
    assert mig2.status_code == 200
    assert mig2.json()["already_migrated"] is True

    # Migrated syllabus is visible in user workspace
    assert client.get(f"/api/syllabi/{guest_syl_id}").status_code == 200

    # Generic password reset response does not reveal account existence
    r1 = client.post("/api/auth/password-reset/request", json={"email": "student@example.com"})
    r2 = client.post("/api/auth/password-reset/request", json={"email": "nobody@example.com"})
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json() == r2.json()

    # Reset password revokes existing sessions
    raw_reset = auth.request_password_reset("student@example.com")
    assert raw_reset
    assert client.post(
        "/api/auth/password-reset/confirm",
        json={"token": raw_reset, "new_password": "NewPassword456!"},
    ).status_code == 200
    assert client.get("/api/auth/me").json()["owner_type"] == "guest"

    # Logout endpoint works cleanly
    assert client.post("/api/auth/logout").status_code == 200


def test_phase2_syllabus_extraction_fallback_and_crud(isolated_client):
    client, _ = isolated_client

    # Malformed AI output falls back cleanly to deterministic parser
    bad_ai = lambda _t: "{not valid json"
    res = extract_syllabus("Subject: DBMS\nUnit 1: SQL\n- Joins\n- Indexing", "DBMS", ai_extractor=bad_ai)
    assert res["extraction_method"] == "deterministic"
    assert any("Fell back" in w for w in res["warnings"])
    assert len(res["subjects"]) == 1

    # Valid AI JSON is accepted
    good_ai = lambda _t: json.dumps({
        "title": "AI",
        "confidence": 0.92,
        "subjects": [{"name": "AI", "units": [{"name": "Search", "topics": ["BFS", "DFS"]}]}],
    })
    res2 = extract_syllabus("ignored", "AI", ai_extractor=good_ai)
    assert res2["extraction_method"] == "gemini"
    assert res2["subjects"][0]["units"][0]["topics"][0]["name"] == "BFS"

    # API CRUD: extract -> edit -> confirm -> delete
    created = client.post(
        "/api/syllabi/extract",
        json={"title": "OS", "text": "Subject: Operating Systems\nUnit 1: Processes\n- Scheduling"},
    ).json()
    assert created["status"] == "draft"
    syl_id = created["id"]

    updated_payload = {
        "title": "OS Updated",
        "subjects": [{"name": "OS Core", "units": [{"name": "Threads", "chapters": [], "topics": ["Mutexes"]}], "topics": []}],
    }
    upd = client.put(f"/api/syllabi/{syl_id}", json=updated_payload)
    assert upd.status_code == 200
    assert upd.json()["title"] == "OS Updated"

    conf = client.post(f"/api/syllabi/{syl_id}/confirm")
    assert conf.status_code == 200
    assert conf.json()["status"] == "confirmed"

    assert client.delete(f"/api/syllabi/{syl_id}").status_code == 200
    assert client.get(f"/api/syllabi/{syl_id}").status_code == 404


def test_phase3_materials_pdf_and_quiz_security(isolated_client):
    client, _ = isolated_client

    syl = client.post(
        "/api/syllabi/extract",
        json={"title": "CS", "text": "Subject: Networks\nUnit 1: TCP\n- Congestion Control"},
    ).json()
    topic_id = syl["subjects"][0]["units"][0]["topics"][0]["id"]

    # Topic Q&A without matching uploaded docs -> insufficient_context + ai_supplementary
    qa = client.post(f"/api/topics/{topic_id}/ask", json={"question": "How does slow start work?"})
    assert qa.status_code == 200
    assert qa.json()["insufficient_context"] is True
    assert qa.json()["classification"] == "ai_supplementary"

    # Material persistence & caching
    m1 = client.post(f"/api/topics/{topic_id}/materials", json={"material_type": "detailed_notes"})
    assert m1.status_code == 201
    assert m1.json()["cached"] is False
    mat_id = m1.json()["id"]

    m2 = client.post(f"/api/topics/{topic_id}/materials", json={"material_type": "detailed_notes"})
    assert m2.status_code == 201
    assert m2.json()["cached"] is True
    assert m2.json()["id"] == mat_id

    # PDF export
    pdf = client.get(f"/api/materials/{mat_id}/download")
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF-1.4")

    # Quiz generation hides answer keys
    qz = client.post(f"/api/topics/{topic_id}/quizzes", json={"question_count": 3, "difficulty": "easy"})
    assert qz.status_code == 201
    quiz_data = qz.json()
    quiz_id = quiz_data["id"]
    for q in quiz_data["questions"]:
        assert "correct_index" not in q
        assert "explanation" not in q

    # Server-side grading & duplicate submission protection
    answers = {q["id"]: 0 for q in quiz_data["questions"]}
    sub1 = client.post(f"/api/quizzes/{quiz_id}/submit", json={"answers": answers, "submission_key": "sub-1"})
    assert sub1.status_code == 200
    assert sub1.json()["score_percent"] == 100.0
    sub_dup = client.post(f"/api/quizzes/{quiz_id}/submit", json={"answers": answers, "submission_key": "sub-1"})
    assert sub_dup.status_code == 409

    # Attempt history preserved
    hist = client.get(f"/api/quizzes/{quiz_id}/attempts")
    assert hist.status_code == 200
    assert len(hist.json()["attempts"]) == 1
