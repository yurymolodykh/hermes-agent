"""Pure-data factory for the ``kanban`` config block's owner delivery policy."""

#: Deliverable file types the owner accepts in a chat. Source, log and diff artifacts stay
#: on disk: they are re-readable evidence for the board, not a message.
OWNER_DELIVERY_ARTIFACT_EXTENSIONS = [
    ".pdf", ".docx", ".doc", ".xlsx", ".pptx", ".html", ".htm",
    ".png", ".jpg", ".jpeg", ".svg", ".webp", ".zip", ".csv", ".txt",
]


def code_card_guards_default() -> dict:
    """``kanban.code_card_guards``: the two machine guards against silent work loss.

    ``profiles`` names the development profiles whose cards edit code — such a card
    created without an explicit workspace kind gets a worktree (branch ``wt/<id>``)
    instead of the disposable scratch directory, or is refused.
    ``repos`` lists extra repositories a reported commit may legitimately live in; the
    board ``default_workdir``, the card's own workspace and the ops checkout are always
    checked, so a card whose commit sits in ops completes normally.
    """
    return {
        "enabled": True,
        "profiles": ["02-hermes-platform", "03-software-engineer", "15-sre-qa"],
        "repos": [],
    }


def owner_delivery_policy_default() -> dict:
    """``kanban.owner_delivery_policy``: decisions and final deliverables only.

    On the platforms listed here the notifier delivers just the categories an owner acts
    on — a request for their decision and the finished deliverables of a card (article +
    whitelisted files). Crashes, time-outs, comments, review handoffs and every other
    machine event stay on the board, and the creator's session is woken for a decision
    only. Other platforms (desktop ``local``, api_server, cron) are untouched.
    ``enabled: false`` restores the previous behaviour verbatim.
    """
    return {
        "enabled": True,
        "platforms": ["telegram"],
        "artifact_extensions": list(OWNER_DELIVERY_ARTIFACT_EXTENSIONS),
        # Operator-named analytical/operational lanes (postmortems, incident investigations,
        # review breakdowns): their terminal/artifact notifications are machine flow for the
        # owner and stay in the suppression journal instead of the Telegram chat. Fail-open:
        # an empty list suppresses nothing. Desktop (local) is never covered by this policy.
        "suppress_terminal_assignees": [],
        # Owner rule 23.12.2026: a completion with a text summary and no files IS a result —
        # it rides out as `final:summary` on every platform of the policy. Explicit opt-out for
        # file-only delivery; shipped default false so a new install never goes silent.
        "suppress_summary_only_completion": False,
        # Owner rule 20.12.2026: the author-duplicate Telegram message ("дубль автору")
        # repeats the same completion the owner already sees; true silences it and journals
        # the suppression (`logs/author-duplicate.jsonl`). false keeps the old behaviour.
        "suppress_author_duplicate": False,
    }


def mission_summary_default() -> dict:
    """``kanban.mission_summary``: one board picture in the owner's home channels.

    Card notifications follow the chat that spawned each card, so with several active chats
    the owner has no single view of what is moving and what is stuck. This watcher posts ONE
    summary — built from ``tasks`` + ``task_events``, no LLM — to the owner's Telegram and
    desktop chat: at most one issue per ``cadence_seconds`` inside the night window, plus one
    morning issue that is sent even on a still board (the owner asked to see the zero).
    A night tick with no board events sends nothing; it journals ``skipped:no-events``
    instead, so silence and "the watcher never ran" stay distinguishable.
    """
    return {
        "enabled": True,
        "tick_seconds": 300,
        "night_start": "21:00",
        "night_end": "09:00",
        "cadence_seconds": 7200,
        "max_per_night": 6,
        "morning_grace_seconds": 21600,
        "max_missions": 15,
        "reason_chars": 160,
    }


def mission_terminal_default() -> dict:
    """``kanban.mission_terminal`` — the terminal mission-итог format for the desktop ``local``
    channel. ``digest``: ``human`` (default for ``local``: a compact human-readable report with
    at most one ``::preview`` plus a durable full-digest file) or ``legacy`` (the historical
    one-``::preview``-per-artifact wall). The switch is one config line; telegram keeps legacy.
    """
    return {
        "digest": "human",
    }


def provider_slots_defaults() -> dict:
    """``kanban.provider_order`` and friends: the shared provider queue.

    A card owns no provider in advance; the dispatcher hands it one when a slot
    frees up (``hermes_cli.kanban_db_provider_slots``). Every key here is ``None``
    by default, and ``None`` means "no queue at all": the single global key-pool
    gate behaves exactly as it did before these keys existed.

    ``provider_order``      the queue, front to back - the first provider with a free
                            slot takes the card. A card's ``provider_override`` is its
                            PIN: it is tried alone first and the queue never moves it
                            (its own limit is still enforced).
    ``provider_slots``      per-provider concurrency: an int, or ``{day: n, night: n}``
                            for a provider with a narrower lane inside ``provider_day_window``.
                            A provider the table does not name is uncapped.
    ``provider_models``     optional model per provider; falls back to ``providers.<name>.model``.
    ``provider_by_model``   optional model -> provider: a card whose ``model_override`` is
                            listed and whose resolved provider sits on that provider's
                            endpoint is handed the mapped provider name instead (the slot
                            table does not name it, so no quota of the base provider is
                            spent). Absent = every card keeps the pin/queue provider.
    ``provider_day_window`` ["HH:MM", "HH:MM"] for the day/night split (default 08:00-20:00 MSK).
    ``provider_day_window_days`` weekday names (``mon``..``sun``) or numbers (``0``..``6``,
                            Monday = 0) on which ``provider_day_window`` applies. A day not in
                            the list is always night; the SHIPPED default is Mon-Fri (so a
                            pre-existing config keeps weekends all-night — an absent key must
                            not fall back to a seven-day window), and an explicit ``[]``/``null``
                            widens the window to all seven days. An unusable non-empty list
                            warns once and keeps the every-day window.
    """
    return {
        "provider_order": None,
        "provider_slots": None,
        "provider_models": None,
        "provider_by_model": None,
        "provider_day_window": None,
        # The Mon–Fri list is the shipped default on purpose (kept in lockstep with
        # ``kanban_db_provider_slots.DEFAULT_PROVIDER_DAY_WINDOW_DAYS``): a config.yaml
        # written before the key existed must keep weekends all-night, matching
        # ``day_window_days``' handling of the same situation.
        "provider_day_window_days": ["mon", "tue", "wed", "thu", "fri"],
    }
