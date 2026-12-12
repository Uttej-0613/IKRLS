from __future__ import annotations
import re
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity


class TfidfRetriever:
    """Hybrid retriever combining TF-IDF cosine similarity with keyword & section matching."""

    def __init__(self):
        self.vectorizer = TfidfVectorizer(stop_words="english", ngram_range=(1, 2), max_features=30000)
        self.matrix = None
        self.chunks = []

    def clear(self):
        self.matrix = None
        self.chunks = []

    def fit(self, chunks):
        self.chunks = list(chunks)
        if not self.chunks:
            self.matrix = None
            return
        self.matrix = self.vectorizer.fit_transform([c["text"] for c in self.chunks])

    def search(self, query: str, k: int = 5, min_score: float = 0.03, sources: list[str] | None = None):
        if self.matrix is None or not query.strip():
            return []
        allowed = set(sources) if sources else None
        q = self.vectorizer.transform([query])
        vec_scores = cosine_similarity(q, self.matrix).ravel()

        q_terms = set(re.findall(r"\b[a-zA-Z0-9]{2,}\b", query.lower()))
        scored = []
        for idx, chunk in enumerate(self.chunks):
            if allowed is not None and chunk["source"] not in allowed:
                continue
            v_score = float(vec_scores[idx])
            c_terms = set(re.findall(r"\b[a-zA-Z0-9]{2,}\b", chunk["text"].lower()))
            kw_overlap = len(q_terms & c_terms) / max(1, len(q_terms)) if q_terms else 0.0
            sec_terms = set(re.findall(r"\b[a-zA-Z0-9]{2,}\b", chunk.get("section", "").lower()))
            sec_boost = 0.1 if (q_terms & sec_terms) else 0.0
            hybrid = 0.7 * v_score + 0.3 * kw_overlap + sec_boost
            if hybrid >= min_score and (v_score > 0 or kw_overlap > 0):
                scored.append((hybrid, idx))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [{**self.chunks[idx], "score": round(score, 4)} for score, idx in scored[:k]]
