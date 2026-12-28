"""Scheduled reminder runner for IKRLS 2.0 Phase 5.

Discovers eligible learning workspaces from the persistent database and runs
idempotent reminder evaluation without requiring any user HTTP request.

Usage:
  # Single pass (recommended for Render Cron Job, e.g., every 15 minutes):
  python -m backend.reminder_runner --once

  # Continuous worker loop (optional):
  python -m backend.reminder_runner --interval-seconds 900
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.notifications import NotificationService, default_smtp_sender
from core.storage import Storage


def run_reminder_pass(
    storage: Storage,
    *,
    now: Optional[datetime] = None,
    email_sender: Optional[Callable[[str, str, str], None]] = None,
    push_sender: Optional[Callable[[Dict[str, Any], str, str], None]] = None,
) -> Dict[str, Any]:
    """Evaluate all workspaces with reminders enabled (defaulting to enabled)."""
    notif = NotificationService(storage)
    now_utc = now or datetime.now(timezone.utc)
    with storage._connect() as conn:
        rows = conn.execute(
            """
            SELECT lw.id
            FROM learning_workspaces lw
            LEFT JOIN notification_preferences np ON np.workspace_id = lw.id
            WHERE COALESCE(np.enabled, 1) = 1
            ORDER BY lw.created_at ASC
            """
        ).fetchall()

    results: List[Dict[str, Any]] = []
    sent = 0
    suppressed = 0
    failed = 0

    for row in rows:
        ws_id = row["id"]
        res = notif.evaluate_and_dispatch(
            ws_id,
            now=now_utc,
            email_sender=email_sender if email_sender is not None else default_smtp_sender,
            push_sender=push_sender,
        )
        res["workspace_id"] = ws_id
        results.append(res)
        if res["status"] == "sent":
            sent += 1
        elif res["status"] == "suppressed":
            suppressed += 1
        else:
            failed += 1

    return {
        "ran_at": now_utc.strftime("%Y-%m-%d %H:%M:%S"),
        "checked_workspaces": len(rows),
        "sent": sent,
        "suppressed": suppressed,
        "failed": failed,
        "results": results,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="IKRLS 2.0 scheduled reminder runner")
    parser.add_argument("--db-path", default=None, help="Path to SQLite database (defaults to data/ikrls.db)")
    parser.add_argument("--once", action="store_true", help="Run a single reminder pass and exit")
    parser.add_argument("--interval-seconds", type=int, default=900, help="Loop interval when --once is not set")
    args = parser.parse_args(argv)

    storage = Storage(Path(args.db_path) if args.db_path else None)
    if args.once:
        summary = run_reminder_pass(storage)
        print(json.dumps(summary))
        return 0

    interval = max(60, args.interval_seconds)
    while True:
        summary = run_reminder_pass(storage)
        print(json.dumps(summary), flush=True)
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main())
