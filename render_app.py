"""Public Render demo: anonymous, isolated, disposable study workspaces.

No owner database is exposed. All data is ephemeral on the single free instance.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import hmac
import secrets
import tempfile
import time
from collections import deque
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from http.cookies import SimpleCookie, CookieError
from pathlib import Path
from tempfile import SpooledTemporaryFile

from starlette.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from backend.api import app as inner, request_engine
from backend import jobs
from core.engine import IKRLSApp

COOKIE = "__Host-ikrls_guest"
IDLE_SECONDS = int(os.getenv("IKRLS_GUEST_IDLE_SECONDS", "3600"))
MAX_SESSIONS = int(os.getenv('IKRLS_MAX_GUEST_SESSIONS', '32'))
MAX_INFLIGHT = int(os.getenv('IKRLS_MAX_INFLIGHT', '24'))
MAX_PER_SESSION_INFLIGHT = int(os.getenv('IKRLS_MAX_PER_SESSION_INFLIGHT', '12'))
REQUESTS_PER_MINUTE = int(os.getenv('IKRLS_WRITES_PER_MINUTE', '90'))
SECRET = secrets.token_bytes(32)
ROOT = tempfile.TemporaryDirectory(prefix="ikrls-guests-")


@dataclass
class Guest:
    path: Path
    last_seen: float
    engine: IKRLSApp | None = None
    active: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    init_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    requests: deque = field(default_factory=deque)


guests: dict[str, Guest] = {}
inflight = 0
uploads_receiving = 0
workers = asyncio.Semaphore(jobs.env_int("IKRLS_CHAT_WORKERS", 2))
legacy_upload_workers = asyncio.Semaphore(1)


def sign(value: str) -> str:
    return hmac.new(SECRET, value.encode("ascii"), hashlib.sha256).hexdigest()


def mint() -> str:
    key = secrets.token_hex(24)
    return key + "." + sign(key)


def read_cookie(headers: dict) -> str | None:
    try:
        jar = SimpleCookie()
        jar.load(headers.get(b"cookie", b"").decode("latin1"))
        value = jar[COOKIE].value
        key, sig = value.split(".")
        if len(key) != 48 or len(sig) != 64 or any(c not in "0123456789abcdef" for c in key + sig):
            return None
        return value if hmac.compare_digest(sign(key), sig) else None
    except (KeyError, ValueError, CookieError):
        return None


def prune() -> None:
    now = time.monotonic()
    for key, guest in list(guests.items()):
        if not guest.active and not (guest.engine and jobs.active(guest.engine)) and now - guest.last_seen >= IDLE_SECONDS:
            del guests[key]
            # SQLite connections close after each operation. Nothing is shared
            # with the local/owner DB, and the filename is server-generated.
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(str(guest.path) + suffix).unlink(missing_ok=True)


async def sweeper():
    while True:
        await asyncio.sleep(60)
        prune()


async def error(scope, receive, send, status, detail, retry_after=None):
    headers = {"Cache-Control": "no-store"}
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    await JSONResponse({"detail": detail}, status_code=status,
                       headers=headers)(scope, receive, send)


class BodyTooLarge(Exception):
    pass


async def bounded_body(receive, limit, idle_timeout):
    """Spool bounded request bodies to disk instead of retaining each chunk in RAM.

    Read timeout is an *idle* timeout per chunk, not a fixed 20-second total
    upload deadline. FastAPI receives the original request body in chunks.
    """
    spool = SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b")
    size = 0
    try:
        while True:
            msg = await asyncio.wait_for(receive(), timeout=idle_timeout)
            if msg["type"] == "http.disconnect":
                spool.close()
                return None, None
            if msg["type"] != "http.request":
                continue
            body = msg.get("body", b"")
            size += len(body)
            if size > limit:
                raise BodyTooLarge()
            if body:
                await run_in_threadpool(spool.write, body)
            if not msg.get("more_body", False):
                break
        await run_in_threadpool(spool.seek, 0)
    except BaseException:
        spool.close()
        raise

    exhausted = False

    async def replay():
        nonlocal exhausted
        if exhausted:
            return await receive()
        chunk = await run_in_threadpool(spool.read, 64 * 1024)
        if not chunk:
            exhausted = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.request", "body": chunk, "more_body": True}

    return replay, spool


def request_body_limit(path):
    if path not in {"/api/upload", "/api/upload/jobs"}:
        return 16 * 1024
    # Per-file cap and per-batch cap must agree with backend.api. The extra
    # 2 MiB covers multipart boundaries; operators may override the total.
    file_mb = max(1, int(os.getenv("IKRLS_GUEST_MAX_FILE_MB", "25")))
    batch = max(1, int(os.getenv("IKRLS_GUEST_MAX_UPLOAD_BATCH", "5")))
    default_mb = file_mb * batch + 2
    total_mb = max(1, int(os.getenv("IKRLS_GUEST_MAX_REQUEST_MB", str(default_mb))))
    return min(total_mb, 256) * 1024 * 1024


def is_expensive(path, method):
    if method not in ("POST", "PUT", "PATCH"):
        return False
    return (path in {"/api/upload", "/api/answer", "/api/reindex",
                     "/api/search", "/api/learning", "/api/evaluate"}
            or (path.startswith("/api/conversations/") and
                (path.endswith("/messages") or path.endswith("/regenerate"))))


async def app(scope, receive, send):
    global inflight, uploads_receiving
    if scope["type"] == "lifespan":
        task = asyncio.create_task(sweeper())
        try:
            return await inner(scope, receive, send)
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    if scope["type"] != "http":
        return await inner(scope, receive, send)

    path = scope["path"]
    method = scope["method"]
    headers = dict(scope.get("headers", []))
    if path == "/api/health" and method == "GET":
        # Readiness must never count somebody's documents or create a guest.
        return await JSONResponse({"status": "ok", "guest": True}, headers={"Cache-Control":"no-store"})(scope, receive, send)

    api = path == "/api" or path.startswith("/api/")
    # Browser requests must be same-origin. No cross-site writes or data reads.
    if api:
        origin = headers.get(b"origin")
        host = headers.get(b"host", b"")
        if ((origin and origin != b"https://" + host)
            or headers.get(b"sec-fetch-site") == b"cross-site"):
            return await error(scope, receive, send, 403, "Use the IKRLS website directly.")

    # Initialize the cookie on the HTML request before React issues parallel
    # API requests. Static assets do not allocate any session.
    cookie = read_cookie(headers)
    setup = not cookie and (api or (method == "GET" and not path.startswith("/assets/")))
    if setup:
        cookie = mint()

    async def wrapped_send(message):
        if message["type"] == "http.response.start":
            response_headers = list(message.get("headers", []))
            response_headers.extend([
                (b"x-content-type-options", b"nosniff"),
                (b"referrer-policy", b"no-referrer"),
                (b"x-frame-options", b"DENY"),
                (b"content-security-policy", b"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"),
            ])
            if api or setup:
                response_headers = [(k, v) for k, v in response_headers if k.lower() != b"cache-control"]
                response_headers.append((b"cache-control", b"private, no-store"))
            if setup:
                response_headers.append((b"set-cookie", (
                    f"{COOKIE}={cookie}; Path=/; Secure; HttpOnly; SameSite=Lax"
                ).encode("ascii")))
            message = {**message, "headers": response_headers}
        await send(message)

    if not api:
        return await inner(scope, receive, wrapped_send)

    # No public API path may fall back to the local database.
    prune()
    key = cookie.split(".")[0]
    guest = guests.get(key)
    upload_request = method == "POST" and path in {"/api/upload", "/api/upload/jobs"}
    heavy = is_expensive(path, method) or upload_request
    if inflight >= MAX_INFLIGHT + (0 if heavy else 8):
        return await error(scope, receive, wrapped_send, 503,
                           "IKRLS is handling concurrent requests. Retry soon.", retry_after=2)
    if guest is None:
        if len(guests) >= MAX_SESSIONS:
            return await error(scope, receive, wrapped_send, 503,
                               "All guest workspaces are busy. Retry later.", retry_after=15)
        guest = Guest(Path(ROOT.name) / (key + ".db"), time.monotonic())
        guests[key] = guest
    if guest.active >= MAX_PER_SESSION_INFLIGHT + (0 if heavy else 4):
        return await error(scope, receive, wrapped_send, 503,
                           "This workspace has too many concurrent requests.", retry_after=2)

    # Reading capabilities, documents or conversations must not consume the
    # write budget or compete with OCR/LLM workers. Previously, the 3-request
    # concurrency guard returned 429 even for initial React API requests.
    is_write = method not in ("GET", "HEAD", "OPTIONS")
    if is_write:
        now = time.monotonic()
        while guest.requests and guest.requests[0] <= now - 60:
            guest.requests.popleft()
        if len(guest.requests) >= REQUESTS_PER_MINUTE:
            retry = max(1, int(61 - (now - guest.requests[0])))
            return await error(scope, receive, wrapped_send, 429,
                               "IKRLS workspace write rate limit reached.", retry_after=retry)
        guest.requests.append(now)

    if upload_request and uploads_receiving >= jobs.env_int("IKRLS_MAX_CONCURRENT_UPLOAD_TRANSFERS", 3):
        return await error(scope, receive, wrapped_send, 503, "Upload transfers are busy. Retry shortly.", retry_after=5)
    if upload_request:
        uploads_receiving += 1
    guest.active += 1
    inflight += 1
    try:
        async with AsyncExitStack() as stack:
            limit = request_body_limit(path)
            try:
                length = int(headers.get(b"content-length", b"0"))
                if length < 0 or length > limit:
                    raise BodyTooLarge()
                idle_timeout = max(10, int(os.getenv("IKRLS_UPLOAD_IDLE_TIMEOUT_SEC", "60")))
                async with asyncio.timeout(jobs.env_int("IKRLS_UPLOAD_TRANSFER_TIMEOUT_SEC", 300) if upload_request else 30):
                    replay, spool = await bounded_body(receive, limit, idle_timeout)
            except (BodyTooLarge, ValueError):
                return await error(scope, receive, wrapped_send, 413,
                                   "Request exceeds configured guest upload size.")
            except asyncio.TimeoutError:
                return await error(scope, receive, wrapped_send, 408,
                                   "Upload stalled; retry with a stable connection.")
            if replay is None:
                return
            try:
                if guest.engine is None:
                    async with guest.init_lock:
                        if guest.engine is None:
                            guest.engine = await run_in_threadpool(
                                lambda: IKRLSApp(db_path=guest.path, public_limits=True))
                document_mutation = method != "GET" and (
                    path in {"/api/upload", "/api/reindex", "/api/documents", "/api/workspace"}
                    or path.startswith("/api/documents/"))
                if document_mutation:
                    if jobs.active(guest.engine):
                        return await error(scope, receive, wrapped_send, 409,
                                           "Document processing is active. Wait or cancel the upload before changing documents.")
                    await stack.enter_async_context(guest.engine.document_lock)
                # Acquire expensive slots only once body reception and guest initialization have finished.
                if method == "POST" and path.startswith("/api/conversations/") and path.endswith(("/messages", "/regenerate")):
                    # A per-session, single chat writer prevents duplicated exchanges without
                    # blocking reads, ingestion or other guest sessions.
                    await stack.enter_async_context(guest.lock)
                if is_expensive(path, method):
                    await stack.enter_async_context(legacy_upload_workers if path == "/api/upload" else workers)
                token = request_engine.set(guest.engine)
                try:
                    await inner(scope, replay, wrapped_send)
                finally:
                    request_engine.reset(token)
            finally:
                await run_in_threadpool(spool.close)
    finally:
        guest.last_seen = time.monotonic()
        guest.active -= 1
        inflight -= 1
        if upload_request:
            uploads_receiving -= 1
