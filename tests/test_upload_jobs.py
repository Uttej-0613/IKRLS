"""Real ASGI background job and independent guest-session regressions."""
import asyncio
import io
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from pypdf import PdfWriter
from PIL import Image, ImageDraw, ImageFont
from core.engine import IKRLSApp
from core import retriever, tutor
import render_app as public


class UploadJobsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.a = httpx.AsyncClient(transport=httpx.ASGITransport(app=public.app), base_url="https://test.example")
        self.b = httpx.AsyncClient(transport=httpx.ASGITransport(app=public.app), base_url="https://test.example")
        await self.a.get("/api/capabilities")
        await self.b.get("/api/capabilities")

    async def asyncTearDown(self):
        await self.a.aclose()
        await self.b.aclose()
        for guest in public.guests.values():
            guest.last_seen -= public.IDLE_SECONDS + 1
        public.prune()

    async def wait_job(self, client, job_id):
        for _ in range(300):
            r = await client.get("/api/upload/jobs/" + job_id)
            self.assertEqual(r.status_code, 200)
            job = r.json()
            if job["state"] in {"completed", "failed", "cancelled"}:
                return job
            await asyncio.sleep(.05)
        self.fail("Upload job exceeded test deadline")

    async def test_chat_and_independent_guests_during_ingestion(self):
        original = IKRLSApp.ingest_files
        def slow(self, *args, **kwargs):
            time.sleep(.5)
            return original(self, *args, **kwargs)

        with patch.object(IKRLSApp, "ingest_files", slow):
            started = time.monotonic()
            a = await self.a.post("/api/upload/jobs", files={"files": ("a.txt", b"Packet routing across networks uses forwarding tables.", "text/plain")})
            b = await self.b.post("/api/upload/jobs", files={"files": ("b.txt", b"Photosynthesis uses chlorophyll and light energy.", "text/plain")})
            self.assertEqual(a.status_code, 202, a.text)
            self.assertEqual(b.status_code, 202, b.text)
            self.assertLess(time.monotonic() - started, .5)
            aid, bid = a.json()["id"], b.json()["id"]
            self.assertEqual((await self.b.get("/api/upload/jobs/" + aid)).status_code, 404)
            self.assertEqual((await self.a.delete("/api/workspace")).status_code, 409)
            r = await self.a.post("/api/conversations", json={"title": "During upload", "attached_docs": []})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual((await self.a.get("/api/documents")).json(), [])
            self.assertEqual((await self.wait_job(self.a, aid))["results"][0]["status"], "ok")
            self.assertEqual((await self.wait_job(self.b, bid))["results"][0]["status"], "ok")
            self.assertEqual([d["name"] for d in (await self.a.get("/api/documents")).json()], ["a.txt"])
            self.assertEqual([d["name"] for d in (await self.b.get("/api/documents")).json()], ["b.txt"])

    async def test_large_scanned_pdf_and_cancellation_recovery(self):
        # Scan with a readable text line, padded outside the PDF to test multipart bounds.
        image = Image.new("RGB", (1000, 500), "white")
        draw = ImageDraw.Draw(image)
        draw.text((45, 70), "Network protocols route packets reliably.", fill="black", font=ImageFont.truetype("DejaVuSans.ttf", 32))
        buf = io.BytesIO()
        image.save(buf, format="PDF")
        # Actual file >11 MiB with a valid PDF comment before EOF, preserving xref.
        raw = buf.getvalue()
        # Append trailing PDF comments (reader tolerates them, keeps EOF within last 1MiB).
        pos = raw.rfind(b"startxref")
        raw = raw[:pos] + b"%" + b"x" * (12 * 1024 * 1024) + b"\n" + raw[pos:]
        with patch.dict(os.environ, {"IKRLS_GUEST_MAX_FILE_MB": "25"}):
            res = await self.a.post("/api/upload/jobs", files={"files": ("large-scan.pdf", raw, "application/pdf")})
            self.assertEqual(res.status_code, 202, res.text)
            job = await self.wait_job(self.a, res.json()["id"])
            self.assertEqual(job["results"][0]["status"], "ok", job)
            self.assertEqual(job["results"][0]["indexed_pages"], 1)
        original = IKRLSApp.ingest_files
        def slow(self, *args, **kwargs):
            time.sleep(.5)
            return original(self, *args, **kwargs)
        with patch.object(IKRLSApp, "ingest_files", slow):
            res = await self.a.post("/api/upload/jobs", files=[("files", ("one.txt", b"First document content.")), ("files", ("two.txt", b"Second document content."))])
            jid = res.json()["id"]
            await self.a.delete("/api/upload/jobs/" + jid)
            self.assertEqual((await self.wait_job(self.a, jid))["state"], "cancelled")
        res = await self.a.post("/api/upload/jobs", files={"files": ("retry.txt", b"A valid retry document.")})
        self.assertEqual((await self.wait_job(self.a, res.json()["id"]))["results"][0]["status"], "ok")

    async def test_no_remote_embedding_without_consent(self):
        env = {"IKRLS_LLM_API_KEY": "test-only", "IKRLS_LLM_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/", "IKRLS_ENABLE_REMOTE_EMBEDDINGS": "1"}
        with patch.dict(os.environ, env), patch.object(retriever, "_embed_gemini_batch") as embed:
            res = await self.a.post("/api/upload/jobs", files={"files": ("private.txt", b"Private notes on network transmission and packets.")})
            self.assertEqual((await self.wait_job(self.a, res.json()["id"]))["results"][0]["status"], "ok")
            await self.a.post("/api/search", json={"question":"network transmission"})
            embed.assert_not_called()

    async def test_general_ai_and_classified_provider_failure(self):
        await self.a.post("/api/settings/consent", json={"allow_external_ai": True})
        conv = (await self.a.post("/api/conversations", json={"attached_docs":[]})).json()
        url = f"/api/conversations/{conv['id']}/messages"
        env = {"IKRLS_LLM_API_KEY":"test-only","IKRLS_LLM_MODEL":"test-model","IKRLS_LLM_BASE_URL":"https://generativelanguage.googleapis.com/v1beta/openai/"}
        with patch.dict(os.environ, env), patch.object(tutor, "request_model_messages", return_value="TCP provides reliable delivery."):
            r = await self.a.post(url, json={"question":"What is TCP?", "knowledge_mode":"general", "allow_external_ai":True})
            self.assertEqual(r.json()["answer_type"], "general_ai")
        with patch.dict(os.environ, env), patch.object(tutor, "request_model_messages", side_effect=tutor.ProviderError("Provider quota exhausted", error_type="quota_exhausted", retryable=True)):
            r = await self.a.post(url, json={"question":"Explain UDP", "knowledge_mode":"general", "allow_external_ai":True})
            self.assertEqual(r.status_code, 503)
            self.assertIn("Retry-After", r.headers)
            self.assertIn("quota", r.json()["detail"])
        self.assertEqual(len((await self.a.get(f"/api/conversations/{conv['id']}")).json()["messages"]), 2)


if __name__ == "__main__":
    unittest.main()
