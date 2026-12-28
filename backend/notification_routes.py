"""FastAPI router for IKRLS 2.0 Phase 5 — Automated Reminders & Notifications."""
from __future__ import annotations

import os
from typing import Any, Callable, Optional

from fastapi import APIRouter, Cookie, HTTPException, Query, Request
from pydantic import BaseModel, Field

from backend.learning_routes import _resolve_workspace
from core.auth import AuthService
from core.notifications import (
    NotificationService,
    default_smtp_sender,
    default_webpush_sender,
    get_delivery_status,
)


class NotificationPreferencesUpdate(BaseModel):
    enabled: Optional[bool] = None
    email_enabled: Optional[bool] = None
    push_enabled: Optional[bool] = None
    frequency_hours: Optional[int] = Field(default=None, ge=1, le=168)
    timezone: Optional[str] = Field(default=None, max_length=64)
    quiet_hours_start: Optional[str] = Field(default=None, max_length=5)
    quiet_hours_end: Optional[str] = Field(default=None, max_length=5)
    cooldown_minutes: Optional[int] = Field(default=None, ge=0, le=240)


class PushSubscriptionKeys(BaseModel):
    p256dh: str = Field(min_length=1, max_length=256)
    auth: str = Field(min_length=1, max_length=256)


class PushSubscriptionCreate(BaseModel):
    endpoint: str = Field(min_length=8, max_length=1024)
    keys: PushSubscriptionKeys


def create_notification_router(get_engine: Callable[[], Any]) -> APIRouter:
    router = APIRouter()

    def services():
        eng = get_engine()
        return AuthService(eng.storage), NotificationService(eng.storage)

    @router.get("/api/notifications/preferences")
    def get_preferences(
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, notif = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        return notif.get_preferences(ctx["workspace_id"])

    @router.put("/api/notifications/preferences")
    def update_preferences(
        payload: NotificationPreferencesUpdate,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, notif = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        try:
            return notif.update_preferences(
                ctx["workspace_id"],
                user_id=ctx.get("user_id"),
                enabled=payload.enabled,
                email_enabled=payload.email_enabled,
                push_enabled=payload.push_enabled,
                frequency_hours=payload.frequency_hours,
                timezone_name=payload.timezone,
                quiet_hours_start=payload.quiet_hours_start,
                quiet_hours_end=payload.quiet_hours_end,
                cooldown_minutes=payload.cooldown_minutes,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @router.get("/api/notifications/push/subscriptions")
    def list_subscriptions(
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, notif = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        return {"subscriptions": notif.list_push_subscriptions(ctx["workspace_id"])}

    @router.post("/api/notifications/push/subscriptions", status_code=201)
    def register_subscription(
        payload: PushSubscriptionCreate,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, notif = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        try:
            return notif.register_push_subscription(
                ctx["workspace_id"],
                payload.endpoint,
                payload.keys.p256dh,
                payload.keys.auth,
                user_id=ctx.get("user_id"),
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @router.delete("/api/notifications/push/subscriptions/{sub_id}")
    def delete_subscription(
        sub_id: str,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, notif = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        if not notif.remove_push_subscription(ctx["workspace_id"], sub_id):
            raise HTTPException(404, "Subscription not found.")
        return {"deleted": True, "id": sub_id}

    @router.get("/api/notifications/history")
    def list_history(
        request: Request,
        limit: int = Query(default=20, ge=1, le=100),
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, notif = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        return {"cycles": notif.list_history(ctx["workspace_id"], limit=limit)}

    @router.get("/api/notifications/status")
    def notification_status():
        return get_delivery_status()

    @router.get("/api/notifications/push/vapid-public-key")
    def vapid_public_key():
        pub = os.getenv("IKRLS_VAPID_PUBLIC_KEY", "").strip()
        if not pub:
            raise HTTPException(503, "Web Push VAPID public key is not configured.")
        return {"public_key": pub}

    @router.post("/api/notifications/trigger")
    def trigger_reminder_check(
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, notif = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        return notif.evaluate_and_dispatch(
            ctx["workspace_id"],
            email_sender=default_smtp_sender,
            push_sender=default_webpush_sender,
        )

    return router
