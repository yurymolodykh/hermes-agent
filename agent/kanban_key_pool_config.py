"""Parsing and validation of the key file (the ``kanban-keypool.json`` schema).

Sibling of :mod:`agent.kanban_key_pool` (facade + siblings layout): the facade
owns reservations and bindings, this module owns *what a valid key file is*.
Nothing here touches state, the provider or a lock, so it is the one place a
schema rule lives and the one place to look when a file "is not in force".

Three declarations are validated with the same philosophy: a declared value
that cannot hold disables the pool instead of being guessed at. A pool that
runs on a misread file hands traffic to an account the owner did not choose.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import AbstractSet
from typing import Any
from typing import Dict
from typing import List
from typing import Optional
from typing import Set

logger = logging.getLogger(__name__)

_warned: Set[str] = set()


def warn_once(message: str) -> None:
    """Log a key-file problem once per process, on the log and on stderr.

    Stderr matters because worker logs are the only surface an operator reads
    for a headless card, and a silently ignored pool is exactly the failure
    mode that looks like "the feature did nothing".
    """
    if message in _warned:
        return
    _warned.add(message)
    logger.warning("key-pool: %s", message)
    try:
        print(f"[key-pool] {message}", file=sys.stderr)
    except Exception:  # health: allow BLE001, S110 -- a closed or redirected stderr must not turn a config warning into a crash of the reserving process; the log line above already carries the message
        pass


def reset_warnings() -> None:
    """Forget the once-per-process warning set (tests, explicit teardown)."""
    _warned.clear()


def parse_background_ids(
    raw: Dict[str, Any], background_id: int, path: Path
) -> Optional[Set[int]]:
    """Resolve ``background_key_ids`` (list) with ``background_key_id`` as synonym.

    Returns the set of ids, or ``None`` when the declaration is contradictory
    (a declared field that does not agree with the other one). An absent
    ``background_key_ids`` is not an error: it means the one historical key, so
    every key file written before this change parses exactly as before.
    """
    declared = raw.get("background_key_ids")
    if declared is None:
        return {background_id}
    if not isinstance(declared, list) or not declared:
        warn_once(
            f"key pool {path}: background_key_ids must be a non-empty list of integers"
        )
        return None
    ids: Set[int] = set()
    for item in declared:
        if isinstance(item, bool):
            warn_once(
                f"key pool {path}: background_key_ids entry {item!r} is not an integer"
            )
            return None
        try:
            ids.add(int(item))
        except (TypeError, ValueError):
            warn_once(
                f"key pool {path}: background_key_ids entry {item!r} is not an integer"
            )
            return None
    if "background_key_id" in raw and background_id not in ids:
        # Both fields present and disagreeing: honouring either one silently
        # would send background traffic to a key the owner did not name.
        warn_once(
            f"key pool {path}: background_key_id {background_id} is not in "
            f"background_key_ids {sorted(ids)}"
        )
        return None
    return ids


def parse_background_thresholds(
    raw: Dict[str, Any], path: Path, defaults: Dict[str, float]
) -> Optional[Dict[str, float]]:
    """Read the cache-cheap rebind gate, rejecting values that cannot hold.

    ``idle ≥ 60`` — below that every turn looks idle and the "cache is cold"
    premise is false; ``hard ≥ idle`` — a backstop earlier than the normal path
    is not a backstop; ``ratio`` within ``0…0.5`` — a ratio of 1 would rebind
    on any difference at all, and above that "skew" stops meaning anything.
    """
    resolved = dict(defaults)
    for field_name, resolved_key in (
        ("rebind_idle_seconds", "idle"),
        ("rebind_hard_seconds", "hard"),
    ):
        raw_value = raw.get(field_name)
        if raw_value is None:
            continue
        try:
            value = float(raw_value)
        except (TypeError, ValueError):
            warn_once(f"key pool {path}: {field_name} {raw_value!r} is not a number")
            return None
        if value < 0:
            warn_once(f"key pool {path}: {field_name} must not be negative")
            return None
        resolved[resolved_key] = value
    raw_ratio = raw.get("rebind_skew_ratio")
    if raw_ratio is not None:
        try:
            resolved["ratio"] = float(raw_ratio)
        except (TypeError, ValueError):
            warn_once(
                f"key pool {path}: rebind_skew_ratio {raw_ratio!r} is not a number"
            )
            return None

    if resolved["idle"] < 60:
        warn_once(
            f"key pool {path}: rebind_idle_seconds {resolved['idle']:g} < 60 — a "
            f"session idle for less than a minute still has a warm cache"
        )
        return None
    if resolved["hard"] < resolved["idle"]:
        warn_once(
            f"key pool {path}: rebind_hard_seconds {resolved['hard']:g} < "
            f"rebind_idle_seconds {resolved['idle']:g}"
        )
        return None
    if not 0.0 <= resolved["ratio"] <= 0.5:
        warn_once(
            f"key pool {path}: rebind_skew_ratio {resolved['ratio']:g} must be "
            f"within 0…0.5"
        )
        return None
    return resolved


def parse_max_cards_per_key(
    raw_value: Any,
    path: Path,
    *,
    default: int,
    env_value: str,
    env_name: str,
) -> Optional[int]:
    """Resolve the per-key slot limit: env override → file → default.

    Returns ``None`` when a *declared* value is unusable, which makes the caller
    reject the whole key file (an ambiguous limit is worse than a broken pool:
    it would put more cards on one account than the owner allowed). An absent
    field is not an error — it means the default.
    """
    file_value = raw_value
    if file_value is not None:
        if isinstance(file_value, bool) or not isinstance(file_value, int):
            try:
                file_value = int(str(file_value).strip())
            except (TypeError, ValueError):
                warn_once(
                    f"key pool {path}: max_cards_per_key {raw_value!r} is not an integer"
                )
                return None
    if env_value:
        try:
            env_value_int: Optional[int] = int(env_value)
        except ValueError:
            warn_once(
                f"key pool: {env_name}={env_value!r} is not an integer; "
                f"using the file value"
            )
            env_value_int = None
        if env_value_int is not None:
            if env_value_int < 1:
                warn_once(f"key pool: {env_name}={env_value_int} < 1; forcing 1")
                return 1
            return env_value_int
    if file_value is None:
        return default
    if file_value < 1:
        warn_once(f"key pool {path}: max_cards_per_key {file_value} < 1; forcing 1")
        return 1
    return file_value


def parse_keys(
    raw_keys: Any, path: Path, valid_roles: "AbstractSet[str]"
) -> Optional[Dict[int, Dict[str, Any]]]:
    """Normalise the ``keys`` array into ``{id: entry}``, or ``None`` if invalid.

    A key file is the one declaration that must be all-or-nothing: parsing the
    good half would hand cards a distribution the owner never wrote.
    """
    if not isinstance(raw_keys, list):
        warn_once(f"key pool {path}: 'keys' must be a list")
        return None
    keys: Dict[int, Dict[str, Any]] = {}
    for index, item in enumerate(raw_keys):
        if not isinstance(item, dict):
            warn_once(f"key pool {path}: keys[{index}] is not an object")
            return None
        raw_id = item.get("id")
        if raw_id is None or isinstance(raw_id, bool):
            warn_once(f"key pool {path}: keys[{index}] has no integer id")
            return None
        try:
            kid = int(raw_id)
        except (TypeError, ValueError):
            warn_once(f"key pool {path}: keys[{index}] has no integer id")
            return None
        if kid in keys:
            warn_once(f"key pool {path}: duplicate key id {kid}")
            return None
        role = str(item.get("role") or "").strip().lower()
        if role not in valid_roles:
            warn_once(
                f"key pool {path}: keys[{index}] role {role!r} must be "
                f"one of {sorted(valid_roles)}"
            )
            return None
        if not str(item.get("api_key") or "").strip():
            warn_once(f"key pool {path}: key id {kid} has an empty api_key")
            return None
        keys[kid] = {
            "id": kid,
            "role": role,
            "label": str(item.get("label") or f"key-{kid}"),
            "api_key": str(item["api_key"]).strip(),
            # ``excluded_from_cards`` is the owner's reservation for a key that
            # belongs to auxiliary/background work (e.g. the compression key).
            # Before this flag was read, such a key was handed to cards by the
            # ordinary free-slot scan, so compression and a card could fight
            # over one account. It only blocks NEW hand-outs: a card already
            # holding the key keeps it (see ``reserve_for_card`` reuse branch).
            "excluded_from_cards": bool(item.get("excluded_from_cards")),
        }
    return keys


def validate_background_roles(
    keys: Dict[int, Dict[str, Any]],
    background_ids: Set[int],
    path: Path,
    role_background: str,
) -> bool:
    """Every listed id exists, is ``background``, and no other key claims that role.

    This replaces the old "only one background key is allowed" rule: two keys
    are the owner's decision. What still must hold is that the list and the
    roles agree — a half-edited file that leaves key #8 out of both
    distributions would silently strand one account.
    """
    for kid in sorted(background_ids):
        if kid not in keys:
            warn_once(f"key pool {path}: background_key_ids entry {kid} is not in keys")
            return False
        if keys[kid]["role"] != role_background:
            warn_once(
                f"key pool {path}: key id {kid} must have role "
                f"{role_background!r} to serve as a background key"
            )
            return False
    for kid, entry in keys.items():
        if entry["role"] == role_background and kid not in background_ids:
            warn_once(
                f"key pool {path}: key id {kid} declares role "
                f"{role_background!r} but is not listed in background_key_ids "
                f"{sorted(background_ids)}"
            )
            return False
    return True


def label_ids(ids: List[int]) -> str:
    """``[1, 8]`` — one rendering for every message and CLI line."""
    return "[" + ", ".join(str(int(kid)) for kid in ids) + "]"
