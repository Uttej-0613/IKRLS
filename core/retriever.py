"""Hybrid lexical + real semantic RAG retriever with RRF fusion and lightweight reranking.

Supports:
- BM25 lexical scoring with heading/section weighting
- Word TF-IDF (1-2 n-gram) cosine similarity
- Character TF-IDF (3-5 n-gram) cosine similarity (typo recovery)
- Real semantic embeddings via Gemini embedding endpoint (batched & SQLite-cached
  per workspace) or an optional local SentenceTransformer model
- Reciprocal Rank Fusion (RRF) + lightweight metadata/diversity reranking

Never falsely claims lexical search is semantic vector retrieval:
`retrieval_mode()` reports the exact active mode honestly.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import urllib.error
import urllib.request
from collections import Counter
from functools import lru_cache
from typing import Any
from urllib.parse import urlsplit

import numpy as np
from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

log = logging.getLogger(__name__)

QUESTION_WORDS = ENGLISH_STOP_WORDS | {
    "explain", "describe", "give", "example", "examples", "simple", "simpler",
    "words", "detail", "detailed", "understand", "tell", "please", "meaning",
    "compare", "difference", "work", "works", "happen", "happens", "question",
    "document", "notes", "pdf", "chapter", "page", "material", "topic",
}

DEFAULT_EMBEDDING_MODEL = "gemini-embedding-001"
RRF_K = 60


def terms(text: str) -> list[str]:
    tokens = [t for t in re.findall(r"[^\W_]+", text.casefold()) if len(t) > 1 and t not in QUESTION_WORDS]
    # Modest plural normalization; avoid language-specific heavy stemming.
    return [
        t[:-2] if len(t) > 5 and t.endswith(("sses", "ches", "shes"))
        else t[:-1] if len(t) > 4 and t.endswith("s") and not t.endswith(("ss", "us", "is"))
        else t
        for t in tokens
    ]


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:32]


def _gemini_embed_config() -> tuple[str, str, str] | None:
    """Return (endpoint_url, model, api_key) if Gemini embeddings are configured and allowed."""
    if os.getenv("IKRLS_ENABLE_REMOTE_EMBEDDINGS", "0").strip().lower() not in {"1", "true", "yes"}:
        return None
    key = os.getenv("IKRLS_LLM_API_KEY", "").strip()
    base = os.getenv("IKRLS_LLM_BASE_URL", "").strip().rstrip("/")
    model = os.getenv("IKRLS_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL).strip().removeprefix("models/")
    parts = urlsplit(base)
    if key and model and parts.scheme == "https" and parts.hostname and parts.hostname == "generativelanguage.googleapis.com":
        url = f"https://{parts.hostname}/v1beta/models/{model}:batchEmbedContents"
        return url, model, key
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Provider redirects are not permitted")


def _embed_gemini_batch(texts: list[str], url: str, model: str, key: str, timeout: int = 20) -> list[np.ndarray] | None:
    """Request normalized embeddings from Gemini batchEmbedContents endpoint."""
    if not texts:
        return []
    vectors: list[np.ndarray] = []
    batch_size = 32
    for start in range(0, len(texts), batch_size):
        batch = texts[start:start + batch_size]
        payload = {
            "requests": [
                {
                    "model": f"models/{model}",
                    "content": {"parts": [{"text": t[:2048]}]},
                }
                for t in batch
            ]
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "x-goog-api-key": key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout) as resp:
                raw = resp.read(8 * 1024 * 1024)
            data = json.loads(raw.decode("utf-8", "replace"))
            items = data.get("embeddings") or []
            if len(items) != len(batch):
                return None
            for item in items:
                vals = item.get("values")
                if not vals:
                    return None
                vec = np.asarray(vals, dtype=np.float32)
                norm = float(np.linalg.norm(vec))
                if norm > 0:
                    vec = vec / norm
                vectors.append(vec)
        except Exception as exc:
            log.warning("Gemini embedding batch failed (%s)", type(exc).__name__)
            return None
    return vectors


@lru_cache(maxsize=1)
def local_model(path: str):
    # Optional extra installed by the operator; never auto-download a model.
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(path, device="cpu", local_files_only=True)


class TfidfRetriever:
    """Hybrid RAG retriever with compatibility name retained."""

    def __init__(self, storage: Any | None = None):
        self.storage = storage
        self.clear()

    def clear(self):
        self.matrix = self.char_matrix = self.embeddings = None
        self.chunks: list[dict[str, Any]] = []
        self.counts: list[Counter] = []
        self.heading_counts: list[Counter] = []
        self.idf: dict[str, float] = {}
        self.avg_length = 1.0
        self.vectorizer = TfidfVectorizer(stop_words="english", ngram_range=(1, 2), max_features=20000)
        self.character = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), max_features=25000, min_df=1)
        self.semantic_path: str | None = None
        self.semantic_model_name: str | None = None
        self.semantic_provider: str | None = None  # "local" | "gemini" | None

    def retrieval_mode(self) -> str:
        if self.semantic_provider == "gemini":
            return f"hybrid_gemini_semantic ({self.semantic_model_name})"
        if self.semantic_provider == "local":
            return "hybrid_local_semantic"
        return "hybrid_lexical_bm25_tfidf_char_rrf"

    def fit(self, chunks: list[dict[str, Any]], allow_remote: bool = True):
        self.clear()
        self.chunks = list(chunks)
        if not self.chunks:
            return
        texts = [c["text"] for c in self.chunks]
        self.heading_counts = [
            Counter(terms((c.get("heading") or "") + " " + (c.get("section") or "")))
            for c in self.chunks
        ]
        self.counts = [
            Counter(terms(t + " " + c.get("section", "") + " " + c.get("heading", "")))
            for t, c in zip(texts, self.chunks)
        ]
        df = Counter(t for count in self.counts for t in count)
        n = len(texts)
        self.idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}
        self.avg_length = max(1.0, sum(sum(c.values()) for c in self.counts) / n)
        for attr, vectorizer in (("matrix", self.vectorizer), ("char_matrix", self.character)):
            try:
                setattr(self, attr, vectorizer.fit_transform(texts))
            except ValueError:  # empty vocabulary, e.g. a file of stop words
                pass

        # Real semantic vector channel 1: optional local SentenceTransformer
        path = os.environ.get("IKRLS_EMBEDDING_MODEL_PATH")
        if path and os.path.isdir(path):
            try:
                self.embeddings = np.asarray(
                    local_model(path).encode(texts, normalize_embeddings=True, show_progress_bar=False),
                    dtype=np.float32,
                )
                self.semantic_path = path
                self.semantic_model_name = os.path.basename(path)
                self.semantic_provider = "local"
                return
            except Exception:
                self.embeddings = None

        # Real semantic vector channel 2: opt-in Gemini embeddings (batched + SQLite cached)
        gem_cfg = _gemini_embed_config() if allow_remote else None
        if gem_cfg:
            url, model, key = gem_cfg
            self._fit_gemini_embeddings(texts, url, model, key)

    def _fit_gemini_embeddings(self, texts: list[str], url: str, model: str, key: str) -> None:
        hashes = [_text_hash(t) for t in texts]
        cached: dict[str, bytes] = {}
        if self.storage is not None and hasattr(self.storage, "get_cached_embeddings"):
            cached = self.storage.get_cached_embeddings(hashes, model)

        missing_indices = [i for i, h in enumerate(hashes) if h not in cached]
        missing_indices = missing_indices[:max(1, int(os.getenv("IKRLS_EMBEDDING_MAX_CHUNKS_PER_FIT", "128")))]
        new_entries: list[tuple[str, str, bytes]] = []
        vecs_by_idx: dict[int, np.ndarray] = {}
        for i, h in enumerate(hashes):
            if h in cached:
                vecs_by_idx[i] = np.frombuffer(cached[h], dtype=np.float32)

        if missing_indices:
            missing_texts = [texts[i] for i in missing_indices]
            new_vecs = _embed_gemini_batch(missing_texts, url, model, key)
            if new_vecs is None:
                return
            for i, vec in zip(missing_indices, new_vecs):
                vecs_by_idx[i] = vec
                new_entries.append((hashes[i], model, vec.astype(np.float32).tobytes()))
            if new_entries and self.storage is not None and hasattr(self.storage, "set_cached_embeddings"):
                self.storage.set_cached_embeddings(new_entries)

        if len(vecs_by_idx) == len(texts):
            dims = {v.shape[0] for v in vecs_by_idx.values()}
            if len(dims) == 1:
                self.embeddings = np.vstack([vecs_by_idx[i] for i in range(len(texts))])
                self.semantic_model_name = model
                self.semantic_provider = "gemini"

    def _embed_query(self, query: str) -> np.ndarray | None:
        if self.semantic_provider == "local" and self.semantic_path:
            try:
                v = local_model(self.semantic_path).encode([query], normalize_embeddings=True, show_progress_bar=False)[0]
                return np.asarray(v, dtype=np.float32)
            except Exception:
                return None
        if self.semantic_provider == "gemini":
            gem_cfg = _gemini_embed_config()
            if not gem_cfg:
                return None
            url, model, key = gem_cfg
            res = _embed_gemini_batch([query], url, model, key, timeout=10)
            return res[0] if res else None
        return None

    def search(self, query: str, k: int = 5, min_score: float = 0.03, sources: list[str] | None = None, allow_remote: bool = True):
        if not self.chunks or not query.strip() or k <= 0:
            return []
        allowed = set(sources) if sources is not None else None
        if allowed is not None and not allowed:
            return []
        query_terms = set(terms(query))
        if not query_terms:
            return []
        normalized_query = " ".join(terms(query))
        n = len(self.chunks)

        word = (
            cosine_similarity(self.vectorizer.transform([normalized_query]), self.matrix).ravel()
            if self.matrix is not None
            else np.zeros(n)
        )
        char = (
            cosine_similarity(self.character.transform([normalized_query]), self.char_matrix).ravel()
            if self.char_matrix is not None
            else np.zeros(n)
        )
        semantic = np.zeros(n)
        has_semantic = False
        if self.embeddings is not None and self.semantic_provider:
            q_vec = self._embed_query(query) if allow_remote or self.semantic_provider != "gemini" else None
            if q_vec is not None and q_vec.shape[0] == self.embeddings.shape[1]:
                semantic = self.embeddings @ q_vec
                has_semantic = True

        # Candidate scoring across channels
        candidates: list[int] = []
        bm_scores: dict[int, float] = {}
        word_scores: dict[int, float] = {}
        char_scores: dict[int, float] = {}
        sem_scores: dict[int, float] = {}
        cov_scores: dict[int, float] = {}
        heading_boosts: dict[int, float] = {}

        for i, (chunk, count, hcount) in enumerate(zip(self.chunks, self.counts, self.heading_counts)):
            if allowed is not None and chunk["source"] not in allowed:
                continue
            matching = query_terms & count.keys()
            length = sum(count.values())
            bm = sum(
                self.idf[t] * count[t] * 2.2 / (count[t] + 1.2 * (0.25 + 0.75 * length / self.avg_length))
                for t in matching
            )
            bm_norm = bm / (bm + 2.0) if bm else 0.0
            coverage = len(matching) / len(query_terms)
            h_cov = len(query_terms & hcount.keys()) / len(query_terms)
            sem = max(0.0, float(semantic[i])) if has_semantic else 0.0
            w = float(word[i])
            ch = float(char[i])

            # Gate out pure noise: require lexical match, decent char typo signal, or strong semantic similarity
            if not matching and ch < 0.20 and (not has_semantic or sem < 0.50):
                continue

            bm_scores[i] = bm_norm
            word_scores[i] = w
            char_scores[i] = ch
            sem_scores[i] = sem
            cov_scores[i] = coverage
            heading_boosts[i] = h_cov
            candidates.append(i)

        if not candidates:
            return []

        # Reciprocal Rank Fusion (RRF) across active channels
        rrf_scores = {i: 0.0 for i in candidates}
        channels: list[tuple[float, dict[int, float]]] = [
            (0.32, word_scores),
            (0.30, bm_scores),
            (0.18, char_scores),
        ]
        if has_semantic:
            channels.append((0.40, sem_scores))
        for weight, score_map in channels:
            ordered = sorted(candidates, key=lambda idx: (-score_map[idx], idx))
            for rank, idx in enumerate(ordered, 1):
                if score_map[idx] > 0:
                    rrf_scores[idx] += weight / (RRF_K + rank)

        max_rrf = max(rrf_scores.values()) or 1.0

        # Lightweight reranking blending direct score, normalized RRF, heading match, coverage & extraction confidence
        ranked: list[tuple[float, int]] = []
        for i in candidates:
            base_score = 0.34 * word_scores[i] + 0.25 * bm_scores[i] + 0.21 * char_scores[i] + 0.20 * cov_scores[i]
            if has_semantic:
                base_score = 0.65 * base_score + 0.35 * sem_scores[i]
            rrf_norm = rrf_scores[i] / max_rrf
            conf_factor = 0.92 + 0.08 * (min(100.0, max(0.0, float(self.chunks[i].get("confidence", 100.0)))) / 100.0)
            final_score = (0.72 * base_score + 0.22 * rrf_norm + 0.06 * heading_boosts[i]) * conf_factor
            if final_score >= min_score:
                ranked.append((final_score, i))

        ranked.sort(key=lambda item: (-item[0], item[1]))
        selected: list[dict[str, Any]] = []
        seen: set[tuple] = set()
        best = ranked[0][0] if ranked else 0.0
        for score, idx in ranked:
            if score < max(min_score, best * 0.32):
                continue
            chunk = self.chunks[idx]
            fingerprint = (chunk["source"], chunk.get("page"), " ".join(chunk["text"].casefold().split()))
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            selected.append({
                **chunk,
                "score": round(score, 4),
                "retrieval_mode": "hybrid_semantic" if has_semantic else "hybrid_lexical",
            })
            if len(selected) == k:
                break
        return selected
