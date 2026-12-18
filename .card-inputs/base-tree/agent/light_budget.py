"""Hard iteration budget for light requests (card t_b3d3a555, platform-audit-2026-12 r08/Д5-3).

Latency is ~linear in the number of model calls (Д5): a 20-50-cycle loop turns a
справка/письмо into an hour. For the light class — the same deterministic predicate the
fast lane uses (``agent.fast_lane.needs_tools``: a short, tool-free text request) — the
turn starts with a small hard iteration budget (4-6). On exhaustion the ordinary budget
stop applies: one toolless summary request, then the best available answer with an
explicit note. The budget stops further tool rounds; it never silently drops the answer.

Owner decision 17.12.2026 (t_566dbb5b): the mechanism must never fire by default. The
code default is DISABLED; an explicit ``enabled: true`` in a profile re-enables it.

Config (``config.yaml``) — disabled by default; a profile can opt in::

    agent:
      light_task_budget:
        enabled: true
        max_iterations: 5    # clamped to 4..6

An absent section means OFF (disabled); a malformed section means off.
"""

from __future__ import annotations

from typing import Any, Optional

LIGHT_BUDGET_MIN = 4
LIGHT_BUDGET_MAX = 6
LIGHT_BUDGET_DEFAULT = 5
LIGHT_BUDGET_ENABLED_DEFAULT = False


def _section(config: Optional[dict[str, Any]]) -> dict[str, Any]:
    agent_cfg = (config or {}).get("agent") if isinstance(config, dict) else None
    section = (agent_cfg or {}).get("light_task_budget") if isinstance(agent_cfg, dict) else None
    return section if isinstance(section, dict) else {}


def load_light_budget_config(config: Optional[dict[str, Any]] = None) -> tuple[bool, int]:
    """Return ``(enabled, max_iterations)``.

    No ``config`` argument reads this profile's config through the config backend; an
    unreadable config disables the cap (never guess a budget). An absent section is OFF
    (the feature defaults to disabled); a malformed (non-dict) section disables it.
    """
    if config is None:
        try:
            from hermes_cli.config import load_config_readonly
            config = load_config_readonly()
        except Exception:
            return False, LIGHT_BUDGET_DEFAULT
    agent_cfg = config.get("agent") if isinstance(config, dict) else None
    raw_section = agent_cfg.get("light_task_budget") if isinstance(agent_cfg, dict) else None
    if raw_section is not None and not isinstance(raw_section, dict):
        return False, LIGHT_BUDGET_DEFAULT
    section = _section(config)
    enabled = bool(section.get("enabled", LIGHT_BUDGET_ENABLED_DEFAULT))
    if not enabled:
        return False, LIGHT_BUDGET_DEFAULT
    raw = section.get("max_iterations", LIGHT_BUDGET_DEFAULT)
    if isinstance(raw, bool):
        value = LIGHT_BUDGET_DEFAULT
    else:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = LIGHT_BUDGET_DEFAULT
    return True, max(LIGHT_BUDGET_MIN, min(LIGHT_BUDGET_MAX, value))


def is_light_request(text: Any) -> bool:
    """Deterministic light-class predicate: short text-only request, no tool triggers.

    Shares ``agent.fast_lane.needs_tools`` so the class is defined in one place.
    """
    if not isinstance(text, str):
        return False
    from agent.fast_lane import needs_tools
    return not needs_tools(text)


def light_budget_for_turn(text: Any, *, config: Optional[dict[str, Any]] = None) -> Optional[int]:
    """Legal hard budget for this turn, or ``None`` when the light budget does not apply."""
    enabled, cap = load_light_budget_config(config)
    if not enabled or not is_light_request(text):
        return None
    return cap
