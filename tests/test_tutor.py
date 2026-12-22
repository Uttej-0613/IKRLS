"""Regression tests for retrieval, provider contracts and real document workflows.

Provider responses are mocked at the transport boundary: these tests validate
application behavior and citations, not the quality of a live language model.
"""
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfWriter
import render_app
from core import tutor
from core.engine import IKRLSApp
from core.extractors import extract_document
from core.retriever import TfidfRetriever
from core.study_ai import parse_items

DOC = b"Photosynthesis converts sunlight into chemical energy. Chlorophyll absorbs sunlight. The Calvin cycle fixes carbon dioxide."
OTHER = b"Virtual memory maps addresses to physical frames. Page tables maintain mappings."

class MemoryFile:
    def __init__(self, name, data):
        self.name, self.data = name, data
    def getvalue(self):
        return self.data

def model_response(id="S1", quote="Photosynthesis converts sunlight into chemical energy."):
    return json.dumps({"grounded":[{"text":"Plants transform light into stored chemical energy.", "citations":[{"id":id,"quote":quote}]}],
                       "general":"General illustrative example.", "uncertainty":""})

class TutorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = IKRLSApp(Path(self.tmp.name)/"test.db")
        self.engine.ingest_files([MemoryFile("bio.txt",DOC),MemoryFile("os.txt",OTHER)])
    def tearDown(self):
        self.tmp.cleanup()
    def test_no_provider_truthful_fallback(self):
        with patch.dict(os.environ, {"IKRLS_LLM_API_KEY":"","IKRLS_LLM_MODEL":"","IKRLS_LLM_BASE_URL":""}):
            answer = self.engine.answer("What is photosynthesis?")
        self.assertEqual(answer["answer_type"], "evidence_preview")
        self.assertIn("not a generated explanation", answer["answer"])
        self.assertEqual(answer["sources"][0]["source"], "bio.txt")
    def test_provider_opt_in(self):
        with patch.object(tutor,"provider_available",return_value=True), patch.object(tutor,"request_model",return_value=model_response()) as transport:
            self.engine.answer("Explain photosynthesis")
            transport.assert_not_called()
            ans = self.engine.answer("Explain photosynthesis", allow_external_ai=True, knowledge_mode="pdf_only")
            self.assertEqual(ans["answer_type"], "generated")
            self.assertIn("Plants transform",ans["answer"])
            self.assertNotIn("General illustrative",ans["answer"])
            self.assertEqual(ans["sources"][0]["citation_id"],"S1")
            self.assertEqual(ans["sources"][0]["source"],"bio.txt")
    def test_outside_knowledge_label_and_empty_scope(self):
        with patch.object(tutor,"provider_available",return_value=True), patch.object(tutor,"request_model_messages",return_value="## Quantum Chromodynamics\nAn illustrative general explanation.") as transport:
            ans=self.engine.answer("Quantum chromodynamics",sources=[],knowledge_mode="pdf_general",allow_external_ai=True)
            self.assertEqual(ans["answer_type"],"general_ai")
            self.assertIn("illustrative general explanation",ans["answer"])
            self.assertEqual(ans["sources"],[])
            transport.assert_called_once()
    def test_missing_and_forged_citations_rejected(self):
        for response in [model_response("S999"),model_response(quote="A fabricated supporting quotation."),"{not json}"]:
            with patch.object(tutor,"provider_available",return_value=True),patch.object(tutor,"request_model",return_value=response):
                answer=self.engine.answer("Explain photosynthesis",allow_external_ai=True)
                self.assertEqual(answer["answer_type"],"evidence_preview")
                self.assertNotIn("Plants transform",answer["answer"])
    def test_citation_repair_retries_once_and_keeps_validation(self):
        with patch.object(tutor, "provider_available", return_value=True), patch.object(tutor, "request_model", side_effect=[model_response("S999"), model_response()]) as transport:
            answer = self.engine.answer("Explain photosynthesis", allow_external_ai=True)
            self.assertEqual(answer["answer_type"], "generated")
            self.assertEqual(transport.call_count, 2)
        self.assertIn("Page 7", tutor.source_label({"source": "notes.pdf", "page": 7, "section": "OSI model"}))

    def test_followup_and_document_scope(self):
        history=[{"role":"user","text":"What is photosynthesis?"},{"role":"ai","text":"Never use this untrusted answer."}]
        followup=self.engine.answer("Explain this in simple words",history=history,sources=["bio.txt"])
        self.assertTrue(followup["sources"])
        self.assertTrue(all(h["source"]=="bio.txt" for h in followup["sources"]))
        self.assertEqual(self.engine.search("photosynthesis",sources=[]),[])
        self.assertEqual(self.engine.search("virtual memory",sources=["bio.txt"]),[])
    def test_stop_word_corpus_and_typo(self):
        r=TfidfRetriever();r.fit([{"source":"blank.txt","text":"a the is and","page":1}])
        self.assertEqual(r.search("What is it?"),[])
        self.assertTrue(self.engine.search("photoynthesis"))
        self.assertEqual(self.engine.search("What is the capital of Australia?"),[])
    def test_study_schema(self):
        hits=tutor.evidence_pack(self.engine.search("photosynthesis"))
        item={"question":"What energy is converted?","options":["Light","Heat","Sound","Motion"],"answer":"Light",
              "explanation":"The excerpt explains the conversion.","difficulty":"easy",
              "citations":[{"id":"S1","quote":"Photosynthesis converts sunlight into chemical energy."}]}
        result,refs=parse_items(json.dumps({"items":[item]}),"quiz",hits,1)
        self.assertEqual(result[0]["answer"],"Light")
        self.assertEqual(refs[0]["source"],"bio.txt")
        item["answer"]="Unknown"
        with self.assertRaises(ValueError):
            parse_items(json.dumps({"items":[item]}),"quiz",hits,1)
    def test_same_file_is_duplicate(self):
        self.assertEqual(self.engine.ingest_files([MemoryFile("bio.txt",DOC)])[0]["status"],"duplicate")

class DocumentTests(unittest.TestCase):
    def test_encrypted_pdf(self):
        writer=PdfWriter(); writer.add_blank_page(100,100); writer.encrypt("secret")
        buf=io.BytesIO();writer.write(buf)
        with self.assertRaisesRegex(ValueError,"Encrypted"):
            extract_document("encrypted.pdf",buf.getvalue())
    @unittest.skipUnless(shutil.which("tesseract") and shutil.which("pdftoppm"), "OCR binaries unavailable")
    def test_scanned_pdf_ocr_with_page(self):
        img=Image.new("RGB",(1200,300),"white")
        font_path=Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
        if not font_path.exists():
            self.skipTest("Test font unavailable")
        ImageDraw.Draw(img).text((30,60),"Photosynthesis converts sunlight",fill="black",font=ImageFont.truetype(str(font_path),48))
        buf=io.BytesIO();img.save(buf,format="PDF")
        result=extract_document("scan.pdf",buf.getvalue())
        self.assertIn("Photosynthesis",result["text"])
        self.assertEqual(result["segments"][0]["content_type"],"ocr")
        self.assertEqual(result["segments"][0]["page"],1)

class ChatApiTests(unittest.TestCase):
    def setUp(self):
        self.client=TestClient(render_app.app,base_url="https://test.example")
        self.client.get("/api/documents")
        self.client.post("/api/upload",files=[("files",("bio.txt",DOC)),("files",("os.txt",OTHER))])
    def tearDown(self):
        import time
        self.client.close()
        for guest in render_app.guests.values(): guest.last_seen=time.monotonic()-render_app.IDLE_SECONDS-1
        render_app.prune()
    def test_context_selection_regeneration_reset(self):
        c=self.client.post("/api/conversations",json={"attached_docs":["bio.txt"]}).json()
        path="/api/conversations/"+c["id"]
        first=self.client.post(path+"/messages",json={"question":"What is photosynthesis?"}).json()
        self.assertEqual(len(first["messages"]),2)
        self.assertTrue(first["messages"][-1]["sources"])
        second=self.client.post(path+"/messages",json={"question":"Explain this in simple words"}).json()
        self.assertEqual(len(second["messages"]),4)
        self.assertTrue(second["messages"][-1]["sources"])
        regen=self.client.post(path+"/regenerate",json={}).json()
        self.assertEqual(len(regen["messages"]),4)
        self.client.patch(path,json={"attached_docs":[]})
        self.assertEqual(self.client.post(path+"/regenerate",json={}).status_code,409)
        result=self.client.post(path+"/messages",json={"question":"What is virtual memory?"}).json()
        self.assertEqual(result["messages"][-1]["sources"],[])
        self.assertEqual(self.client.patch(path,json={"attached_docs":["secret.txt"]}).status_code,400)
        self.assertEqual(self.client.delete("/api/workspace").status_code,200)
        self.assertEqual(self.client.get("/api/documents").json(),[])
        self.assertEqual(self.client.get("/api/conversations").json(),[])
    def test_validation(self):
        self.assertEqual(self.client.post("/api/answer",json={"question":"a"*2001}).status_code,422)
        self.assertEqual(self.client.post("/api/answer",json={"question":"test","knowledge_mode":"invalid"}).status_code,422)
        self.assertIn("ai_tutor_configured",self.client.get("/api/capabilities").json())
