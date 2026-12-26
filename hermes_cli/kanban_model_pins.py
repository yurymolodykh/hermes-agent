"""Tree-wide model pin: the model a chat runs on governs every card of its tree.

OWNER DECISION (10.12.2026): a task filed in a chat whose selected model is listed
under ``kanban.model_tree_pins`` must be worked by cards that run on THAT model — the
root card and every child a worker creates — and those cards get the wall-clock fuse
multiplied by the entry's ``time_multiplier``.

Where the table lives
---------------------
The table is read from the SHARED root config (``<hermes root>/config.yaml``) because
profiles do NOT inherit each other's ``config.yaml``: a per-profile setting would apply
only to the profile that happened to receive it. A profile may still override an entry
in its own file, and that override then wins for that profile's turns.

```yaml
kanban:
  model_tree_pins:
    halogen-qwen3.8-flash-next:
      provider: halogen          # optional; falls back to providers.<name>.model pairing
      time_multiplier: 2         # optional; 1 = keep the default fuse
```

Where the card's model comes from, in precedence order
-----------------------------------------------------
1. an explicit ``model`` argument on ``kanban_create`` — the caller's own choice, and
   the multiplier is still applied when that model is in the table;
2. the parent card's pin — a dispatcher worker creating a child inherits the tree's
   model, so a tree never mixes models;
3. the creating session's own model, read from ``<profile home>/state.db``
   (``sessions.model`` + ``model_config.provider``), which is exactly what the chat's
   model picker persists.

Fail-open everywhere: an unreadable config or state DB means "no pin" — the card is
created exactly as it was before this module existed.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

CONFIG_KEY = "model_tree_pins"


# --- config -----------------------------------------------------------------

def _yaml_load(path: Path) -> dict:
    try:
        from hermes_yaml import safe_load

        text = path.read_text(encoding="utf-8-sig")
        data = safe_load(text) or {}
    except FileNotFoundError:
        return {}
    except Exception:  # health: allow BLE001 -- a bad config must not stop card creation
        logger.warning("model_tree_pins: cannot read %s", path, exc_info=True)
        return {}
    return data if isinstance(data, dict) else {}


def _kanban_section(path: Path) -> dict:
    section = _yaml_load(path).get("kanban")
    return section if isinstance(section, dict) else {}


def _root_config_path() -> Path:
    """The shared config of the install: ``<hermes root>/config.yaml``."""
    try:
        from hermes_constants import get_default_hermes_root, get_hermes_home

        root = get_default_hermes_root()
        if root is None:
            root = get_hermes_home()
    except Exception:  # health: allow BLE001 -- fall back to the active home
        from hermes_constants import get_hermes_home

        root = get_hermes_home()
    return Path(root) / "config.yaml"


def _profile_config_path() -> Path:
    try:
        from hermes_constants import get_hermes_home

        return Path(get_hermes_home()) / "config.yaml"
    except Exception:  # health: allow BLE001 -- no profile file simply means no override
        return Path()


def _entry(model: str, raw: Any) -> Optional[dict]:
    """One normalised table entry, or None when the value says nothing usable."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        raw = {"time_multiplier": raw}
    if not isinstance(raw, dict):
        return None
    try:
        multiplier = float(raw.get("time_multiplier", 1))
    except (TypeError, ValueError):
        multiplier = 1.0
    if multiplier < 1:
        multiplier = 1.0
    provider = raw.get("provider")
    provider = str(provider).strip() if isinstance(provider, str) and provider.strip() else None
    return {"model": model, "provider": provider, "time_multiplier": multiplier}


def _table(section: dict) -> dict[str, dict]:
    raw = section.get(CONFIG_KEY)
    if not isinstance(raw, dict):
        return {}
    table: dict[str, dict] = {}
    for key, value in raw.items():
        model = str(key or "").strip()
        if not model:
            continue
        entry = _entry(model, value)
        if entry is not None:
            table[model] = entry
    return table


def pin_table() -> dict[str, dict]:
    """The shared table with the active profile's own entries laid over it."""
    table = _table(_kanban_section(_root_config_path()))
    profile_path = _profile_config_path()
    if profile_path and profile_path.exists():
        table.update(_table(_kanban_section(profile_path)))
    return table


def pin_for(model: Optional[str]) -> Optional[dict]:
    """The table entry for ``model`` (None when the model is not pinned)."""
    name = (model or "").strip()
    if not name:
        return None
    entry = pin_table().get(name)
    return dict(entry) if entry else None


def time_multiplier_for(model: Optional[str]) -> float:
    """The fuse multiplier for ``model``; 1.0 when it is not pinned."""
    entry = pin_for(model)
    return float(entry["time_multiplier"]) if entry else 1.0


# --- the creating session's own route ---------------------------------------

def _state_db_path() -> Optional[Path]:
    """``state.db`` of the profile that is filing the card.

    Under a multiplexed gateway ``HERMES_HOME`` is the ROOT, so the profile of this
    turn is what decides the file; the plain home is the fallback for a CLI/cron turn.
    """
    try:
        from gateway.session_context import get_session_env

        profile = (get_session_env("HERMES_SESSION_PROFILE", "") or "").strip()
    except Exception:  # health: allow BLE001 -- no bound session, use the process home
        profile = ""
    home: Optional[Path] = None
    if profile:
        try:
            from hermes_cli.profiles import resolve_profile_env

            home = Path(resolve_profile_env(profile))
        except Exception:  # health: allow BLE001 -- unresolvable name falls through to the home
            home = None
    if home is None:
        try:
            from hermes_constants import get_hermes_home

            home = Path(get_hermes_home())
        except Exception:  # health: allow BLE001 -- nothing to read
            return None
    return home / "state.db"


def session_route(session_id: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """``(model, provider)`` the creating session runs on, read from its state DB row.

    ``sessions.model`` is written by every model switch (the chat picker included) and
    ``model_config.provider``/``gateway_runtime.provider`` names its backend.
    """
    sid = (session_id or "").strip()
    if not sid:
        return None, None
    path = _state_db_path()
    if path is None or not path.exists():
        return None, None
    row = None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
        try:
            row = conn.execute(
                "SELECT model, model_config FROM sessions WHERE id = ?", (sid,)
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        logger.warning("model_tree_pins: cannot read session %s route", sid, exc_info=True)
        return None, None
    if not row:
        return None, None
    model = str(row[0] or "").strip() or None
    provider = None
    try:
        config = json.loads(row[1] or "{}")
    except (TypeError, ValueError):
        config = {}
    if isinstance(config, dict):
        runtime = config.get("gateway_runtime")
        for candidate in (config.get("provider"),
                          runtime.get("provider") if isinstance(runtime, dict) else None):
            if isinstance(candidate, str) and candidate.strip():
                provider = candidate.strip()
                break
    return model, provider


# --- what a new card gets ---------------------------------------------------

def resolve_card_pin(
    *,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    parent_model: Optional[str] = None,
    parent_provider: Optional[str] = None,
    session_id: Optional[str] = None,
) -> Optional[dict]:
    """The pin a card should be created with, or None for "leave the route alone".

    Returning None is the whole unchanged behaviour: no model pin, default fuse.
    """
    explicit = (model or "").strip() or None
    if explicit:
        entry = pin_for(explicit) or {}
        return {
            "model": explicit,
            "provider": (provider or "").strip() or None or entry.get("provider"),
            "time_multiplier": float(entry.get("time_multiplier", 1.0)),
            "source": "explicit",
        }
    inherited = (parent_model or "").strip() or None
    if inherited:
        # A tree runs on ONE model: the child of a pinned card is pinned the same way,
        # even when that model is no longer (or never was) in the table.
        entry = pin_for(inherited) or {}
        return {
            "model": inherited,
            "provider": (parent_provider or "").strip() or None or entry.get("provider"),
            "time_multiplier": float(entry.get("time_multiplier", 1.0)),
            "source": "parent",
        }
    session_model, _session_provider = session_route(session_id)
    entry = pin_for(session_model)
    if not entry:
        return None
    return {
        "model": entry["model"],
        "provider": entry["provider"],
        "time_multiplier": float(entry["time_multiplier"]),
        "source": "session",
    }


def fuse_seconds(model: Optional[str]) -> Optional[int]:
    """The doubled (or otherwise multiplied) card fuse for ``model``; None = default."""
    multiplier = time_multiplier_for(model)
    if multiplier <= 1.0:
        return None
    from hermes_cli.kanban_db import DEFAULT_MAX_RUNTIME_SECONDS

    return int(DEFAULT_MAX_RUNTIME_SECONDS * multiplier)


def fused_default_wall(model: Optional[str]) -> int:
    """Стенка по умолчанию с множителем ``time_multiplier`` для запаянной модели.

    Одна точка для tool/CLI/дашборда (create_task): плохая таблица пинов не мешает
    постановке карточки — возвращается обычный дефолт.
    """
    from hermes_cli.kanban_db import DEFAULT_MAX_RUNTIME_SECONDS

    try:
        return fuse_seconds(model) or DEFAULT_MAX_RUNTIME_SECONDS
    except Exception:  # health: allow BLE001 -- a bad pin table must not block filing
        return DEFAULT_MAX_RUNTIME_SECONDS


def lifted_run_budget(base: Any, model: Optional[str]) -> Optional[float]:
    """``base`` seconds times the multiplier for ``model``; None when there is nothing to lift.

    The worker's soft budget must sit at (or above) the card's multiplied fuse, otherwise
    the run wraps up at the profile default and the extra wall is never used.
    """
    multiplier = time_multiplier_for(model)
    if multiplier <= 1.0:
        return None
    if isinstance(base, bool) or not isinstance(base, (int, float)) or base <= 0:
        return None
    return float(base) * multiplier
