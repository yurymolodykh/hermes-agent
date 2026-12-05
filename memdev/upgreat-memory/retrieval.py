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


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    den = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / den if den else 0.0


class HybridRetriever:
    """Conservative lexical + local dense retrieval with explicit abstention."""

    def __init__(
        self,
        embedder: Any | None,
        *,
        lexical_threshold: float = 0.25,
        semantic_threshold: float = 0.72,
        relative_score_floor: float = 0.95,
    ):
        self.embedder = embedder
        self.lexical_threshold = float(lexical_threshold)
        self.semantic_threshold = float(semantic_threshold)
        self.relative_score_floor = float(relative_score_floor)
        self._token_cache: dict[str, tuple[str, set[str]]] = {}
        self._matrix_cache_key: tuple | None = None
        self._matrix_cache = None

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

    @staticmethod
    def lexical_score(query: str, content: str) -> float:
        q = set(normalize(query)); c = set(normalize(content))
        if not q or not c:
            return 0.0
        overlap = len(q & c)
        return overlap / len(q)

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
