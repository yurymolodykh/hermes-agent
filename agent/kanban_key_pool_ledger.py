"""Resolve which kanban key-pool key carried an API call, for the usage ledger.

The pool hands out keys at runtime (``apply_card_key`` for cards, the background
binder for sessions) but the audit of *which* key served a call never reached the
usage journal — ``apply_card_key`` only stamps the runtime dict of the call. This
module closes that gap at the one place every writer can see: the wire credential
about to be used. Matching the secret back to its key id is exact for every path
(card, background, aux client, fork) because the pool key IS the api_key the
client sends.

The result feeds ``session_model_usage.key_id`` / ``key_role`` (see the column
comment in ``hermes_state_common``):

* ``None``          — not pool traffic (pool off/unusable, different endpoint,
                      no credential): attribution stays untouched.
* ``(0, "")``       — pool endpoint traffic that provably carries NO pool key
                      (e.g. the env key while the pool file is present).
* ``(kid, role)``   — the pool key whose secret matched.
"""

from __future__ import annotations

import hmac
import logging
from typing import Optional

logger = logging.getLogger(__name__)


def usage_key_audit(api_key: Optional[str], base_url: Optional[str]) -> Optional[tuple[int, Optional[str]]]:
    """Map a wire credential + endpoint to ``(key_id, role)`` for the usage ledger.

    Never raises: a broken pool file degrades to ``None`` (no attribution), exactly
    like :func:`agent.kanban_key_pool.load_config`.
    """
    try:
        from agent.kanban_key_pool import _normalize_base_url, load_config

        cfg = load_config()
        if cfg is None or not cfg.usable:
            return None
        if _normalize_base_url(base_url or "") != _normalize_base_url(cfg.base_url):
            return None
        token = (api_key or "").strip()
        if not token:
            # The caller does not know the wire credential (e.g. a context set without one):
            # honest answer is "unknown", not the no-pool-key marker.
            return None
        for kid in sorted(cfg.keys):
            secret = cfg.secret(kid)
            if secret and hmac.compare_digest(secret, token):
                return kid, str(cfg.keys[kid].get("role") or "") or None
        return 0, ""
    except Exception:  # pragma: no cover — the ledger must never break a usage write
        logger.debug("usage_key_audit failed; leaving usage unattributed", exc_info=True)
        return None


def is_pool_secret(api_key: Optional[str], base_url: Optional[str]) -> bool:
    """True when ``api_key`` is a kanban key-pool key for the pool endpoint.

    Used by the per-turn env-credential refresh: a session on a pool key must
    not be stomped back onto the shared ``.env`` key (pool key #1) — the pool
    is a rotation source like the credential pool (t_a7626c3a).
    """
    audit = usage_key_audit(api_key, base_url)
    return bool(audit and audit[0] and audit[0] > 0)
