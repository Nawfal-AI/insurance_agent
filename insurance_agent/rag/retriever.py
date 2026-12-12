"""Hybrid retriever: dense vector search + BM25, fused with Reciprocal Rank Fusion, with an explicit
'nothing relevant' outcome so the agent can abstain instead of guessing."""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from insurance_agent.rag.bm25 import BM25
from insurance_agent.rag.chunking import Chunk, chunk_document, load_documents
from insurance_agent.rag.index import make_index

INDEX_FORMAT = 2


@dataclass
class Hit:
    chunk: Chunk
    score: float        # fused RRF score (ranking only)
    dense: float        # cosine similarity
    bm25: float


def _corpus_fingerprint(chunks: list[Chunk], embedder_name: str, params: dict) -> str:
    h = hashlib.sha256()
    h.update(json.dumps([INDEX_FORMAT, embedder_name, params], sort_keys=True).encode())
    for c in chunks:
        h.update(c.chunk_id.encode())
        h.update(c.embed_text.encode())
    return h.hexdigest()


class Retriever:
    def __init__(self, chunks: list[Chunk], matrix: np.ndarray, embedder, *, backend="numpy", rrf_k=60,
                 candidate_k=20, dense_weight=1.0, bm25_weight=1.0, min_dense=0.30, min_bm25=3.0,
                 reranker=None):
        self.chunks, self.embedder = chunks, embedder
        self._matrix = np.ascontiguousarray(matrix, dtype=np.float32)
        self.index = make_index(backend, matrix)
        self.bm25 = BM25([c.embed_text for c in chunks])
        self.rrf_k, self.candidate_k = rrf_k, candidate_k
        self.wd, self.wb = dense_weight, bm25_weight
        self.min_dense, self.min_bm25 = min_dense, min_bm25
        self.reranker = reranker          # optional callable(query, hits) -> hits

    # ---- construction -------------------------------------------------------
    @classmethod
    def build(cls, cfg, embedder, corpus_dir: str | Path | None = None, index_dir: str | Path | None = None,
              persist: bool = True) -> "Retriever":
        corpus_dir = corpus_dir or cfg.resolve_path("retrieval.corpus_dir")
        index_dir = Path(index_dir or cfg.resolve_path("retrieval.index_dir"))
        size, overlap = cfg.get("retrieval.chunk_words", 140), cfg.get("retrieval.chunk_overlap_words", 25)
        chunks = [c for d in load_documents(corpus_dir) for c in chunk_document(d, size, overlap)]
        if not chunks:
            raise RuntimeError(f"No documents found in {corpus_dir}")
        fp = _corpus_fingerprint(chunks, embedder.name, {"size": size, "overlap": overlap})
        manifest, emb_file = index_dir / "manifest.json", index_dir / "embeddings.npy"
        matrix = None
        if manifest.exists() and emb_file.exists():
            if json.loads(manifest.read_text()).get("fingerprint") == fp:
                matrix = np.load(emb_file)
        if matrix is None:
            matrix = embedder.embed([c.embed_text for c in chunks])
            if persist:
                try:
                    index_dir.mkdir(parents=True, exist_ok=True)
                    np.save(emb_file, matrix)
                    (index_dir / "chunks.json").write_text(json.dumps([asdict(c) for c in chunks]), encoding="utf-8")
                    manifest.write_text(json.dumps({"fingerprint": fp, "embedder": embedder.name,
                                                    "chunks": len(chunks), "format": INDEX_FORMAT}), encoding="utf-8")
                except OSError:        # read-only filesystem: serve from memory, rebuild on next start
                    logging.getLogger(__name__).warning("could not persist index to %s", index_dir)
        return cls(chunks, matrix, embedder,
                   backend=cfg.get("retrieval.vector_backend", "numpy"), rrf_k=cfg.get("retrieval.rrf_k", 60),
                   candidate_k=cfg.get("retrieval.candidate_k", 20),
                   dense_weight=cfg.get("retrieval.dense_weight", 1.0), bm25_weight=cfg.get("retrieval.bm25_weight", 1.0),
                   min_dense=cfg.get("retrieval.min_dense_score", 0.30), min_bm25=cfg.get("retrieval.min_bm25_score", 3.0))

    # ---- search ---------------------------------------------------------------
    def search(self, query: str, k: int = 4, lang: str | None = None) -> list[Hit]:
        if not query.strip():
            return []
        q = self.embedder.embed([query])[0]
        dense = dict(self.index.search(q, self.candidate_k))
        bm = self.bm25.scores(query)
        bm_ranked = sorted(range(len(bm)), key=lambda i: -bm[i])[: self.candidate_k]
        bm_ranked = [i for i in bm_ranked if bm[i] > 0]
        dense_ranked = sorted(dense, key=lambda i: -dense[i])

        fused: dict[int, float] = {}
        for rank, i in enumerate(dense_ranked):
            fused[i] = fused.get(i, 0.0) + self.wd / (self.rrf_k + rank + 1)
        for rank, i in enumerate(bm_ranked):
            fused[i] = fused.get(i, 0.0) + self.wb / (self.rrf_k + rank + 1)

        hits = []
        for i, score in sorted(fused.items(), key=lambda kv: -kv[1]):
            d, b = dense.get(i, float(self._matrix[i] @ q)), bm[i]
            if d < self.min_dense and b < self.min_bm25:
                continue                     # neither signal is convincing -> not relevant
            if lang and self.chunks[i].lang != lang and d < self.min_dense * 1.5:
                continue
            hits.append(Hit(self.chunks[i], score, d, b))
        if self.reranker and hits:
            hits = self.reranker(query, hits)
        return hits[:k]
