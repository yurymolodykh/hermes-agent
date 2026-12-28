from __future__ import annotations

import math
import re
import unicodedata
from typing import Any


_RU_EN_STOP = {
    "что", "как", "какой", "какая", "какие", "какого", "это", "для", "про", "при", "или", "его", "ее", "мои", "мне", "мой", "ли",
    "в", "во", "на", "по", "к", "ко", "от", "до", "из", "у", "о", "об", "а", "и", "но", "не", "нет", "если", "этой", "этот", "является",
    "the", "what", "how", "which", "for", "and", "with", "about", "from",
}
_RU_SUFFIXES = tuple(sorted({
    "иями", "ями", "ами", "ого", "ему", "ому", "ыми", "ими", "ей", "ой", "ий", "ый", "ая", "яя", "ое", "ее",
    "ать", "ять", "ить", "еть", "уть", "ться", "ся", "ов", "ев", "ам", "ям", "ах", "ях", "ом", "ем", "ую", "юю",
    "ы", "и", "а", "я", "у", "ю", "е", "о",
}, key=len, reverse=True))

# Entity/identifier extraction: filenames (ext), profile-like tokens, version/numbers,
# uppercased handles, latin runs (id/codes), paths. Used only for the entity channel.
_ENTITY_RE = re.compile(
    r"(?<!\w)(?:[A-ZА-ЯЁa-zа-яё_][\w._-]{1,64}\."
    r"[A-Za-z0-9]{1,8}|[A-ZА-ЯЁ0-9][A-ZА-ЯЁ0-9_-]{1,}|"
    r"(?<!\d)\d{2,}|[A-Za-z]{2,})"
)

_RRF_K = 60
_BM25_K1 = 1.2
_BM25_B = 0.75


def _stem(token: str) -> str:
    if not re.search("[а-я]", token) or len(token) < 5:
        return token
    for suffix in _RU_SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 4:
            return token[:-len(suffix)]
    return token


def normalize(text: str) -> list[str]:
    value = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    tokens = [t for t in re.findall(r"[^\W_]+", value, flags=re.UNICODE) if len(t) >= 2 and t not in _RU_EN_STOP]
    return [_stem(t) for t in tokens]


# E6 (entity_lookup): hyphenated identifiers (планёрка-К, Вега-9, коробка-Д, ТВ-40)
# that the baseline regex misses because it requires 2+ digits or an uppercase run.
_ENTITY_HYPHEN_RE = re.compile(
    r"(?<![\w-])[A-Za-zА-Яа-яЁё0-9]+(?:-[A-Za-zА-Яа-яЁё0-9]+)+(?![\w-])"
)


def _extract_entities(text: str) -> set[str]:
    """Identifier-like tokens: file names/extensions, profile names, numbers, handles.

    Casefolded (translit/latin run) + exact-case tokens so an identifier still matches
    when the query spells the same handle with different case or a latin/cyrillic case.
    """
    value = unicodedata.normalize("NFKC", str(text))
    found = set()
    for m in _ENTITY_RE.finditer(value):
        token = m.group(0)
        found.add(token.casefold())
        found.add(token)
    return found


def _extract_entities_v2(text: str) -> set[str]:
    """E6 entity extraction: baseline tokens + hyphenated identifiers (Вега-9, планёрка-К).

    Enabled only with the ``entity_lookup`` flag; with the flag off the baseline
    ``_extract_entities`` is used and behaviour is unchanged.
    """
    found = _extract_entities(text)
    value = unicodedata.normalize("NFKC", str(text))
    for m in _ENTITY_HYPHEN_RE.finditer(value):
        token = m.group(0)
        found.add(token.casefold())
        found.add(token)
    return found


def _token_sim(a: str, b: str) -> float:
    """Token similarity for the E6 deterministic reranker: 1.0 exact, else the shared
    prefix length (>=4 chars) as a share of the longer token. Zero below 4 chars."""
    if a == b:
        return 1.0
    if len(a) < 4 or len(b) < 4:
        return 0.0
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    if n < 4:
        return 0.0
    return n / max(len(a), len(b))


def _query_coverage(q_terms: list[str], doc_tokens: set[str]) -> float:
    """Fraction of the query's terms found in the document (exact or fuzzy prefix)."""
    if not q_terms or not doc_tokens:
        return 0.0
    total = 0.0
    for term in q_terms:
        total += max((_token_sim(term, d) for d in doc_tokens), default=0.0)
    return total / len(q_terms)


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    den = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / den if den else 0.0


def _mean(vals: list[float]) -> float:
    if not vals:
        return 0.0
    return sum(vals) / len(vals)


def _z_scores(scores: list[float]) -> list[float]:
    if not scores:
        return []
    m = _mean(scores)
    var = sum((v - m) ** 2 for v in scores) / len(scores)
    sd = var ** 0.5
    if sd < 1e-9:
        return [0.0] * len(scores)
    return [(v - m) / sd for v in scores]


class _Bm25Index:
    """Content-addressed BM25 (pure python) built once per item set, reused per query.

    The index is keyed by a content signature of the item set so the hot path never
    rebuilds it between queries (scale-safe to tens of thousands of facts). BM25 uses
    no sklearn; document length normalization and IDF come from the corpus itself.
    """

    def __init__(self) -> None:
        self._sig: Any = None
        self._postings: dict[str, dict[int, int]] = {}  # term -> {doc_idx: tf}
        self._dl: list[int] = []
        self._avgdl = 1.0

    def _ensure(self, sig: Any, items: list[dict], text_of) -> None:
        if sig is not None and sig == self._sig and len(self._dl) == len(items):
            return
        tokens = [normalize(text_of(row)) for row in items]
        self._doc_order = [row["id"] for row in items]
        self._postings = {}
        self._dl = [len(t) for t in tokens]
        self._avgdl = _mean([d for d in self._dl if d]) if self._dl else 1.0
        for doc_idx, toks in enumerate(tokens):
            for term in set(toks):
                tf = toks.count(term)
                self._postings.setdefault(term, {})[doc_idx] = tf
        if not self._avgdl:
            self._avgdl = 1.0
        self._sig = sig

    def scores(self, query: str, items: list[dict]) -> list[float]:
        """Score one query against ``items``. ``count`` is derived from the indexed
        order; results are returned aligned to ``items`` by document id, so the BM25
        index (once built for a content signature) stays valid even if the item
        ordering changes between calls (e.g. a retrieval bumping ``updated_at``)."""
        count = len(items)
        id_to_idx = {doc_id: ord_idx for ord_idx, doc_id in enumerate(self._doc_order)}
        dispatch = [id_to_idx.get(row["id"], -1) for row in items]
        raw = self._scores_by_index(query, count)
        out = [0.0] * count
        for slot, ord_idx in enumerate(dispatch):
            if 0 <= ord_idx < len(raw):
                out[slot] = raw[ord_idx]
        return out

    def _scores_by_index(self, query: str, count: int) -> list[float]:
        q_terms = [t for t in normalize(query)]
        out = [0.0] * count
        if not q_terms:
            return out
        n = count
        idf_terms = {}
        for term in set(q_terms):
            df = len(self._postings.get(term, {}))
            idf_terms[term] = math.log(1.0 + (n - df + 0.5) / (df + 0.5))
        for term in q_terms:
            idf = idf_terms.get(term, 0.0)
            if not idf:
                continue
            for doc_idx, tf in self._postings.get(term, {}).items():
                dl = self._dl[doc_idx] if self._dl else 0
                denom = tf + _BM25_K1 * (1.0 - _BM25_B + _BM25_B * dl / self._avgdl)
                out[doc_idx] += idf * (tf * (_BM25_K1 + 1.0)) / (denom if denom else 1e-9)
        return out


class HybridRetriever:
    """Conservative multi-signal retrieval (BM25 + local dense + entity) with RRF fusion
    and explicit abstention.

    Structure (semantic/BM25/entity signals fused by reciprocal-rank) borrows the
    multi-signal retrieval design of mem0 (Apache-2.0); the implementation is adapted
    to the local provider (zero network). See NOTICE.txt.
    """

    def __init__(
        self,
        embedder: Any | None,
        *,
        lexical_threshold: float = 0.25,
        semantic_threshold: float = 0.72,
        relative_score_floor: float = 0.95,
        version: int = 1,
    ) -> None:
        self.embedder = embedder
        self.lexical_threshold = float(lexical_threshold)
        self.semantic_threshold = float(semantic_threshold)
        self.relative_score_floor = float(relative_score_floor)
        self.version = int(version)
        self._token_cache: dict[str, tuple[str, set[str]]] = {}
        self._matrix_cache_key: tuple | None = None
        self._matrix_cache = None
        self._bm25 = _Bm25Index()
        self._bm25_sig: Any = None
        # E6: derived in-memory entity index (entity -> doc idx set), keyed by content sig.
        self._entity_sig: Any = None
        self._entity_index: dict[str, set[int]] = {}

    def _lexical_score_cached(self, query_tokens: set[str], row: dict) -> float:
        if not query_tokens:
            return 0.0
        text = row.get("search_text", row["canonical_text"])
        cached = self._token_cache.get(row["id"])
        if cached is None or cached[0] != text:
            cached = (text, set(normalize(text)))
            self._token_cache[row["id"]] = cached
        return len(query_tokens & cached[1]) / len(query_tokens) if cached[1] else 0.0

    def _semantic_scores(self, qvec, items: list[dict], vectors: dict[str, list[float]]) -> list[float]:
        if qvec is None:
            return [0.0] * len(items)
        ids = tuple(row["id"] for row in items)
        cache_key = (id(vectors), ids)
        try:
            import numpy as np
            if self._matrix_cache_key != cache_key:
                valid = [vectors.get(mid) for mid in ids]
                if not valid or any(vector is None or len(vector) != len(qvec) for vector in valid):
                    return [_cosine(list(qvec), list(vectors.get(mid) or [])) for mid in ids]
                matrix = np.asarray(valid, dtype=np.float32)
                norms = np.linalg.norm(matrix, axis=1)
                self._matrix_cache = (matrix, norms)
                self._matrix_cache_key = cache_key
            matrix, norms = self._matrix_cache
            query = np.asarray(qvec, dtype=np.float32)
            qnorm = float(np.linalg.norm(query))
            if not qnorm:
                return [0.0] * len(items)
            scores = (matrix @ query) / np.maximum(norms * qnorm, 1e-12)
            return [float(value) for value in scores]
        except (ImportError, ValueError, TypeError):
            return [_cosine(list(qvec), list(vectors.get(mid) or [])) for mid in ids]

    def _entity_scores(self, query: str, items: list[dict], *, extended: bool = False) -> list[float]:
        q_entities = _extract_entities_v2(query) if extended else _extract_entities(query)
        if not q_entities:
            return [0.0] * len(items)
        out = []
        for row in items:
            text = str(row.get("search_text", row["canonical_text"])).casefold()
            hit = 0
            for ent in q_entities:
                folded = ent.casefold()
                if re.search(r"(?<!\w)" + re.escape(folded) + r"(?!\w)", text):
                    hit += 1
            out.append(hit / len(q_entities))
        return out

    def _entity_scores_indexed(
        self, query: str, items: list[dict], sig: Any,
    ) -> list[float]:
        """E6 entity lookup: derived in-memory entity table over ``items``.

        Built once per content signature (same lifecycle as the BM25 index), then a
        query's entities are looked up in O(entities * docs) instead of regex-scanning
        every document. Fallback to the regex scan when the signature is unknown.
        """
        if sig is None:
            return self._entity_scores(query, items, extended=True)
        if self._entity_sig != sig or self._entity_index is None:
            index: dict[str, set[int]] = {}
            for idx, row in enumerate(items):
                text = str(row.get("search_text", row["canonical_text"])).casefold()
                for ent in _extract_entities_v2(text):
                    index.setdefault(ent.casefold(), set()).add(idx)
            self._entity_index = index
            self._entity_sig = sig
        q_entities = _extract_entities_v2(query)
        out = [0.0] * len(items)
        if not q_entities:
            return out
        folded = {e.casefold() for e in q_entities}
        hits: dict[int, int] = {}
        for ent in folded:
            for idx in self._entity_index.get(ent, ()):
                hits[idx] = hits.get(idx, 0) + 1
        for idx, count in hits.items():
            out[idx] = count / len(folded)
        return out

    @staticmethod
    def lexical_score(query: str, content: str) -> float:
        q = set(normalize(query)); c = set(normalize(content))
        if not q or not c:
            return 0.0
        overlap = len(q & c)
        return overlap / len(q)

    # ------------------------------------------------------------------ v1 (legacy)
    def search(
        self,
        query: str,
        items: list[dict],
        *,
        top_k: int = 5,
        max_chars: int = 2500,
        document_vectors: dict[str, list[float]] | None = None,
        semantic_enabled: bool = True,
    ) -> list[dict]:
        if not query.strip() or not items:
            return []
        if not semantic_enabled:
            # Hot-path owner rule: on a stale/missing generation search degrades to
            # lexical, exactly like an absent sklearn embedder (self.embedder is not
            # consulted at all, so nothing is built or embedded).
            qvec = None
        else:
            qvec = self.embedder.embed_query(query) if self.embedder else None
        if self.embedder and semantic_enabled:
            document_vectors = document_vectors or {}
            missing = [i for i in items if i["id"] not in document_vectors]
            generated = self.embedder.embed_documents([i.get("search_text", i["canonical_text"]) for i in missing]) if missing else []
            for row, vector in zip(missing, generated):
                document_vectors[row["id"]] = list(vector)
        else:
            document_vectors = {}
        semantic_scores = self._semantic_scores(qvec, items, document_vectors)
        query_tokens = set(normalize(query))
        identifiers = {value.casefold() for value in re.findall(r"(?<!\w)[A-ZА-ЯЁ0-9][A-ZА-ЯЁ0-9_-]{1,}(?!\w)", query)}
        ranked = []
        for row, semantic in zip(items, semantic_scores):
            lexical = self._lexical_score_cached(query_tokens, row)
            search_text_folded = str(row.get("search_text", row["canonical_text"])).casefold()
            if identifiers and any(re.search(rf"(?<!\w){re.escape(value)}(?!\w)", search_text_folded) for value in identifiers):
                lexical = 1.0
            lexical_ok = lexical >= self.lexical_threshold
            semantic_ok = semantic >= self.semantic_threshold
            if not lexical_ok and not semantic_ok:
                continue
            reason = "hybrid" if lexical_ok and semantic_ok else "semantic" if semantic_ok else "lexical"
            score = max(lexical, semantic) + min(lexical, semantic) * 0.15 + float(row.get("importance", 0.5)) * 0.02
            out = dict(row)
            out.update({"score": round(score, 6), "lexical_score": round(lexical, 6), "semantic_score": round(semantic, 6), "retrieval_reason": reason})
            ranked.append(out)
        ranked.sort(key=lambda r: (-r["score"], r["id"]))
        if ranked:
            floor = ranked[0]["score"] * self.relative_score_floor
            ranked = [row for row in ranked if row["score"] >= floor]
        selected, chars = [], 0
        for row in ranked[: max(int(top_k), 0)]:
            size = len(row["canonical_text"])
            if selected and chars + size > max_chars:
                continue
            if not selected and size > max_chars:
                row = dict(row); row["canonical_text"] = row["canonical_text"][:max_chars]; size = len(row["canonical_text"])
            selected.append(row); chars += size
        return selected

    # ------------------------------------------------------------------ v2
    def search_v2(
        self,
        query: str,
        items: list[dict],
        *,
        top_k: int = 3,
        max_chars: int = 1200,
        document_vectors: dict[str, list[float]] | None = None,
        sig: Any = None,
        abstention_z: float = 1.5,
        absolute_floor: float = 1.0 / 60.0,
        veto_enabled: bool = False,
        veto_threshold: float = 0.35,
        rerank_enabled: bool = False,
        rerank_floor: float = 0.50,
        rerank_margin: float = 0.10,
        rerank_weights: tuple[float, float, float, float] = (1.0, 3.0, 0.6, 1.0),
        recency_enabled: bool = False,
        recency_alpha: float = 0.05,
        recency_tau_days: float = 30.0,
        importance_beta: float = 0.10,
        entity_lookup: bool = False,
        now_ts: float | None = None,
    ) -> list[dict]:
        """Multi-signal retrieval: BM25 + local dense (LSA) + entity matching, fused by
        RRF, cut off by per-query z-score and an abstention rule ("no certainty → return
        nothing"). ``sig`` is a content signature of *items* used to avoid rebuilding the
        BM25 index per query (scale-safe); pass the same value each call for one corpus.

        Neural-model veto (``veto_enabled``): once the fused candidate window is chosen,
        the already-loaded dense model (``self.embedder``) has the final call — if its
        closeness to the *best* candidate (neural cosine queried from ``document_vectors``,
        the ``memory_embeddings`` rows) is below ``veto_threshold`` the layer stays silent.
        A candidate with no stored vector is embedded incrementally on the spot (one
        ``embed_documents`` call for just the missing candidates — never a full rebuild).
        This is the "чужое не подставлять" gate the ranking layer alone cannot separate
        (measured: alien queries ≤0.45, true facts 0.68–0.77; owner 06.12.2026).

        Abstention — main window: a candidate passes only on the measured working point
        ``abstention_z`` (≈1.5). **Owner decision 06.12.2026 (mode б): no weakened
        agreement rule (≥2 channels at a reduced z) and no substitute rule is applied
        for the case of an ABSENT semantic channel — without the semantic index the
        layer is allowed to stay silent (measured recall@3 0.38, false 0/40 on M1)
        rather than fall back to a looser lexical rule.

        One exception is the **degenerate window** (a single candidate, so the z-score is
        statistically undefined): there the only honest gate is an *absolute floor* on the
        fused score (``absolute_floor`` = one channel's rank-0 RRF contribution ≈ 1/60).
        This keeps a genuinely unique fact retrievable and is not a semantic-absence
        substitute. When exactly one live channel is present with several candidates the
        primary ``abstention_z`` threshold already applies (the measured single-channel
        point), so leakage stays at the single-channel working point; a lone confident
        top match still clears the same absolute floor. "No certainty → nothing" when
        none of the above holds.
        """
        if not query.strip() or not items:
            return []
        self._bm25._ensure(sig, items, lambda row: row.get("search_text", row["canonical_text"]))
        self._bm25_sig = sig
        n = len(items)
        # --- per-channel scores over ALL candidates (no threshold pre-filter here). ---
        bm25 = self._bm25.scores(query, items)
        # E6 entity lookup (flag ``entity_lookup``): indexed entity table + hyphenated
        # identifiers; with the flag off the baseline regex scan is used unchanged.
        entity = (
            self._entity_scores_indexed(query, items, sig)
            if entity_lookup
            else self._entity_scores(query, items)
        )
        qvec = self.embedder.embed_query(query) if self.embedder else None
        semantic = self._semantic_scores(qvec, items, document_vectors or {})
        # --- per-channel "retrieved" sets: a channel only surfaces a doc it genuinely
        #     matched (positive score), so RRF is never fed near-zero noise. ---
        sem_max = max(semantic) if semantic else 0.0
        sem_floor = max(self.semantic_threshold, 0.5 * sem_max)
        set_bm25 = {i for i in range(n) if bm25[i] > 1e-9}
        set_ent = {i for i in range(n) if entity[i] > 1e-9}
        set_sem = {i for i in range(n) if semantic[i] >= sem_floor and sem_max > 0.05}
        # --- Reciprocal-Rank Fusion over each channel's retrieved set. ---
        def _ranks(channel: set[int], key) -> list[int]:
            return sorted(channel, key=lambda i: (-key[i], i))
        pool_chan = [
            (set_bm25, bm25), (set_sem, semantic), (set_ent, entity),
        ]
        rrf: dict[int, float] = {}
        n_chans: dict[int, int] = {}
        for channel, key in pool_chan:
            if not channel:
                continue
            for rank, i in enumerate(_ranks(channel, key)):
                rrf[i] = rrf.get(i, 0.0) + 1.0 / (_RRF_K + rank)
                n_chans[i] = n_chans.get(i, 0) + 1
        candidate_idx = sorted(rrf, key=lambda i: (-rrf[i], i))
        if not candidate_idx:
            return []
        # --- E6 deterministic reranker (flag ``rerank_enabled``; off by default →
        #     the baseline z-gate path below runs unchanged, byte-for-byte). ---
        if rerank_enabled:
            return self._rerank_candidates(
                query, items, candidate_idx, rrf, bm25, semantic, entity,
                top_k=top_k, max_chars=max_chars,
                floor=rerank_floor, margin=rerank_margin, weights=rerank_weights,
                recency_enabled=recency_enabled, recency_alpha=recency_alpha,
                recency_tau_days=recency_tau_days, importance_beta=importance_beta,
                now_ts=now_ts,
            )
        # --- Candidate window: z-score the fused scores; abstain below threshold.
        #     Owner decision 06.12.2026 (mode б): a real (non-degenerate) window passes
        #     ONLY on the primary threshold z >= abstention_z — the weakened agreement
        #     escape and any substitute rule for an ABSENT semantic channel are removed,
        #     so without the semantic index the layer stays silent (measured recall@3
        #     0.38, false substitution 0/40 on M1). A degenerate window (a single
        #     candidate → z is undefined) instead uses an absolute floor on the fused
        #     score (≈ one channel's rank-0 RRF share) so a genuine unique fact is still
        #     retrievable — this is not a looseness substitute. ---
        fused = [rrf[i] for i in candidate_idx]
        zlist = _z_scores(fused)
        zmap = dict(zip(candidate_idx, zlist))
        degenerate = len(fused) < 2 or (max(fused) - min(fused)) < 1e-9
        confident = [
            i for i in candidate_idx
            if (rrf[i] >= absolute_floor if degenerate else zmap[i] >= abstention_z)
        ]
        if not confident:
            return []
        # --- Neural-model veto: the already-loaded dense model (query vector + the
        #     stored ``memory_embeddings`` rows) is the final gate. If its closeness to
        #     the BEST candidate is below ``veto_threshold``, the layer stays silent —
        #     "чужое не отдаём". A candidate lacking a stored vector is embedded on the
        #     spot (one embed_documents call for just the missing ones, never a full
        #     rebuild). The caller's ``document_vectors`` dict is never mutated across
        #     calls; a missing vector is resolved through a local scratch copy.
        if veto_enabled and self.embedder is not None:
            qvec = self.embedder.embed_query(query)
            vecmap = document_vectors if document_vectors is not None else {}
            scratch = None
            missing = [i for i in confident if items[i]["id"] not in vecmap]
            if missing:
                texts = [items[i].get("search_text", items[i]["canonical_text"]) for i in missing]
                scratch = dict(vecmap)
                for i, vector in zip(missing, self.embedder.embed_documents(texts)):
                    scratch[items[i]["id"]] = list(vector)
            best_cos = -1.0
            for i in confident:
                mid = items[i]["id"]
                vec = scratch.get(mid) if scratch is not None else vecmap.get(mid)
                best_cos = max(best_cos, _cosine(list(qvec), list(vec or [])))
            if best_cos < float(veto_threshold):
                return []
        rows = []
        for i in confident:
            out = dict(items[i])
            out.update({
                "score": round(rrf[i], 6),
                "bm25_score": round(bm25[i], 6),
                "semantic_score": round(semantic[i], 6),
                "lexical_score": round(bm25[i], 6),
                "entity_score": round(entity[i], 6),
                "z_score": round(zmap[i], 4),
                "retrieval_reason": "hybrid",
            })
            rows.append(out)
        rows.sort(key=lambda r: (-r["score"], r["id"]))
        selected, chars = [], 0
        for row in rows[: max(int(top_k), 0)]:
            size = len(row["canonical_text"])
            if selected and chars + size > max_chars:
                continue
            if not selected and size > max_chars:
                row = dict(row); row["canonical_text"] = row["canonical_text"][:max_chars]; size = len(row["canonical_text"])
            selected.append(row); chars += size
        return selected

    # ------------------------------------------------------------------ E6 reranker
    def _rerank_candidates(
        self,
        query: str,
        items: list[dict],
        candidate_idx: list[int],
        rrf: dict[int, float],
        bm25: list[float],
        semantic: list[float],
        entity: list[float],
        *,
        top_k: int,
        max_chars: int,
        floor: float,
        margin: float,
        weights: tuple[float, float, float, float],
        recency_enabled: bool,
        recency_alpha: float,
        recency_tau_days: float,
        importance_beta: float,
        now_ts: float | None,
    ) -> list[dict]:
        """E6 deterministic re-ranker (single rollback flag).

        Deterministic, no model calls: an explicit weighted sum of the already-computed
        channel signals (RRF share, fuzzy query coverage, cosine, entity match), then a
        two-part acceptance gate — the winner must cover at least ``floor`` of the query
        terms and lead the runner-up by at least ``margin`` (ambiguous → abstain,
        "no certainty → nothing"). Issued rows keep the same coverage band
        ``cov >= floor and cov >= top_cov - margin``. Every number is reproducible from
        the channel arrays; the only optional extras (recency by ``last_recalled_at``,
        importance) are off unless their own flag is set.
        """
        w_rrf, w_cov, w_sem, w_ent = (float(v) for v in weights)
        q_terms = list(dict.fromkeys(normalize(query)))
        now = float(now_ts) if now_ts is not None else None
        if now is None and recency_enabled:
            import time
            now = time.time()
        scored: list[tuple[float, float, int]] = []
        token_cache = self._token_cache
        for i in candidate_idx:
            row = items[i]
            text = row.get("search_text", row["canonical_text"])
            cached = token_cache.get(row["id"])
            if cached is None or cached[0] != text:
                cached = (text, set(normalize(str(text))))
                token_cache[row["id"]] = cached
            cov = _query_coverage(q_terms, cached[1])
            s = w_rrf * (rrf[i] / 0.02) + w_cov * cov + w_sem * float(semantic[i]) + w_ent * float(entity[i])
            if recency_enabled and now is not None:
                s += float(recency_alpha) * self._recency_weight(items[i], now, float(recency_tau_days))
            if recency_enabled and importance_beta:
                s += float(importance_beta) * float(items[i].get("importance", 0.5))
            scored.append((s, cov, i))
        if not scored:
            return []
        scored.sort(key=lambda t: (-t[0], items[t[2]]["id"]))
        top_cov = scored[0][1]
        second_cov = scored[1][1] if len(scored) > 1 else 0.0
        if top_cov < float(floor) or (top_cov - second_cov) < float(margin):
            return []
        band = max(float(floor), top_cov - float(margin))
        accepted = [t for t in scored if t[1] >= band]
        rows = []
        for s, cov, i in accepted[: max(int(top_k), 0)]:
            out = dict(items[i])
            out.update({
                "score": round(s, 6),
                "bm25_score": round(bm25[i], 6),
                "semantic_score": round(semantic[i], 6),
                "lexical_score": round(bm25[i], 6),
                "entity_score": round(entity[i], 6),
                "coverage": round(cov, 6),
                "retrieval_reason": "hybrid",
            })
            rows.append(out)
        selected, chars = [], 0
        for row in rows:
            size = len(row["canonical_text"])
            if selected and chars + size > max_chars:
                continue
            if not selected and size > max_chars:
                row = dict(row)
                row["canonical_text"] = row["canonical_text"][:max_chars]
                size = len(row["canonical_text"])
            selected.append(row)
            chars += size
        return selected

    @staticmethod
    def _recency_weight(row: dict, now_ts: float, tau_days: float) -> float:
        """Exponential freshness in [0, 1] from ``last_recalled_at``/``updated_at``."""
        stamp = row.get("last_recalled_at") or row.get("updated_at") or ""
        try:
            from datetime import datetime, timezone
            dt = datetime.fromisoformat(str(stamp))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            age_days = max(0.0, (now_ts - dt.timestamp()) / 86400.0)
        except (ValueError, TypeError):
            return 0.0
        if tau_days <= 0:
            return 0.0
        import math as _math
        return _math.exp(-age_days / tau_days)
