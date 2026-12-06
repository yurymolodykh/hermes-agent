"""UpGreat Memory: local, governed, Russian-capable memory for Hermes."""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.append(str(_ROOT))

from provider import UpGreatMemoryProvider


def _load_config() -> dict:
    try:
        from hermes_cli.config import cfg_get, load_config
        cfg = load_config()
        value = cfg_get(cfg, "memory", "upgreat_memory", default={})
        return dict(value) if isinstance(value, dict) else {}
    except Exception:
        return {}


def register_memory_provider(ctx) -> None:
    ctx.register_memory_provider(UpGreatMemoryProvider(config=_load_config()))


def register(ctx) -> None:
    register_memory_provider(ctx)


__all__ = ["UpGreatMemoryProvider", "register", "register_memory_provider"]
