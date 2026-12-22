"""Bounded, workspace-owned asynchronous ingestion, with disk-backed uploads."""
from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from starlette.concurrency import run_in_threadpool

log = logging.getLogger(__name__)
# One OCR/indexing worker on the small free instance; chat has its own worker lane.
_workers: asyncio.Semaphore | None = None
_pending = 0
_tasks: set[asyncio.Task] = set()
ACTIVE = {"receiving", "queued", "processing", "indexing"}


def env_int(name, default):
    try:
        return max(1, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def capacity():
    return env_int("IKRLS_MAX_PENDING_UPLOAD_JOBS", 8)


def reserve(engine, filenames):
    global _pending
    if _pending >= capacity() or any(j["state"] in ACTIVE for j in engine.upload_jobs.values()):
        return None
    # Keep terminal metadata small, and retain recent jobs across page refreshes.
    for key, _ in sorted(engine.upload_jobs.items(), key=lambda item: item[1]["created_at"])[:-9]:
        engine.upload_jobs.pop(key, None)
    job = {"id": uuid.uuid4().hex, "state": "receiving", "files": filenames,
           "completed_files": 0, "results": [], "progress": {}, "created_at": time.time()}
    engine.upload_jobs[job["id"]] = job
    _pending += 1
    return job


def release(job, state):
    global _pending
    if job["state"] in ACTIVE:
        _pending -= 1
    job["state"] = state
    job["finished_at"] = time.time()


class DiskFile:
    def __init__(self, name, path):
        self.name, self.path = name, path

    def getvalue(self):
        return self.path.read_bytes()


def submit(engine, job, directory, files, allow_ai):
    """Keep strong task references; request cancellation never cancels OCR."""
    global _workers
    # Production uses one event loop; allow isolated test loops to start afresh.
    if _workers is None or not _tasks:
        _workers = asyncio.Semaphore(env_int("IKRLS_UPLOAD_WORKERS", 1))
    job["state"] = "queued"
    task = asyncio.create_task(_run(engine, job, directory, files, allow_ai, _workers))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _run(engine, job, directory, files, allow_ai, workers):
    try:
        async with engine.document_lock:
            async with workers:
                job["state"] = "processing"
                for f in files:
                    if job.get("cancel_requested"):
                        break
                    job["progress"] = {"stage": "extracting", "filename": f.name}
                    # An opt-out while queued prevents the job from sending data.
                    use_ai = allow_ai and engine.get_consent()
                    def progress(event):
                        job["progress"] = {"filename": f.name, **event}
                    result = await run_in_threadpool(
                        lambda: engine.ingest_files([f], allow_external_ai=use_ai, progress_cb=progress)
                    )
                    job["results"].extend(result)
                    job["completed_files"] += 1
                    f.path.unlink(missing_ok=True)
        release(job, "cancelled" if job.get("cancel_requested") else "completed")
    except Exception:
        log.exception("Upload job failed")
        job["error"] = "Document processing failed. Retry the affected file."
        release(job, "failed")
    finally:
        if job["state"] in ACTIVE:
            release(job, "failed")
        directory.cleanup()


def active(engine):
    return any(j["state"] in ACTIVE for j in engine.upload_jobs.values())
