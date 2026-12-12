"""Vector indexes (exact cosine/inner-product on L2-normalised vectors)."""
from __future__ import annotations

import numpy as np


class NumpyIndex:
    backend = "numpy"

    def __init__(self, matrix: np.ndarray):
        self.m = np.ascontiguousarray(matrix, dtype=np.float32)

    def search(self, q: np.ndarray, k: int) -> list[tuple[int, float]]:
        if len(self.m) == 0:
            return []
        scores = self.m @ q.astype(np.float32)
        k = min(k, len(scores))
        top = np.argpartition(-scores, k - 1)[:k]
        top = top[np.argsort(-scores[top])]
        return [(int(i), float(scores[i])) for i in top]


class FaissIndex:
    """Same contract as NumpyIndex; needs `faiss-cpu`. Not exercised in CI (numpy is the default)."""
    backend = "faiss"

    def __init__(self, matrix: np.ndarray):
        import faiss
        self._index = faiss.IndexFlatIP(matrix.shape[1])
        self._index.add(np.ascontiguousarray(matrix, dtype=np.float32))
        self._n = matrix.shape[0]

    def search(self, q: np.ndarray, k: int) -> list[tuple[int, float]]:
        if not self._n:
            return []
        scores, ids = self._index.search(q.astype(np.float32).reshape(1, -1), min(k, self._n))
        return [(int(i), float(s)) for i, s in zip(ids[0], scores[0]) if i >= 0]


def make_index(backend: str, matrix: np.ndarray):
    if backend == "faiss":
        return FaissIndex(matrix)
    if backend == "numpy":
        return NumpyIndex(matrix)
    raise ValueError(f"unknown vector backend {backend!r}")
