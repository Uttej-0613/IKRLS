"""Small synthetic retrieval benchmark; not a generative-answer quality benchmark."""
import argparse
import json
import sys
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.retriever import TfidfRetriever
from core.tutor import contextual_question

def evaluate(cls, use_history):
    data = json.loads(Path(__file__).with_name("cases.json").read_text())
    docs = [{**x, "chunk_id": i, "content_type": "text"} for i,x in enumerate(data["passages"])]
    index = cls()
    t = time.perf_counter()
    index.fit(docs)
    fit_ms = (time.perf_counter() - t) * 1000
    rows = []
    for case in data["cases"]:
        q = contextual_question(case["question"], case.get("history")) if use_history else case["question"]
        t = time.perf_counter()
        hits = index.search(q, k=3, sources=case.get("sources"))
        elapsed = (time.perf_counter()-t)*1000
        got = {f'{h["source"]}:{h["page"]}' for h in hits}
        expected = set(case["expected"])
        matched = len(expected & got)
        rows.append({"category":case["category"],"question":case["question"],"hits":sorted(got),
                     "expected":sorted(expected),"precision":matched / len(got) if got else float(not expected),
                     "recall":matched / len(expected) if expected else float(not got),
                     "full_coverage": expected <= got if expected else not got, "latency_ms": round(elapsed, 3)})
    n = len(rows)
    return {"cases":n, "precision_at_3":round(sum(r["precision"] for r in rows)/n, 3),
            "recall_at_3":round(sum(r["recall"] for r in rows)/n, 3),
            "full_evidence_coverage":sum(r["full_coverage"] for r in rows),
            "mean_query_ms":round(sum(r["latency_ms"] for r in rows)/n, 3),
            "fit_ms":round(fit_ms,3),"details":rows}

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path, help="A copy of the original retriever.py")
    args = parser.parse_args()
    result = {"improved":evaluate(TfidfRetriever, True)}
    if args.baseline:
        import importlib.util
        spec=importlib.util.spec_from_file_location("baseline", args.baseline)
        mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
        result["baseline"]=evaluate(mod.TfidfRetriever, False)
    print(json.dumps(result, indent=2))
