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
    ``provider_day_window`` ["HH:MM", "HH:MM"] for the day/night split (default 08:00-20:00 MSK).
    """
    return {
        "provider_order": None,
        "provider_slots": None,
        "provider_models": None,
        "provider_day_window": None,
    }
