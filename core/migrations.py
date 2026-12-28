"""Versioned, idempotent database migrations for IKRLS 2.0.

Preserves existing SQLite tables (`documents`, `chunks`, `extraction_cache`,
`embedding_cache`, `workspace_settings`, `conversations`, `messages`) and adds
the Phase 1-3 schema:
  - v1: Identity and persistent workspaces
  - v2: Syllabus intelligence hierarchy
  - v3: Persistent AI learning engine (materials & quizzes)

Phase 4/5 tables (`topic_progress`, `learning_activity`, `notification_*`) are
intentionally NOT created here; foreign-key targets (`learning_workspaces`,
`syllabus_topics`, `users`) and indexes are prepared for them.
"""
from __future__ import annotations

import sqlite3
from typing import Callable, List, Tuple

MigrationFn = Callable[[sqlite3.Connection], None]


def _v001_identity_and_workspaces(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            display_name TEXT NOT NULL DEFAULT '',
            email_verified INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS learning_workspaces (
            id TEXT PRIMARY KEY,
            owner_type TEXT NOT NULL CHECK (owner_type IN ('user', 'guest')),
            owner_id TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT 'My Workspace',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE (owner_type, owner_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS guest_workspaces (
            guest_key TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'migrated', 'expired')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            last_seen_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS user_sessions (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            workspace_id TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            expires_at TEXT NOT NULL,
            revoked_at TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            last_seen_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS verification_tokens (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            purpose TEXT NOT NULL CHECK (purpose IN ('email_verify', 'password_reset')),
            token_hash TEXT NOT NULL UNIQUE,
            expires_at TEXT NOT NULL,
            used_at TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS guest_migrations (
            id TEXT PRIMARY KEY,
            guest_key TEXT NOT NULL,
            source_workspace_id TEXT NOT NULL,
            target_user_id TEXT NOT NULL,
            target_workspace_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'completed',
            result_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE (guest_key, target_user_id),
            FOREIGN KEY (source_workspace_id) REFERENCES learning_workspaces(id),
            FOREIGN KEY (target_user_id) REFERENCES users(id),
            FOREIGN KEY (target_workspace_id) REFERENCES learning_workspaces(id)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS ix_user_sessions_user ON user_sessions(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_user_sessions_expires ON user_sessions(expires_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_verification_tokens_user ON verification_tokens(user_id, purpose)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_learning_workspaces_owner ON learning_workspaces(owner_type, owner_id)")


def _v002_syllabus_intelligence(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS syllabi (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            title TEXT NOT NULL,
            source_filename TEXT NOT NULL DEFAULT '',
            raw_text TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'confirmed')),
            extraction_method TEXT NOT NULL DEFAULT 'deterministic',
            confidence REAL NOT NULL DEFAULT 0.0,
            warnings_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            confirmed_at TEXT,
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS subjects (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            syllabus_id TEXT NOT NULL,
            name TEXT NOT NULL,
            position INTEGER NOT NULL DEFAULT 0,
            confidence REAL NOT NULL DEFAULT 1.0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE,
            FOREIGN KEY (syllabus_id) REFERENCES syllabi(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS syllabus_units (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            subject_id TEXT NOT NULL,
            name TEXT NOT NULL,
            position INTEGER NOT NULL DEFAULT 0,
            confidence REAL NOT NULL DEFAULT 1.0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE,
            FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS syllabus_chapters (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            unit_id TEXT NOT NULL,
            name TEXT NOT NULL,
            position INTEGER NOT NULL DEFAULT 0,
            confidence REAL NOT NULL DEFAULT 1.0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE,
            FOREIGN KEY (unit_id) REFERENCES syllabus_units(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS syllabus_topics (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            syllabus_id TEXT NOT NULL,
            subject_id TEXT NOT NULL,
            unit_id TEXT,
            chapter_id TEXT,
            name TEXT NOT NULL,
            position INTEGER NOT NULL DEFAULT 0,
            confidence REAL NOT NULL DEFAULT 1.0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE,
            FOREIGN KEY (syllabus_id) REFERENCES syllabi(id) ON DELETE CASCADE,
            FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE,
            FOREIGN KEY (unit_id) REFERENCES syllabus_units(id) ON DELETE SET NULL,
            FOREIGN KEY (chapter_id) REFERENCES syllabus_chapters(id) ON DELETE SET NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS ix_syllabi_workspace ON syllabi(workspace_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_subjects_syllabus ON subjects(syllabus_id, position)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_units_subject ON syllabus_units(subject_id, position)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_chapters_unit ON syllabus_chapters(unit_id, position)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_topics_workspace ON syllabus_topics(workspace_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_topics_syllabus ON syllabus_topics(syllabus_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_topics_subject ON syllabus_topics(subject_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_topics_unit ON syllabus_topics(unit_id)")


def _v003_persistent_learning_engine(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS study_materials (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            topic_id TEXT NOT NULL,
            material_type TEXT NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            classification TEXT NOT NULL CHECK (classification IN ('uploaded_source', 'ai_supplementary', 'mixed')),
            sources_json TEXT NOT NULL DEFAULT '[]',
            cache_key TEXT NOT NULL DEFAULT '',
            source_version TEXT NOT NULL DEFAULT '',
            version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE,
            FOREIGN KEY (topic_id) REFERENCES syllabus_topics(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS quizzes (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            topic_id TEXT NOT NULL,
            title TEXT NOT NULL,
            difficulty TEXT NOT NULL DEFAULT 'medium',
            questions_json TEXT NOT NULL,
            classification TEXT NOT NULL DEFAULT 'mixed' CHECK (classification IN ('uploaded_source', 'ai_supplementary', 'mixed')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE,
            FOREIGN KEY (topic_id) REFERENCES syllabus_topics(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS quiz_attempts (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            quiz_id TEXT NOT NULL,
            topic_id TEXT NOT NULL,
            submission_key TEXT,
            answers_json TEXT NOT NULL,
            results_json TEXT NOT NULL,
            score_percent REAL NOT NULL,
            correct_count INTEGER NOT NULL,
            incorrect_count INTEGER NOT NULL,
            total_questions INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE (workspace_id, quiz_id, submission_key),
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE,
            FOREIGN KEY (quiz_id) REFERENCES quizzes(id) ON DELETE CASCADE,
            FOREIGN KEY (topic_id) REFERENCES syllabus_topics(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS ix_materials_workspace_topic ON study_materials(workspace_id, topic_id, material_type)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_materials_cache_key ON study_materials(workspace_id, cache_key)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_quizzes_workspace_topic ON quizzes(workspace_id, topic_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_quiz_attempts_workspace_topic ON quiz_attempts(workspace_id, topic_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_quiz_attempts_quiz ON quiz_attempts(quiz_id)")


def _v004_learning_progress_and_intelligence(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS topic_progress (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            user_id TEXT,
            topic_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'not_started' CHECK (status IN ('not_started', 'in_progress', 'completed')),
            completion_source TEXT CHECK (completion_source IS NULL OR completion_source IN ('student', 'system_confirmed')),
            last_studied_at TEXT,
            completed_at TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE (workspace_id, topic_id),
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE,
            FOREIGN KEY (topic_id) REFERENCES syllabus_topics(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS learning_activity (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            user_id TEXT,
            topic_id TEXT,
            activity_type TEXT NOT NULL,
            dedupe_key TEXT,
            duration_seconds INTEGER,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE (workspace_id, dedupe_key),
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE,
            FOREIGN KEY (topic_id) REFERENCES syllabus_topics(id) ON DELETE SET NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS study_recommendations (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            topic_id TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'study' CHECK (kind IN ('study', 'completion')),
            priority TEXT NOT NULL DEFAULT 'medium' CHECK (priority IN ('high', 'medium', 'low')),
            reason TEXT NOT NULL,
            evidence_json TEXT NOT NULL DEFAULT '[]',
            next_action TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'accepted', 'rejected')),
            cache_key TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            decided_at TEXT,
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE,
            FOREIGN KEY (topic_id) REFERENCES syllabus_topics(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS ix_topic_progress_ws ON topic_progress(workspace_id, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_learning_activity_ws_time ON learning_activity(workspace_id, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_learning_activity_ws_topic ON learning_activity(workspace_id, topic_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_recommendations_ws_status ON study_recommendations(workspace_id, kind, status)")


def _v005_automated_reminders_and_notifications(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS notification_preferences (
            workspace_id TEXT PRIMARY KEY,
            user_id TEXT,
            enabled INTEGER NOT NULL DEFAULT 1,
            email_enabled INTEGER NOT NULL DEFAULT 1,
            push_enabled INTEGER NOT NULL DEFAULT 0,
            frequency_hours INTEGER NOT NULL DEFAULT 12 CHECK (frequency_hours >= 1 AND frequency_hours <= 168),
            timezone TEXT NOT NULL DEFAULT 'UTC',
            quiet_hours_start TEXT,
            quiet_hours_end TEXT,
            cooldown_minutes INTEGER NOT NULL DEFAULT 30,
            last_reminded_at TEXT,
            next_eligible_at TEXT,
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            user_id TEXT,
            endpoint TEXT NOT NULL UNIQUE,
            p256dh TEXT NOT NULL,
            auth TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            last_error TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reminder_cycles (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            window_key TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'suppressed', 'failed')),
            suppressed_reason TEXT,
            pending_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE (workspace_id, window_key),
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS notification_deliveries (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            cycle_id TEXT NOT NULL,
            channel TEXT NOT NULL CHECK (channel IN ('email', 'push')),
            status TEXT NOT NULL CHECK (status IN ('sent', 'failed', 'suppressed', 'skipped')),
            attempts INTEGER NOT NULL DEFAULT 1,
            error_message TEXT,
            delivered_at TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (workspace_id) REFERENCES learning_workspaces(id) ON DELETE CASCADE,
            FOREIGN KEY (cycle_id) REFERENCES reminder_cycles(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS ix_push_subs_ws_active ON push_subscriptions(workspace_id, is_active)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_reminder_cycles_ws_time ON reminder_cycles(workspace_id, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_deliveries_cycle ON notification_deliveries(cycle_id)")


MIGRATIONS: List[Tuple[int, str, MigrationFn]] = [
    (1, "v001_identity_and_workspaces", _v001_identity_and_workspaces),
    (2, "v002_syllabus_intelligence", _v002_syllabus_intelligence),
    (3, "v003_persistent_learning_engine", _v003_persistent_learning_engine),
    (4, "v004_learning_progress_and_intelligence", _v004_learning_progress_and_intelligence),
    (5, "v005_automated_reminders_and_notifications", _v005_automated_reminders_and_notifications),
]


def run_migrations(conn: sqlite3.Connection) -> List[str]:
    """Apply all pending migrations inside the caller's transaction. Idempotent."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    applied = {
        row[0]
        for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }
    newly_applied: List[str] = []
    for version, name, fn in MIGRATIONS:
        if version in applied:
            continue
        fn(conn)
        conn.execute(
            "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
            (version, name),
        )
        newly_applied.append(name)
    return newly_applied
