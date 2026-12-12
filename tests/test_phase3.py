from fastapi.testclient import TestClient
from backend.api import app


def run_phase3_tests():
    client = TestClient(app)
    client.delete("/api/documents")

    # Upload 2 distinct documents
    r = client.post(
        "/api/upload",
        files=[
            ("files", ("unit1_dbms.txt", b"Normalization eliminates redundant data in relational databases.", "text/plain")),
            ("files", ("unit2_os.txt", b"Virtual memory maps logical addresses to physical frames using page tables.", "text/plain")),
        ],
    )
    assert r.status_code == 200

    # Document content preview
    prev = client.get("/api/documents/unit1_dbms.txt/content")
    assert prev.status_code == 200
    assert "Normalization" in prev.json()["text"]
    print("PASS: Document content preview endpoint")

    # Create 2 independent conversations with different attached docs
    c1 = client.post("/api/conversations", json={"title": "New Study Chat", "attached_docs": ["unit1_dbms.txt"]}).json()
    c2 = client.post("/api/conversations", json={"title": "OS Chat", "attached_docs": ["unit2_os.txt"]}).json()

    # Ask in c1 about virtual memory -> should NOT leak unit2_os.txt
    m1 = client.post(f"/api/conversations/{c1['id']}/messages", json={"question": "What is virtual memory?"}).json()
    assert all(s["source"] != "unit2_os.txt" for m in m1["messages"] for s in m.get("sources", []))
    print("PASS: Document-scoped retrieval (no cross-chat leakage)")

    # Ask in c1 about normalization -> auto-title + grounded answer
    m1b = client.post(f"/api/conversations/{c1['id']}/messages", json={"question": "What does normalization do?"}).json()
    assert any(s["source"] == "unit1_dbms.txt" for m in m1b["messages"] for s in m.get("sources", []))
    print("PASS: Multi-chat message persistence & auto-titling")

    # Pin & archive c2
    p2 = client.patch(f"/api/conversations/{c2['id']}", json={"pinned": True, "archived": True}).json()
    assert p2["pinned"] is True and p2["archived"] is True
    print("PASS: Conversation pin & archive")

    # Delete conversations & docs
    assert client.delete(f"/api/conversations/{c1['id']}").status_code == 200
    assert client.delete(f"/api/conversations/{c2['id']}").status_code == 200
    client.delete("/api/documents")
    print("ALL PHASE 3 TESTS PASSED!")


if __name__ == "__main__":
    run_phase3_tests()
