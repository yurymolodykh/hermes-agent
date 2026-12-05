"""lsa_semantic.py — strictly-local character-ngram TF-IDF + LSA semantic index.

Implements the same local semantic scheme as the techcontest knowledge base
(retrieval_profiles.json ``local-corpus-char-ngram-tfidf-lsa``: char_wb 3-5 grams,
TF-IDF, TruncatedSVD 256 dims, L2-normalized, ``external_model: false``) so a
memory profile gets meaning-aware recall with **no model download and no network**.

The fitted vectorizer + document projection are cached to disk next to the memory
DB and rebuilt only when the set of searchable items changes. On any failure the
index degrades gracefully (caller falls back to lexical-only).

Interface mirrors the expected ``embedder`` contract used by ``provider.UpGreatMemoryProvider``:
``embed_query(text) -> list[float]`` and ``embed_documents(texts) -> list[list[float]]``.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

_LOG = logging.getLogger(__name__)

_DIMENSIONS = 256
_NGRAM_RANGE = (3, 5)
_MAX_FEATURES = 50000


class LocalLsaSemantic:
    """Character-biword TF-IDF + LSA semantic embedder, disk-cached, fully offline."""

    def __init__(self, model_name: str, cache_dir: Path):
        import numpy as np
        from sklearn.decomposition import TruncatedSVD
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.preprocessing import normalize

        self.model_name = model_name + "|char-wb-3-5-tfidf-lsa-256"
        self._np = np
        self._cache_dir = Path(cache_dir)
        self._vectorizer: TfidfVectorizer | None = None
        self._svd: TruncatedSVD | None = None
        self._doc_ids: list[str] = []
        self._id_to_row: dict[str, int] = {}
        self._matrix: Any = None  # L2-normalized (n_docs, 256) float32
        self._TfidfVectorizer = TfidfVectorizer
        self._TruncatedSVD = TruncatedSVD
        self._normalize = normalize

    # --- index building / caching -------------------------------------------
    def _signature(self, items: list[dict], text_of) -> str:
        digest = hashlib.sha256()
        digest.update(str(len(items)).encode())
        for row in items:
            digest.update(row["id"].encode("utf-8"))
            digest.update(b"\x00")
            digest.update(text_of(row).encode("utf-8", "replace"))
            digest.update(b"\x01")
        return digest.hexdigest()[:32]

    def cache_paths(self, sig: str) -> tuple[Path, Path, Path]:
        base = self._cache_dir / f"lsa_index_{sig}"
        return base.with_suffix(".npz"), base.with_suffix(".json"), base.with_suffix(".pkl")

    def _save_model(self, pkl_path: Path, vectorizer, svd, sig: str) -> None:
        import pickle
        with pkl_path.open("wb") as fh:
            pickle.dump({"sig": sig, "vectorizer": vectorizer, "svd": svd}, fh)

    def _load_model(self, pkl_path: Path, sig: str):
        import pickle
        with pkl_path.open("rb") as fh:
            obj = pickle.load(fh)
        if obj.get("sig") != sig:
            return None, None
        return obj["vectorizer"], obj["svd"]

    def build(self, items: list[dict], text_of) -> bool:
        """Fit (or load from cache) the LSA index for *items*. Returns True if ready."""
        np = self._np
        texts = [text_of(row) for row in items]
        sig = self._signature(items, text_of)
        npz_path, meta_path, pkl_path = self.cache_paths(sig)
        vectorizer = svd = None
        try:
            if npz_path.is_file() and meta_path.is_file():
                meta = json.loads(meta_path.read_text("utf-8"))
                if meta.get("sig") == sig and meta.get("dims") == _DIMENSIONS:
                    data = np.load(npz_path, allow_pickle=False)
                    self._doc_ids = meta["doc_ids"]
                    self._matrix = data["matrix"]
                    self._id_to_row = {cid: i for i, cid in enumerate(self._doc_ids)}
                    vectorizer, svd = self._load_model(pkl_path, sig)
        except Exception as exc:  # pragma: no cover - defensive cache-read guard
            vectorizer = svd = None
            _LOG.warning("UpGreat LSA: cache read failed (%s); rebuilding", exc)
        if vectorizer is None or svd is None:
            try:
                vectorizer = self._TfidfVectorizer(
                    analyzer="char_wb",
                    ngram_range=_NGRAM_RANGE,
                    max_features=_MAX_FEATURES,
                    sublinear_tf=True,
                )
                X = vectorizer.fit_transform(texts)
                svd = self._TruncatedSVD(n_components=_DIMENSIONS, random_state=42)
                M = self._normalize(svd.fit_transform(X), norm="l2")
                self._doc_ids = [row["id"] for row in items]
                self._id_to_row = {cid: i for i, cid in enumerate(self._doc_ids)}
                self._matrix = M.astype(np.float32)
                npz_path.parent.mkdir(parents=True, exist_ok=True)
                np.savez_compressed(npz_path, matrix=self._matrix)
                meta_path.write_text(json.dumps({
                    "sig": sig, "dims": _DIMENSIONS, "doc_ids": self._doc_ids,
                    "variant": "char-wb-3-5-tfidf-lsa-256",
                }), "utf-8")
                self._save_model(pkl_path, vectorizer, svd, sig)
            except Exception as exc:
                _LOG.warning("UpGreat LSA: build failed: %s", exc)
                return False
        self._vectorizer = vectorizer
        self._svd = svd
        return True

    def embed_query(self, text: str) -> list[float]:
        if self._svd is None or self._vectorizer is None:
            raise RuntimeError("LSA index not built")
        vec = self._normalize(self._svd.transform(self._vectorizer.transform([text]))).astype(self._np.float32)[0]
        return [float(value) for value in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Return L2-normalized LSA vectors for the pre-indexed corpus rows, keyed by order."""
        if self._matrix is None:
            return []
        # Only meaningful for the pre-indexed corpus; returns stored rows.
        rows = []
        for t in texts:
            vec = self.embed_query(t)
            rows.append(vec)
        return rows
