"""pytest plugin: restore the PRE-FIX ``_telegram_adapter`` to prove the new tests are red.

Loaded with ``-p red_patch_old_adapter`` from the card tree (PYTHONPATH=.) so the three
multiplex tests run against the shipped-before implementation.
"""
from gateway import kanban_owner_mirror as mirror
from gateway.config import Platform


def _old_telegram_adapter(runner, profile=None):
    adapters = getattr(runner, "adapters", None) or {}
    adapter = adapters.get(Platform.TELEGRAM)
    if adapter is not None:
        return adapter
    resolver = getattr(runner, "_authorization_adapter", None)
    if resolver is None:
        return None
    try:
        return resolver(Platform.TELEGRAM, None)
    except Exception:
        return None


mirror._telegram_adapter = _old_telegram_adapter
