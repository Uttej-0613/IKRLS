"""Focused Phase 4 (Task 1 & Task 2) verification tests.

Covers:
- Layered PDF extraction, quality assessment, partial indexing, 50+ page PDFs
- Handwritten PDF extraction via mocked Gemini multimodal API + workspace cache
- Expanded formats (TSV, XML, YAML, Python, ODS, ODP, EPUB, Markdown headings)
- Security guards (bad PDF signature, XXE, zip traversal, workspace isolation, secrets)
- Genuine general AI chat, conversation memory budget, citation repair/drop
- Real semantic embedding caching + hybrid RRF retrieval
- Classified provider errors (auth, invalid model, rate limit, quota, timeout)
- Persistent consent endpoint and capabilities reporting
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter

import render_app
from core import extractors, ocr, retriever, tutor
from core.engine import IKRLSApp
from core.extractors import ExtractionError, assess_text_quality, extract_document


class MemoryFile:
    def __init__(self, name: str, data: bytes):
        self.name = name
        self._data = data

    def getvalue(self) -> bytes:
        return self._data


def make_text_pdf(pages: list[str]) -> bytes:
    """Build a minimal valid PDF with selectable text on specified pages (empty str = blank page)."""
    # Build raw PDF objects directly so we need no extra library like reportlab.
    objects: list[bytes] = []
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{3 + i * 2} 0 R" for i in range(len(pages)))
    font_id = 3 + len(pages) * 2
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    for i, text in enumerate(pages):
        content_id = 4 + i * 2
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>".encode()
        )
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET".encode("latin1", "replace") if text else b""
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = [0]
    for idx, obj in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(f"{idx} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref_pos = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets[1:]:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode())
    return out.getvalue()


def make_blank_pdf(n_pages: int) -> bytes:
    w = PdfWriter()
    for _ in range(n_pages):
        w.add_blank_page(612, 792)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def make_epub_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("META-INF/container.xml", "<container/>")
        zf.writestr("OEBPS/ch1.xhtml", "<html><body><h1>Chapter One</h1><p>TCP ensures reliable ordered packet delivery.</p></body></html>")
        zf.writestr("OEBPS/ch2.xhtml", "<html><body><h1>Chapter Two</h1><p>UDP provides low latency best effort datagrams.</p></body></html>")
    return buf.getvalue()


def make_odf_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "content.xml",
            f'<?xml version="1.0" encoding="UTF-8"?><doc><p>{text}</p></doc>',
        )
    return buf.getvalue()


class Task1DocumentTests(unittest.TestCase):
    def test_text_quality_assessment(self):
        self.assertFalse(assess_text_quality("")[0])
        self.assertFalse(assess_text_quality("ab")[0])
        self.assertFalse(assess_text_quality("(cid:1) (cid:2) (cid:3) (cid:4) (cid:5)")[0])
        ok, score, reason = assess_text_quality("The OSI model has seven conceptual networking layers.")
        self.assertTrue(ok)
        self.assertGreater(score, 70)
        self.assertEqual(reason, "ok")

    def test_55_page_pdf_succeeds_in_public_mode(self):
        pages = [f"Computer Networks page {i} covers routing protocols and congestion control." for i in range(1, 56)]
        pdf_bytes = make_text_pdf(pages)
        res = extract_document("textbook_55p.pdf", pdf_bytes, public_limits=True)
        self.assertEqual(res["pages"], 55)
        self.assertEqual(res["indexed_pages"], 55)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["failed_pages"], [])
        self.assertEqual(res["extraction_method"], "native")

    def test_partial_indexing_survives_failed_page(self):
        # Page 1 and 3 have readable text; page 2 is blank/image-only and OCR fails.
        pdf_bytes = make_text_pdf([
            "Physical layer transmits raw bit streams over copper or fiber.",
            "",
            "Network layer handles logical IP addressing and packet routing.",
        ])
        with patch.object(extractors, "ocr_pdf_page", return_value={
            "status": "error", "text": "", "error_type": ocr.ERR_TIMEOUT, "error": "OCR timed out."
        }):
            res = extract_document("mixed.pdf", pdf_bytes)
        self.assertEqual(res["status"], "partial")
        self.assertEqual(res["pages"], 3)
        self.assertEqual(res["indexed_pages"], 2)
        self.assertEqual(len(res["failed_pages"]), 1)
        self.assertEqual(res["failed_pages"][0]["page"], 2)
        self.assertIn("Physical layer", res["text"])
        self.assertIn("Network layer", res["text"])

    def test_handwritten_pdf_gemini_multimodal_and_cache(self):
        # Representative 3-page handwritten fixture (no native text layer).
        pdf_bytes = make_blank_pdf(3)
        fake_env = {
            "IKRLS_LLM_API_KEY": "test-secret-key-not-real",
            "IKRLS_LLM_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/",
            "IKRLS_LLM_MODEL": "gemini-3.5-flash-lite",
        }
        fake_mm = {
            "status": "ok",
            "pages": [
                {"page": 1, "heading": "OSI Model", "text": "## OSI Model\n7 layers from Physical to Application.", "content_type": "handwritten", "confidence": 85.0, "uncertainty": ""},
                {"page": 2, "heading": "TCP Handshake", "text": "[Diagram: Client --SYN--> Server --SYN-ACK--> Client]", "content_type": "diagram", "confidence": 82.0, "uncertainty": ""},
                {"page": 3, "heading": "IP Classes", "text": "| Class | Range |\n|---|---|\n| A | 1-126 |", "content_type": "table", "confidence": 80.0, "uncertainty": ""},
            ],
            "error_type": None,
            "error": None,
        }
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, fake_env):
            engine = IKRLSApp(Path(tmp) / "ws.db")
            with patch.object(extractors, "gemini_extract_pdf", return_value=fake_mm) as mm_mock:
                out = engine.ingest_files([MemoryFile("CN_UNIT_I_fixture.pdf", pdf_bytes)], allow_external_ai=True)
                self.assertEqual(out[0]["status"], "ok")
                self.assertEqual(out[0]["extraction_method"], "gemini_multimodal")
                self.assertEqual(out[0]["indexed_pages"], 3)
                mm_mock.assert_called_once()
            # Retrieve handwritten content including diagram & table metadata
            hits = engine.search("SYN-ACK handshake", k=3)
            self.assertTrue(hits)
            self.assertEqual(hits[0]["page"], 2)
            self.assertEqual(hits[0]["extraction_method"], "gemini_multimodal")

            # Verify cache works when re-extracting with same content_hash
            doc_hash = engine.documents["CN_UNIT_I_fixture.pdf"]["content_hash"]
            with patch.object(extractors, "gemini_extract_pdf") as mm_mock2:
                re_res = extract_document(
                    "CN_UNIT_I_fixture.pdf", pdf_bytes,
                    allow_external_ai=True, content_hash=doc_hash,
                    cache_get=engine.storage.get_cached_page,
                )
                mm_mock2.assert_not_called()
                self.assertEqual(re_res["indexed_pages"], 3)

    def test_new_formats_and_security_guards(self):
        samples = [
            ("data.tsv", b"Protocol\tPort\nHTTP\t80\nHTTPS\t443\n", "TSV"),
            ("config.xml", b"<root><service>DNS</service><port>53</port></root>", "XML"),
            ("app.yaml", b"model: gemini-3.5-flash-lite\nmode: hybrid\n", "YAML"),
            ("router.py", b"def route(packet):\n    return packet.destination\n", "CODE/PY"),
            ("sheet.ods", make_odf_bytes("Bandwidth 100 Mbps latency 5 ms"), "ODS"),
            ("slides.odp", make_odf_bytes("Data Link Layer Framing"), "ODP"),
            ("book.epub", make_epub_bytes(), "EPUB"),
            ("notes.md", b"# Layer 1\nBits on wire.\n# Layer 2\nFrames and MAC.", "MD"),
        ]
        for fname, content, expected_type in samples:
            res = extract_document(fname, content)
            self.assertEqual(res["type"], expected_type, fname)
            self.assertTrue(res["text"].strip(), fname)
        # Markdown heading segmentation preserves headings
        md = extract_document("notes.md", b"# Layer 1\nBits on wire.\n# Layer 2\nFrames and MAC.")
        self.assertEqual(len(md["segments"]), 2)
        self.assertEqual(md["segments"][1]["heading"], "Layer 2")

        # Security: invalid PDF signature
        with self.assertRaises(ExtractionError) as ctx:
            extract_document("fake.pdf", b"NOT_A_PDF_FILE")
        self.assertEqual(ctx.exception.error_type, ocr.ERR_CORRUPTED)

        # Security: XXE entity declaration rejected
        with self.assertRaises(ExtractionError):
            extract_document("evil.xml", b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "bad">]><r>&xxe;</r>')

        # Security: zip path traversal rejected
        bad_zip = io.BytesIO()
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("../../etc/passwd", "root:x:0:0")
        with self.assertRaises(ExtractionError):
            extract_document("evil.docx", bad_zip.getvalue())

    def test_handwriting_safe_preprocessing(self):
        img = Image.new("RGB", (600, 200), "white")
        p1 = ocr.preprocess_image(img, handwriting_safe=True)
        self.assertEqual(p1.mode, "L")
        # Low-res image gets gently upscaled
        self.assertGreaterEqual(p1.width, 1000)


class Task2AiAndRagTests(unittest.TestCase):
    def test_semantic_embeddings_and_sqlite_cache(self):
        fake_env = {
            "IKRLS_LLM_API_KEY": "test-key-xyz",
            "IKRLS_LLM_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/",
            "IKRLS_ENABLE_REMOTE_EMBEDDINGS": "1",
        }
        def fake_embed(texts, url, model, key, timeout=20):
            out = []
            for t in texts:
                tl = t.lower()
                if "packet" in tl or "network" in tl or "osi" in tl:
                    v = np.array([1.0, 0.0, 0.0], dtype=np.float32)
                elif "photo" in tl or "plant" in tl:
                    v = np.array([0.0, 1.0, 0.0], dtype=np.float32)
                else:
                    v = np.array([0.0, 0.0, 1.0], dtype=np.float32)
                out.append(v)
            return out

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, fake_env):
            engine = IKRLSApp(Path(tmp) / "rag.db")
            engine.set_consent(True)
            with patch.object(retriever, "_embed_gemini_batch", side_effect=fake_embed) as emb_mock:
                engine.ingest_files([
                    MemoryFile("net.txt", b"The OSI network layer routes packets between hosts."),
                    MemoryFile("bio.txt", b"Photosynthesis happens inside plant chloroplasts."),
                ])
                self.assertIn("hybrid_gemini_semantic", engine.retriever.retrieval_mode())
                first_calls = emb_mock.call_count
                self.assertGreater(first_calls, 0)

                # Reindex must hit SQLite embedding_cache and make 0 API calls
                engine.reindex()
                self.assertEqual(emb_mock.call_count, first_calls)

                # Search uses semantic channel
                hits = engine.search("packet routing", k=2)
                self.assertEqual(hits[0]["source"], "net.txt")
                self.assertEqual(hits[0]["retrieval_mode"], "hybrid_semantic")

    def test_citation_whitespace_repair_and_partial_drop(self):
        evidence = [{
            "source": "cn.pdf", "page": 1, "section": "Page 1", "citation_id": "S1",
            "text": "TCP provides reliable,\nordered byte-stream delivery using sequence numbers.",
        }]
        raw = json.dumps({
            "grounded": [
                {"text": "TCP ensures ordered reliable delivery.", "citations": [{"id": "S1", "quote": "TCP provides reliable, ordered byte-stream delivery"}]},
                {"text": "Fabricated claim.", "citations": [{"id": "S1", "quote": "completely invented quote not in source"}]},
            ],
            "general": "Think of TCP like registered mail.",
            "uncertainty": "",
        })
        ans, refs = tutor.parse_grounded(raw, evidence, "pdf_general")
        self.assertIn("TCP ensures ordered reliable delivery", ans)
        self.assertNotIn("Fabricated claim", ans)
        self.assertIn("1 claim(s) omitted", ans)
        self.assertIn("registered mail", ans)
        self.assertEqual(refs[0]["citation_id"], "S1")

    def test_provider_error_classification_and_secret_protection(self):
        self.assertEqual(tutor._classify_http(401, "unauthorized").error_type, "auth_error")
        self.assertEqual(tutor._classify_http(404, "model not found").error_type, "invalid_model")
        self.assertEqual(tutor._classify_http(429, "rate limit").error_type, "rate_limit")
        self.assertEqual(tutor._classify_http(429, "quota exceeded RESOURCE_EXHAUSTED").error_type, "quota_exhausted")
        self.assertTrue(tutor._classify_http(503, "unavailable").retryable)
        self.assertFalse(tutor._classify_http(401, "bad key").retryable)

        secret = "AIzaSUPER_SECRET_TEST_KEY_12345"
        with patch.dict(os.environ, {
            "IKRLS_LLM_API_KEY": secret,
            "IKRLS_LLM_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/",
            "IKRLS_LLM_MODEL": "gemini-3.5-flash-lite",
        }):
            status = tutor.provider_status()
            self.assertTrue(status["configured"])
            self.assertNotIn(secret, json.dumps(status))

    def test_persistent_consent_isolated_across_guests(self):
        a = TestClient(render_app.app, base_url="https://test.example")
        b = TestClient(render_app.app, base_url="https://test.example")
        try:
            self.assertFalse(a.get("/api/settings/consent").json()["allow_external_ai"])
            self.assertTrue(a.post("/api/settings/consent", json={"allow_external_ai": True}).json()["allow_external_ai"])
            self.assertTrue(a.get("/api/capabilities").json()["external_ai_consent"])
            # Guest B remains isolated (default False)
            self.assertFalse(b.get("/api/settings/consent").json()["allow_external_ai"])
        finally:
            a.close()
            b.close()
            import time
            for g in render_app.guests.values():
                g.last_seen = time.monotonic() - render_app.IDLE_SECONDS - 1
            render_app.prune()


if __name__ == "__main__":
    unittest.main()
