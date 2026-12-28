"""FastAPI router for IKRLS 2.0 Phase 4 — Learning Progress & Intelligence."""
from __future__ import annotations

from typing import Any, Callable, Dict, Literal, Optional

from fastapi import APIRouter, Cookie, HTTPException, Query, Request
from pydantic import BaseModel, Field

from backend.learning_routes import _resolve_workspace
from core.auth import AuthService
from core.progress import ProgressService


class TopicStatusUpdate(BaseModel):
    status: Literal["not_started", "in_progress", "completed"]


class ActivityCreateRequest(BaseModel):
    activity_type: str = Field(min_length=1, max_length=60)
    topic_id: Optional[str] = Field(default=None, max_length=80)
    dedupe_key: Optional[str] = Field(default=None, max_length=128)
    duration_seconds: Optional[int] = Field(default=None, ge=0, le=86400)
    metadata: Optional[Dict[str, Any]] = None


class RecommendationDecisionRequest(BaseModel):
    topic_id: str = Field(min_length=1, max_length=80)
    kind: Literal["study", "completion"] = "study"
    decision: Literal["accepted", "rejected"]


def create_progress_router(get_engine: Callable[[], Any]) -> APIRouter:
    router = APIRouter()

    def services():
        eng = get_engine()
        return AuthService(eng.storage), ProgressService(eng.storage)

    @router.get("/api/progress/topics")
    def list_topic_progress(
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, prog = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        return {"topics": prog.list_topic_progress(ctx["workspace_id"])}

    @router.get("/api/progress/topics/{topic_id}")
    def get_topic_progress(
        topic_id: str,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, prog = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        res = prog.get_topic_progress(ctx["workspace_id"], topic_id)
        if not res:
            raise HTTPException(404, "Topic not found.")
        return res

    @router.put("/api/progress/topics/{topic_id}")
    def update_topic_progress(
        topic_id: str,
        payload: TopicStatusUpdate,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, prog = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        try:
            return prog.set_topic_status(
                ctx["workspace_id"],
                topic_id,
                payload.status,
                user_id=ctx.get("user_id"),
                completion_source="student",
            )
        except LookupError as exc:
            raise HTTPException(404, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @router.post("/api/progress/activity", status_code=201)
    def record_activity(
        payload: ActivityCreateRequest,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, prog = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        try:
            return prog.record_activity(
                ctx["workspace_id"],
                payload.activity_type,
                user_id=ctx.get("user_id"),
                topic_id=payload.topic_id,
                dedupe_key=payload.dedupe_key,
                duration_seconds=payload.duration_seconds,
                metadata=payload.metadata,
            )
        except LookupError as exc:
            raise HTTPException(404, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @router.get("/api/progress/activity")
    def list_activity(
        request: Request,
        topic_id: Optional[str] = Query(default=None),
        activity_type: Optional[str] = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, prog = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        return {
            "activities": prog.list_activities(
                ctx["workspace_id"],
                topic_id=topic_id,
                activity_type=activity_type,
                limit=limit,
            )
        }

    @router.get("/api/progress/overview")
    def get_progress_overview(
        request: Request,
        include_drafts: bool = Query(default=True),
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, prog = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        return prog.compute_progress_overview(ctx["workspace_id"], include_drafts=include_drafts)

    @router.get("/api/progress/quizzes")
    def get_quiz_analytics(
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, prog = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        return prog.compute_quiz_analytics(ctx["workspace_id"])

    @router.get("/api/progress/recommendations")
    def get_recommendations(
        request: Request,
        limit: int = Query(default=5, ge=1, le=20),
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, prog = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        return prog.get_recommendations(ctx["workspace_id"], limit=limit)

    @router.post("/api/progress/recommendations/decide")
    def decide_recommendation(
        payload: RecommendationDecisionRequest,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        auth, prog = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        try:
            return prog.decide_recommendation(
                ctx["workspace_id"],
                payload.topic_id,
                payload.kind,
                payload.decision,
                user_id=ctx.get("user_id"),
            )
        except LookupError as exc:
            raise HTTPException(404, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    return router
