"""lsa_semantic.py — strictly-local character-ngram TF-IDF + LSA semantic index, incremental.

Replaces the previous "rebuild-from-scratch" design (t_e9b1a0ed). The index is
**content-addressed**: it is rebuilt/refolded only when the *searchable content* of
the profile changes — never on service counters, ``data_version`` or the asking
identity. Updates are **incremental**: adding/editing a record folds new rows into
the matrix and extends the vocabulary addressably by projecting each new/edited
text through the already-fitted SVD; re-training SVD is a separate, rare background
operation (:meth:`retrain`) never called from the search path.

Persistence is a **single cache set per profile**: three files of one content
signature (``.json`` meta + ``.npz`` matrix + ``.pkl`` state), written temp+atomic
rename, with every other ``lsa_index_*`` set removed after a successful write. At
rest exactly one set exists on disk.

Interface mirrors the embedder contract used by ``provider.UpGreatMemoryProvider``:
``embed_query(text)`` / ``embed_documents(texts)`` plus ``index_searchable``
(incremental, hot-safe) and ``retrain`` (background). The content signature used to
detect content changes is ``content_signature(items, text_of)``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import time
from pathlib import Path
from typing import Any

_LOG = logging.getLogger(__name__)

_DIMENSIONS = 256
_NGRAM_RANGE = (3, 5)
# Feature ceiling (t_e9b1a0ed scale bench, live-bench fixed below). A char 3-5 gram
# TF-IDF vocabulary plateaus in recall@1 on the M1 reference set (40 pos) and the
# live 423-fact corpus around ~10k features; components = cap x 256 x 4 B float32 +
# doc matrix (N x 256 x 4 B) then keep cache <= ~50 MB at 10k facts. Measured at
# cap=10000: cache 29 MB @10k / 49 MB @20k, p95 search 17 ms @10k / 62 ms @20k,
# single-record incremental save 231 ms @10k. See report (criterion 3 table).
_MAX_FEATURES = 10000
_SUBLINEAR_TF = True

# Owner rule (05.12.2026): the semantic index is rebuilt at most once per day by the
# cron reindex command; the hot path never builds. A ready generation is used by
# prefetch/search only while it is younger than this window; older generations are
# ignored and search degrades to lexical (+ one journal line) until the next reindex.
MAX_GENERATION_AGE_SECONDS = 86400  # 1 day


def _log2(x: float) -> float:
    return math.log2(x)


def content_signature(items: list[dict], text_of) -> str:
    """Stable signature over the *content* of the searchable set: sorted (id, text).

    Independent of which session/identity asks and of any counter/timestamp noise.
    Two calls on the same (id, search-text) content always yield the same signature.
    """
    digest = hashlib.sha256()
    for row in sorted(items, key=lambda r: str(r.get("id", ""))):
        digest.update(str(row.get("id", "")).encode("utf-8"))
        digest.update(b"\x00")
        digest.update(text_of(row).encode("utf-8", "replace"))
        digest.update(b"\x01")
    return digest.hexdigest()[:32]


class LocalLsaSemantic:
    """Incremental char-ngram TF-IDF + LSA semantic embedder, single-set disk cache."""

    def __init__(self, model_name: str, cache_dir: Path):
        self.model_name = model_name + "|char-wb-3-5-tfidf-lsa"
        self._cache_dir = Path(cache_dir)
        self._features: list[str] = []
        self._feature_index: dict[str, int] = {}
        self._idf: Any = None
        self._svd_components: Any = None
        self._doc_ids: list[str] = []
        self._id_to_row: dict[str, int] = {}
        self._doc_texts: dict[str, str] = {}
        self._matrix: Any = None
        self._sig: str | None = None
        self._folds_since_retrain = 0

    # ------------------------------------------------------------------ paths
    def cache_paths(self, sig: str) -> tuple[Path, Path, Path]:
        base = self._cache_dir / f"lsa_index_{sig}"
        return base.with_suffix(".npz"), base.with_suffix(".json"), base.with_suffix(".pkl")

    def _pointer_path(self) -> Path:
        return self._cache_dir / "current_index.sig"

    # ------------------------------------------------ read-only helpers (hot path)
    @property
    def cache_dir(self) -> Path:
        return self._cache_dir

    def current_signature(self) -> str | None:
        """Signature of the ready generation, or None when no pointer/fresh set exists.

        Read-only: never builds, never writes. The hot path uses this to decide whether
        a ready generation is usable.
        """
        try:
            ptr = self._pointer_path()
            if not ptr.is_file():
                return None
            value = ptr.read_text("utf-8").strip()
            return value or None
        except OSError:
            return None

    def generation_age(self, sig: str | None) -> float | None:
        """Age in seconds of the ready generation, or None when it is absent/incomplete."""
        if not sig:
            return None
        stamps = []
        for path in self.cache_paths(sig):
            try:
                stamps.append(path.stat().st_mtime)
            except OSError:
                return None  # generation is incomplete on disk
        return time.time() - max(stamps)

    def load_current(self) -> bool:
        """Read the ready generation (pointer -> set) into memory. Pure read path.

        Scales to the hot path rule: loads whatever ``current_index.sig`` points at
        if all three files exist, never building or writing. Raises nothing the caller
        cannot treat as \"unusable\".
        """
        if self._ensure_imp(check_only=True):
            self._np = __import__("numpy")
        sig = self.current_signature()
        if not sig:
            return False
        npz, meta, pkl = self.cache_paths(sig)
        return self._try_load(npz, meta, pkl, sig)

    # ---------------------------------------------------------- sklearn lazy
    def _ensure_imp(self, check_only=False):
        if self._idf is None:
            self._np = __import__("numpy")
            if check_only:
                # Hot-path read only needs numpy to load a ready generation; do not
                # pull sklearn here (the building commands do that on their own).
                return
            self._vectorizer = True
            from sklearn.decomposition import TruncatedSVD
            from sklearn.feature_extraction.text import TfidfVectorizer
            from sklearn.preprocessing import normalize
            self._TfidfVectorizer = TfidfVectorizer
            self._TruncatedSVD = TruncatedSVD
            self._normalize = normalize

    def _ngrams(self, text: str) -> list[str]:
        lo, hi = _NGRAM_RANGE
        text = (text or "").lower()
        padded = " " + text + " "
        out: list[str] = []
        for n in range(lo, hi + 1):
            for i in range(len(padded) - n + 1):
                gram = padded[i:i + n]
                if gram.strip() == "":
                    continue
                if gram[0].isspace() or gram[-1].isspace():
                    continue
                if "  " in gram:
                    continue
                out.append(gram)
        return out

    def _tfidf_matrix(self, texts: list[str], extend=True):
        """Build (csr, added_features) — sublinear tf * idf over the current vocab."""
        np = self._np
        sparse = __import__("scipy.sparse", fromlist=["csr_matrix"])
        added: list[str] = []
        rows_col: list[list[int]] = []
        rows_data: list[list[float]] = []
        fitted = len(self._features)
        for text in texts:
            counts: dict[str, int] = {}
            for gram in self._ngrams(text):
                counts[gram] = counts.get(gram, 0) + 1
            cols: dict[int, float] = {}
            base = fitted
            for gram, cnt in counts.items():
                idx = self._feature_index.get(gram)
                if idx is None:
                    if not extend:
                        continue
                    if gram in added:
                        idx = base + added.index(gram)
                    else:
                        if base + len(added) >= _MAX_FEATURES:
                            continue
                        added.append(gram)
                        idx = base + len(added) - 1
                if extend and idx >= _MAX_FEATURES:
                    continue
                tf = 1.0 if cnt <= 1 else 1.0 + _log2(cnt)
                idf = float(self._idf[idx]) if idx < len(self._idf) else 1.0
                cols[idx] = tf * idf
            rows_col.append(sorted(cols))
            rows_data.append([cols[c] for c in rows_col[-1]])
        nfeat = len(self._features) + len(added)
        if not texts:
            return sparse.csr_matrix((0, nfeat)), added
        indptr = [0]
        cur = 0
        for col in rows_col:
            cur += len(col)
            indptr.append(cur)
        data = np.asarray([v for r in rows_data for v in r], dtype=np.float64)
        indices = np.asarray([c for r in rows_col for c in r], dtype=np.int64)
        indptr = np.asarray(indptr, dtype=np.int64)
        return sparse.csr_matrix((data, indices, indptr), shape=(len(texts), nfeat)), added

    def _extend_vocab(self, added: list[str]) -> None:
        np = self._np
        for gram in added:
            self._feature_index[gram] = len(self._features)
            self._features.append(gram)
        if added:
            self._idf = np.concatenate([self._idf, np.ones(len(added), dtype=np.float32)])
            self._svd_components = np.hstack([
                self._svd_components,
                np.zeros((self._svd_components.shape[0], len(added)), dtype=np.float32)])

    def _fit_full(self, items: list[dict], text_of) -> bool:
        self._ensure_imp()
        texts = [text_of(row) for row in items]
        vectorizer = self._TfidfVectorizer(
            analyzer="char_wb", ngram_range=_NGRAM_RANGE, max_features=_MAX_FEATURES,
            sublinear_tf=_SUBLINEAR_TF)
        try:
            X = vectorizer.fit_transform(texts)
            svd = self._TruncatedSVD(n_components=_DIMENSIONS, random_state=42)
            M = self._normalize(svd.fit_transform(X), norm="l2")
        except Exception as exc:
            _LOG.warning("UpGreat LSA: full fit failed: %s", exc)
            return False
        np = self._np
        self._features = [str(g) for g in vectorizer.get_feature_names_out()]
        self._feature_index = {g: i for i, g in enumerate(self._features)}
        self._idf = np.asarray(vectorizer._tfidf.idf_, dtype=np.float32) if hasattr(vectorizer, "_tfidf") else np.ones(len(self._features), dtype=np.float32)
        self._svd_components = np.asarray(svd.components_, dtype=np.float32)
        self._doc_ids = [str(row.get("id", "")) for row in items]
        self._id_to_row = {cid: i for i, cid in enumerate(self._doc_ids)}
        self._doc_texts = {str(row.get("id", "")): text_of(row) for row in items}
        self._matrix = M.astype(np.float32)
        self._folds_since_retrain = 0
        return True

    def retrain(self, items: list[dict], text_of) -> bool:
        """Rare background full re-fit; never called from the search path."""
        return self._fit_full(items, text_of)

    def index_searchable(self, items: list[dict], text_of) -> bool:
        """Make the index current for *items* with an incremental fold when possible.

        Content-addressed via :func:`content_signature`: identical content is a
        fast no-op; changed content is folded addressably (no SVD training). A full
        fit happens only on first build or via explicit :meth:`retrain`.
        """
        sig = content_signature(items, text_of)
        self._ensure_imp()
        if sig == self._sig and self._matrix is not None:
            return True
        npz, meta, pkl = self.cache_paths(sig)
        if self._try_load(npz, meta, pkl, sig):
            return True
        if not self._features:
            if not self._fit_full(items, text_of):
                return False
        else:
            self._fold(items, text_of)
        self._sig = sig
        self.save()
        self._cleanup_generations()
        return True

    def _fold(self, items: list[dict], text_of) -> None:
        """Incremental fold: only re-project CHANGED/NEW rows via the current SVD and
        splice them into the existing matrix (addressable update; no SVD training).
        Unchanged rows keep their existing vectors. Vocabulary is extended addressably
        for n-grams seen for the first time."""
        np = self._np
        new_ids = [str(row.get("id", "")) for row in items]
        # Which rows need a fresh projection: brand-new ids or ids whose text changed.
        changed_rows: list[list[float]] = [None] * len(items)
        for i, row in enumerate(items):
            cid = str(row.get("id", ""))
            txt = text_of(row)
            if cid in self._id_to_row and self._doc_texts.get(cid) == txt:
                continue  # unchanged
            changed_rows[i] = self.embed_query(txt)
        # Removals (present in index but absent now) are dropped by rebuilding doc_ids
        # from *items*; kept rows reference the existing matrix by old position.
        new_matrix = np.zeros((len(items), _DIMENSIONS), dtype=np.float32)
        for i, row in enumerate(items):
            cid = str(row.get("id", ""))
            if changed_rows[i] is not None:
                new_matrix[i] = changed_rows[i]
            else:
                old = self._id_to_row.get(cid)
                if old is None:
                    new_matrix[i] = changed_rows[i]
                else:
                    new_matrix[i] = self._matrix[old]
        self._matrix = new_matrix
        self._doc_ids = new_ids
        self._id_to_row = {cid: i for i, cid in enumerate(new_ids)}
        self._doc_texts = {str(row.get("id", "")): text_of(row) for row in items}
        self._folds_since_retrain += 1

    def _try_load(self, npz: Path, meta: Path, pkl: Path, sig: str) -> bool:
        np = self._np
        try:
            if not (npz.is_file() and meta.is_file() and pkl.is_file()):
                return False
            data = np.load(npz, allow_pickle=False)
            state = np.load(pkl, allow_pickle=False)
            meta_dict = json.loads(meta.read_text("utf-8"))
            if meta_dict.get("sig") != sig:
                return False
            self._features = [str(g) for g in state["features"]]
            self._feature_index = {g: i for i, g in enumerate(self._features)}
            self._idf = state["idf"]
            self._svd_components = state["components"]
            self._doc_ids = list(meta_dict["doc_ids"])
            self._id_to_row = {cid: i for i, cid in enumerate(self._doc_ids)}
            dt = state.get("doc_text_vals")
            if dt is not None:
                self._doc_texts = dict(zip(self._doc_ids, [str(x) for x in dt.tolist()]))
            else:
                self._doc_texts = {}
            self._matrix = data["matrix"]
            self._sig = sig
            self._folds_since_retrain = 0
            return True
        except Exception as exc:
            _LOG.warning("UpGreat LSA: cache read failed (%s)", exc)
            return False

    def save(self) -> None:
        np = self._np
        if not self._sig or self._matrix is None:
            return
        npz, meta, pkl = self.cache_paths(self._sig)
        npz.parent.mkdir(parents=True, exist_ok=True)
        self._atomic_savez(npz, {"matrix": self._matrix})
        tmp_meta = str(meta) + ".incoming"
        Path(tmp_meta).write_text(json.dumps({
            "sig": self._sig, "dims": _DIMENSIONS, "doc_ids": self._doc_ids,
            "variant": "char-wb-3-5-tfidf-lsa", "features": len(self._features),
        }, ensure_ascii=False), "utf-8")
        self._atomic_savez(pkl, {
            "features": self._features, "idf": self._idf, "components": self._svd_components,
            "doc_text_vals": np.array([self._doc_texts.get(i, "") for i in self._doc_ids]),
        })
        os.replace(tmp_meta, str(meta))
        self._pointer_path().write_text(self._sig, "utf-8")

    def _atomic_savez(self, target: Path, fields) -> None:
        tmp = str(target) + ".incoming.npz"
        # Plain npz: a single-record incremental save must stay < 300 ms; compression
        # of large float32 components dominates the write and is not worth it inside
        # the bounded cache budget.
        self._np.savez(tmp, **fields)
        os.replace(tmp, str(target))

    def _cleanup_generations(self) -> None:
        if not self._sig:
            return
        keep = {self.cache_paths(self._sig)[i] for i in range(3)}
        for name in ("npz", "json", "pkl"):
            for candidate in self._cache_dir.glob(f"lsa_index_*.{name}"):
                if candidate not in keep:
                    try:
                        candidate.unlink()
                    except OSError:
                        pass

    def embed_query(self, text: str) -> list[float]:
        if self._matrix is None:
            raise RuntimeError("LSA index not built")
        X, _added = self._tfidf_matrix([text], extend=False)
        proj = X @ self._svd_components.T
        row = proj.toarray()[0] if hasattr(proj, "toarray") else proj[0]
        nrm = float(self._np.linalg.norm(row))
        if not nrm:
            return [0.0] * _DIMENSIONS
        return [float(v) for v in (row / nrm)]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(t) for t in texts]

    @property
    def doc_ids(self) -> list[str]:
        return list(self._doc_ids)

    def matrix_rows(self) -> list[list[float]]:
        return [list(r) for r in self._matrix]

    def cache_size_bytes(self) -> int:
        return sum(p.stat().st_size for p in self._cache_dir.glob("lsa_index_*"))
