"""Comprehensive tests for IKRLS 2.0 Phase 4 — Learning Progress & Intelligence."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import backend.api as api_mod
from core.engine import IKRLSApp
from core.migrations import run_migrations
from core.progress import MAX_SESSION_SECONDS


@pytest.fixture()
def isolated_client(tmp_path):
    db_path = tmp_path / "test_phase4_progress.db"
    eng = IKRLSApp(db_path=db_path)
    tok = api_mod.request_engine.set(eng)
    try:
        with TestClient(api_mod.app) as client:
            yield client, eng
    finally:
        api_mod.request_engine.reset(tok)


def test_v4_migration_idempotent(isolated_client):
    _, eng = isolated_client
    with eng.storage._connect() as conn:
        assert run_migrations(conn) == []
        versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
    assert {1, 2, 3, 4}.issubset(set(versions))


def test_empty_syllabus_analytics(isolated_client):
    client, _ = isolated_client
    ov = client.get("/api/progress/overview").json()
    assert ov["total_topics"] == 0
    assert ov["overall_completion_percent"] == 0.0
    assert ov["subjects"] == []
    qz = client.get("/api/progress/quizzes").json()
    assert qz["total_attempts"] == 0
    assert qz["average_score"] == 0.0


def test_topic_progress_transitions_and_activity(isolated_client):
    client, _ = isolated_client
    syl = client.post(
        "/api/syllabi/extract",
        json={"title": "CS", "text": "Subject: Algorithms\nUnit 1: Graphs\n- BFS\n- DFS"},
    ).json()
    t1 = syl["subjects"][0]["units"][0]["topics"][0]["id"]
    t2 = syl["subjects"][0]["units"][0]["topics"][1]["id"]

    # Default status
    assert client.get(f"/api/progress/topics/{t1}").json()["status"] == "not_started"

    # Activity moves last_studied_at and never auto-completes
    a1 = client.post(
        "/api/progress/activity",
        json={"activity_type": "study_session_ended", "topic_id": t1, "duration_seconds": MAX_SESSION_SECONDS + 999, "dedupe_key": "sess-1"},
    )
    assert a1.status_code == 201
    assert a1.json()["duration_seconds"] == MAX_SESSION_SECONDS
    assert client.get(f"/api/progress/topics/{t1}").json()["status"] == "in_progress"

    # Duplicate activity rejected silently (returns duplicate=True)
    a_dup = client.post(
        "/api/progress/activity",
        json={"activity_type": "study_session_ended", "topic_id": t1, "dedupe_key": "sess-1"},
    )
    assert a_dup.status_code == 201
    assert a_dup.json()["duplicate"] is True

    # Invalid topic returns 404
    assert client.post("/api/progress/activity", json={"activity_type": "topic_opened", "topic_id": "nonexistent"}).status_code == 404

    # Complete, reopen, reset
    done = client.put(f"/api/progress/topics/{t1}", json={"status": "completed"}).json()
    assert done["status"] == "completed"
    assert done["completion_source"] == "student"
    assert done["completed_at"] is not None

    ov = client.get("/api/progress/overview").json()
    assert ov["total_topics"] == 2
    assert ov["completed_topics"] == 1
    assert ov["overall_completion_percent"] == 50.0
    assert ov["study_sessions"]["completed_sessions"] == 1

    reopened = client.put(f"/api/progress/topics/{t1}", json={"status": "in_progress"}).json()
    assert reopened["status"] == "in_progress"
    assert reopened["completed_at"] is None

    reset = client.put(f"/api/progress/topics/{t2}", json={"status": "not_started"}).json()
    assert reset["status"] == "not_started"


def test_quiz_analytics_and_recommendations_flow(isolated_client):
    client, _ = isolated_client
    syl = client.post(
        "/api/syllabi/extract",
        json={"title": "Math", "text": "Subject: Linear Algebra\nUnit 1: Matrices\n- Eigenvalues\n- Determinants"},
    ).json()
    t_weak = syl["subjects"][0]["units"][0]["topics"][0]["id"]
    t_strong = syl["subjects"][0]["units"][0]["topics"][1]["id"]

    # Weak quiz (0%)
    q1 = client.post(f"/api/topics/{t_weak}/quizzes", json={"question_count": 2, "difficulty": "easy"}).json()
    wrong_ans = {q["id"]: 3 for q in q1["questions"]}
    client.post(f"/api/quizzes/{q1['id']}/submit", json={"answers": wrong_ans, "submission_key": "w1"})

    # Strong quiz (100%)
    q2 = client.post(f"/api/topics/{t_strong}/quizzes", json={"question_count": 2, "difficulty": "easy"}).json()
    right_ans = {q["id"]: 0 for q in q2["questions"]}
    client.post(f"/api/quizzes/{q2['id']}/submit", json={"answers": right_ans, "submission_key": "s1"})

    stats = client.get("/api/progress/quizzes").json()
    assert stats["total_attempts"] == 2
    assert stats["average_score"] == 50.0
    assert stats["best_score"] == 100.0
    assert len(stats["weak_topics"]) == 1
    assert stats["weak_topics"][0]["topic_id"] == t_weak

    recs = client.get("/api/progress/recommendations").json()
    assert recs["study_recommendations"][0]["topic_id"] == t_weak
    assert recs["study_recommendations"][0]["priority"] == "high"
    assert len(recs["completion_recommendations"]) == 1
    assert recs["completion_recommendations"][0]["topic_id"] == t_strong

    # Rejecting a study recommendation suppresses it
    client.post(
        "/api/progress/recommendations/decide",
        json={"topic_id": t_weak, "kind": "study", "decision": "rejected"},
    )
    recs2 = client.get("/api/progress/recommendations").json()
    assert all(r["topic_id"] != t_weak for r in recs2["study_recommendations"])

    # Accepting a completion recommendation explicitly completes the topic
    dec = client.post(
        "/api/progress/recommendations/decide",
        json={"topic_id": t_strong, "kind": "completion", "decision": "accepted"},
    ).json()
    assert dec["progress"]["status"] == "completed"
    assert dec["progress"]["completion_source"] == "system_confirmed"


def test_cross_workspace_isolation(isolated_client):
    client, _ = isolated_client
    syl = client.post(
        "/api/syllabi/extract",
        json={"title": "Private", "text": "Subject: Security\nUnit 1: Auth\n- Tokens"},
    ).json()
    topic_id = syl["subjects"][0]["units"][0]["topics"][0]["id"]

    # Register & sign in as a separate user workspace
    reg = client.post(
        "/api/auth/register",
        json={"email": "other@example.com", "password": "Password123!", "display_name": "Other"},
    ).json()
    client.post("/api/auth/verify-email", json={"token": reg["verification_token"]})
    client.post("/api/auth/login", json={"email": "other@example.com", "password": "Password123!"})

    # Other user cannot access or mutate guest workspace topic progress
    assert client.get(f"/api/progress/topics/{topic_id}").status_code == 404
    assert client.put(f"/api/progress/topics/{topic_id}", json={"status": "completed"}).status_code == 404
    assert client.post("/api/progress/recommendations/decide", json={"topic_id": topic_id, "kind": "completion", "decision": "accepted"}).status_code == 404
