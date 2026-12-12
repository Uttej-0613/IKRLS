from __future__ import annotations
from collections import Counter
import random
import re
from typing import Dict, List, Tuple

STOP = set(
    "a an the and or but if then than with from into for of to in on by is are was were be been being "
    "this that these those it its as at we you they he she them their our your which who what when where how "
    "can could should would may might will shall about over under between through using used use system "
    "document project research study paper based also more most very such not no do does did have has had".split()
)


def chunk_text(text: str, size: int = 180, overlap: int = 35) -> List[str]:
    words = text.split()
    out: List[str] = []
    start = 0
    while start < len(words):
        end = min(start + size, len(words))
        chunk = " ".join(words[start:end]).strip()
        if chunk:
            out.append(chunk)
        if end == len(words):
            break
        start = max(start + 1, end - overlap)
    return out


def chunk_pages(pages_text: List[Tuple[int, str]], size: int = 180, overlap: int = 35) -> List[Dict]:
    chunks: List[Dict] = []
    for page_num, page_text in pages_text:
        for ch in chunk_text(page_text, size=size, overlap=overlap):
            chunks.append({"page": page_num, "section": f"Page {page_num}", "content_type": "text", "text": ch})
    return chunks


def chunk_segments(segments: List[Dict], size: int = 180, overlap: int = 35) -> List[Dict]:
    chunks: List[Dict] = []
    for seg in segments:
        for ch in chunk_text(seg["text"], size=size, overlap=overlap):
            chunks.append({
                "page": seg.get("page", 1),
                "section": seg.get("section", "Document"),
                "content_type": seg.get("content_type", "text"),
                "text": ch,
            })
    return chunks


def sentences(text: str) -> List[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if len(s.strip()) > 25]


def summarize_text(text: str, n: int | None = None, length: str = "medium") -> Dict:
    length_map = {"short": 4, "medium": 7, "long": 12}
    target_n = n if n is not None else length_map.get(length.lower(), 7)
    sents = sentences(text)
    if not sents:
        return {"summary": text[:500], "key_points": [], "topics": extract_topics(text, 8)}

    if len(sents) <= target_n:
        selected = sents
    else:
        words = re.findall(r"\b[a-zA-Z]{4,}\b", text.lower())
        freq = Counter(w for w in words if w not in STOP)
        scored = []
        for i, s in enumerate(sents):
            ws = re.findall(r"\b[a-zA-Z]{4,}\b", s.lower())
            score = sum(freq[w] for w in ws if w not in STOP) / max(1, len(ws))
            scored.append((score, i, s))
        top = sorted(scored, reverse=True)[:target_n]
        top.sort(key=lambda x: x[1])
        selected = [s for _, _, s in top]

    return {
        "summary": " ".join(selected),
        "key_points": selected[:5],
        "topics": extract_topics(text, 8),
    }


def extract_topics(text: str, n: int = 10) -> List[str]:
    words = re.findall(r"\b[a-zA-Z][a-zA-Z-]{4,}\b", text.lower())
    counts = Counter(w for w in words if w not in STOP)
    return [w.replace("-", " ").title() for w, _ in counts.most_common(n)]


def make_quiz(text: str, n: int = 7) -> List[Dict]:
    sents = sentences(text)
    vocab = list(
        {
            w.lower(): w
            for w in re.findall(r"\b[A-Za-z][A-Za-z-]{4,}\b", text)
            if w.lower() not in STOP
        }.values()
    )
    rng = random.Random(42)
    result: List[Dict] = []

    for s in sents:
        words = [w for w in re.findall(r"\b[A-Za-z][A-Za-z-]{5,}\b", s) if w.lower() not in STOP]
        if not words:
            continue
        answer = max(words, key=len)
        question = re.sub(rf"\b{re.escape(answer)}\b", "_____", s, count=1)

        distractors = [w for w in vocab if w.lower() != answer.lower()]
        if len(distractors) >= 3:
            chosen = rng.sample(distractors, 3)
        else:
            fallback = ["Algorithm", "Framework", "Architecture", "Mechanism"]
            chosen = (distractors + [f for f in fallback if f.lower() != answer.lower()])[:3]

        options = chosen + [answer]
        rng.shuffle(options)

        result.append(
            {
                "question": question,
                "options": options,
                "answer": answer,
                "explanation": s,
            }
        )
        if len(result) >= n:
            break
    return result


def make_flashcards(text: str, n: int = 8) -> List[Dict]:
    sents = sentences(text)
    cards: List[Dict] = []
    for s in sents:
        words = [w for w in re.findall(r"\b[A-Za-z][A-Za-z-]{4,}\b", s) if w.lower() not in STOP]
        if not words:
            continue
        term = max(words, key=len)
        cards.append({"front": f"What is {term}?", "back": s})
        if len(cards) >= n:
            break
    return cards


def make_true_false(text: str, n: int = 6) -> List[Dict]:
    sents = sentences(text)
    items: List[Dict] = []
    for idx, s in enumerate(sents):
        if idx % 2 == 0:
            items.append({"statement": s, "answer": True, "explanation": "Directly supported by the document."})
        else:
            words = [w for w in re.findall(r"\b[A-Za-z][A-Za-z-]{5,}\b", s) if w.lower() not in STOP]
            if not words:
                continue
            target = max(words, key=len)
            negated = re.sub(rf"\b{re.escape(target)}\b", "unrelated_concept", s, count=1)
            items.append({"statement": negated, "answer": False, "explanation": f"Original text states: {s}"})
        if len(items) >= n:
            break
    return items


def make_fill_blanks(text: str, n: int = 6) -> List[Dict]:
    sents = sentences(text)
    items: List[Dict] = []
    for s in sents:
        words = [w for w in re.findall(r"\b[A-Za-z][A-Za-z-]{5,}\b", s) if w.lower() not in STOP]
        if not words:
            continue
        ans = max(words, key=len)
        q = re.sub(rf"\b{re.escape(ans)}\b", "_____", s, count=1)
        items.append({"question": q, "answer": ans})
        if len(items) >= n:
            break
    return items


def extract_glossary(text: str, n: int = 10) -> List[Dict]:
    sents = sentences(text)
    seen = set()
    glossary: List[Dict] = []
    for s in sents:
        words = [w for w in re.findall(r"\b[A-Za-z][A-Za-z-]{4,}\b", s) if w.lower() not in STOP]
        if not words:
            continue
        term = max(words, key=len)
        if term.lower() in seen:
            continue
        seen.add(term.lower())
        glossary.append({"term": term.title(), "definition": s})
        if len(glossary) >= n:
            break
    return glossary


def extract_formulas(text: str) -> List[str]:
    patterns = re.findall(r"[A-Za-z0-9_()\[\]\s+\-*/^]+=[A-Za-z0-9_()\[\]\s+\-*/^∑∫√]+", text)
    cleaned = []
    for p in patterns:
        p = " ".join(p.split())
        if 5 <= len(p) <= 120 and p not in cleaned:
            cleaned.append(p)
    return cleaned[:15]


def make_important_questions(text: str, n: int = 6) -> List[Dict]:
    topics = extract_topics(text, n=n)
    marks = ["2 Marks", "5 Marks", "10 Marks"]
    return [
        {
            "question": f"Explain {t} in detail with its significance and examples from the text.",
            "marks": marks[i % len(marks)],
            "topic": t,
        }
        for i, t in enumerate(topics)
    ]


def make_revision_plan(doc_names: List[str]) -> List[Dict]:
    return [
        {
            "step": i + 1,
            "document": name,
            "activity": "Read Summary & Key Topics → Practice Flashcards → Take MCQ Quiz",
        }
        for i, name in enumerate(doc_names)
    ]


def evaluate_student_answer(user_answer: str, reference_text: str) -> Dict:
    ref_terms = {w.lower() for w in re.findall(r"\b[a-zA-Z]{4,}\b", reference_text) if w.lower() not in STOP}
    ans_terms = {w.lower() for w in re.findall(r"\b[a-zA-Z]{4,}\b", user_answer) if w.lower() not in STOP}
    if not ref_terms:
        return {"score": 0, "feedback": "No reference content available to evaluate against.", "matched_concepts": []}
    matched = sorted(ref_terms & ans_terms)
    ratio = min(1.0, len(matched) / max(1, min(10, len(ref_terms))))
    score = round(ratio * 100)
    if score >= 70:
        feedback = "Strong answer! You covered the key concepts accurately."
    elif score >= 40:
        feedback = "Good attempt. Include a few more specific terms from the source material."
    else:
        feedback = "Needs improvement. Review the key definitions and concepts in the document."
    return {"score": score, "feedback": feedback, "matched_concepts": matched[:10]}
