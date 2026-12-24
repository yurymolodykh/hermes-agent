"""One shared queue, one key per card: provider-slot assignment for the dispatcher.

The owner's model (02.12.2026): a card owns no provider in advance. When a
vacancy opens the dispatcher takes the next ready card and hands it a key —
either the Letovo pool or the KTS endpoint. Capacity is per provider:

```yaml
kanban:
  provider_order: [deepseek-kb, letovo]     # the queue order the owner fixed
  provider_slots:
    deepseek-kb: 3                          # round the clock, OVER the Letovo pool
    letovo: {day: 1, night: 6}              # daytime window below
  provider_models:                          # optional; defaults to providers.<name>.model
    deepseek-kb: deepseek-v4-flash-local
  provider_by_model:                        # optional: a card with this model resolved to a
    qwen4-35b-a3b: letovo-qwen4             #   provider on the mapped endpoint gets that name
  provider_day_window: ["08:00", "20:00"]   # Letovo day/night switch
  provider_day_window_days: [mon, tue, wed, thu, fri]  # default; weekends are always night
```

Three rules this module owns, and nothing else does:

* **A pin wins.** ``provider_override`` (set by a human at create time) is the
  card's provider; the queue never moves it. Its limit is still enforced —
  an over-pinned provider defers the card instead of over-subscribing it.
* **The queue is the order, not a rotation.** ``provider_order`` is walked
  front to back; the first provider with a free slot under its limit (and, for
  the pooled provider, a free pool key) takes the card. Nothing is sticky per
  card beyond the recorded assignment.
* **Absence is today's behaviour.** No ``provider_order``/``provider_slots``
  config ⇒ :func:`assign_slot_for_card` returns ``None`` and the dispatcher
  keeps the single global key-pool gate it had before this module existed.

``provider_day_window_days`` narrows the daytime window to the listed weekdays
(``mon``…``sun``, or ``0``…``6`` with Monday as ``0``): on any other weekday the
provider is **always** night, so a weekend keeps the wide night limit all day.
The Mon–Fri list is the shipped default for an absent key; an explicit ``[]`` or
``null`` widens the window to all seven days.

The assignment is recorded on the task (``assigned_provider`` /
``assigned_model``) plus one ``provider_assigned`` event, so the fact of the
hand-out is durable, audit-able and readable by the gateway when it builds the
worker's launch policy. Capacity is counted from ``status='running'`` rows with
that assignment, so a finished run frees its slot by itself.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from datetime import time as dt_time
from datetime import timedelta
from datetime import timezone
from typing import Any
from typing import Optional

log = logging.getLogger(__name__)

DEFAULT_DAY_WINDOW = ("08:00", "20:00")
DEFAULT_TZ = "Europe/Moscow"
_FALLBACK_TZ = timezone(timedelta(hours=3))

# Kept in lockstep with ``config_defaults_kanban.DEFAULT_CONFIG`` (the shipped
# default documented there): an ABSENT ``provider_day_window_days`` key must
# resolve to Mon–Fri, so a dispatcher started from a profile config.yaml written
# before the key existed keeps the weekday rule instead of silently applying the
# daytime window at weekends.
DEFAULT_PROVIDER_DAY_WINDOW_DAYS: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri")

_DAY_NAMES = {
    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
}

_log_warned: set[str] = set()


def _warn_once(key: str, message: str, *args: Any) -> None:
    """WARN once per distinct bad-config value; a 60s tick must not spam."""
    if key in _log_warned:
        return
    _log_warned.add(key)
    log.warning(message, *args)


def _parse_day_of_week(raw: Any) -> Optional[int]:
    """``"mon"``/``"Mon"``/``0`` -> ``0`` (Monday); anything else -> ``None``."""
    if isinstance(raw, bool):  # bool is an int subclass; not a weekday
        return None
    if isinstance(raw, int):
        return raw if 0 <= raw <= 6 else None
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in _DAY_NAMES:
            return _DAY_NAMES[text]
        if text.isdigit():
            value = int(text)
            return value if 0 <= value <= 6 else None
    return None


def _parse_days(raw: Any) -> Optional[frozenset[int]]:
    """``kanban.provider_day_window_days`` -> the weekdays the window applies to.

    Three outcomes, deliberately distinguishable:

    * ``frozenset({...})`` — only the listed weekdays get the daytime window; a
      day not in the list is **always** night.
    * ``None`` — the window applies to **all seven days**. That is what an
      explicit empty list and an explicit ``null`` mean (an owner's choice to
      widen the window, so no warning).
    * ``None`` — "every day", also the fallback for an unusable non-empty list
      (a typo must not silently flip weekend day-limits the wrong way, so it is
      treated as all-days with a single WARN).

    An ABSENT key never reaches this function: :func:`load_slot_config` resolves
    it to the shipped Mon–Fri default via the config merge and ``.get()``.
    """
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)) and not raw:
        return None
    days: set[int] = set()
    if isinstance(raw, (list, tuple)) and raw:
        for item in raw:
            day = _parse_day_of_week(item)
            if day is None:
                days = set()
                break
            days.add(day)
    if not days:
        _warn_once(
            f"provider-days:{raw!r}",
            "provider slots: invalid kanban.provider_day_window_days=%r (expected a "
            "non-empty list of mon..sun or 0..6, Monday = 0); the daytime window "
            "applies to every day of the week",
            raw,
        )
        return None
    return frozenset(days)


@dataclass(frozen=True)
class SlotConfig:
    """The parsed, usable provider-slot configuration of one tick."""

    order: tuple[str, ...]
    slots: dict[str, Any]              # provider -> int | {"day": n, "night": n}
    models: dict[str, str]             # provider -> model (may be empty)
    day_window: tuple[dt_time, dt_time]
    tz: Any                            # tzinfo
    days: Optional[frozenset[int]] = None  # weekdays the daytime window applies to
    pool_provider: Optional[str] = None
    model_providers: dict[str, str] = field(default_factory=dict)  # model -> provider
    provider_endpoints: dict[str, str] = field(default_factory=dict)  # provider -> base_url

    def is_pool_endpoint(self, provider: Optional[str]) -> bool:
        """True when ``provider`` spends a key of the pool (same endpoint or the pool name)."""
        if not provider:
            return False
        if provider == self.pool_provider:
            return True
        url = self.provider_endpoints.get(provider)
        pool_url = self.provider_endpoints.get(self.pool_provider or "")
        return bool(url and pool_url and url == pool_url)

    def limit(self, provider: str, now: Optional[float] = None) -> Optional[int]:
        """Concurrent cards allowed for ``provider`` at ``now``; ``None`` = uncapped."""
        raw = self.slots.get(provider)
        if raw is None:
            return None
        if isinstance(raw, dict):
            day_limit = _as_positive_int(raw.get("day"))
            night_limit = _as_positive_int(raw.get("night"))
            local = datetime.fromtimestamp(
                float(now) if now is not None else _now(), self.tz
            )
            hour = local.timetz().replace(tzinfo=None)
            start, end = self.day_window
            in_day = start <= hour < end
            if self.days is not None and local.weekday() not in self.days:
                # A weekday outside ``provider_day_window_days`` is always night.
                in_day = False
            picked = day_limit if in_day else night_limit
            return picked if picked is not None else (night_limit if in_day else day_limit)
        return _as_positive_int(raw)


def _now() -> float:
    import time

    return time.time()


def _as_positive_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 1 else None


def _parse_time(raw: Any) -> Optional[dt_time]:
    if not isinstance(raw, str):
        return None
    try:
        hours, minutes = raw.strip().split(":")
        return dt_time(int(hours), int(minutes))
    except (AttributeError, TypeError, ValueError):
        return None


def _kanban_section() -> dict[str, Any]:
    try:
        from hermes_cli.config import load_config_readonly

        section = (load_config_readonly() or {}).get("kanban")
        return section if isinstance(section, dict) else {}
    except Exception:  # health: allow BLE001 -- config trouble must not stop dispatch
        log.warning("provider slots: cannot read kanban config", exc_info=True)
        return {}


def _provider_model_map() -> dict[str, str]:
    """``providers.<name>.model`` — the SHIPPED pairing behind ``provider_models``."""
    try:
        from hermes_cli.config import load_config_readonly

        providers = (load_config_readonly() or {}).get("providers") or {}
    except Exception:  # health: allow BLE001 -- an unreadable config only costs the pairing
        return {}
    out: dict[str, str] = {}
    for name, entry in providers.items():
        if isinstance(entry, dict):
            model = entry.get("model")
            if isinstance(model, str) and model.strip():
                out[str(name)] = model.strip()
    return out


def _provider_endpoints() -> dict[str, str]:
    """``providers.<name>.base_url`` — the endpoint each provider name resolves to.

    Behind ``kanban.provider_by_model``: the mapped provider is the SAME endpoint
    under a second name, so only a card resolved to that endpoint is remapped.
    """
    try:
        from hermes_cli.config import load_config_readonly

        providers = (load_config_readonly() or {}).get("providers") or {}
    except Exception:  # health: allow BLE001 -- an unreadable config only costs the pairing
        return {}
    out: dict[str, str] = {}
    for name, entry in providers.items():
        if isinstance(entry, dict):
            url = entry.get("base_url")
            if isinstance(url, str) and url.strip():
                out[str(name)] = url.strip().rstrip("/").lower()
    return out


def load_slot_config() -> Optional[SlotConfig]:
    """The usable slot configuration, or ``None`` (= today's single-gate behaviour)."""
    section = _kanban_section()
    raw_order = section.get("provider_order")
    raw_slots = section.get("provider_slots")
    if not isinstance(raw_order, (list, tuple)) or not raw_order:
        return None
    if not isinstance(raw_slots, dict) or not raw_slots:
        return None
    order = tuple(str(p).strip() for p in raw_order if str(p or "").strip())
    if not order:
        return None
    slots = {str(k).strip(): v for k, v in raw_slots.items() if str(k or "").strip()}
    if not slots:
        return None
    models = _provider_model_map()
    raw_models = section.get("provider_models")
    if isinstance(raw_models, dict):
        for name, value in raw_models.items():
            if isinstance(value, str) and value.strip():
                models[str(name)] = value.strip()
    model_providers: dict[str, str] = {}
    raw_by_model = section.get("provider_by_model")
    if isinstance(raw_by_model, dict):
        for model_name, provider_name in raw_by_model.items():
            if (isinstance(model_name, str) and model_name.strip()
                    and isinstance(provider_name, str) and provider_name.strip()):
                model_providers[model_name.strip()] = provider_name.strip()
    window = DEFAULT_DAY_WINDOW
    raw_window = section.get("provider_day_window")
    if isinstance(raw_window, (list, tuple)) and len(raw_window) == 2:
        start, end = _parse_time(raw_window[0]), _parse_time(raw_window[1])
        if start is not None and end is not None and start < end:
            window = (raw_window[0], raw_window[1])
        else:
            log.warning(
                "provider slots: invalid kanban.provider_day_window=%r; using %s",
                raw_window, "/".join(DEFAULT_DAY_WINDOW),
            )
    day_window = (_parse_time(window[0]) or dt_time(8, 0), _parse_time(window[1]) or dt_time(20, 0))
    tz: Any = _FALLBACK_TZ
    name = str(section.get("day_window_tz") or DEFAULT_TZ).strip() or DEFAULT_TZ
    try:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(name)
    except Exception:  # health: allow BLE001 -- no tz database: fixed UTC+3 keeps the window meaningful
        tz = _FALLBACK_TZ
    # An ABSENT ``provider_day_window_days`` key resolves to the shipped Mon–Fri
    # default (the config merge injects it, and this fallback covers a backend
    # that skips the merge); an explicit ``[]``/``null`` widens the window to all
    # seven days.
    days = _parse_days(section.get("provider_day_window_days", DEFAULT_PROVIDER_DAY_WINDOW_DAYS))
    return SlotConfig(
        order=tuple(dict.fromkeys(order)), slots=slots, models=models,
        day_window=day_window, tz=tz, days=days, pool_provider=_pool_provider(),
        model_providers=model_providers, provider_endpoints=_provider_endpoints(),
    )


def _pool_provider() -> Optional[str]:
    """The provider the Letovo key pool owns, or ``None`` when no pool is configured."""
    try:
        from hermes_cli.kanban_db_keypool import pool_provider

        return pool_provider()
    except Exception:  # health: allow BLE001 -- pool trouble must not stop dispatch
        return None


def running_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Cards in ``running`` per provider on THIS board (fail-open).

    A card started before the queue existed has no ``assigned_provider`` but may
    already hold a provider through ``provider_override``; counting only the
    assignment let those cards occupy keys invisibly and the table over-subscribe
    on the very first tick after the feature was switched on.
    """
    try:
        rows = conn.execute(
            "SELECT COALESCE(NULLIF(assigned_provider, ''), "
            "NULLIF(provider_override, '')) AS prov, COUNT(*) FROM tasks "
            "WHERE status = 'running' GROUP BY prov"
        ).fetchall()
    except sqlite3.Error:
        log.warning("provider slots: cannot count running cards by provider", exc_info=True)
        return {}
    counts: dict[str, int] = {}
    for prov, n in rows:
        if not prov:
            continue
        name = _provider_name(prov)
        counts[name] = counts.get(name, 0) + int(n)
    return counts


def running_counts_other_boards(board: Optional[str] = None) -> dict[str, int]:
    """Same count across every OTHER board: the keys are host-wide, not per board."""
    from hermes_cli import kanban_db as _kb
    from hermes_cli import kanban_db_connect as _kbc

    try:
        current = str(_kb.kanban_db_path(board=board).expanduser().resolve())
    except (OSError, RuntimeError, ValueError):
        current = None
    try:
        boards = _kb.list_boards(include_archived=False)
    except Exception:  # health: allow BLE001 -- no registry: this board's count stands alone
        return {}
    total: dict[str, int] = {}
    for meta in boards:
        slug = meta.get("slug") or _kb.DEFAULT_BOARD
        try:
            path = _kb.kanban_db_path(board=slug).expanduser()
            if current is not None and str(path.resolve()) == current:
                continue
            if not path.exists():
                continue
            other = _kbc.connect(board=slug)
            try:
                for name, count in running_counts(other).items():
                    total[name] = total.get(name, 0) + count
            finally:
                try:
                    other.close()
                except sqlite3.Error:
                    pass
        except Exception:  # health: allow BLE001 -- one unreadable board is skipped, never fatal
            log.warning("provider slots: skipping board %r", slug, exc_info=True)
    return total


@dataclass
class Assignment:
    """What a card was handed, and why."""

    provider: str
    model: Optional[str]
    source: str  # "pin" | "queue"


def _capacity_left(cfg: SlotConfig, provider: str, counts: dict[str, int],
                   now: Optional[float], reserved: int = 0) -> bool:
    limit = cfg.limit(provider, now)
    if limit is None:
        return True
    if counts.get(provider, 0) >= limit:
        return False
    if provider == cfg.pool_provider:
        # The pool is the real ceiling for its own provider: the configured
        # number can only narrow it, never lend keys that do not exist.
        from hermes_cli.kanban_db_keypool import keypool_free_slots

        # The pool is also the ceiling *within* one tick: a key handed to an
        # earlier card in the same pass is already spoken for, so the free count
        # must be read net of ``reserved`` -- otherwise six cards are handed out
        # against two keys and four workers die at key resolution.
        return keypool_free_slots() - reserved > 0
    return True


def _model_target(cfg: SlotConfig, model: Optional[str]) -> Optional[str]:
    """``kanban.provider_by_model`` -> the provider name a ``model`` card must get."""
    name = _text(model)
    if not name:
        return None
    return cfg.model_providers.get(name) or None


def _remapped(cfg: SlotConfig, model: Optional[str], provider: str,
              source: str, reserved: int = 0) -> Optional[Assignment]:
    """The model's mapped provider when ``provider`` is the same endpoint under its base name.

    Owner's rule (22.12.2026): a qwen4 card must not spend
    ``kanban.provider_slots.letovo``. A card whose ``model_override`` is listed
    under ``kanban.provider_by_model`` and whose resolved provider sits on the
    mapped provider's endpoint is handed the mapped name (``letovo-qwen4``),
    which the slot table does not name — no quota of the base provider is
    spent, and the key pool follows the endpoint as it always did. A card
    resolved to a different endpoint (halogen, deepseek-kb) is not touched.
    """
    target = _model_target(cfg, model)
    if not target or target == provider:
        return None
    base_url = cfg.provider_endpoints.get(provider)
    target_url = cfg.provider_endpoints.get(target)
    if not base_url or base_url != target_url:
        return None
    if cfg.is_pool_endpoint(target):
        # The mapped name is outside the SLOT table, not outside the KEY pool:
        # the pool still bounds how many keys the endpoint can hand out.
        from hermes_cli.kanban_db_keypool import keypool_free_slots

        if keypool_free_slots() - reserved <= 0:
            return None
    return Assignment(provider=target, model=_text(model), source=source)


def choose(cfg: SlotConfig, counts: dict[str, int], *, pinned: Optional[str],
           now: Optional[float] = None, reserved: int = 0,
           model: Optional[str] = None) -> Optional[Assignment]:
    """Pick the provider for one card; ``None`` = no capacity anywhere.

    A pinned provider is tried alone (the queue never moves a pin), then the
    configured order. ``counts`` is the live tally the caller keeps for this
    tick, so two cards in one tick cannot both take the last slot. ``model``
    is the card's ``model_override``: see :func:`_remapped` for the
    ``kanban.provider_by_model`` hand-out.
    """
    if pinned:
        remapped = _remapped(cfg, model, pinned, "pin", reserved)
        if remapped is not None:
            return remapped
        if pinned not in cfg.slots:
            # A pin to an unmanaged provider keeps its own key/endpoint: the slot
            # table only governs providers it names. But a pin that sits ON THE POOL
            # ENDPOINT (same base_url as the pool's provider — ``letovo-qwen4`` on
            # the letovo endpoint) still spends pool keys: the worker resolves its
            # key by base_url, so spawning it with the pool full dies at key
            # resolution (exit 79) and burns the run — the bypass window 2 measured
            # as 53 key_slot_wait + 53 worker_lost, 49 of them this pin
            # (t_97843aa9). The pool bounds it too: wait cheaply instead.
            if cfg.is_pool_endpoint(pinned):
                from hermes_cli.kanban_db_keypool import keypool_free_slots
                if keypool_free_slots() - reserved <= 0:
                    return None
            return Assignment(provider=pinned, model=cfg.models.get(pinned), source="pin")
        if _capacity_left(cfg, pinned, counts, now, reserved):
            return Assignment(provider=pinned, model=cfg.models.get(pinned), source="pin")
        return None
    for provider in cfg.order:
        remapped = _remapped(cfg, model, provider, "queue", reserved)
        if remapped is not None:
            # The mapped name is outside the slot table: no quota is spent.
            return remapped
        if _capacity_left(cfg, provider, counts, now, reserved):
            return Assignment(provider=provider, model=cfg.models.get(provider), source="queue")
    return None


def record_assignment(conn: sqlite3.Connection, task_id: str, assignment: Assignment,
                      *, dry_run: bool) -> None:
    """Persist the hand-out (columns + one event) unless the row already says it."""
    if dry_run:
        return
    from hermes_cli import kanban_db as _kb

    with _kb.write_txn(conn):
        conn.execute(
            "UPDATE tasks SET assigned_provider = ?, assigned_model = ? WHERE id = ?",
            (assignment.provider, assignment.model, task_id),
        )
        _kb._append_event(
            conn, task_id, "provider_assigned",
            {"provider": assignment.provider, "model": assignment.model,
             "source": assignment.source},
        )


def choose_for_row(row: Any, cfg: SlotConfig, counts: dict[str, int],
                   *, now: Optional[float] = None,
                   reserved: int = 0) -> Optional[Assignment]:
    """Pick the provider for one lane row WITHOUT persisting or counting it.

    The caller records the hand-out only once the card is actually claimed, so a
    card that loses the claim race or is held at a later gate does not leave a
    ``provider_assigned`` event behind on every tick. Fails open to ``None`` on a
    probe error, which the caller reads as "no capacity" — the card stays
    ``ready`` and costs nothing.
    """
    try:
        pinned = _provider_name(row["provider_override"]) or None
        card_model = _text(row["model_override"]) or None
        assignment = choose(cfg, counts, pinned=pinned, now=now, reserved=reserved,
                            model=card_model)
        if assignment is None:
            return None
        if assignment.source == "pin":
            model = card_model or assignment.model
            return Assignment(provider=assignment.provider, model=model, source="pin")
        if card_model and assignment.provider == _model_target(cfg, card_model):
            return Assignment(provider=assignment.provider, model=card_model, source="queue")
        return assignment
    except Exception:  # health: allow BLE001 -- slot bookkeeping must never stop a tick
        log.warning("provider slots: choosing a provider failed", exc_info=True)
        return None


def _text(value: Any) -> str:
    return str(value or "").strip()


def _provider_name(value: Any) -> str:
    """Cards pin providers as ``custom:letovo``; the slot table speaks bare names."""
    name = _text(value)
    if name.startswith("custom:"):
        name = name[len("custom:"):].strip()
    return name


def pool_is_the_blocker(row: Any, cfg: SlotConfig, *, reserved: int = 0,
                        free_slots=None) -> bool:
    """True when a deferred card was held by the KEY POOL, not by a provider limit.

    With a queue configured, every refusal used to be reported as
    ``skipped_no_capacity`` ("no free provider slot"). When the queue's pooled
    provider is the one with nothing left, the truth is the key pool: six cards
    held a six-key pool full while the dispatch log said "deferred (no free
    provider slot)" — the same masking as the ``rate_limited`` exit code, one
    layer up (04.12.2026). The pool is named only when it is actually the
    ceiling: the card could be queued onto it, and its keys (net of what this
    tick already handed out) are gone.
    """
    pool = cfg.pool_provider
    if not pool:
        return False
    pinned = _provider_name(row["provider_override"]) or None
    # A pin to another provider is never held by the pool — unless the pin sits
    # on the pool endpoint itself under a second name (``letovo-qwen4``): its
    # worker spends pool keys too, so the pool is the ceiling (t_97843aa9).
    candidates = (pinned,) if (pinned and pinned in cfg.slots) else tuple(cfg.order)
    if pool not in candidates and not (pinned and cfg.is_pool_endpoint(pinned)):
        return False
    if free_slots is None:
        from hermes_cli.kanban_db_keypool import keypool_free_slots as free_slots
    try:
        return int(free_slots() or 0) - int(reserved or 0) <= 0
    except Exception:  # health: allow BLE001 -- a broken pool must never stop a tick
        return False


def lane_gate(row: Any, *, slot_cfg: Optional[SlotConfig], slot_counts: Optional[dict[str, int]],
              spawned_this_tick: int, keypool_exempt: bool,
              keypool_free=lambda reserve=0: True,
              pool_reserved: int = 0,
              keypool_free_slots=None) -> tuple[Optional[Assignment], Optional[str]]:
    """Hand one lane row a provider, or name the ``DispatchResult`` bucket it waits in.

    One branch for the dispatcher: with the queue configured the card is handed a
    provider and measured against THAT provider's limit; without it the single
    global key-pool gate the dispatcher always had applies. A skipped card costs
    nothing and stays ``ready``.
    """
    if slot_cfg is not None:
        # The pool's ceiling is a count of KEYS, so only pool hand-outs may
        # reserve against it; a card given KTS in this same tick frees no key
        # and must not shrink the pool (D6).
        assignment = choose_for_row(row, slot_cfg, slot_counts or {},
                                    reserved=pool_reserved)
        if assignment is not None:
            return assignment, None
        # A full key pool is capacity on the POOL axis, and it must be named as such: the
        # board's own words are "no free card key", not "no free provider slot".
        if pool_is_the_blocker(row, slot_cfg, reserved=pool_reserved,
                               free_slots=keypool_free_slots):
            return None, "skipped_keypool_capped"
        return None, "skipped_no_capacity"
    if not keypool_exempt and not keypool_free(reserve=spawned_this_tick):
        return None, "skipped_keypool_capped"
    return None, None


def apply_assignment(conn: sqlite3.Connection, claimed: Any, assignment: Assignment,
                     counts: Optional[dict[str, int]]) -> None:
    """Persist the hand-out for a card we have just claimed and count the slot.

    Called only under a won claim: a card that loses the claim race must not
    leave a ``provider_assigned`` event behind on every tick.
    """
    record_assignment(conn, claimed.id, assignment, dry_run=False)
    if counts is not None:
        claim_slot(counts, assignment)
    claimed.assigned_provider = assignment.provider
    claimed.assigned_model = assignment.model


def claim_slot(counts: dict[str, int], assignment: Assignment) -> None:
    """Count this tick's claim so the next card in the SAME tick sees it taken."""
    counts[assignment.provider] = counts.get(assignment.provider, 0) + 1


def tick_state(conn: sqlite3.Connection, board: Optional[str]) -> tuple[Optional[SlotConfig], dict[str, int]]:
    """Config plus the live per-provider tally for one dispatch tick.

    The tally is host-wide (the keys are), starts from ``running`` rows on this
    board and every other board, and is then kept in memory so two cards in one
    tick cannot both take the last slot. ``(None, {})`` when the config keys are
    absent: the dispatcher then keeps its single global key-pool gate.
    """
    cfg = load_slot_config()
    if cfg is None:
        return None, {}
    counts = running_counts(conn)
    for name, count in running_counts_other_boards(board).items():
        counts[name] = counts.get(name, 0) + count
    return cfg, counts
