"""Fast-lane turn attempt for the gateway (card t_87d502da, platform-audit-2026-12 Д5-4).

Hooked from ``GatewayRunner._run_agent`` (the profile-scoped funnel every surface —
Telegram, api_server/OWUI, webapp — passes through). When the deterministic predicate
classifies the turn as tool-free, the turn runs on the short profile's model with no
tools and a bounded step budget; any failure, timeout or empty answer falls back to the
ordinary full pipeline, so the task never dies on the fast lane.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)


def _gateway_fast_lane_config() -> dict[str, Any]:
    """The root gateway config section ``fast_lane`` (platform-wide switch, not per-user)."""
    try:
        from gateway.run import _load_gateway_config
        cfg = _load_gateway_config()
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        logger.debug("fast-lane: gateway config unreadable; feature off", exc_info=True)
        return {}


async def fast_lane_attempt(runner: Any, message: Any, history: list[dict[str, Any]],
                            source: Any, *, is_internal: bool = False) -> Optional[dict[str, Any]]:
    """Try the fast lane for one turn. Returns a shaped agent-result dict on success,
    ``None`` when the ordinary route must run (disabled, ineligible, failed, timed out).
    """
    from agent.fast_lane import fast_lane_eligible, load_fast_lane_config, run_fast_turn

    config = load_fast_lane_config(_gateway_fast_lane_config())
    if not fast_lane_eligible(message, config=config, is_internal=is_internal):
        return None
    platform = getattr(source, "platform", None)
    platform_key = getattr(platform, "value", None) or (str(platform) if platform else "")
    loop = asyncio.get_running_loop()
    try:
        result = await asyncio.wait_for(
            loop.run_in_executor(
                None,
                lambda: run_fast_turn(message, history, config, platform=platform_key),
            ),
            timeout=config.timeout_seconds,
        )
    except TimeoutError:
        logger.info("fast-lane: timed out after %.0fs; ordinary route", config.timeout_seconds)
        return None
    except Exception:
        logger.warning("fast-lane: executor failed; ordinary route", exc_info=True)
        return None
    if result is None:
        return None
    # Defense in depth: an unusable answer must never count as a fast-lane success.
    if not (result.get("final_response") or "").strip() or result.get("failed"):
        logger.info("fast-lane: unusable result shape; ordinary route")
        return None
    logger.info(
        "fast-lane: answered on short profile %r (%s api calls, %s chars)",
        config.profile, result.get("api_call_count", "?"), len(result.get("final_response") or ""),
    )
    return result
