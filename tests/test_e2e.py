import io
import tempfile
from pathlib import Path
from fastapi.testclient import TestClient
from docx import Document
from pptx import Presentation

from backend.api import app
from core.engine import IKRLSApp


def make_docx_bytes(text: str) -> bytes:
    doc = Document()
    doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def make_pptx_bytes(title: str, body: str) -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = title
    slide.placeholders[1].text = body
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def run_all_tests():
    client = TestClient(app)

    # Clear first
    r = client.delete("/api/documents")
    assert r.status_code == 200

    # 1. Health check
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    print("PASS: Health check")

    # 2. Upload TXT, DOCX, PPTX
    txt_content = (
        b"Retrieval-Augmented Generation combines vector search with language models. "
        b"TF-IDF and cosine similarity retrieve relevant document chunks for grounded answers. "
        b"IKRLS supports multi-modal knowledge retrieval across PDF, DOCX, PPTX, TXT, and images."
    )
    docx_bytes = make_docx_bytes(
        "Machine learning models evaluate features and optimize loss functions. "
        "Neural networks learn hierarchical representations from large datasets."
    )
    pptx_bytes = make_pptx_bytes(
        "IKRLS Architecture",
        "FastAPI serves the REST API while React powers the interactive dashboard."
    )

    r = client.post(
        "/api/upload",
        files=[
            ("files", ("rag_notes.txt", txt_content, "text/plain")),
            ("files", ("ml_guide.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")),
            ("files", ("slides.pptx", pptx_bytes, "application/vnd.openxmlformats-officedocument.presentationml.presentation")),
        ],
    )
    assert r.status_code == 200
    res_list = r.json()["results"]
    assert all(x["status"] == "ok" for x in res_list), res_list
    print("PASS: Multi-format upload (TXT, DOCX, PPTX)")

    # 3. Document listing
    r = client.get("/api/documents")
    assert r.status_code == 200
    assert len(r.json()) == 3
    print("PASS: Document listing")

    # 4. RAG Answer + Citations + Page
    r = client.post("/api/answer", json={"question": "How does Retrieval-Augmented Generation work?", "k": 5})
    assert r.status_code == 200
    ans = r.json()
    assert "Retrieval-Augmented Generation" in ans["answer"] or "vector search" in ans["answer"]
    assert len(ans["sources"]) > 0
    assert "page" in ans["sources"][0]
    print("PASS: RAG Answer & Citations")

    # 5. Search
    r = client.post("/api/search", json={"question": "FastAPI React", "k": 5})
    assert r.status_code == 200
    assert len(r.json()["results"]) > 0
    print("PASS: Semantic/TF-IDF Search")

    # 6. Summary
    r = client.post("/api/learning", json={"documents": ["rag_notes.txt"], "mode": "Summary", "length": "short"})
    assert r.status_code == 200
    assert "summary" in r.json()["result"]
    print("PASS: Summarization")

    # 7. Topics
    r = client.post("/api/learning", json={"documents": ["rag_notes.txt", "ml_guide.docx"], "mode": "Topics"})
    assert r.status_code == 200
    assert len(r.json()["result"]) > 0
    print("PASS: Topic Extraction")

    # 8. Quiz (MCQ)
    r = client.post("/api/learning", json={"documents": ["rag_notes.txt"], "mode": "Quiz", "quiz_count": 3})
    assert r.status_code == 200
    quiz = r.json()["result"]
    assert len(quiz) > 0
    assert "options" in quiz[0] and len(quiz[0]["options"]) == 4
    assert quiz[0]["answer"] in quiz[0]["options"]
    print("PASS: MCQ Quiz Generation")

    # 9. Compare
    r = client.post("/api/compare", json={"left": "rag_notes.txt", "right": "ml_guide.docx"})
    assert r.status_code == 200
    cmp_res = r.json()
    assert "similarity" in cmp_res and "unique_a" in cmp_res
    print("PASS: Document Comparison")

    # 10. Delete individual document
    r = client.delete("/api/documents/slides.pptx")
    assert r.status_code == 200
    assert len(r.json()["documents"]) == 2
    print("PASS: Individual Document Deletion")

    # 11. Invalid file upload
    r = client.post("/api/upload", files=[("files", ("malware.exe", b"MZ...", "application/octet-stream"))])
    assert r.status_code == 200
    assert r.json()["results"][0]["status"] == "error"
    print("PASS: Invalid File Rejection")

    # 12. Persistence across restart
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db = Path(tmp) / "test_persist.db"
        e1 = IKRLSApp(db_path=db)
        class MemFile:
            def __init__(self, name, data): self.name, self._data = name, data
            def getvalue(self): return self._data
        e1.ingest_files([MemFile("persist.txt", b"Persistent knowledge base storage in SQLite.")])
        e2 = IKRLSApp(db_path=db)
        assert "persist.txt" in e2.documents
        assert len(e2.search("SQLite", k=3)) > 0
    print("PASS: SQLite Persistence Across Restart")

    # Clean up
    client.delete("/api/documents")
    print("ALL E2E TESTS PASSED!")


if __name__ == "__main__":
    run_all_tests()
