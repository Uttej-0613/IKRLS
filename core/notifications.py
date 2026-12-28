"""Phase 5: Automated Reminders & Notifications Engine.

Implements:
  - Persistent user/workspace notification preferences (default 12h cadence, timezone, quiet hours)
  - Browser push subscription persistence, removal, and expiry handling
  - Study-aware suppression (active study sessions & post-session cooldown)
  - DB-backed idempotent reminder cycles (safe across restarts & concurrent runs)
  - Email & push dispatch hooks with failure handling and retry tracking
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import smtplib
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from core.storage import Storage

HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
DEFAULT_FREQUENCY_HOURS = 12
ACTIVE_SESSION_MAX_MINUTES = 120


def validate_push_endpoint(endpoint: str) -> str:
    """Validate push subscription endpoint to mitigate SSRF risks."""
    clean = (endpoint or "").strip()
    parsed = urlparse(clean)
    if parsed.scheme != "https":
        raise ValueError("Push subscription endpoint must use HTTPS.")
    host = (parsed.hostname or "").lower()
    if not host or host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        raise ValueError("Push subscription endpoint host is not allowed.")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise ValueError("Push subscription endpoint cannot target a private IP address.")
    except ValueError as exc:
        if "private IP" in str(exc):
            raise
    return clean


def get_delivery_status() -> Dict[str, Any]:
    """Return non-sensitive readiness status for email and Web Push delivery."""
    smtp_configured = bool(os.getenv("IKRLS_SMTP_HOST", "").strip())
    vapid_pub = os.getenv("IKRLS_VAPID_PUBLIC_KEY", "").strip()
    vapid_priv = os.getenv("IKRLS_VAPID_PRIVATE_KEY", "").strip()
    vapid_sub = os.getenv("IKRLS_VAPID_SUBJECT", "").strip()
    try:
        import pywebpush  # noqa: F401
        pywebpush_installed = True
    except ImportError:
        pywebpush_installed = False
    return {
        "email_smtp_configured": smtp_configured,
        "webpush_vapid_configured": bool(vapid_pub and vapid_priv and vapid_sub),
        "webpush_library_installed": pywebpush_installed,
        "webpush_ready": bool(vapid_pub and vapid_priv and vapid_sub and pywebpush_installed),
    }


def default_webpush_sender(subscription: Dict[str, Any], subject: str, body: str) -> None:
    """Dispatch an encrypted Web Push notification via pywebpush using VAPID env vars."""
    priv_key = os.getenv("IKRLS_VAPID_PRIVATE_KEY", "").strip()
    vapid_sub = os.getenv("IKRLS_VAPID_SUBJECT", "").strip()
    if not priv_key or not vapid_sub:
        raise RuntimeError("Web Push VAPID credentials are not configured.")
    from pywebpush import webpush  # type: ignore[import-untyped]
    payload = json.dumps({"title": subject, "body": body})
    sub_info = {
        "endpoint": subscription["endpoint"],
        "keys": {"p256dh": subscription["p256dh"], "auth": subscription["auth"]},
    }
    webpush(
        subscription_info=sub_info,
        data=payload,
        vapid_private_key=priv_key,
        vapid_claims={"sub": vapid_sub},
        timeout=10,
    )



def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _fmt_dt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _parse_dt(val: str) -> datetime:
    return datetime.strptime(val, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def _validate_tz(tz_name: str) -> str:
    clean = (tz_name or "UTC").strip()
    try:
        ZoneInfo(clean)
    except Exception:
        raise ValueError(f"Invalid timezone: {clean}")
    return clean


def _validate_hhmm(val: Optional[str]) -> Optional[str]:
    if val is None or val == "":
        return None
    if not HHMM_RE.match(val):
        raise ValueError(f"Time must be in HH:MM 24-hour format (got '{val}').")
    return val


def is_in_quiet_hours(now_utc: datetime, tz_name: str, start_hhmm: Optional[str], end_hhmm: Optional[str]) -> bool:
    if not start_hhmm or not end_hhmm:
        return False
    local_dt = now_utc.astimezone(ZoneInfo(tz_name))
    cur = local_dt.hour * 60 + local_dt.minute
    sh, sm = map(int, start_hhmm.split(":"))
    eh, em = map(int, end_hhmm.split(":"))
    start_m = sh * 60 + sm
    end_m = eh * 60 + em
    if start_m == end_m:
        return False
    if start_m < end_m:
        return start_m <= cur < end_m
    # Overnight window (e.g., 22:00 to 07:00)
    return cur >= start_m or cur < end_m


def default_smtp_sender(to_email: str, subject: str, body: str) -> None:
    """Send reminder email via SMTP when configured via environment variables."""
    host = os.getenv("IKRLS_SMTP_HOST", "")
    port = int(os.getenv("IKRLS_SMTP_PORT", "587"))
    user = os.getenv("IKRLS_SMTP_USER", "")
    password = os.getenv("IKRLS_SMTP_PASSWORD", "")
    sender = os.getenv("IKRLS_SMTP_FROM", user or "no-reply@ikrls.local")
    if not host:
        raise RuntimeError("SMTP is not configured (IKRLS_SMTP_HOST unset).")
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP(host, port, timeout=10) as smtp:
        smtp.starttls()
        if user and password:
            smtp.login(user, password)
        smtp.send_message(msg)


class NotificationService:
    """Workspace-scoped preferences, push subscriptions, and idempotent reminder engine."""

    def __init__(self, storage: Storage):
        self.storage = storage

    # ---------- Preferences ----------

    def get_preferences(self, workspace_id: str) -> Dict[str, Any]:
        with self.storage._connect() as conn:
            row = conn.execute(
                "SELECT * FROM notification_preferences WHERE workspace_id = ?",
                (workspace_id,),
            ).fetchone()
        if not row:
            return {
                "workspace_id": workspace_id,
                "enabled": True,
                "email_enabled": True,
                "push_enabled": False,
                "frequency_hours": DEFAULT_FREQUENCY_HOURS,
                "timezone": "UTC",
                "quiet_hours_start": None,
                "quiet_hours_end": None,
                "cooldown_minutes": 30,
                "last_reminded_at": None,
                "next_eligible_at": None,
            }
        return self._pref_row(row)

    def update_preferences(
        self,
        workspace_id: str,
        *,
        user_id: Optional[str] = None,
        enabled: Optional[bool] = None,
        email_enabled: Optional[bool] = None,
        push_enabled: Optional[bool] = None,
        frequency_hours: Optional[int] = None,
        timezone_name: Optional[str] = None,
        quiet_hours_start: Optional[str] = None,
        quiet_hours_end: Optional[str] = None,
        cooldown_minutes: Optional[int] = None,
    ) -> Dict[str, Any]:
        cur = self.get_preferences(workspace_id)
        new_enabled = cur["enabled"] if enabled is None else bool(enabled)
        new_email = cur["email_enabled"] if email_enabled is None else bool(email_enabled)
        new_push = cur["push_enabled"] if push_enabled is None else bool(push_enabled)
        new_freq = cur["frequency_hours"] if frequency_hours is None else int(frequency_hours)
        if not (1 <= new_freq <= 168):
            raise ValueError("frequency_hours must be between 1 and 168.")
        new_tz = cur["timezone"] if timezone_name is None else _validate_tz(timezone_name)
        new_qs = cur["quiet_hours_start"] if quiet_hours_start is None else _validate_hhmm(quiet_hours_start)
        new_qe = cur["quiet_hours_end"] if quiet_hours_end is None else _validate_hhmm(quiet_hours_end)
        new_cd = cur["cooldown_minutes"] if cooldown_minutes is None else max(0, min(240, int(cooldown_minutes)))

        now_s = _fmt_dt(_utcnow())
        with self.storage._connect() as conn:
            conn.execute(
                """
                INSERT INTO notification_preferences (
                    workspace_id, user_id, enabled, email_enabled, push_enabled,
                    frequency_hours, timezone, quiet_hours_start, quiet_hours_end,
                    cooldown_minutes, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(workspace_id) DO UPDATE SET
                    enabled = excluded.enabled,
                    email_enabled = excluded.email_enabled,
                    push_enabled = excluded.push_enabled,
                    frequency_hours = excluded.frequency_hours,
                    timezone = excluded.timezone,
                    quiet_hours_start = excluded.quiet_hours_start,
                    quiet_hours_end = excluded.quiet_hours_end,
                    cooldown_minutes = excluded.cooldown_minutes,
                    updated_at = excluded.updated_at
                """,
                (
                    workspace_id, user_id, int(new_enabled), int(new_email), int(new_push),
                    new_freq, new_tz, new_qs, new_qe, new_cd, now_s,
                ),
            )
            row = conn.execute("SELECT * FROM notification_preferences WHERE workspace_id = ?", (workspace_id,)).fetchone()
        return self._pref_row(row)

    def _pref_row(self, row) -> Dict[str, Any]:
        return {
            "workspace_id": row["workspace_id"],
            "enabled": bool(row["enabled"]),
            "email_enabled": bool(row["email_enabled"]),
            "push_enabled": bool(row["push_enabled"]),
            "frequency_hours": row["frequency_hours"],
            "timezone": row["timezone"],
            "quiet_hours_start": row["quiet_hours_start"],
            "quiet_hours_end": row["quiet_hours_end"],
            "cooldown_minutes": row["cooldown_minutes"],
            "last_reminded_at": row["last_reminded_at"],
            "next_eligible_at": row["next_eligible_at"],
        }

    # ---------- Push Subscriptions ----------

    def register_push_subscription(
        self,
        workspace_id: str,
        endpoint: str,
        p256dh: str,
        auth: str,
        *,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        endpoint = validate_push_endpoint(endpoint)
        now_s = _fmt_dt(_utcnow())
        with self.storage._connect() as conn:
            existing = conn.execute("SELECT id, workspace_id FROM push_subscriptions WHERE endpoint = ?", (endpoint,)).fetchone()
            if existing and existing["workspace_id"] != workspace_id:
                raise PermissionError("Subscription endpoint belongs to another workspace.")
            if existing:
                conn.execute(
                    """
                    UPDATE push_subscriptions
                    SET p256dh = ?, auth = ?, is_active = 1, last_error = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (p256dh, auth, now_s, existing["id"]),
                )
                sub_id = existing["id"]
            else:
                sub_id = _new_id("psub")
                conn.execute(
                    """
                    INSERT INTO push_subscriptions (id, workspace_id, user_id, endpoint, p256dh, auth, is_active, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (sub_id, workspace_id, user_id, endpoint, p256dh, auth, now_s, now_s),
                )
            row = conn.execute("SELECT * FROM push_subscriptions WHERE id = ?", (sub_id,)).fetchone()
        return self._sub_row(row)

    def list_push_subscriptions(self, workspace_id: str, *, active_only: bool = True) -> List[Dict[str, Any]]:
        q = "SELECT * FROM push_subscriptions WHERE workspace_id = ?"
        if active_only:
            q += " AND is_active = 1"
        with self.storage._connect() as conn:
            rows = conn.execute(q, (workspace_id,)).fetchall()
        return [self._sub_row(r) for r in rows]

    def remove_push_subscription(self, workspace_id: str, sub_id: str) -> bool:
        with self.storage._connect() as conn:
            cur = conn.execute(
                "DELETE FROM push_subscriptions WHERE id = ? AND workspace_id = ?",
                (sub_id, workspace_id),
            )
            return cur.rowcount > 0

    def mark_subscription_expired(self, workspace_id: str, sub_id: str, reason: str = "expired") -> None:
        with self.storage._connect() as conn:
            conn.execute(
                "UPDATE push_subscriptions SET is_active = 0, last_error = ?, updated_at = ? WHERE id = ? AND workspace_id = ?",
                (reason[:200], _fmt_dt(_utcnow()), sub_id, workspace_id),
            )

    def _sub_row(self, row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "endpoint": row["endpoint"],
            "is_active": bool(row["is_active"]),
            "last_error": row["last_error"],
            "created_at": row["created_at"],
        }

    # ---------- Reminder Evaluation & Dispatch ----------

    def _check_active_study(self, conn, workspace_id: str, now_utc: datetime, cooldown_minutes: int) -> Optional[str]:
        last_start = conn.execute(
            """
            SELECT created_at FROM learning_activity
            WHERE workspace_id = ? AND activity_type = 'study_session_started'
            ORDER BY created_at DESC LIMIT 1
            """,
            (workspace_id,),
        ).fetchone()
        last_end = conn.execute(
            """
            SELECT created_at FROM learning_activity
            WHERE workspace_id = ? AND activity_type = 'study_session_ended'
            ORDER BY created_at DESC LIMIT 1
            """,
            (workspace_id,),
        ).fetchone()
        if last_start:
            st_dt = _parse_dt(last_start["created_at"])
            end_dt = _parse_dt(last_end["created_at"]) if last_end else None
            if (end_dt is None or st_dt > end_dt) and (now_utc - st_dt) <= timedelta(minutes=ACTIVE_SESSION_MAX_MINUTES):
                return "active_study_session"
        if last_end and cooldown_minutes > 0:
            end_dt = _parse_dt(last_end["created_at"])
            if (now_utc - end_dt) < timedelta(minutes=cooldown_minutes):
                return "post_study_cooldown"
        return None

    def evaluate_and_dispatch(
        self,
        workspace_id: str,
        *,
        now: Optional[datetime] = None,
        email_sender: Optional[Callable[[str, str, str], None]] = None,
        push_sender: Optional[Callable[[Dict[str, Any], str, str], None]] = None,
    ) -> Dict[str, Any]:
        now_utc = now or _utcnow()
        now_s = _fmt_dt(now_utc)
        prefs = self.get_preferences(workspace_id)

        if not prefs["enabled"]:
            return {"status": "suppressed", "reason": "reminders_disabled"}

        if is_in_quiet_hours(now_utc, prefs["timezone"], prefs["quiet_hours_start"], prefs["quiet_hours_end"]):
            return {"status": "suppressed", "reason": "quiet_hours"}

        if prefs["last_reminded_at"]:
            next_ok = _parse_dt(prefs["last_reminded_at"]) + timedelta(hours=prefs["frequency_hours"])
            if now_utc < next_ok:
                return {"status": "suppressed", "reason": "within_frequency_window", "next_eligible_at": _fmt_dt(next_ok)}

        with self.storage._connect() as conn:
            study_block = self._check_active_study(conn, workspace_id, now_utc, prefs["cooldown_minutes"])
            if study_block:
                return {"status": "suppressed", "reason": study_block}

            pending_topics = conn.execute(
                """
                SELECT t.id, t.name
                FROM syllabus_topics t
                LEFT JOIN topic_progress p ON p.topic_id = t.id AND p.workspace_id = t.workspace_id
                WHERE t.workspace_id = ? AND COALESCE(p.status, 'not_started') != 'completed'
                ORDER BY t.position ASC LIMIT 5
                """,
                (workspace_id,),
            ).fetchall()
            if not pending_topics:
                return {"status": "suppressed", "reason": "no_pending_topics"}

            # DB-backed idempotency window key.
            bucket = int(now_utc.timestamp()) // (prefs["frequency_hours"] * 3600)
            window_key = f"w_{prefs['frequency_hours']}h_{bucket}"
            dup = conn.execute(
                "SELECT id FROM reminder_cycles WHERE workspace_id = ? AND window_key = ?",
                (workspace_id, window_key),
            ).fetchone()
            if dup:
                return {"status": "suppressed", "reason": "duplicate_window", "cycle_id": dup["id"]}

            cycle_id = _new_id("cyc")
            conn.execute(
                """
                INSERT INTO reminder_cycles (id, workspace_id, window_key, status, pending_count, created_at)
                VALUES (?, ?, ?, 'pending', ?, ?)
                """,
                (cycle_id, workspace_id, window_key, len(pending_topics), now_s),
            )

            # Resolve recipient email if this is a user workspace.
            user_row = conn.execute(
                """
                SELECT u.email FROM learning_workspaces lw
                JOIN users u ON u.id = lw.owner_id
                WHERE lw.id = ? AND lw.owner_type = 'user'
                """,
                (workspace_id,),
            ).fetchone()
            subs = conn.execute(
                "SELECT * FROM push_subscriptions WHERE workspace_id = ? AND is_active = 1",
                (workspace_id,),
            ).fetchall()

        topic_names = [r["name"] for r in pending_topics]
        subject = f"IKRLS Reminder: {len(topic_names)} pending topic(s) to review"
        body = (
            "You have pending syllabus topics waiting for you:\n- "
            + "\n- ".join(topic_names)
            + "\n\nLog in to IKRLS to continue studying."
        )

        deliveries: List[Dict[str, Any]] = []
        any_sent = False

        # Email delivery
        if prefs["email_enabled"] and user_row and email_sender is not None:
            try:
                email_sender(user_row["email"], subject, body)
                deliveries.append({"channel": "email", "status": "sent", "error": None})
                any_sent = True
            except Exception as exc:
                deliveries.append({"channel": "email", "status": "failed", "error": str(exc)[:200]})
        elif prefs["email_enabled"]:
            deliveries.append({"channel": "email", "status": "skipped", "error": "Email sender or recipient unavailable"})

        # Push delivery
        if prefs["push_enabled"] and subs and push_sender is not None:
            for sub in subs:
                try:
                    push_sender(dict(sub), subject, body)
                    deliveries.append({"channel": "push", "status": "sent", "error": None})
                    any_sent = True
                except Exception as exc:
                    err = str(exc)[:200]
                    if "expired" in err.lower() or "410" in err:
                        self.mark_subscription_expired(workspace_id, sub["id"], reason=err)
                    deliveries.append({"channel": "push", "status": "failed", "error": err})
        elif prefs["push_enabled"]:
            deliveries.append({"channel": "push", "status": "skipped", "error": "No active push subscriptions or sender"})

        cycle_status = "sent" if any_sent else "failed"
        next_eligible = _fmt_dt(now_utc + timedelta(hours=prefs["frequency_hours"]))
        with self.storage._connect() as conn:
            conn.execute("UPDATE reminder_cycles SET status = ? WHERE id = ?", (cycle_status, cycle_id))
            for d in deliveries:
                conn.execute(
                    """
                    INSERT INTO notification_deliveries (id, workspace_id, cycle_id, channel, status, attempts, error_message, delivered_at, created_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)
                    """,
                    (
                        _new_id("del"),
                        workspace_id,
                        cycle_id,
                        d["channel"],
                        d["status"],
                        d["error"],
                        now_s if d["status"] == "sent" else None,
                        now_s,
                    ),
                )
            if any_sent:
                conn.execute(
                    """
                    INSERT INTO notification_preferences (workspace_id, last_reminded_at, next_eligible_at, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(workspace_id) DO UPDATE SET
                        last_reminded_at = excluded.last_reminded_at,
                        next_eligible_at = excluded.next_eligible_at,
                        updated_at = excluded.updated_at
                    """,
                    (workspace_id, now_s, next_eligible, now_s),
                )

        return {
            "status": cycle_status,
            "cycle_id": cycle_id,
            "window_key": window_key,
            "pending_count": len(topic_names),
            "deliveries": deliveries,
            "next_eligible_at": next_eligible if any_sent else None,
        }

    def list_history(self, workspace_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        with self.storage._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM reminder_cycles WHERE workspace_id = ? ORDER BY created_at DESC LIMIT ?",
                (workspace_id, max(1, min(100, int(limit)))),
            ).fetchall()
        return [dict(r) for r in rows]
