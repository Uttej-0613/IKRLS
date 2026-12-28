"""Phase 1: Identity, secure sessions, persistent workspaces, and guest migration."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from core.storage import Storage

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SESSION_TTL_HOURS = 24 * 7
VERIFY_TOKEN_TTL_HOURS = 24
RESET_TOKEN_TTL_MINUTES = 30
MIN_PASSWORD_LENGTH = 8

SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _fmt_dt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _parse_dt(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def hash_password(password: str) -> str:
    """Hash password with scrypt and a 16-byte random salt."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
    )
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time verification against a stored scrypt hash."""
    try:
        scheme, n_s, r_s, p_s, salt_hex, hash_hex = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
        )
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def validate_email(email: str) -> str:
    norm = (email or "").strip().lower()
    if not norm or len(norm) > 254 or not EMAIL_RE.match(norm):
        raise ValueError("Please provide a valid email address.")
    return norm


def validate_password(password: str) -> None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if len(password) > 128:
        raise ValueError("Password is too long.")


class AuthRateLimiter:
    """Simple thread-safe sliding-window rate limiter for auth endpoints."""

    def __init__(self, max_requests: int = 20, window_seconds: int = 60):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._hits: Dict[str, deque[float]] = {}

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.max_requests:
                return False
            q.append(now)
            return True


class AuthService:
    """Manages users, sessions, verification/reset tokens, workspaces, and guest migration."""

    def __init__(self, storage: Storage):
        self.storage = storage

    def register(self, email: str, password: str, display_name: str = "") -> Dict[str, Any]:
        norm_email = validate_email(email)
        validate_password(password)
        name = (display_name or norm_email.split("@")[0]).strip()[:80]
        user_id = f"usr_{uuid.uuid4().hex}"
        workspace_id = f"ws_{uuid.uuid4().hex}"
        pw_hash = hash_password(password)
        raw_verify = generate_token()
        verify_expires = _fmt_dt(_utcnow() + timedelta(hours=VERIFY_TOKEN_TTL_HOURS))

        with self.storage._connect() as conn:
            existing = conn.execute("SELECT id FROM users WHERE email = ?", (norm_email,)).fetchone()
            if existing:
                raise ValueError("An account with this email already exists.")
            conn.execute(
                """
                INSERT INTO users (id, email, password_hash, display_name, email_verified, is_active)
                VALUES (?, ?, ?, ?, 0, 1)
                """,
                (user_id, norm_email, pw_hash, name),
            )
            conn.execute(
                """
                INSERT INTO learning_workspaces (id, owner_type, owner_id, name)
                VALUES (?, 'user', ?, ?)
                """,
                (workspace_id, user_id, f"{name}'s Workspace"),
            )
            conn.execute(
                """
                INSERT INTO verification_tokens (id, user_id, purpose, token_hash, expires_at)
                VALUES (?, ?, 'email_verify', ?, ?)
                """,
                (f"tok_{uuid.uuid4().hex}", user_id, hash_token(raw_verify), verify_expires),
            )
        return {
            "user": {
                "id": user_id,
                "email": norm_email,
                "display_name": name,
                "email_verified": False,
                "workspace_id": workspace_id,
            },
            "verification_token": raw_verify,
        }

    def verify_email(self, raw_token: str) -> Dict[str, Any]:
        if not raw_token:
            raise ValueError("Verification token is required.")
        tok_hash = hash_token(raw_token)
        now_s = _fmt_dt(_utcnow())
        with self.storage._connect() as conn:
            row = conn.execute(
                """
                SELECT id, user_id, expires_at, used_at
                FROM verification_tokens
                WHERE token_hash = ? AND purpose = 'email_verify'
                """,
                (tok_hash,),
            ).fetchone()
            if not row:
                raise ValueError("Invalid verification token.")
            if row["used_at"] is not None:
                raise ValueError("Verification token has already been used.")
            if _parse_dt(row["expires_at"]) < _utcnow():
                raise ValueError("Verification token has expired.")
            conn.execute("UPDATE verification_tokens SET used_at = ? WHERE id = ?", (now_s, row["id"]))
            conn.execute(
                "UPDATE users SET email_verified = 1, updated_at = ? WHERE id = ?",
                (now_s, row["user_id"]),
            )
            user = conn.execute(
                "SELECT id, email, display_name, email_verified FROM users WHERE id = ?",
                (row["user_id"],),
            ).fetchone()
            ws = conn.execute(
                "SELECT id FROM learning_workspaces WHERE owner_type = 'user' AND owner_id = ?",
                (row["user_id"],),
            ).fetchone()
        return {
            "verified": True,
            "user": {
                "id": user["id"],
                "email": user["email"],
                "display_name": user["display_name"],
                "email_verified": bool(user["email_verified"]),
                "workspace_id": ws["id"] if ws else "",
            },
        }

    def login(self, email: str, password: str) -> Dict[str, Any]:
        norm_email = validate_email(email)
        with self.storage._connect() as conn:
            row = conn.execute(
                "SELECT id, email, password_hash, display_name, email_verified, is_active FROM users WHERE email = ?",
                (norm_email,),
            ).fetchone()
            if not row or not row["is_active"] or not verify_password(password or "", row["password_hash"]):
                raise PermissionError("Invalid email or password.")
            ws = conn.execute(
                "SELECT id FROM learning_workspaces WHERE owner_type = 'user' AND owner_id = ?",
                (row["id"],),
            ).fetchone()
            if not ws:
                ws_id = f"ws_{uuid.uuid4().hex}"
                conn.execute(
                    "INSERT INTO learning_workspaces (id, owner_type, owner_id, name) VALUES (?, 'user', ?, ?)",
                    (ws_id, row["id"], f"{row['display_name']}'s Workspace"),
                )
            else:
                ws_id = ws["id"]
            raw_session = generate_token(32)
            expires_at = _fmt_dt(_utcnow() + timedelta(hours=SESSION_TTL_HOURS))
            conn.execute(
                """
                INSERT INTO user_sessions (id, user_id, workspace_id, token_hash, expires_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (f"ses_{uuid.uuid4().hex}", row["id"], ws_id, hash_token(raw_session), expires_at),
            )
        return {
            "session_token": raw_session,
            "expires_at": expires_at,
            "user": {
                "id": row["id"],
                "email": row["email"],
                "display_name": row["display_name"],
                "email_verified": bool(row["email_verified"]),
                "workspace_id": ws_id,
            },
        }

    def get_session(self, raw_token: str | None) -> Optional[Dict[str, Any]]:
        if not raw_token:
            return None
        tok_hash = hash_token(raw_token)
        with self.storage._connect() as conn:
            row = conn.execute(
                """
                SELECT s.id AS session_id, s.user_id, s.workspace_id, s.expires_at, s.revoked_at,
                       u.email, u.display_name, u.email_verified, u.is_active
                FROM user_sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ?
                """,
                (tok_hash,),
            ).fetchone()
            if not row or row["revoked_at"] is not None or not row["is_active"]:
                return None
            if _parse_dt(row["expires_at"]) < _utcnow():
                return None
            conn.execute(
                "UPDATE user_sessions SET last_seen_at = ? WHERE id = ?",
                (_fmt_dt(_utcnow()), row["session_id"]),
            )
            return {
                "session_id": row["session_id"],
                "user_id": row["user_id"],
                "workspace_id": row["workspace_id"],
                "email": row["email"],
                "display_name": row["display_name"],
                "email_verified": bool(row["email_verified"]),
                "owner_type": "user",
            }

    def logout(self, raw_token: str | None) -> bool:
        if not raw_token:
            return False
        with self.storage._connect() as conn:
            cur = conn.execute(
                "UPDATE user_sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
                (_fmt_dt(_utcnow()), hash_token(raw_token)),
            )
            return cur.rowcount > 0

    def request_password_reset(self, email: str) -> Optional[str]:
        """Return raw reset token only if account exists; API layer returns a generic message."""
        try:
            norm_email = validate_email(email)
        except ValueError:
            return None
        with self.storage._connect() as conn:
            row = conn.execute("SELECT id FROM users WHERE email = ? AND is_active = 1", (norm_email,)).fetchone()
            if not row:
                return None
            raw_token = generate_token()
            expires_at = _fmt_dt(_utcnow() + timedelta(minutes=RESET_TOKEN_TTL_MINUTES))
            conn.execute(
                """
                INSERT INTO verification_tokens (id, user_id, purpose, token_hash, expires_at)
                VALUES (?, ?, 'password_reset', ?, ?)
                """,
                (f"tok_{uuid.uuid4().hex}", row["id"], hash_token(raw_token), expires_at),
            )
            return raw_token

    def reset_password(self, raw_token: str, new_password: str) -> bool:
        if not raw_token:
            raise ValueError("Reset token is required.")
        validate_password(new_password)
        tok_hash = hash_token(raw_token)
        now_s = _fmt_dt(_utcnow())
        new_hash = hash_password(new_password)
        with self.storage._connect() as conn:
            row = conn.execute(
                """
                SELECT id, user_id, expires_at, used_at
                FROM verification_tokens
                WHERE token_hash = ? AND purpose = 'password_reset'
                """,
                (tok_hash,),
            ).fetchone()
            if not row:
                raise ValueError("Invalid reset token.")
            if row["used_at"] is not None:
                raise ValueError("Reset token has already been used.")
            if _parse_dt(row["expires_at"]) < _utcnow():
                raise ValueError("Reset token has expired.")
            conn.execute("UPDATE verification_tokens SET used_at = ? WHERE id = ?", (now_s, row["id"]))
            conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                (new_hash, now_s, row["user_id"]),
            )
            # Revoke all existing sessions after password reset.
            conn.execute(
                "UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (now_s, row["user_id"]),
            )
        return True

    def ensure_guest_workspace(self, guest_key: str) -> str:
        """Idempotently ensure a persistent workspace record for a guest key."""
        clean_key = (guest_key or "local-default").strip()[:128]
        with self.storage._connect() as conn:
            row = conn.execute(
                "SELECT workspace_id FROM guest_workspaces WHERE guest_key = ?",
                (clean_key,),
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE guest_workspaces SET last_seen_at = ? WHERE guest_key = ?",
                    (_fmt_dt(_utcnow()), clean_key),
                )
                return row["workspace_id"]
            ws_id = f"gws_{uuid.uuid4().hex}"
            conn.execute(
                "INSERT INTO learning_workspaces (id, owner_type, owner_id, name) VALUES (?, 'guest', ?, 'Guest Workspace')",
                (ws_id, clean_key),
            )
            conn.execute(
                "INSERT INTO guest_workspaces (guest_key, workspace_id, status) VALUES (?, ?, 'active')",
                (clean_key, ws_id),
            )
            return ws_id

    def migrate_guest_to_user(self, guest_key: str, user_id: str) -> Dict[str, Any]:
        """Transactionally and idempotently migrate a guest workspace to a user workspace."""
        clean_key = (guest_key or "").strip()[:128]
        if not clean_key:
            raise ValueError("Guest workspace key is required.")
        with self.storage._connect() as conn:
            existing_mig = conn.execute(
                "SELECT id, result_json, target_user_id FROM guest_migrations WHERE guest_key = ? AND target_user_id = ?",
                (clean_key, user_id),
            ).fetchone()
            if existing_mig:
                result = json.loads(existing_mig["result_json"] or "{}")
                result["already_migrated"] = True
                result["migration_id"] = existing_mig["id"]
                return result

            # Prevent another user from claiming an already-migrated guest workspace.
            claimed = conn.execute(
                "SELECT target_user_id FROM guest_migrations WHERE guest_key = ? AND target_user_id != ?",
                (clean_key, user_id),
            ).fetchone()
            if claimed:
                raise PermissionError("This guest workspace has already been migrated to another account.")

            user_ws = conn.execute(
                "SELECT id FROM learning_workspaces WHERE owner_type = 'user' AND owner_id = ?",
                (user_id,),
            ).fetchone()
            if not user_ws:
                raise ValueError("Target user workspace not found.")
            target_ws_id = user_ws["id"]

            guest = conn.execute(
                "SELECT workspace_id, status FROM guest_workspaces WHERE guest_key = ?",
                (clean_key,),
            ).fetchone()
            if not guest:
                raise ValueError("Guest workspace not found.")
            source_ws_id = guest["workspace_id"]

            # Move workspace-scoped syllabus & learning records atomically.
            counts = {}
            for table in (
                "syllabi",
                "subjects",
                "syllabus_units",
                "syllabus_chapters",
                "syllabus_topics",
                "study_materials",
                "quizzes",
                "quiz_attempts",
            ):
                cur = conn.execute(
                    f"UPDATE {table} SET workspace_id = ? WHERE workspace_id = ?",
                    (target_ws_id, source_ws_id),
                )
                counts[table] = cur.rowcount

            conn.execute(
                "UPDATE guest_workspaces SET status = 'migrated', last_seen_at = ? WHERE guest_key = ?",
                (_fmt_dt(_utcnow()), clean_key),
            )
            mig_id = f"mig_{uuid.uuid4().hex}"
            result = {
                "migration_id": mig_id,
                "source_workspace_id": source_ws_id,
                "target_workspace_id": target_ws_id,
                "already_migrated": False,
                "migrated_counts": counts,
            }
            conn.execute(
                """
                INSERT INTO guest_migrations (id, guest_key, source_workspace_id, target_user_id, target_workspace_id, status, result_json)
                VALUES (?, ?, ?, ?, ?, 'completed', ?)
                """,
                (mig_id, clean_key, source_ws_id, user_id, target_ws_id, json.dumps(result)),
            )
            return result
