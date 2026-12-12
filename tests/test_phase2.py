from fastapi.testclient import TestClient
from backend.api import app


def run_phase2_tests():
    client = TestClient(app)
    client.delete("/api/documents")

    study_doc = (
        b"Neural networks consist of interconnected layers of neurons that learn representations from data. "
        b"Backpropagation computes gradients of the loss function with respect to each weight using the chain rule. "
        b"Gradient descent updates weights using the formula W_new = W_old - lr * gradient. "
        b"Overfitting occurs when a model memorizes training data and fails to generalize to unseen test data. "
        b"Regularization techniques such as dropout and L2 weight decay reduce overfitting."
    )
    r = client.post("/api/upload", files=[("files", ("deep_learning.txt", study_doc, "text/plain"))])
    assert r.status_code == 200 and r.json()["results"][0]["status"] == "ok"

    # 1. Test all 9 QA learning modes
    modes = [
        "Simple Explanation",
        "Detailed Learning",
        "Exam Preparation",
        "Quick Revision",
        "Step-by-Step Learning",
        "Compare Concepts",
        "Example-Based Learning",
        "Doubt Clarification",
        "Teach Me",
    ]
    for m in modes:
        res = client.post("/api/answer", json={"question": "How does backpropagation work?", "k": 5, "mode": m})
        assert res.status_code == 200, m
        data = res.json()
        assert data["mode"] == m
        assert "Source" in data["answer"] and len(data["sources"]) > 0
    print("PASS: All 9 QA learning modes")

    # 2. Insufficient context detection
    res_empty = client.post("/api/answer", json={"question": "What is quantum chromodynamics?", "k": 5, "mode": "Detailed Learning"})
    assert res_empty.status_code == 200
    assert "Insufficient Context" in res_empty.json()["answer"] or len(res_empty.json()["sources"]) == 0
    print("PASS: Insufficient-context detection")

    # 3. All advanced study modes
    for mode in ["Flashcards", "TrueFalse", "FillBlanks", "Glossary", "Formulas", "ImportantQuestions", "RevisionPlan"]:
        res = client.post("/api/learning", json={"documents": ["deep_learning.txt"], "mode": mode})
        assert res.status_code == 200, mode
        assert len(res.json()["result"]) > 0, f"{mode} returned empty"
    print("PASS: All 7 new study modes (Flashcards, TrueFalse, FillBlanks, Glossary, Formulas, ImportantQuestions, RevisionPlan)")

    # 4. Answer evaluation
    eval_res = client.post(
        "/api/evaluate",
        json={
            "documents": ["deep_learning.txt"],
            "user_answer": "Backpropagation computes gradients of the loss function using the chain rule to update weights.",
        },
    )
    assert eval_res.status_code == 200
    assert eval_res.json()["score"] >= 40
    print(f"PASS: Answer evaluation (score: {eval_res.json()['score']}%)")

    client.delete("/api/documents")
    print("ALL PHASE 2 TESTS PASSED!")


if __name__ == "__main__":
    run_phase2_tests()
