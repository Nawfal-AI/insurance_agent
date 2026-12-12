from __future__ import annotations

import hashlib
import re

import numpy as np

_TOKEN = re.compile(r"\w+", re.UNICODE)


class HashingEmbedder:
    """Deterministic, dependency-free lexical embedder (word + char-trigram feature hashing).
    Used for CI/offline tests. It is NOT cross-lingual and is weaker than a trained model."""

    def __init__(self, dim: int = 768):
        self.dim = dim
        self.name = f"hashing-{dim}"

    def _features(self, text: str):
        for w in _TOKEN.findall(text.lower()):
            yield "w:" + w, 1.0
            padded = f"#{w}#"
            for i in range(len(padded) - 2):
                yield "c:" + padded[i:i + 3], 0.5

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for r, t in enumerate(texts):
            for feat, weight in self._features(t):
                h = int.from_bytes(hashlib.blake2b(feat.encode(), digest_size=8).digest(), "little")
                out[r, h % self.dim] += weight if (h >> 63) & 1 else -weight
        norms = np.linalg.norm(out, axis=1, keepdims=True)
        return out / np.maximum(norms, 1e-9)


class SentenceTransformerEmbedder:
    def __init__(self, model: str):
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise RuntimeError("pip install sentence-transformers (or set EMBEDDER_KIND=hashing)") from exc
        self.name = model
        self._m = SentenceTransformer(model)
        self.dim = self._m.get_sentence_embedding_dimension()

    def embed(self, texts: list[str]) -> np.ndarray:
        return np.asarray(self._m.encode(texts, normalize_embeddings=True, show_progress_bar=False),
                          dtype=np.float32)


def make_embedder(cfg):
    kind = cfg.get("retrieval.embedder.kind", "sentence_transformers")
    if kind == "hashing":
        return HashingEmbedder(cfg.get("retrieval.embedder.hashing_dim", 768))
    if kind == "sentence_transformers":
        return SentenceTransformerEmbedder(cfg.get("retrieval.embedder.model"))
    raise ValueError(f"unknown embedder kind {kind!r}")
