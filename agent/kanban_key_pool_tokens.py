"""Daily per-key token load for the background balancer (ЛЕТОВО-БАЛАНС 3/5).

Why this module exists: the background binder balanced by resolution count
(``weight += 1`` per resolution), and equal weights hid a 1.78x token spread
across the four background keys (live 24.12.2026: weights 1451..1553 — 7%
apart — while 72 h tokens ran 136.5 M..243.2 M). One resolution is a
500-token compression on one key and a 200k-token cached turn on another;
the count was never the quantity the owner wants equal. This module answers
"how many tokens did each background key carry in the last 24 h" from the
usage journal (``session_model_usage``) so the binder can balance on it.

Two sources, in trust order:

* ``ledger``   — rows attributed by ``session_model_usage.key_id`` (written by
  the usage ledger). Counts every call the key served, including traffic no
  binding can see: the unbound rotation and the dedicated aux-compression
  route on key #8 land here, which is exactly why token balancing subsumes
  the special case.
* ``bindings`` — interim estimate for stores whose gateway does not attribute
  yet (no ``key_id`` column, or rows written before the restart): per-session
  sums mapped to keys through the live session→key bindings. Unbound traffic
  is invisible to this view, which is why the ledger wins whenever it has data.

The binder runs on every background resolution, so re-scanning every profile
store per call is not acceptable: answers are cached in-process for
``CACHE_TTL_SECONDS`` (measured 25.12.2026: one scan over all 51 live
state.db files = 0.07 s). Any failure returns ``None`` and the binder keeps
its weight-based behaviour — token balancing may only ever be an upgrade,
never a new way to break key selection.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

#: Balance window: the owner's target is comparable *daily* shares per key.
TOKEN_WINDOW_SECONDS = 24.0 * 3600.0

#: How long one scan answer is reused. The hot path pays at most one scan per
#: window per process; a long-lived gateway refreshes once a minute.
CACHE_TTL_SECONDS = 60.0

#: Read-only connect timeout per store: a locked or slow db is skipped, not
#: waited on — key selection must never block on the journal.
_DB_TIMEOUT_SECONDS = 2.0

_TOKEN_SUM_SQL = (
    "COALESCE(input_tokens,0)+COALESCE(output_tokens,0)+COALESCE(cache_read_tokens,0)"
    "+COALESCE(cache_write_tokens,0)+COALESCE(reasoning_tokens,0)"
)


@dataclass(frozen=True)
class TokenLoad:
    """One answer: tokens per background key over the window, plus provenance."""

    #: tokens per background key id (every requested id present, 0 when unseen)
    key_tokens: dict[int, int]
    #: tokens per session id in the window (rebind cost estimate for one session)
    session_tokens: dict[str, int]
    #: which source produced ``key_tokens``: "ledger" or "bindings"
    source: str
    window_seconds: float = TOKEN_WINDOW_SECONDS


_cache: dict[tuple, tuple[float, Optional[TokenLoad]]] = {}
_cache_lock = threading.Lock()


def reset_token_cache() -> None:
    """Forget cached answers (tests; also useful after a manual ledger repair)."""
    global _cache
    _cache = {}


def route_substr(base_url: str) -> str:
    """Host label identifying pool-endpoint traffic inside ``billing_base_url``.

    Same derivation as ``scripts/keypool_usage_report.py`` (middle label of the
    host, e.g. ``letovo``); keep the two in step or the balancer and the report
    would count different traffic.
    """
    host = urlparse(base_url or "").hostname or ""
    parts = [p for p in host.split(".") if p]
    if len(parts) >= 3:
        return parts[-2]
    return host or "letovo"


def _discover_dbs(root: Path) -> list:
    """Every state.db under the pool's home root (root store + profile stores).

    Anchored to the key-file parent — the same anchor as the pool state file —
    so an instance (or test) with its own key file reads its own journal.
    """
    paths = [root / "state.db"]
    profiles = root / "profiles"
    if profiles.is_dir():
        try:
            for name in sorted(p.name for p in profiles.iterdir()):
                candidate = profiles / name / "state.db"
                if candidate.is_file():
                    paths.append(candidate)
        except OSError:
            pass
    return [p for p in paths if p.is_file()]


def _scan_db(path: Path, route: str, cutoff: float) -> tuple[dict[int, int], dict[str, int]]:
    """One store → (per-key-id sums from attribution, per-session sums).

    Per-session sums cover every pool-route row in the window regardless of
    attribution: the ledger view groups them by ``key_id``, the bindings
    fallback maps them through the binding table instead.
    """
    by_key: dict[int, int] = {}
    by_session: dict[str, int] = {}
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=_DB_TIMEOUT_SECONDS)
    except sqlite3.Error:
        return by_key, by_session
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(session_model_usage)")}
        if not cols:
            return by_key, by_session
        select_kid = "key_id" if "key_id" in cols else "NULL"
        rows = conn.execute(
            f"SELECT session_id, {select_kid} AS kid, COALESCE(SUM({_TOKEN_SUM_SQL}),0) "
            f"FROM session_model_usage "
            f"WHERE billing_base_url LIKE ? AND last_seen >= ? "
            f"GROUP BY session_id, kid",
            (f"%{route}%", cutoff),
        ).fetchall()
        for session_id, kid, tokens in rows:
            tokens = int(tokens or 0)
            if isinstance(kid, int) and kid > 0:
                by_key[kid] = by_key.get(kid, 0) + tokens
            if session_id:
                by_session[session_id] = by_session.get(session_id, 0) + tokens
    except sqlite3.Error:
        return by_key, by_session
    finally:
        conn.close()
    return by_key, by_session


def _scan(cfg: Any, bindings: Optional[dict[str, Any]], ids: tuple[int, ...], route: str,
          now: float) -> Optional[TokenLoad]:
    from agent.kanban_key_pool import key_pool_path

    cutoff = now - TOKEN_WINDOW_SECONDS
    root = key_pool_path().parent
    ledger: dict[int, int] = {}
    sessions: dict[str, int] = {}
    for db in _discover_dbs(root):
        by_key, by_session = _scan_db(db, route, cutoff)
        for kid, tokens in by_key.items():
            ledger[kid] = ledger.get(kid, 0) + tokens
        for sid, tokens in by_session.items():
            sessions[sid] = sessions.get(sid, 0) + tokens
    idset = set(ids)
    if any(tokens for kid, tokens in ledger.items() if kid in idset):
        return TokenLoad(
            key_tokens={kid: int(ledger.get(kid, 0)) for kid in ids},
            session_tokens=sessions,
            source="ledger",
        )
    # No attribution yet: estimate through the bindings (interim until the
    # gateway restart makes key_id real — see the module docstring). A caller
    # with no bindings to offer (card keys) has no estimate: ``None``.
    key_tokens = {kid: 0 for kid in ids}
    seen = False
    for session_id, entry in (bindings or {}).items():
        kid = entry.get("key_id")
        tokens = sessions.get(str(session_id), 0)
        if kid in key_tokens and tokens:
            key_tokens[kid] += tokens
            seen = True
    if not seen:
        return None
    return TokenLoad(key_tokens=key_tokens, session_tokens=sessions, source="bindings")


def token_load(
    cfg: Any,
    bindings: Optional[dict[str, Any]],
    *,
    now: Optional[float] = None,
    key_ids: Optional[tuple[int, ...]] = None,
) -> Optional[TokenLoad]:
    """Tokens each pooled key carried in the last 24 h, or ``None``.

    ``None`` (no journal data, unreadable stores, any plumbing failure) tells
    the caller to keep balancing by weight. Cached per (key set, route) for
    ``CACHE_TTL_SECONDS``; a concurrent refresh returns the previous (possibly
    stale) answer rather than stacking scans on the same hot path.

    ``key_ids`` widens the answer beyond the background group (ЛЕТОВО-БАЛАНС
    4/5 asks the same question for the card keys, where the caller has no
    bindings to offer and passes ``bindings=None`` — ledger source only).
    """
    try:
        ids = tuple(sorted(key_ids if key_ids is not None else cfg.background_key_ids))
        if not ids:
            return None
        route = route_substr(cfg.base_url)
        cache_key = (ids, route)
        stamp = time.time() if now is None else float(now)
        hit = _cache.get(cache_key)
        if hit is not None and stamp - hit[0] < CACHE_TTL_SECONDS:
            return hit[1]
        if not _cache_lock.acquire(blocking=False):
            return hit[1] if hit is not None else None
        try:
            load = _scan(cfg, bindings, ids, route, stamp)
            _cache[cache_key] = (stamp, load)
            return load
        finally:
            _cache_lock.release()
    except Exception:  # pragma: no cover — balancing degrades to weight, never breaks
        logger.debug("background token load unavailable; balancing by weight", exc_info=True)
        return None
