"""CLI: build/refresh the persisted index.   python -m insurance_agent.rag.ingest [--corpus DIR]"""
from __future__ import annotations

import argparse

from insurance_agent.config import load_config
from insurance_agent.rag.chunking import chunk_document, load_documents
from insurance_agent.rag.embeddings import make_embedder
from insurance_agent.rag.retriever import Retriever


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus")
    ap.add_argument("--index-dir")
    args = ap.parse_args()
    cfg = load_config()
    docs = load_documents(args.corpus or cfg.resolve_path("retrieval.corpus_dir"))
    n_chunks = sum(len(chunk_document(d, cfg.get("retrieval.chunk_words"), cfg.get("retrieval.chunk_overlap_words")))
                   for d in docs)
    r = Retriever.build(cfg, make_embedder(cfg), args.corpus, args.index_dir)
    print(f"indexed {len(docs)} documents -> {n_chunks} chunks (embedder={r.embedder.name}, backend={r.index.backend})")


if __name__ == "__main__":
    main()
