"""Fast-lane routing for simple requests (platform-audit-2026-12, Д5-4 / card t_87d502da).

A deterministic (no-LLM) predicate decides whether a request needs tools. Requests that
clearly do not (short справка/письмо/перевод/объяснение) run on a short profile — by
default ``11-fast-answers`` — with a bounded step budget and no tools; anything else,
anything ambiguous, and every failure falls back to the ordinary full pipeline, so a
misclassification or a dead fast provider never loses the task.

Config (the profile's ``config.yaml``, section ``fast_lane``)::

    fast_lane:
      enabled: true            # master switch, default off
      route_to_profile: true   # kept for compatibility with the previous design
      profile: 11-fast-answers # short profile whose model/runtime is used
      max_steps: 10            # hard iteration budget for the fast turn
      timeout_seconds: 90      # wall-clock cap; exceeding it falls back

The fast turn runs in the session's own profile (same session, same transcript, same
delivery) but with the short profile's model/runtime, no tools and the bounded budget.
Per-message profile switching across the session-identity machinery is deliberately not
attempted: sessions are keyed per profile home and the identity is canonicalized before
the turn (gateway/AGENTS.md), so switching homes mid-conversation would break provenance
and continuity. The behavioral contract of the card — light requests answer in tens of
seconds, failures return to the ordinary route — is met in place.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

DEFAULT_FAST_PROFILE = "11-fast-answers"
DEFAULT_MAX_STEPS = 10
DEFAULT_TIMEOUT_SECONDS = 90.0

# Requests longer than this, or with more lines, are treated as needing the full
# pipeline (documents to process, code to review, multi-part tasks).
_MAX_SIMPLE_CHARS = 600
_MAX_SIMPLE_LINES = 12

# Deterministic "this needs tools" triggers. The predicate is conservative: any hit —
# or any doubt — keeps the request on the ordinary route.
_URL_RE = re.compile(r"(https?://|www\.)", re.IGNORECASE)
_PATH_RE = re.compile(r"(~[/\\]|/home/|/etc/|/var/|/tmp/|[A-Za-z]:\\|\.(py|md|json|ya?ml|csv|txt|sh|sql|docx?|xlsx?|pdf|png|jpg|jpeg|html)\b)", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```")
_ATTACHMENT_MARKERS = (
    "[attached file", "[image attached", "[file attached", "[audio", "[video",
    "attached files saved", "media attached",
)
# Verbs/phrases that concretely require tools or external state on this platform.
_TOOL_ACTION_RE = re.compile(
    r"""(?ix)
    (?:
        # external lookups / network
        найди|найдите|поищи|поиск|погугли|загугли|ищи[её]?\s+(?:в\s+интернете|в\s+сети)|
        в\s+интернете|в\s+сети|с\s+интернета|открой\s+(?:сайт|ссылку|браузер)|
        скачай|загрузи\s+(?:с\s+интернета|файл)|
        # execution / filesystem
        запусти|выполни|выполнить|установи|поставь\s+пакет|задеплой|деплой|перезапусти|
        создай\s+(?:файл|папку|директорию|репозиторий|карточку|задачу|kanban|канбан)|
        запиши|сохрани\s+(?:в\s+файл|файл)|удали|перемести|переименуй|
        скоммить|закоммить|смержь|смержь|сделай\s+коммит|создай\s+ветку|
        # devices / surfaces / scheduling
        скриншот|сфоткай|сними\s+экран|отправь|позвони|напиши\s+сообщение\s+в\s+|
        поставь\s+(?:cron|крон|напоминание|задачу)|напомни|напоминание|расписание|
        kanban|канбан|карточк[аи]\s+(?:канбан|kanban)|
        # code artifacts
        скрипт|скрипта|скрипту|программ[аы]|код\s+на\s+|напиши\s+код|баг|ошибк[аи]\s+(?:в\s+коде|в\s+скрипте|в\s+файле)|
        # reading local state
        покажи\s+(?:содержимое|файл|лог|логи|статус|вывод)|прочитай\s+(?:файл|лог|логи)|
        посмотри\s+(?:файл|лог|логи|содержимое)|статус\s+(?:сервера|системы|шлюза|гейтвея)
    )
    """
)
# A "письмо/справка" that must actually be SENT needs tools; drafting one does not.
_SEND_RE = re.compile(r"(?i)(?:отправ|разошли|разосл|поставь\s+в\s+очередь)")


def needs_tools(text: Any, *, has_attachments: bool = False) -> bool:
    """Deterministic predicate: does this request plausibly need tools or external state?

    Conservative by construction: anything that is not clearly a self-contained
    text-only request (справка, письмо-проект, перевод, объяснение, краткий ответ)
    returns ``True`` and stays on the ordinary route.
    """
    if has_attachments:
        return True
    if not isinstance(text, str):
        return True
    stripped = text.strip()
    if not stripped:
        return True
    if stripped.startswith("/"):  # slash command
        return True
    if len(stripped) > _MAX_SIMPLE_CHARS:
        return True
    if stripped.count("\n") + 1 > _MAX_SIMPLE_LINES:
        return True
    lowered = stripped.lower()
    if _URL_RE.search(stripped) or _PATH_RE.search(stripped) or _CODE_FENCE_RE.search(stripped):
        return True
    if any(marker in lowered for marker in _ATTACHMENT_MARKERS):
        return True
    if _TOOL_ACTION_RE.search(stripped):
        return True
    if _SEND_RE.search(stripped):
        return True
    return False


@dataclass(frozen=True)
class FastLaneConfig:
    enabled: bool = False
    profile: str = DEFAULT_FAST_PROFILE
    max_steps: int = DEFAULT_MAX_STEPS
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS


def load_fast_lane_config(config: Optional[dict[str, Any]]) -> FastLaneConfig:
    """Read the ``fast_lane`` section; absent or malformed section means disabled."""
    section = (config or {}).get("fast_lane")
    if not isinstance(section, dict) or not section.get("enabled"):
        return FastLaneConfig()
    try:
        max_steps = int(section.get("max_steps", DEFAULT_MAX_STEPS))
    except (TypeError, ValueError):
        max_steps = DEFAULT_MAX_STEPS
    try:
        timeout = float(section.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS))
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_SECONDS
    profile = str(section.get("profile") or DEFAULT_FAST_PROFILE)
    return FastLaneConfig(enabled=True, profile=profile, max_steps=max(1, max_steps),
                          timeout_seconds=max(5.0, timeout))


def fast_lane_eligible(text: Any, *, config: FastLaneConfig, is_internal: bool = False) -> bool:
    """Gate for one turn: enabled config + plain-text, tool-free, non-internal request."""
    if not config.enabled or is_internal:
        return False
    if not isinstance(text, str):
        return False
    return not needs_tools(text)


def _profile_home(profile: str) -> Path:
    # Root-anchored (not get_hermes_home()): under multiplex the current home is a
    # profile itself, while named profiles always live under the default root.
    from hermes_constants import get_default_hermes_root
    return Path(get_default_hermes_root()) / "profiles" / profile


def resolve_fast_runtime(profile: str) -> Optional[tuple[str, dict[str, Any]]]:
    """Resolve ``(model, runtime_kwargs)`` from the short profile's config.yaml + .env.

    Returns ``None`` when the profile, its model section or its API key are missing —
    the caller then falls back to the ordinary route.
    """
    import yaml

    home = _profile_home(profile)
    cfg_path = home / "config.yaml"
    if not cfg_path.is_file():
        return None
    try:
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    except Exception:
        return None
    model_cfg = cfg.get("model") or {}
    model = str(model_cfg.get("default") or "").strip()
    provider = str(model_cfg.get("provider") or "").strip()
    if not model or not provider:
        return None
    base_url = str(model_cfg.get("base_url") or "").strip()
    key_env = ""
    api_mode = str(model_cfg.get("api_mode") or "").strip()
    prov_cfg = ((cfg.get("providers") or {}).get(provider) or {})
    if isinstance(prov_cfg, dict):
        base_url = str(prov_cfg.get("base_url") or base_url).strip()
        key_env = str(prov_cfg.get("key_env") or "").strip()
    api_key = os.environ.get(key_env, "") if key_env else ""
    if not api_key:
        env_path = home / ".env"
        if key_env and env_path.is_file():
            try:
                for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = line.strip()
                    if line.startswith(f"{key_env}="):
                        api_key = line.split("=", 1)[1].strip().strip('"').strip("'")
                        break
            except Exception:
                api_key = ""
    if not api_key or not base_url:
        return None
    runtime: dict[str, Any] = {"api_key": api_key, "base_url": base_url, "provider": provider}
    if api_mode:
        runtime["api_mode"] = api_mode
    return model, runtime


def run_fast_turn(message: str, history: Optional[list[dict[str, Any]]],
                  config: FastLaneConfig, *, platform: str = "") -> Optional[dict[str, Any]]:
    """Run one tool-free turn on the short profile's model. Returns the conversation
    result dict on success, ``None`` on any failure (caller falls back to the full route).

    Never raises: a broken fast lane must be invisible to the user.
    """
    import logging

    log = logging.getLogger("gateway.fast_lane")
    try:
        resolved = resolve_fast_runtime(config.profile)
        if resolved is None:
            log.info("fast-lane: profile %r runtime unresolved; ordinary route", config.profile)
            return None
        model, runtime = resolved
        from run_agent import AIAgent

        agent = AIAgent(
            model=model, max_iterations=config.max_steps, quiet_mode=True,
            enabled_toolsets=[], disabled_toolsets=None,
            skip_memory=True, skip_context_files=True, load_soul_identity=False,
            session_id=None, session_db=None, platform=platform or None,
            **runtime,
        )
        result = agent.run_conversation(user_message=message, conversation_history=history)
        if not isinstance(result, dict):
            return None
        final = (result.get("final_response") or "").strip()
        if not final or result.get("failed") or result.get("completed") is False:
            log.info("fast-lane: no usable answer (final=%r failed=%s); ordinary route",
                     final[:80], result.get("failed"))
            return None
        result["_fast_lane_profile"] = config.profile
        return result
    except Exception:
        log.warning("fast-lane: attempt failed; ordinary route", exc_info=True)
        return None
