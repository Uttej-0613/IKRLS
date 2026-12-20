from __future__ import annotations
from pathlib import Path
from contextvars import ContextVar
from threading import Lock
from starlette.concurrency import run_in_threadpool
from typing import List
from fastapi import FastAPI, File, UploadFile, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from core.engine import IKRLSApp

MAX_FILE_SIZE_BYTES = 25 * 1024 * 1024  # 25 MB

app = FastAPI(title="IKRLS API", version="2.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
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
    def __getattr__(self, name):
        global _local_engine
        current = request_engine.get()
        if current is None:
            with _local_lock:
                if _local_engine is None:
                    _local_engine = IKRLSApp()
                current = _local_engine
        return getattr(current, name)


engine = _EngineProxy()


class Query(BaseModel):
    question: str
    k: int = 6
    mode: str = "Detailed Learning"


class EvaluateRequest(BaseModel):
    documents: List[str]
    user_answer: str


class LearningRequest(BaseModel):
    documents: List[str]
    mode: str
    quiz_count: int = 10
    length: str = "medium"


class CompareRequest(BaseModel):
    left: str
    right: str


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "documents": len(engine.documents),
        "chunks": len(engine.chunks),
    }


@app.get("/api/documents")
def documents():
    return [
        {
            "name": n,
            "pages": v["pages"],
            "type": v["type"],
            "words": v.get("words", len(v["text"].split())),
            "size_bytes": v.get("size_bytes", 0),
            "created_at": v.get("created_at", ""),
        }
        for n, v in engine.documents.items()
    ]


@app.post("/api/upload")
async def upload(files: List[UploadFile] = File(...)):
    if not files:
        raise HTTPException(400, "No files provided")
    public = engine.public_limits
    if public and len(files) > 3:
        raise HTTPException(413, "Upload at most 3 files at a time.")
    limit = 5 * 1024 * 1024 if public else MAX_FILE_SIZE_BYTES
    results = []
    for f in files:
        data = await f.read(limit + 1)
        if len(data) > limit:
            results.append(
                {
                    "name": f.filename or "unknown",
                    "status": "error",
                    "error": f"File exceeds {limit // (1024 * 1024)} MB size limit.",
                }
            )
            continue

        class MemoryFile:
            def __init__(self, name, data):
                self.name, self._data = name, data

            def getvalue(self):
                return self._data

        results.extend(await run_in_threadpool(engine.ingest_files, [MemoryFile(f.filename or "document", data)]))
    return {"results": results, "documents": documents()}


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
    return engine.answer(payload.question, max(1, min(payload.k, 10)), mode=payload.mode)


@app.post("/api/search")
def search(payload: Query):
    if not payload.question.strip():
        raise HTTPException(400, "Search query is required")
    return {"results": engine.search(payload.question, max(1, min(payload.k, 12)))}


@app.post("/api/learning")
def learning(payload: LearningRequest):
    selected = [d for d in payload.documents if d in engine.documents]
    if not selected:
        raise HTTPException(400, "Select at least one document")
    text = "\n\n".join(engine.documents[d]["text"] for d in selected)
    mode = payload.mode.lower()
    if mode == "summary":
        return {
            "mode": "Summary",
            "documents": selected,
            "result": engine.summarize(text, length=payload.length),
        }
    if mode == "topics":
        return {
            "mode": "Topics",
            "documents": selected,
            "result": engine.extract_topics(text),
        }
    if mode == "quiz":
        return {
            "mode": "Quiz",
            "documents": selected,
            "result": engine.generate_quiz(text, n=max(1, min(payload.quiz_count, 20))),
        }
    if mode == "flashcards":
        return {"mode": "Flashcards", "documents": selected, "result": engine.generate_flashcards(text)}
    if mode == "truefalse":
        return {"mode": "TrueFalse", "documents": selected, "result": engine.generate_true_false(text)}
    if mode == "fillblanks":
        return {"mode": "FillBlanks", "documents": selected, "result": engine.generate_fill_blanks(text)}
    if mode == "glossary":
        return {"mode": "Glossary", "documents": selected, "result": engine.generate_glossary(text)}
    if mode == "formulas":
        return {"mode": "Formulas", "documents": selected, "result": engine.generate_formulas(text)}
    if mode == "importantquestions":
        return {"mode": "ImportantQuestions", "documents": selected, "result": engine.generate_important_questions(text)}
    if mode == "revisionplan":
        return {"mode": "RevisionPlan", "documents": selected, "result": engine.generate_revision_plan(selected)}
    raise HTTPException(400, "Unsupported learning mode")


@app.post("/api/evaluate")
def evaluate(payload: EvaluateRequest):
    selected = [d for d in payload.documents if d in engine.documents]
    if not selected:
        raise HTTPException(400, "Select at least one document")
    if not payload.user_answer.strip():
        raise HTTPException(400, "Answer text is required")
    text = "\n\n".join(engine.documents[d]["text"] for d in selected)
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
    title: str = "New Study Chat"
    mode: str = "Detailed Learning"
    attached_docs: List[str] = []


class ConversationUpdate(BaseModel):
    title: str | None = None
    mode: str | None = None
    attached_docs: List[str] | None = None
    pinned: bool | None = None
    archived: bool | None = None
    group_name: str | None = None


class ChatMessageRequest(BaseModel):
    question: str
    k: int = 6
    mode: str | None = None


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
    if engine.public_limits and len(engine.storage.list_conversations()) >= 10:
        raise HTTPException(429, "Guest limit: 10 study chats. Delete a chat to create another.")
    cid = uuid.uuid4().hex[:12]
    return engine.storage.create_conversation(
        cid=cid,
        title=payload.title,
        mode=payload.mode,
        attached_docs=payload.attached_docs,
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
        attached_docs=payload.attached_docs,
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
    if engine.public_limits and len(conv["messages"]) >= 24:
        raise HTTPException(429, "Guest limit: 12 exchanges per chat. Start a new chat.")
    q = payload.question.strip()
    if not q:
        raise HTTPException(400, "Question is required")

    mode = payload.mode or conv["mode"]
    attached = conv["attached_docs"] or None

    engine.storage.add_message(cid, "user", q, [])
    if conv["title"] == "New Study Chat" and not conv["messages"]:
        auto_title = q[:42] + ("..." if len(q) > 42 else "")
        engine.storage.update_conversation(cid, title=auto_title)

    ans = engine.answer(q, k=max(1, min(payload.k, 10)), mode=mode, sources=attached)
    engine.storage.add_message(cid, "ai", ans["answer"], ans["sources"])
    return engine.storage.get_conversation(cid)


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
