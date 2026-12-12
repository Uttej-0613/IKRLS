from __future__ import annotations
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from .text_tools import extract_topics


def compare_texts(a: str, b: str) -> dict:
    vec = TfidfVectorizer(stop_words="english", ngram_range=(1, 2))
    m = vec.fit_transform([a, b])
    similarity = float(cosine_similarity(m[0:1], m[1:2])[0][0])
    ka = set(extract_topics(a, 15))
    kb = set(extract_topics(b, 15))
    return {
        "similarity": similarity,
        "keywords_a": sorted(ka),
        "keywords_b": sorted(kb),
        "shared_topics": sorted(ka & kb),
        "unique_a": sorted(ka - kb),
        "unique_b": sorted(kb - ka),
    }
