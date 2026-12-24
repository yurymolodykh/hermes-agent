"""Choosing and pinning the **background** key: one key per session, balanced by load.

Background traffic — interactive chat, Telegram, cron, oneshot, auxiliary —
used to be pinned to a single account (key #1) by construction, so the whole
non-card half of the bill sat on one key (1.97 G tokens in one 24 h window,
45% of the total). The owner's decision is two background keys with a rule
that keeps the prompt cache intact:

* **A key belongs to a session.** 88.6% of the volume is ``cache_read``, and
  that cache lives on the account: switching keys inside a session throws the
  cached prefix away and re-bills the whole context as ``input``. So the first
  resolution pins a key to ``session_id`` and every later resolution returns
  the same one — no rotation inside a session, ever.
* **The pin is chosen by load.** Load is the daily token burn per key from
  the usage journal (:mod:`agent.kanban_key_pool_tokens`, TTL-cached so the
  hot path never re-scans the journal per call); the pin goes to the
  least-burned key, ties break by a persisted round-robin cursor. The
  per-resolution ``weight`` counter stays as the tie-breaker between
  token-equal keys and as the whole metric when the journal cannot answer
  (no ledger rows yet, unreadable store) — the pre-token behaviour.
* **Moving a session is the exception.** Only when the imbalance is real
  (``max - min > skew_ratio * avg``, measured in daily tokens when the
  journal answers, in weight otherwise) *and* the move is cache-cheap: the
  session has been idle longer than ``rebind_idle_seconds`` (its cache is
  cold anyway) or it has been bound longer than ``rebind_hard_seconds``
  (the backstop for a session that never goes quiet).
* **A call with no session rotates the ring.** It has no cache to protect and
  no binding row to balance on, so it takes the next key on the persisted
  ``background_rr_cursor`` ring instead of the least-loaded key: a weight pick
  never grows the weight of the key it picks on this path, so it always returns
  the SAME key and concentrates all session-less traffic on one account
  (ЛЕТОВО-БАЛАНС 2/5).

Split out of ``agent/kanban_key_pool.py``: that facade is over its line
ratchet and this is a self-contained topic. The facade keeps the public names
(``background_key`` / ``apply_card_key``) and re-imports from here.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any
from typing import Dict
from typing import List
from typing import Optional
from typing import Tuple

#: A binding untouched for this long is dropped by ``keypool sweep``: a session
#: that has not resolved a key in a day is over, and keeping its row forever
#: would slowly pull the load metric towards the past instead of the present.
BINDING_TTL_SECONDS = 24 * 3600.0

#: Defaults for the rebind gate (overridable from the key file, validated by
#: ``KeyPoolConfig``: idle ≥ 60, hard ≥ idle, ratio 0…0.5).
DEFAULT_REBIND_IDLE_SECONDS = 900.0
DEFAULT_REBIND_HARD_SECONDS = 21600.0
DEFAULT_SKEW_RATIO = 0.10

#: The three defaults in the shape the key-file parser takes them, so the
#: facade has one source of truth for the numbers and no copy to drift.
THRESHOLD_DEFAULTS = {
    "idle": DEFAULT_REBIND_IDLE_SECONDS,
    "hard": DEFAULT_REBIND_HARD_SECONDS,
    "ratio": DEFAULT_SKEW_RATIO,
}


def _module():
    from agent import kanban_key_pool

    return kanban_key_pool


def _as_int(raw: Any) -> Optional[int]:
    try:
        return None if raw is None else int(raw)
    except (TypeError, ValueError):
        return None


def _token_loads(cfg: Any, bindings: dict[str, dict[str, Any]]) -> Any:
    """Daily per-key token load, or ``None`` when the journal cannot answer.

    Never raises: a missing or broken journal keeps the weight-based
    behaviour that predates token balancing (ЛЕТОВО-БАЛАНС 3/5). The scan is
    TTL-cached inside :mod:`agent.kanban_key_pool_tokens`, so this is cheap
    on every resolution.
    """
    try:
        from agent.kanban_key_pool_tokens import token_load

        return token_load(cfg, bindings)
    except Exception:  # pragma: no cover - the module itself never raises
        logging.getLogger(__name__).debug(
            "background token load failed; balancing by weight", exc_info=True
        )
        return None


def _rotate_unbound(state: dict[str, Any], ids: list[int]) -> int:
    """Hand out the next key on the persisted background ring.

    Shares ``background_rr_cursor`` with the fresh-session picker's tie-break:
    both answer "which background key was handed out last", so the two paths
    continue one ring instead of independently piling onto the same key. A
    cursor naming a key the config no longer has restarts the ring at the
    lowest id.
    """
    cursor = _as_int(state.get("background_rr_cursor"))
    if cursor is None or cursor not in ids:
        chosen = ids[0]
    else:
        chosen = ids[(ids.index(cursor) + 1) % len(ids)]
    state["background_rr_cursor"] = chosen
    return chosen


def binding_for_session(
    cfg: Any, session_id: Optional[str], now: Optional[float] = None
) -> int:
    """Return the key id for ``session_id``, pinning or rebinding as needed.

    Runs one read-modify-write of the state file under the pool's own state
    lock, so two processes starting in the same second cannot both pin the
    same under-loaded key and cannot lose each other's bindings.

    ``session_id is None`` (a caller that has no session, e.g. a bare cron
    shell) rotates the persisted background ring and writes only the cursor:
    there is no session to pin, and a weight pick would return the same key
    forever (nothing on this path grows its weight), concentrating all
    session-less traffic on one account.
    """
    kp = _module()
    ids = list(cfg.background_key_ids)
    if not ids:
        raise kp.KeyPoolError("key pool declares no background key")
    if len(ids) == 1:
        # Behaviour identical to the single-key pool: no state, no time.
        return ids[0]

    stamp = time.time() if now is None else float(now)
    path = kp.state_path()
    if path is None:  # pragma: no cover - state_path always resolves
        return ids[0]

    session = (session_id or "").strip() or None
    with kp._state_lock(path):
        state = kp._read_state(path)
        bindings: Dict[str, Dict[str, Any]] = state.setdefault("background_bindings", {})
        weights = _key_weights(bindings, ids)
        # Only sessions balance on the journal; an unbound call rotates the
        # ring and must not pay for a scan it will not use.
        loads = _token_loads(cfg, bindings) if session is not None else None

        chosen: Optional[int] = None
        if session is not None:
            entry = bindings.get(session)
            if isinstance(entry, dict) and int(entry.get("key_id") or 0) in ids:
                chosen = int(entry["key_id"])
                # An existing pin is honoured... unless the load got skewed
                # while this session was cache-cold.
                chosen = _maybe_rebind(
                    cfg, state, bindings, weights, session, chosen, stamp, loads
                )

        wrote = False
        if chosen is None:
            if session is None:
                # No session to pin: rotate the ring instead of the weights —
                # see the module docstring (ЛЕТОВО-БАЛАНС 2/5).
                chosen = _rotate_unbound(state, ids)
                wrote = True
            else:
                chosen = _pick_least_loaded(state, weights, ids, loads)
                bindings[session] = {
                    "key_id": chosen,
                    "assigned_at": stamp,
                    "last_seen": stamp,
                    "weight": 0.0,
                }
                weights = _key_weights(bindings, ids)
                wrote = True

        if session is not None:
            entry = bindings.get(session)
            if isinstance(entry, dict):
                entry["key_id"] = chosen
                entry["last_seen"] = stamp
                entry["weight"] = float(entry.get("weight") or 0.0) + 1.0
                wrote = True

        if wrote:
            kp._write_state(path, state)
    return chosen


def apply_background_key(cfg: Any, runtime: dict[str, Any]) -> dict[str, Any]:
    """Resolve the background key for ``runtime`` — or raise, never the shared key.

    The shared ``.env`` key IS pool key #1's account (sha256-verified
    23.12.2026), so a silent fallback to it re-concentrates exactly the
    traffic this pool exists to spread. A failure to produce a pooled key is
    an explicit ``KeyPoolError`` labelled "unpooled" — the same fail-closed
    contract the card path has (ЛЕТОВО-БАЛАНС 2/5).
    """
    kp = _module()
    try:
        bg = kp.background_key(
            session_identity(runtime, os.environ.get(kp.ENV_SESSION_ID))
        )
    except kp.KeyPoolError:
        raise
    except Exception as exc:
        raise kp.KeyPoolError(
            f"key pool is enabled for {cfg.base_url} but no background key "
            f"could be resolved ({type(exc).__name__}: {exc}); refusing to "
            f"run this call on the shared key (unpooled)"
        ) from exc
    if bg is None or not bg.api_key:
        raise kp.KeyPoolError(
            f"key pool is enabled for {cfg.base_url} but resolved no usable "
            f"background key; refusing to run this call on the shared key "
            f"(unpooled)"
        )
    out = dict(runtime)
    out["api_key"] = bg.api_key
    out["key_pool"] = bg.to_audit()
    return out


def session_identity(runtime: Dict[str, Any], env_value: Optional[str]) -> Optional[str]:
    """Best available session id for background pinning: runtime → env → None.

    The runtime dict is authoritative when it names a session; the env value
    covers a worker spawned as its own process. ``None`` is a legitimate
    answer (a one-shot cron shell with no session): it still needs a key, it
    just cannot pin one.
    """
    for candidate in (runtime.get("session_id"), env_value):
        if candidate is None:
            continue
        text = str(candidate).strip()
        if text:
            return text
    return None


def _key_weights(bindings: Dict[str, Dict[str, Any]], ids: List[int]) -> Dict[int, float]:
    """Total bound weight per background key (absent key → 0.0)."""
    weights = {kid: 0.0 for kid in ids}
    for entry in bindings.values():
        if not isinstance(entry, dict):
            continue
        try:
            kid = _as_int(entry.get("key_id"))
        except (TypeError, ValueError):
            continue
        if kid is None:
            continue
        if kid in weights:
            weights[kid] += float(entry.get("weight") or 0.0)
    return weights


def _pick_least_loaded(
    state: Dict[str, Any],
    weights: Dict[int, float],
    ids: List[int],
    loads: Any = None,
) -> int:
    """Least daily tokens (fallback: least weight); ties go round-robin.

    Token mode (ЛЕТОВО-БАЛАНС 3/5): the journal says what each key actually
    carried in the last 24 h, so the fresh pin goes to the least-burned key
    and ``weight`` only breaks ties between token-equal keys. With no journal
    data the answer is exactly the pre-token behaviour.
    """
    tokens = loads.key_tokens if loads is not None else {}
    use_tokens = bool(tokens) and any(int(tokens.get(kid, 0)) for kid in ids)

    def rank(kid: int) -> tuple[int, float]:
        return (int(tokens.get(kid, 0)) if use_tokens else 0, weights[kid])

    lowest = min(rank(kid) for kid in ids)
    tied = [kid for kid in ids if rank(kid) == lowest]
    if len(tied) == 1:
        return tied[0]
    try:
        cursor = _as_int(state.get("background_rr_cursor"))
    except (TypeError, ValueError):
        cursor = None
    after = [kid for kid in tied if cursor is not None and kid > cursor]
    chosen = after[0] if after else tied[0]
    state["background_rr_cursor"] = chosen
    return chosen


def skew(bindings: Dict[str, Dict[str, Any]], ids: List[int]) -> Tuple[float, float]:
    """``(max - min, average)`` of the per-key bound weight."""
    weights = _key_weights(bindings, ids)
    values = [weights[kid] for kid in ids]
    return max(values) - min(values), sum(values) / len(values)


def _maybe_rebind(
    cfg: Any,
    state: Dict[str, Any],
    bindings: Dict[str, Dict[str, Any]],
    weights: Dict[int, float],
    session: str,
    current: int,
    now: float,
    loads: Any = None,
) -> int:
    """Move ``session`` off ``current`` when the load is skewed and it is cheap.

    Returns the key the session should use now (``current`` when no move is
    justified). One move per resolution at most: a sweep of every session on
    the hot path would turn a chat turn into a state-file rewrite of the whole
    key population.

    With journal data the skew, the hot/cold keys and the price of the move
    are all measured in daily tokens (``_maybe_rebind_tokens``); without it
    every quantity stays the pre-token weight.
    """
    ids = list(cfg.background_key_ids)
    tokens = loads.key_tokens if loads is not None else {}
    if bool(tokens) and any(int(tokens.get(kid, 0)) for kid in ids):
        return _maybe_rebind_tokens(
            cfg, state, bindings, weights, session, current, now, loads, ids
        )
    spread, _average = skew(bindings, ids)
    if spread <= float(cfg.skew_ratio) * _average:
        return current
    if current != max(ids, key=lambda kid: weights[kid]):
        return current
    entry = bindings.get(session) or {}
    if not _cache_cold(entry, now, cfg):
        return current
    target = min(ids, key=lambda kid: weights[kid])
    if target == current:
        return current
    # A move is only worth its price if it actually *reduces* the spread. With
    # one heavy session and an empty key, hopping moves the whole weight across
    # and leaves the imbalance identical — that is churn, not balancing, and it
    # would destroy whatever cache the session had left for nothing.
    moved = float(entry.get("weight") or 0.0)
    after = dict(weights)
    after[current] -= moved
    after[target] += moved
    if max(after.values()) - min(after.values()) >= spread:
        return current
    # The session's weight travels with it: it measures *this session's* volume,
    # and the account that served it is exactly what the balance is about.
    entry["key_id"] = target
    entry["assigned_at"] = now
    bindings[session] = entry
    state["background_bindings"] = bindings
    return target


def _cache_cold(entry: dict[str, Any], now: float, cfg: Any) -> bool:
    """Idle past ``rebind_idle_seconds`` or bound past ``rebind_hard_seconds``."""
    last_seen = entry.get("last_seen")
    assigned_at = entry.get("assigned_at")
    idle_for = (now - float(last_seen)) if last_seen is not None else 0.0
    bound_for = (now - float(assigned_at)) if assigned_at is not None else 0.0
    return idle_for > float(cfg.rebind_idle_seconds) or bound_for > float(
        cfg.rebind_hard_seconds
    )


def _maybe_rebind_tokens(
    cfg: Any,
    state: dict[str, Any],
    bindings: dict[str, dict[str, Any]],
    weights: dict[int, float],
    session: str,
    current: int,
    now: float,
    loads: Any,
    ids: list[int],
) -> int:
    """The same gate as the weight path, every quantity in daily tokens.

    Skew, hot key, cold target and the price of the move are measured in the
    unit the owner wants equalised (tokens), not in resolution counts. A
    session with no measured tokens in the window is never moved: its hop
    cannot improve the token spread we balance on, so it would only pay the
    cache price — the fresh-session picker handles the future instead.
    """
    vals = {kid: int(loads.key_tokens.get(kid, 0)) for kid in ids}
    spread = max(vals.values()) - min(vals.values())
    if spread <= float(cfg.skew_ratio) * (sum(vals.values()) / len(vals)):
        return current
    if current != max(ids, key=lambda kid: (vals[kid], weights[kid])):
        return current
    entry = bindings.get(session) or {}
    if not _cache_cold(entry, now, cfg):
        return current
    target = min(ids, key=lambda kid: (vals[kid], weights[kid]))
    if target == current:
        return current
    moved = int((loads.session_tokens or {}).get(session, 0))
    if moved <= 0:
        return current
    moved = min(moved, vals[current])
    after = dict(vals)
    after[current] -= moved
    after[target] += moved
    if max(after.values()) - min(after.values()) >= spread:
        return current
    entry["key_id"] = target
    entry["assigned_at"] = now
    bindings[session] = entry
    state["background_bindings"] = bindings
    return target


def bindings_view(
    ids: List[int], state: Dict[str, Any], now: float
) -> Dict[str, Any]:
    """The status view of the background distribution: per-key weight and pins.

    Written for ``hermes kanban keypool status``: an operator deciding whether
    the two background keys really are balanced needs the accumulated weight
    and the session count per key, not just the ids.
    """
    bindings = state.get("background_bindings") or {}
    weights = _key_weights(bindings if isinstance(bindings, dict) else {}, ids)
    counts = {kid: 0 for kid in ids}
    stale = 0
    rows = []
    if isinstance(bindings, dict):
        for session_id, entry in bindings.items():
            if not isinstance(entry, dict):
                continue
            kid = _as_int(entry.get("key_id"))
            if kid in counts:
                counts[kid] += 1
            last_seen = entry.get("last_seen")
            age = None
            if last_seen is not None:
                try:
                    age = now - float(last_seen)
                except (TypeError, ValueError):
                    age = None
            if age is not None and age > BINDING_TTL_SECONDS:
                stale += 1
            rows.append(
                {
                    "session_id": session_id,
                    "key_id": kid,
                    "weight": float(entry.get("weight") or 0.0),
                    "idle_seconds": round(age, 1) if age is not None else None,
                }
            )
    rows.sort(key=lambda row: (-row["weight"], str(row["session_id"])))
    spread, average = skew(
        bindings if isinstance(bindings, dict) else {}, ids
    ) if ids else (0.0, 0.0)
    return {
        "keys": [
            {
                "key_id": kid,
                "weight": weights.get(kid, 0.0),
                "sessions": counts.get(kid, 0),
            }
            for kid in ids
        ],
        "sessions": rows,
        "session_count": len(rows),
        "stale_sessions": stale,
        "spread": spread,
        "average": average,
    }


def sweep_bindings(state: Dict[str, Any], now: float) -> List[Dict[str, Any]]:
    """Drop bindings whose session has not resolved a key for a day."""
    bindings = state.get("background_bindings")
    if not isinstance(bindings, dict) or not bindings:
        return []
    dropped: List[Dict[str, Any]] = []
    for session_id in list(bindings.keys()):
        entry = bindings.get(session_id)
        if not isinstance(entry, dict):
            bindings.pop(session_id, None)
            continue
        last_seen = entry.get("last_seen")
        if last_seen is None:
            continue
        try:
            age = now - float(last_seen)
        except (TypeError, ValueError):
            continue
        if age > BINDING_TTL_SECONDS:
            dropped.append({"session_id": session_id, **entry})
            bindings.pop(session_id, None)
    return dropped
