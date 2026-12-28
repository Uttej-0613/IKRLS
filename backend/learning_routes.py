"""FastAPI routers for IKRLS 2.0 Phases 1-3:
  - /api/auth/* (Registration, login, logout, email verification, password reset, current user)
  - /api/workspaces/migrate-guest (Transactional, idempotent guest-to-user migration)
  - /api/syllabi/* (Upload/extract, list, get, update hierarchy, confirm, delete)
  - /api/topics/{topic_id}/* (Topic Q&A, material generation/listing, quiz generation/listing)
  - /api/materials/* (Retrieve, PDF download)
  - /api/quizzes/* (Retrieve without answer keys, submit for server-side grading, attempt history)
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Literal, Optional

from fastapi import APIRouter, Cookie, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field

from core.auth import AuthRateLimiter, AuthService
from core.learning import LearningService, MATERIAL_TYPES, render_material_pdf
from core.syllabus import SyllabusService

SESSION_COOKIE = "ikrls_session"
GUEST_COOKIE = "__Host-ikrls_guest"
LOCAL_GUEST_KEY = "local-default"

_auth_limiter = AuthRateLimiter(max_requests=30, window_seconds=60)


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _resolve_workspace(
    auth: AuthService,
    request: Request,
    session_token: Optional[str],
    guest_key: Optional[str],
) -> Dict[str, Any]:
    """Resolve verified workspace ownership from session cookie/header or guest cookie."""
    bearer = request.headers.get("Authorization", "")
    raw_session = session_token or (bearer[7:].strip() if bearer.startswith("Bearer ") else None)
    if raw_session:
        ses = auth.get_session(raw_session)
        if ses:
            return ses
    # Fall back to persistent guest workspace (never trusting arbitrary client workspace_id).
    gk = guest_key or request.cookies.get(GUEST_COOKIE) or LOCAL_GUEST_KEY
    ws_id = auth.ensure_guest_workspace(gk)
    return {"owner_type": "guest", "guest_key": gk, "workspace_id": ws_id, "user_id": None}


def _safe_download_name(title: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", (title or "study_material").strip()).strip("_")
    return f"{slug[:80] or 'study_material'}.pdf"


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(default="", max_length=80)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class TokenRequest(BaseModel):
    token: str = Field(min_length=1, max_length=256)


class PasswordResetRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class PasswordResetConfirm(BaseModel):
    token: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=128)


class GuestMigrateRequest(BaseModel):
    guest_key: Optional[str] = Field(default=None, max_length=128)


class SyllabusTextRequest(BaseModel):
    title: str = Field(default="My Syllabus", min_length=1, max_length=160)
    text: str = Field(min_length=1, max_length=200_000)


class SyllabusHierarchyUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    subjects: List[Dict[str, Any]] = Field(max_length=100)


class TopicQuestionRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class MaterialGenerateRequest(BaseModel):
    material_type: str = Field(default="detailed_notes", max_length=60)
    force_refresh: bool = False


class QuizGenerateRequest(BaseModel):
    question_count: int = Field(default=5, ge=1, le=15)
    difficulty: Literal["easy", "medium", "hard"] = "medium"


class QuizSubmitRequest(BaseModel):
    answers: Dict[str, int] = Field(default_factory=dict)
    submission_key: Optional[str] = Field(default=None, max_length=128)


def create_learning_router(get_engine: Callable[[], Any]) -> APIRouter:
    router = APIRouter()

    def services():
        eng = get_engine()
        return eng, AuthService(eng.storage), SyllabusService(eng.storage), LearningService(eng.storage)

    # ---------- Phase 1: Auth & Workspaces ----------

    @router.post("/api/auth/register", status_code=201)
    def auth_register(payload: RegisterRequest, request: Request):
        if not _auth_limiter.allow(f"reg:{_client_key(request)}"):
            raise HTTPException(429, "Too many registration attempts. Please try again later.")
        _, auth, _, _ = services()
        try:
            result = auth.register(payload.email, payload.password, payload.display_name)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return {
            "user": result["user"],
            "verification_required": True,
            # Returned in non-SMTP environments so flows/tests can verify emails without logs.
            "verification_token": result["verification_token"],
        }

    @router.post("/api/auth/verify-email")
    def auth_verify_email(payload: TokenRequest):
        _, auth, _, _ = services()
        try:
            return auth.verify_email(payload.token)
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @router.post("/api/auth/login")
    def auth_login(payload: LoginRequest, request: Request, response: Response):
        if not _auth_limiter.allow(f"login:{_client_key(request)}"):
            raise HTTPException(429, "Too many login attempts. Please try again later.")
        _, auth, _, _ = services()
        try:
            result = auth.login(payload.email, payload.password)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except PermissionError as exc:
            raise HTTPException(401, str(exc))
        is_https = request.url.scheme == "https"
        response.set_cookie(
            key=SESSION_COOKIE,
            value=result["session_token"],
            httponly=True,
            samesite="lax",
            secure=is_https,
            max_age=60 * 60 * 24 * 7,
            path="/",
        )
        return result

    @router.post("/api/auth/logout")
    def auth_logout(
        request: Request,
        response: Response,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, _, _ = services()
        bearer = request.headers.get("Authorization", "")
        raw_session = ikrls_session or (bearer[7:].strip() if bearer.startswith("Bearer ") else None)
        revoked = auth.logout(raw_session)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {"logged_out": True, "revoked": revoked}

    @router.get("/api/auth/me")
    def auth_me(
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, _, _ = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        return ctx

    @router.post("/api/auth/password-reset/request")
    def auth_password_reset_request(payload: PasswordResetRequest, request: Request):
        if not _auth_limiter.allow(f"rst:{_client_key(request)}"):
            raise HTTPException(429, "Too many password reset requests. Please try again later.")
        _, auth, _, _ = services()
        auth.request_password_reset(payload.email)
        # Generic response so account existence is never revealed.
        return {"message": "If an account exists for that email, a password reset link has been sent."}

    @router.post("/api/auth/password-reset/confirm")
    def auth_password_reset_confirm(payload: PasswordResetConfirm):
        _, auth, _, _ = services()
        try:
            auth.reset_password(payload.token, payload.new_password)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return {"reset": True}

    @router.post("/api/workspaces/migrate-guest")
    def migrate_guest_workspace(
        payload: GuestMigrateRequest,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, _, _ = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        if ctx["owner_type"] != "user":
            raise HTTPException(401, "You must be signed in to migrate a guest workspace.")
        guest_key = payload.guest_key or request.cookies.get(GUEST_COOKIE) or LOCAL_GUEST_KEY
        try:
            return auth.migrate_guest_to_user(guest_key, ctx["user_id"])
        except PermissionError as exc:
            raise HTTPException(403, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    # ---------- Phase 2: Syllabus Intelligence ----------

    @router.post("/api/syllabi/extract", status_code=201)
    def extract_syllabus_from_text(
        payload: SyllabusTextRequest,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, syl_svc, _ = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        return syl_svc.create_from_text(ctx["workspace_id"], payload.title, payload.text)

    @router.post("/api/syllabi/upload", status_code=201)
    async def upload_syllabus_file(
        request: Request,
        file: UploadFile = File(...),
        title: str = Form(default=""),
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        eng, auth, syl_svc, _ = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        data = await file.read()
        if not data:
            raise HTTPException(400, "Uploaded file is empty.")
        if len(data) > 25 * 1024 * 1024:
            raise HTTPException(413, "Syllabus file exceeds 25 MB limit.")
        filename = file.filename or "syllabus.txt"
        raw_text = ""
        try:
            # Reuse existing extractor when available.
            from core.extractors import extract_document
            import tempfile
            from pathlib import Path
            suffix = Path(filename).suffix or ".txt"
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as tmp:
                tmp.write(data)
                tmp.flush()
                doc = extract_document(tmp.name, filename)
                raw_text = doc.get("text", "") if isinstance(doc, dict) else str(doc)
        except Exception:
            raw_text = data.decode("utf-8", errors="replace")
        if not raw_text.strip():
            raise HTTPException(400, "Could not extract readable text from the syllabus file.")
        syl_title = title.strip() or filename.rsplit(".", 1)[0]
        return syl_svc.create_from_text(ctx["workspace_id"], syl_title, raw_text, source_filename=filename)

    @router.get("/api/syllabi")
    def list_syllabi(
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, syl_svc, _ = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        return {"syllabi": syl_svc.list_syllabi(ctx["workspace_id"])}

    @router.get("/api/syllabi/{syllabus_id}")
    def get_syllabus(
        syllabus_id: str,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, syl_svc, _ = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        syl = syl_svc.get_syllabus(ctx["workspace_id"], syllabus_id)
        if not syl:
            raise HTTPException(404, "Syllabus not found.")
        return syl

    @router.put("/api/syllabi/{syllabus_id}")
    def update_syllabus(
        syllabus_id: str,
        payload: SyllabusHierarchyUpdate,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, syl_svc, _ = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        try:
            updated = syl_svc.update_hierarchy(ctx["workspace_id"], syllabus_id, payload.model_dump())
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        if not updated:
            raise HTTPException(404, "Syllabus not found.")
        return updated

    @router.post("/api/syllabi/{syllabus_id}/confirm")
    def confirm_syllabus(
        syllabus_id: str,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, syl_svc, _ = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        confirmed = syl_svc.confirm_syllabus(ctx["workspace_id"], syllabus_id)
        if not confirmed:
            raise HTTPException(404, "Syllabus not found.")
        return confirmed

    @router.delete("/api/syllabi/{syllabus_id}")
    def delete_syllabus(
        syllabus_id: str,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, syl_svc, _ = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        deleted = syl_svc.delete_syllabus(ctx["workspace_id"], syllabus_id)
        if not deleted:
            raise HTTPException(404, "Syllabus not found.")
        return {"deleted": True, "id": syllabus_id}

    # ---------- Phase 3: Topic Learning, Materials & Quizzes ----------

    @router.get("/api/materials/types")
    def list_material_types():
        return {"types": MATERIAL_TYPES}

    @router.post("/api/topics/{topic_id}/ask")
    def ask_topic(
        topic_id: str,
        payload: TopicQuestionRequest,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        eng, auth, syl_svc, learn_svc = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        topic = syl_svc.get_topic(ctx["workspace_id"], topic_id)
        if not topic:
            raise HTTPException(404, "Topic not found.")
        return learn_svc.answer_topic_question(ctx["workspace_id"], topic, eng, payload.question)

    @router.post("/api/topics/{topic_id}/materials", status_code=201)
    def generate_topic_material(
        topic_id: str,
        payload: MaterialGenerateRequest,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        eng, auth, syl_svc, learn_svc = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        topic = syl_svc.get_topic(ctx["workspace_id"], topic_id)
        if not topic:
            raise HTTPException(404, "Topic not found.")
        try:
            return learn_svc.generate_material(
                ctx["workspace_id"], topic, eng, payload.material_type, force_refresh=payload.force_refresh
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @router.get("/api/topics/{topic_id}/materials")
    def list_topic_materials(
        topic_id: str,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, syl_svc, learn_svc = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        topic = syl_svc.get_topic(ctx["workspace_id"], topic_id)
        if not topic:
            raise HTTPException(404, "Topic not found.")
        return {"materials": learn_svc.list_materials(ctx["workspace_id"], topic_id=topic_id)}

    @router.get("/api/materials/{material_id}")
    def get_material(
        material_id: str,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, _, learn_svc = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        mat = learn_svc.get_material(ctx["workspace_id"], material_id)
        if not mat:
            raise HTTPException(404, "Study material not found.")
        return mat

    @router.get("/api/materials/{material_id}/download")
    def download_material_pdf(
        material_id: str,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, _, learn_svc = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        mat = learn_svc.get_material(ctx["workspace_id"], material_id)
        if not mat:
            raise HTTPException(404, "Study material not found.")
        pdf_bytes = render_material_pdf(mat["title"], mat["material_type"], mat["classification"], mat["content"])
        filename = _safe_download_name(mat["title"])
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @router.post("/api/topics/{topic_id}/quizzes", status_code=201)
    def generate_topic_quiz(
        topic_id: str,
        payload: QuizGenerateRequest,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        eng, auth, syl_svc, learn_svc = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        topic = syl_svc.get_topic(ctx["workspace_id"], topic_id)
        if not topic:
            raise HTTPException(404, "Topic not found.")
        return learn_svc.generate_quiz(
            ctx["workspace_id"], topic, eng, question_count=payload.question_count, difficulty=payload.difficulty
        )

    @router.get("/api/topics/{topic_id}/quizzes")
    def list_topic_quizzes(
        topic_id: str,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, syl_svc, learn_svc = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        topic = syl_svc.get_topic(ctx["workspace_id"], topic_id)
        if not topic:
            raise HTTPException(404, "Topic not found.")
        return {"quizzes": learn_svc.list_quizzes(ctx["workspace_id"], topic_id=topic_id)}

    @router.get("/api/quizzes/{quiz_id}")
    def get_quiz(
        quiz_id: str,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, _, learn_svc = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        quiz = learn_svc.get_quiz(ctx["workspace_id"], quiz_id, include_answers=False)
        if not quiz:
            raise HTTPException(404, "Quiz not found.")
        return quiz

    @router.post("/api/quizzes/{quiz_id}/submit")
    def submit_quiz(
        quiz_id: str,
        payload: QuizSubmitRequest,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, _, learn_svc = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        try:
            return learn_svc.submit_quiz(
                ctx["workspace_id"], quiz_id, payload.answers, submission_key=payload.submission_key
            )
        except LookupError as exc:
            raise HTTPException(404, str(exc))
        except ValueError as exc:
            raise HTTPException(409, str(exc))

    @router.get("/api/quizzes/{quiz_id}/attempts")
    def list_quiz_attempts(
        quiz_id: str,
        request: Request,
        ikrls_session: Optional[str] = Cookie(default=None),
    ):
        _, auth, _, learn_svc = services()
        ctx = _resolve_workspace(auth, request, ikrls_session, None)
        return {"attempts": learn_svc.list_attempts(ctx["workspace_id"], quiz_id=quiz_id)}

    return router
