"""Public Render demo: anonymous, isolated, disposable study workspaces.

No owner database is exposed. All data is ephemeral on the single free instance.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import tempfile
import time
from collections import deque
from dataclasses import dataclass, field
from http.cookies import SimpleCookie, CookieError
from pathlib import Path

from starlette.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from backend.api import app as inner, request_engine
from core.engine import IKRLSApp

COOKIE = "__Host-ikrls_guest"
IDLE_SECONDS = 30 * 60
MAX_SESSIONS = 16
MAX_INFLIGHT = 8
MAX_PER_SESSION_INFLIGHT = 3
REQUESTS_PER_MINUTE = 90
SECRET = secrets.token_bytes(32)
ROOT = tempfile.TemporaryDirectory(prefix="ikrls-guests-")


@dataclass
class Guest:
    path: Path
    last_seen: float
    engine: IKRLSApp | None = None
    active: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    requests: deque = field(default_factory=deque)


guests: dict[str, Guest] = {}
inflight = 0
workers = asyncio.Semaphore(2)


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
        if not guest.active and now - guest.last_seen >= IDLE_SECONDS:
            del guests[key]
            # SQLite connections close after each operation. Nothing is shared
            # with the local/owner DB, and the filename is server-generated.
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(str(guest.path) + suffix).unlink(missing_ok=True)


async def sweeper():
    while True:
        await asyncio.sleep(60)
        prune()


async def error(scope, receive, send, status, detail):
    await JSONResponse({"detail": detail}, status_code=status,
                       headers={"Cache-Control": "no-store"})(scope, receive, send)


class BodyTooLarge(Exception):
    pass


async def bounded_body(receive, limit):
    parts = []
    size = 0
    while True:
        msg = await receive()
        if msg["type"] == "http.disconnect":
            return None
        body = msg.get("body", b"")
        size += len(body)
        if size > limit:
            raise BodyTooLarge()
        parts.append(msg)
        if not msg.get("more_body", False):
            break
    iterator = iter(parts)

    async def replay():
        try:
            return next(iterator)
        except StopIteration:
            return await receive()

    return replay


async def app(scope, receive, send):
    global inflight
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
    if inflight >= MAX_INFLIGHT:
        return await error(scope, receive, wrapped_send, 503, "IKRLS is busy. Please retry soon.")
    if guest is None:
        if len(guests) >= MAX_SESSIONS:
            return await error(scope, receive, wrapped_send, 503, "All guest workspaces are busy. Please try again later.")
        guest = Guest(Path(ROOT.name) / (key + ".db"), time.monotonic())
        guests[key] = guest
    now = time.monotonic()
    while guest.requests and guest.requests[0] <= now - 60:
        guest.requests.popleft()
    if len(guest.requests) >= REQUESTS_PER_MINUTE or guest.active >= MAX_PER_SESSION_INFLIGHT:
        return await error(scope, receive, wrapped_send, 429, "Too many requests. Please wait briefly.")

    guest.requests.append(now)
    guest.active += 1
    inflight += 1
    try:
        async with guest.lock, workers:
            # Bound request bodies, including chunked requests before FastAPI
            # can spool multipart data. Allow two 5 MB files plus framing.
            limit = 11 * 1024 * 1024 if path == "/api/upload" else 16 * 1024
            try:
                length = int(headers.get(b"content-length", b"0"))
                if length < 0 or length > limit:
                    raise BodyTooLarge()
                replay = await asyncio.wait_for(bounded_body(receive, limit), timeout=20)
            except (BodyTooLarge, ValueError):
                return await error(scope, receive, wrapped_send, 413, "Request exceeds guest size limit.")
            except asyncio.TimeoutError:
                return await error(scope, receive, wrapped_send, 408, "Request upload timed out.")
            if replay is None:
                return
            if guest.engine is None:
                guest.engine = await run_in_threadpool(lambda: IKRLSApp(db_path=guest.path, public_limits=True))
            token = request_engine.set(guest.engine)
            try:
                await inner(scope, replay, wrapped_send)
            finally:
                request_engine.reset(token)
    finally:
        guest.last_seen = time.monotonic()
        guest.active -= 1
        inflight -= 1
