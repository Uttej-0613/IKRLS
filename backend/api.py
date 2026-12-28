from __future__ import annotations
from pathlib import Path
from contextvars import ContextVar
from threading import Lock
from starlette.concurrency import run_in_threadpool
from typing import List, Literal
from fastapi import FastAPI, File, UploadFile, HTTPException, Query as QueryParam
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from backend import jobs
import tempfile
from pydantic import BaseModel, Field
import os
from core.engine import IKRLSApp
from core.resource_limits import guest_upload_limits
from core.extractors import get_extraction_limits, SUPPORTED_EXTENSIONS, sanitize_filename
from core.ocr import check_ocr_capabilities
from core.tutor import provider_available, provider_status
from core.study_ai import generate as generate_study

MAX_FILE_SIZE_BYTES = int(os.getenv("IKRLS_MAX_FILE_MB", "50")) * 1024 * 1024

app = FastAPI(title="IKRLS API", version="4.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# The local server retains its original database. Hosted requests must bind
# an isolated engine in render_app before accessing any document/chat route.
request_engine: ContextVar[IKRLSApp | None] = ContextVar("request_engine", default=None)
_local_engine = None
_local_lock = Lock()


class _EngineProxy:
    def current(self):
        global _local_engine
        current = request_engine.get()
        if current is None:
            with _local_lock:
                if _local_engine is None:
                    _local_engine = IKRLSApp()
                current = _local_engine
        return current

    def __getattr__(self, name):
        return getattr(self.current(), name)


engine = _EngineProxy()

from backend.learning_routes import create_learning_router
app.include_router(create_learning_router(engine.current))

from backend.progress_routes import create_progress_router
app.include_router(create_progress_router(engine.current))

from backend.notification_routes import create_notification_router
app.include_router(create_notification_router(engine.current))


class Query(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    k: int = Field(default=6, ge=1, le=12)
    mode: str = Field(default="Detailed Learning", max_length=80)
    sources: list[str] | None = Field(default=None, max_length=50)
    knowledge_mode: Literal["pdf_only", "pdf_general", "general"] = "pdf_general"
    allow_external_ai: bool = False


class ConsentRequest(BaseModel):
    allow_external_ai: bool


class EvaluateRequest(BaseModel):
    documents: List[str] = Field(max_length=50)
    user_answer: str = Field(min_length=1, max_length=8000)
    question: str | None = Field(default=None, max_length=2000)
    allow_external_ai: bool = False


class LearningRequest(BaseModel):
    documents: List[str] = Field(max_length=50)
    mode: str = Field(max_length=80)
    quiz_count: int = Field(default=10, ge=1, le=20)
    length: Literal["short", "medium", "long"] = "medium"
    allow_external_ai: bool = False


class CompareRequest(BaseModel):
    left: str = Field(max_length=255)
    right: str = Field(max_length=255)


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "documents": len(engine.documents),
        "chunks": len(engine.chunks),
    }


@app.get("/api/capabilities")
def capabilities():
    p_status = provider_status()
    return {
        "version": "4.0.0",
        "ai_tutor_configured": p_status["configured"],
        "provider": p_status,
        "ocr": check_ocr_capabilities(),
        "external_ai_consent": engine.get_consent(),
        "knowledge_modes": ["pdf_only", "pdf_general", "general"],
        "external_ai_opt_in_required": True,
        "retrieval": engine.retriever.retrieval_mode(),
        "limits": {**get_extraction_limits(engine.public_limits),
                   **(guest_upload_limits() if engine.public_limits else {"max_file_mb": MAX_FILE_SIZE_BYTES // (1024 * 1024), "max_upload_batch": jobs.env_int("IKRLS_GUEST_MAX_UPLOAD_BATCH", 5)}),
                   "supported_extensions": sorted(SUPPORTED_EXTENSIONS)},
        "background_uploads": True,
        "study_tools": "AI-grounded generation with extractive offline fallback",
    }


@app.get("/api/settings/consent")
def get_consent():
    return {"allow_external_ai": engine.get_consent()}


@app.post("/api/settings/consent")
def set_consent(payload: ConsentRequest):
    engine.set_consent(payload.allow_external_ai)
    return {"allow_external_ai": engine.get_consent()}


def check_sources(sources):
    if sources is not None:
        if any(s not in engine.documents for s in sources):
            raise HTTPException(400, "One or more selected documents are unavailable.")
        return list(dict.fromkeys(sources))
    return None


@app.get("/api/documents")
def documents():
    return [
        {
            "name": n,
            "pages": v["pages"],
            "indexed_pages": v.get("indexed_pages", v["pages"]),
            "failed_pages": v.get("failed_pages", []),
            "warnings": v.get("warnings", []),
            "status": v.get("status", "ok"),
            "extraction_method": v.get("extraction_method", "native"),
            "type": v["type"],
            "words": v.get("words", len(v["text"].split())),
            "size_bytes": v.get("size_bytes", 0),
            "created_at": v.get("created_at", ""),
        }
        for n, v in engine.documents.items()
    ]


@app.post("/api/upload")
async def upload(
    files: List[UploadFile] = File(...),
    allow_external_ai: bool | None = QueryParam(default=None),
):
    if not files:
        raise HTTPException(400, "No files provided")
    public = engine.public_limits
    max_batch = guest_upload_limits()["max_upload_batch"]
    if public and len(files) > max_batch:
        raise HTTPException(413, f"Upload at most {max_batch} files at a time.")
    guest_mb = guest_upload_limits()["max_file_mb"]
    limit = guest_mb * 1024 * 1024 if public else MAX_FILE_SIZE_BYTES
    use_ai = engine.get_consent() if allow_external_ai is None else bool(allow_external_ai)
    results = []
    for f in files:
        try:
            data = await f.read(limit + 1)
        finally:
            await f.close()
        if len(data) > limit:
            results.append(
                {
                    "name": f.filename or "unknown",
                    "status": "error",
                    "error_type": "resource_limit",
                    "error": f"File exceeds {limit // (1024 * 1024)} MB size limit.",
                }
            )
            continue

        class MemoryFile:
            def __init__(self, name, data):
                self.name, self._data = name, data

            def getvalue(self):
                return self._data

        results.extend(
            await run_in_threadpool(
                lambda mf=MemoryFile(f.filename or "document", data): engine.ingest_files([mf], allow_external_ai=use_ai)
            )
        )
    return {"results": results, "documents": documents()}


@app.post("/api/upload/jobs", status_code=202)
async def enqueue_upload(
    files: List[UploadFile] = File(...),
    allow_external_ai: bool | None = QueryParam(default=None),
):
    current = engine.current()
    max_batch = guest_upload_limits()["max_upload_batch"]
    limit = guest_upload_limits()["max_file_mb"] * 1024 * 1024 if current.public_limits else MAX_FILE_SIZE_BYTES
    if not files or len(files) > max_batch:
        raise HTTPException(413, f"Choose 1–{max_batch} files per batch.")
    job = jobs.reserve(current, [sanitize_filename(f.filename or "document") for f in files])
    if job is None:
        raise HTTPException(503, "An upload is already processing or the queue is full. Try again shortly.", headers={"Retry-After": "5"})
    directory = None
    staged = []
    try:
        directory = tempfile.TemporaryDirectory(prefix="ikrls-upload-")
        for i, f in enumerate(files):
            name = sanitize_filename(f.filename or "document")
            if Path(name).suffix.lower() not in SUPPORTED_EXTENSIONS:
                job["results"].append({"name": name, "status": "error", "error_type": "unsupported_format", "error": "Unsupported file format."})
                job["completed_files"] += 1
                continue
            path = Path(directory.name) / str(i)
            size = 0
            with path.open("wb") as output:
                while chunk := await f.read(256 * 1024):
                    size += len(chunk)
                    if size > limit:
                        break
                    await run_in_threadpool(output.write, chunk)
            if not size or size > limit:
                path.unlink(missing_ok=True)
                job["results"].append({"name": name, "status": "error", "error_type": "resource_limit",
                                       "error": f"Empty file or exceeds {limit // (1024 * 1024)} MB."})
                job["completed_files"] += 1
            else:
                staged.append(jobs.DiskFile(name, path))
        # Persisted consent AND explicit request permission are required for remote extraction.
        use_ai = current.get_consent() and allow_external_ai is not False
        jobs.submit(current, job, directory, staged, use_ai)
        return {"id": job["id"], "state": job["state"]}
    except BaseException:
        jobs.release(job, "failed")
        if directory is not None:
            directory.cleanup()
        raise
    finally:
        for f in files:
            await f.close()


@app.get("/api/upload/jobs")
def list_upload_jobs():
    return list(engine.upload_jobs.values())


@app.get("/api/upload/jobs/{job_id}")
def get_upload_job(job_id: str):
    job = engine.upload_jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "Upload job not found or workspace expired.")
    return job


@app.delete("/api/upload/jobs/{job_id}")
def cancel_upload_job(job_id: str):
    job = engine.upload_jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "Upload job not found.")
    if job["state"] in jobs.ACTIVE:
        job["cancel_requested"] = True
    return job


@app.delete("/api/documents/{name}")
def delete_document(name: str):
    if not engine.delete_document(name):
        raise HTTPException(404, f"Document '{name}' not found")
    return {"status": "deleted", "name": name, "documents": documents()}


@app.delete("/api/documents")
def clear_documents():
    engine.clear()
    return {"status": "cleared"}


@app.post("/api/reindex")
def reindex_documents():
    return {"status": "reindexed", **engine.reindex()}


@app.post("/api/answer")
def answer(payload: Query):
    if not payload.question.strip():
        raise HTTPException(400, "Question is required")
    return engine.answer(payload.question, min(payload.k, 10), mode=payload.mode, sources=check_sources(payload.sources), knowledge_mode=payload.knowledge_mode, allow_external_ai=payload.allow_external_ai)


@app.post("/api/search")
def search(payload: Query):
    if not payload.question.strip():
        raise HTTPException(400, "Search query is required")
    return {"results": engine.search(payload.question, payload.k, sources=check_sources(payload.sources))}


@app.post("/api/learning")
def learning(payload: LearningRequest):
    selected = check_sources(payload.documents)
    if not selected:
        raise HTTPException(400, "Select at least one document")
    text = "\n\n".join(engine.documents[d]["text"] for d in selected)
    mode = payload.mode.lower()
    labels = {"summary":"Summary","topics":"Topics","quiz":"Quiz","flashcards":"Flashcards",
              "truefalse":"TrueFalse","fillblanks":"FillBlanks","glossary":"Glossary","formulas":"Formulas",
              "importantquestions":"ImportantQuestions","revisionplan":"RevisionPlan"}
    if mode not in labels:
        raise HTTPException(400, "Unsupported learning mode")
    generated = generate_study(mode, engine.chunks, selected, count=payload.quiz_count, length=payload.length,
                               allow_external_ai=payload.allow_external_ai)
    if generated:
        return {"mode":labels[mode], "documents":selected, **generated}
    operations = {
        "summary":lambda:engine.summarize(text,length=payload.length),
        "topics":lambda:engine.extract_topics(text),
        "quiz":lambda:engine.generate_quiz(text,n=payload.quiz_count),
        "flashcards":lambda:engine.generate_flashcards(text),
        "truefalse":lambda:engine.generate_true_false(text),
        "fillblanks":lambda:engine.generate_fill_blanks(text),
        "glossary":lambda:engine.generate_glossary(text),
        "formulas":lambda:engine.generate_formulas(text),
        "importantquestions":lambda:engine.generate_important_questions(text),
        "revisionplan":lambda:engine.generate_revision_plan(selected),
    }
    return {"mode":labels[mode], "documents":selected, "result":operations[mode](),
            "generation_type":"extractive_practice",
            "coverage_notice":"Offline extractive practice, not AI-generated or expert-validated."}



@app.post("/api/evaluate")
def evaluate(payload: EvaluateRequest):
    selected = check_sources(payload.documents)
    if not selected:
        raise HTTPException(400, "Select at least one document")
    if not payload.user_answer.strip():
        raise HTTPException(400, "Answer text is required")
    text = "\n\n".join(engine.documents[d]["text"] for d in selected)
    generated = generate_study("evaluate", engine.chunks, selected, count=1, question=payload.question,
                               user_answer=payload.user_answer, allow_external_ai=payload.allow_external_ai)
    if generated:
        return {**generated["result"], "sources":generated["sources"]}
    if payload.question:
        hits = engine.search(payload.question, 3, sources=selected)
        if not hits:
            return {"score":0,"feedback":"No evidence found for this question; no grade can be assigned.",
                    "assessment_type":"ungraded","matched_concepts":[],"missing_concepts":[]}
        text = "\n".join(h["text"] for h in hits)
    return engine.evaluate_answer(payload.user_answer, text)


@app.post("/api/compare")
def compare(payload: CompareRequest):
    if payload.left == payload.right:
        raise HTTPException(400, "Choose two different documents")
    if payload.left not in engine.documents or payload.right not in engine.documents:
        raise HTTPException(404, "Document not found")
    return engine.compare(payload.left, payload.right)


# SPA catch-all is registered at the bottom of the file.


# --- Phase 3: Document Content Preview & Multi-Chat Endpoints ---
import uuid


class ConversationCreate(BaseModel):
    title: str = Field(default="New Study Chat", max_length=120)
    mode: str = Field(default="Detailed Learning", max_length=80)
    attached_docs: List[str] | None = Field(default=None, max_length=50)


class ConversationUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    mode: str | None = Field(default=None, max_length=80)
    attached_docs: List[str] | None = Field(default=None, max_length=50)
    pinned: bool | None = None
    archived: bool | None = None
    group_name: str | None = Field(default=None, max_length=80)


class ChatMessageRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    k: int = Field(default=6, ge=1, le=10)
    mode: str | None = Field(default=None, max_length=80)
    knowledge_mode: Literal["pdf_only", "pdf_general", "general"] = "pdf_general"
    allow_external_ai: bool = False


@app.get("/api/documents/{name}/content")
def get_document_content(name: str):
    if name not in engine.documents:
        raise HTTPException(404, f"Document '{name}' not found")
    doc = engine.documents[name]
    doc_chunks = [c for c in engine.chunks if c["source"] == name]
    return {
        "name": name,
        "type": doc["type"],
        "pages": doc["pages"],
        "words": doc.get("words", len(doc["text"].split())),
        "text": doc["text"],
        "chunks": doc_chunks,
    }


@app.get("/api/conversations")
def list_conversations():
    return engine.storage.list_conversations()


@app.post("/api/conversations")
def create_conversation(payload: ConversationCreate):
    if engine.public_limits and len(engine.storage.list_conversations()) >= jobs.env_int("IKRLS_MAX_WORKSPACE_CONVERSATIONS", 100):
        raise HTTPException(409, "Workspace conversation storage is full. Delete an unused chat.")
    cid = uuid.uuid4().hex[:12]
    return engine.storage.create_conversation(
        cid=cid,
        title=payload.title,
        mode=payload.mode,
        attached_docs=check_sources(payload.attached_docs) if payload.attached_docs is not None else list(engine.documents),
    )


@app.get("/api/conversations/{cid}")
def get_conversation(cid: str):
    conv = engine.storage.get_conversation(cid)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    return conv


@app.patch("/api/conversations/{cid}")
def update_conversation(cid: str, payload: ConversationUpdate):
    conv = engine.storage.update_conversation(
        cid,
        title=payload.title,
        mode=payload.mode,
        attached_docs=check_sources(payload.attached_docs),
        pinned=payload.pinned,
        archived=payload.archived,
        group_name=payload.group_name,
    )
    if not conv:
        raise HTTPException(404, "Conversation not found")
    return conv


@app.delete("/api/conversations/{cid}")
def delete_conversation(cid: str):
    if not engine.storage.delete_conversation(cid):
        raise HTTPException(404, "Conversation not found")
    return {"status": "deleted", "id": cid}


@app.post("/api/conversations/{cid}/messages")
def post_chat_message(cid: str, payload: ChatMessageRequest):
    conv = engine.storage.get_conversation(cid)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    if engine.public_limits and len(conv["messages"]) >= jobs.env_int("IKRLS_MAX_CHAT_MESSAGES", 200):
        raise HTTPException(409, "Chat storage budget reached. Start another chat.")
    q = payload.question.strip()
    if not q:
        raise HTTPException(400, "Question is required")

    mode = payload.mode or conv["mode"]
    # An empty selection is explicitly empty, never all workspace documents.
    attached = [d for d in conv["attached_docs"] if d in engine.documents]
    history = [m for m in conv["messages"] if m["id"] > conv.get("context_start", 0)]
    ans = engine.answer(q, k=payload.k, mode=mode, sources=attached, history=history,
                        knowledge_mode=payload.knowledge_mode, allow_external_ai=payload.allow_external_ai)
    auto_title = q[:42] + ("..." if len(q) > 42 else "") if conv["title"] == "New Study Chat" and not conv["messages"] else None
    if ans.get("answer_type") == "provider_error":
        raise HTTPException(503 if ans.get("retryable") else 502, ans["answer"], headers={"Retry-After":"10"} if ans.get("retryable") else None)
    engine.storage.add_exchange(cid, q, ans["answer"], ans["sources"], auto_title)
    return {**engine.storage.get_conversation(cid), "answer_type": ans.get("answer_type"), "provider_error_type": ans.get("error_type")}


class RegenerateRequest(BaseModel):
    knowledge_mode: Literal["pdf_only", "pdf_general", "general"] = "pdf_general"
    allow_external_ai: bool = False


@app.post("/api/conversations/{cid}/regenerate")
def regenerate(cid: str, payload: RegenerateRequest):
    conv = engine.storage.get_conversation(cid)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    msgs = conv["messages"]
    if len(msgs) < 2 or msgs[-2]["role"] != "user" or msgs[-1]["role"] != "ai":
        raise HTTPException(409, "No completed answer to regenerate")
    if msgs[-2]["id"] <= conv.get("context_start", 0):
        raise HTTPException(409, "Document selection changed; ask a new question.")
    attached = [d for d in conv["attached_docs"] if d in engine.documents]
    history = [m for m in msgs[:-2] if m["id"] > conv.get("context_start", 0)]
    ans = engine.answer(msgs[-2]["text"], mode=conv["mode"], sources=attached, history=history,
                        knowledge_mode=payload.knowledge_mode, allow_external_ai=payload.allow_external_ai)
    if ans.get("answer_type") == "provider_error":
        raise HTTPException(503 if ans.get("retryable") else 502, ans["answer"], headers={"Retry-After":"10"} if ans.get("retryable") else None)
    if not engine.storage.regenerate_exchange(cid, msgs[-1]["id"], ans["answer"], ans["sources"]):
        raise HTTPException(409, "Conversation changed; refresh and retry.")
    return engine.storage.get_conversation(cid)


@app.delete("/api/workspace")
def reset_workspace():
    engine.storage.reset_workspace()
    engine.reindex()
    return {"status": "cleared"}


# Serve the production React build from the same FastAPI origin (must be last).
DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if DIST.exists():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{full_path:path}")
    async def frontend(full_path: str):
        requested = (DIST / full_path).resolve()
        if requested.is_relative_to(DIST.resolve()) and requested.is_file():
            return FileResponse(requested)
        return FileResponse(DIST / "index.html")
