import io
import zipfile
from fastapi.testclient import TestClient
from docx import Document
from pptx import Presentation
import openpyxl
from PIL import Image

from backend.api import app
from core.ocr import preprocess_image, run_ocr


def make_docx_bytes() -> bytes:
    doc = Document()
    doc.add_heading("Introduction to RAG", level=1)
    doc.add_paragraph("Retrieval-Augmented Generation grounds LLM answers in retrieved documents.")
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Component"
    tbl.cell(0, 1).text = "Role"
    tbl.cell(1, 0).text = "Retriever"
    tbl.cell(1, 1).text = "Finds relevant chunks"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def make_pptx_bytes() -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "System Architecture"
    slide.placeholders[1].text = "FastAPI backend with hybrid TF-IDF and keyword retrieval."
    slide.notes_slide.notes_text_frame.text = "Speaker note: emphasize persistent SQLite storage."
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def make_xlsx_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Metrics"
    ws1.append(["Model", "Accuracy"])
    ws1.append(["Hybrid-RAG", 0.94])
    ws2 = wb.create_sheet("Datasets")
    ws2.append(["Name", "Samples"])
    ws2.append(["IKRLS-Eval", 500])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def make_odt_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "content.xml",
            '<?xml version="1.0" encoding="UTF-8"?><office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"><office:body><office:text><text:p>ODT format extraction works cleanly.</text:p></office:text></office:body></office:document-content>',
        )
    return buf.getvalue()


def run_phase1_tests():
    client = TestClient(app)
    client.delete("/api/documents")

    files = [
        ("files", ("doc.docx", make_docx_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")),
        ("files", ("deck.pptx", make_pptx_bytes(), "application/vnd.openxmlformats-officedocument.presentationml.presentation")),
        ("files", ("data.xlsx", make_xlsx_bytes(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")),
        ("files", ("table.csv", b"col1,col2\nalpha,beta\n", "text/csv")),
        ("files", ("notes.md", b"# Markdown Title\nHybrid retrieval combines semantic and keyword search.", "text/markdown")),
        ("files", ("page.html", b"<html><body><h1>Web Doc</h1><p>HTML extraction test.</p></body></html>", "text/html")),
        ("files", ("config.json", b'{"system": "IKRLS", "phase": 1}', "application/json")),
        ("files", ("sample.odt", make_odt_bytes(), "application/vnd.oasis.opendocument.text")),
        ("files", ("sample.rtf", br"{\rtf1\ansi RTF document content here.}", "application/rtf")),
    ]

    r = client.post("/api/upload", files=files)
    assert r.status_code == 200
    results = r.json()["results"]
    assert all(x["status"] == "ok" for x in results), results
    print(f"PASS: Uploaded & extracted {len(results)} formats")

    # Duplicate detection
    r_dup = client.post("/api/upload", files=[("files", ("table_copy.csv", b"col1,col2\nalpha,beta\n", "text/csv"))])
    assert r_dup.status_code == 200
    assert r_dup.json()["results"][0]["status"] == "duplicate"
    print("PASS: Duplicate detection (SHA-256)")

    # Hybrid retrieval with section & content_type
    r_ans = client.post("/api/answer", json={"question": "What does the speaker note say about SQLite?", "k": 5})
    assert r_ans.status_code == 200
    sources = r_ans.json()["sources"]
    assert any(s.get("content_type") == "notes" for s in sources), sources
    print("PASS: PPTX speaker notes & content_type citation")

    # Multi-sheet XLSX retrieval
    r_xlsx = client.post("/api/search", json={"question": "IKRLS-Eval 500", "k": 3})
    assert r_xlsx.status_code == 200
    assert any(s.get("source") == "data.xlsx" and "Datasets" in s.get("section", "") for s in r_xlsx.json()["results"])
    print("PASS: Multi-sheet XLSX extraction & sheet citation")

    # Image preprocessing & OCR check
    img = Image.new("RGB", (120, 40), color="white")
    proc = preprocess_image(img)
    assert proc.mode == "L"
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    ocr_res = run_ocr(buf.getvalue())
    assert ocr_res["status"] in {"ok", "unavailable"}
    print(f"PASS: Image preprocessing (OCR status: {ocr_res['status']})")

    # Reindex
    r_re = client.post("/api/reindex")
    assert r_re.status_code == 200
    assert r_re.json()["status"] == "reindexed"
    print("PASS: Re-indexing endpoint")

    client.delete("/api/documents")
    print("ALL PHASE 1 TESTS PASSED!")


if __name__ == "__main__":
    run_phase1_tests()
