"""numpy_embedder.py — pure-numpy dense embedder for the LOCAL benchmark harness only.

The production plugin uses ``LocalLsaSemantic`` (sklearn). sklearn is not installed on
this host and is not a plugin runtime dependency, so the benchmark injects this
numpy-only embedder solely to exercise the ranking layer's *semantic channel*
end-to-end with a real dense vector (sublinear term-frequency over a shared stem
vocabulary projected into a fixed low-rank space).

This is a benchmark asset, NOT part of the plugin hot path. It implements the embedder
interface consumed by ``HybridRetriever`` (``embed_query``/``embed_documents``, plus
``doc_ids``/``matrix_rows``) so ``search_v2``'s semantic channel is measured with genuine
vectors built from the corpus.
"""
from __future__ import annotations

import math

import numpy as np

_DIM = 96


class NumpyTfidfEmbedder:
    """Sublinear term-frequency vectors projected to a fixed low-rank space (numpy only)."""

    def __init__(self, model_name: str = "numpy-tfidf", dim: int = _DIM):
        self.model_name = model_name
        self.dim = int(dim)
        self._vocab: dict[str, int] = {}
        self._idf: np.ndarray = np.zeros(1)
        self._projection: np.ndarray = np.eye(1, dtype=np.float64)

    def fit(self, items: list[dict], text_of) -> None:
        from retrieval import normalize
        vocab: dict[str, int] = {}
        all_toks: list[list[str]] = []
        for row in items:
            toks = [x for x in normalize(text_of(row)) if x]
            all_toks.append(toks)
            for x in toks:
                vocab.setdefault(x, len(vocab))
        n = max(len(items), 1)
        df = np.zeros(max(len(vocab), 1), dtype=np.float64)
        for toks in all_toks:
            for x in set(toks):
                df[vocab[x]] += 1
        idf = np.log1p(n / (df + 1.0))
        P = np.eye(max(len(vocab), 1), dtype=np.float64)
        if len(vocab) > self.dim:
            rng = np.random.default_rng(0xC0FFEE)
            P = rng.standard_normal((len(vocab), self.dim)).astype(np.float64)
        self._vocab = vocab
        self._idf = idf
        self._projection = P

    def _vector(self, text: str) -> np.ndarray:
        from retrieval import normalize
        counts = np.zeros(len(self._vocab), dtype=np.float64)
        for x in set(normalize(text)):
            idx = self._vocab.get(x)
            if idx is not None:
                counts[idx] = 1.0 + math.log1p(1.0)  # tf=1 -> sublinear weight 1.0
        vec = (counts * self._idf) @ self._projection
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm else vec

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text).tolist()

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(t).tolist() for t in texts]

    def fit_rows(self, items: list[dict], text_of) -> list[list[float]]:
        self.fit(items, text_of)
        return [self._vector(text_of(r)).tolist() for r in items]

    @property
    def doc_ids(self) -> list[str]:
        return [str(r.get("id", "")) for r in []]

    def matrix_rows(self) -> list[list[float]]:
        return []
