"""Bounded lexical/character hybrid search with optional local semantic vectors.

The default requires no network, model downloads, or API key. All indexes
belong to one engine/workspace; source filtering precedes result selection.
"""
from __future__ import annotations

import math
import os
import re
from collections import Counter
from functools import lru_cache

import numpy as np
from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

QUESTION_WORDS = ENGLISH_STOP_WORDS | {
    "explain", "describe", "give", "example", "examples", "simple", "simpler",
    "words", "detail", "detailed", "understand", "tell", "please", "meaning",
    "compare", "difference", "work", "works", "happen", "happens", "question",
    "document", "notes", "pdf", "chapter", "page", "material", "topic",
}


def terms(text):
    tokens = [t for t in re.findall(r"[^\W_]+", text.casefold()) if len(t) > 1 and t not in QUESTION_WORDS]
    # Modest plural normalization; avoid language-specific heavy stemming.
    return [t[:-2] if len(t) > 5 and t.endswith(("sses", "ches", "shes"))
            else t[:-1] if len(t) > 4 and t.endswith("s") and not t.endswith(("ss", "us", "is"))
            else t for t in tokens]


@lru_cache(maxsize=1)
def local_model(path):
    # Optional extra installed by the operator; never auto-download a model.
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(path, device="cpu", local_files_only=True)


class TfidfRetriever:
    """Compatibility name retained; scores are relevance heuristics, not probabilities."""

    def __init__(self):
        self.clear()

    def clear(self):
        self.matrix = self.char_matrix = self.embeddings = None
        self.chunks = []
        self.counts = []
        self.idf = {}
        self.avg_length = 1.0
        self.vectorizer = TfidfVectorizer(stop_words="english", ngram_range=(1, 2), max_features=20000)
        self.character = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), max_features=25000, min_df=1)
        self.semantic_path = None

    def fit(self, chunks):
        self.clear()
        self.chunks = list(chunks)
        if not self.chunks:
            return
        texts = [c["text"] for c in self.chunks]
        self.counts = [Counter(terms(t + " " + c.get("section", ""))) for t, c in zip(texts, self.chunks)]
        df = Counter(t for count in self.counts for t in count)
        n = len(texts)
        self.idf = {t: math.log(1 + (n - d + .5) / (d + .5)) for t, d in df.items()}
        self.avg_length = max(1., sum(sum(c.values()) for c in self.counts) / n)
        for attr, vectorizer in (("matrix", self.vectorizer), ("char_matrix", self.character)):
            try:
                setattr(self, attr, vectorizer.fit_transform(texts))
            except ValueError:  # empty vocabulary, e.g. a file of stop words
                pass
        path = os.environ.get("IKRLS_EMBEDDING_MODEL_PATH")
        if path and os.path.isdir(path):
            try:
                self.embeddings = local_model(path).encode(texts, normalize_embeddings=True, show_progress_bar=False)
                self.semantic_path = path
            except Exception:
                # Optional local model failure must not disable lexical retrieval.
                self.embeddings = None

    def search(self, query, k=5, min_score=.03, sources=None):
        if not self.chunks or not query.strip() or k <= 0:
            return []
        allowed = set(sources) if sources is not None else None
        query_terms = set(terms(query))
        if not query_terms:
            return []
        normalized_query = " ".join(terms(query))
        n = len(self.chunks)
        word = cosine_similarity(self.vectorizer.transform([normalized_query]), self.matrix).ravel() if self.matrix is not None else np.zeros(n)
        char = cosine_similarity(self.character.transform([normalized_query]), self.char_matrix).ravel() if self.char_matrix is not None else np.zeros(n)
        semantic = np.zeros(n)
        if self.semantic_path:
            try:
                vector = local_model(self.semantic_path).encode([query], normalize_embeddings=True, show_progress_bar=False)[0]
                semantic = self.embeddings @ vector
            except Exception:
                pass
        ranked = []
        for i, (chunk, count) in enumerate(zip(self.chunks, self.counts)):
            if allowed is not None and chunk["source"] not in allowed:
                continue
            matching = query_terms & count.keys()
            # BM25 gives rare terms greater weight; generic query words never qualify a hit.
            length = sum(count.values())
            bm = sum(self.idf[t] * count[t] * 2.2 / (count[t] + 1.2 * (.25 + .75 * length / self.avg_length)) for t in matching)
            bm = bm / (bm + 2) if bm else 0
            coverage = len(matching) / len(query_terms)
            sem = max(0., float(semantic[i]))
            # Character channel recovers typos but requires meaningful signal.
            if not matching and char[i] < .20 and sem < .55:
                continue
            score = .34 * float(word[i]) + .25 * bm + .21 * float(char[i]) + .20 * coverage
            if self.semantic_path:
                score = .70 * score + .30 * sem
            if score >= min_score:
                ranked.append((score, i))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        selected = []
        seen = set()
        # Keep source/page-specific evidence, avoid exact duplicated chunks.
        best = ranked[0][0] if ranked else 0
        for score, idx in ranked:
            if score < max(min_score, best * .32):
                continue
            chunk = self.chunks[idx]
            fingerprint = (chunk["source"], chunk.get("page"), " ".join(chunk["text"].casefold().split()))
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            selected.append({**chunk, "score": round(score, 4)})
            if len(selected) == k:
                break
        return selected
