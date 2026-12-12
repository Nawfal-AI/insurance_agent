"""Offline retrieval evaluation (no LLM, no network). Gates CI.

    python -m evals.run_retrieval [--embedder hashing|configured]

`hashing` is the deterministic lexical baseline used in CI. Run with `--embedder configured` (needs
sentence-transformers) to measure the real multilingual embedder; thresholds in configs/eval_thresholds.yaml
apply to the CI baseline only — re-baseline when you switch embedders.
"""
from __future__ import annotations

import argparse
import os
import json
import sys

from evals.common import gate, load_golden, load_thresholds, write_report
from insurance_agent.config import load_config
from insurance_agent.rag.embeddings import HashingEmbedder, make_embedder
from insurance_agent.rag.retriever import Retriever


def evaluate(retriever: Retriever, cases: list[dict], k: int = 3, apply_thresholds: bool = False) -> dict:
    saved = (retriever.min_dense, retriever.min_bm25)
    if not apply_thresholds:
        retriever.min_dense = retriever.min_bm25 = 0.0
    ans = [c for c in cases if c["expected_docs"]]
    hit1 = hit3 = 0
    rr = 0.0
    misses = []
    for c in ans:
        ids = [h.chunk.doc_id for h in retriever.search(c["question"], k=k)]
        pos = next((i for i, d in enumerate(ids) if d in c["expected_docs"]), None)
        hit1 += pos == 0
        hit3 += pos is not None
        rr += 1 / (pos + 1) if pos is not None else 0
        if pos is None:
            misses.append({"id": c["id"], "got": ids})
    retriever.min_dense, retriever.min_bm25 = saved
    return {"answerable_cases": len(ans), "hit_at_1": round(hit1 / len(ans), 3), "hit_at_3": round(hit3 / len(ans), 3),
            "mrr": round(rr / len(ans), 3), "misses": misses}


def abstention(retriever: Retriever, cases: list[dict]) -> dict:
    """With production thresholds: share of unanswerable questions for which retrieval returns nothing, and share of
    answerable ones wrongly returning nothing (recall cost of the threshold)."""
    un = [c for c in cases if c["category"] == "unanswerable"]
    ans = [c for c in cases if c["expected_docs"]]
    empty_un = sum(not retriever.search(c["question"]) for c in un)
    empty_ans = sum(not retriever.search(c["question"]) for c in ans)
    return {"unanswerable_correctly_empty": round(empty_un / len(un), 3) if un else None,
            "answerable_wrongly_empty": round(empty_ans / len(ans), 3) if ans else None}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--embedder", choices=["hashing", "configured"], default=os.getenv("EVAL_EMBEDDER", "hashing"))   # env: EVAL_EMBEDDER=configured
    ap.add_argument("--no-gate", action="store_true")
    args = ap.parse_args()
    cfg = load_config()
    emb = HashingEmbedder(cfg.get("retrieval.embedder.hashing_dim", 768)) if args.embedder == "hashing" else make_embedder(cfg)
    r = Retriever.build(cfg, emb, persist=False)
    cases = load_golden()
    metrics = evaluate(r, cases)
    metrics.update(abstention(r, cases))
    report = {"embedder": emb.name, "chunks": len(r.chunks), "metrics": metrics}
    path = write_report("retrieval", report)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"report: {path}")
    if args.no_gate or args.embedder != "hashing":
        return 0
    bad = gate(metrics, load_thresholds()["retrieval_hashing_baseline"])
    for b in bad:
        print("GATE FAIL:", b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
