"""Авто-разблокировка канбан-очереди: тесты профиля 01-orchestrator (t_0b656a7a).

Живая реализация (`kanban_auto_unblock.py`) и её тесты принадлежат профилю
01-orchestrator (`<profile>/scripts/`), не дереву hermes-agent: там их читает и
запускает cron-задача `kanban-auto-unblock` (job 71867d0c249d). Здесь тесты
профиля подгружаются в дерево ветки карточки, чтобы приёмка шла из hermes-agent
и проверяла ту же реализацию.

Путь к скриптам профиля берётся из `HERMES_AUTO_UNBLOCK_SCRIPTS`, по умолчанию —
`~/.hermes/profiles/01-orchestrator/scripts`. На хосте без профиля модуль
пропускается (skip), а не падает.
"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

PROFILE_SCRIPTS = Path(
    os.environ.get(
        "HERMES_AUTO_UNBLOCK_SCRIPTS",
        str(Path.home() / ".hermes" / "profiles" / "01-orchestrator" / "scripts"),
    )
)
TEST_FILE = PROFILE_SCRIPTS / "test_kanban_auto_unblock_whitelist.py"

if not TEST_FILE.exists():  # pragma: no cover - хост без профиля
    pytest.skip(f"нет тестов профиля 01-orchestrator: {TEST_FILE}",
                allow_module_level=True)

sys.path.insert(0, str(PROFILE_SCRIPTS))
_spec = importlib.util.spec_from_file_location(
    "profile_test_kanban_auto_unblock_whitelist", TEST_FILE)
assert _spec is not None and _spec.loader is not None, TEST_FILE
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

# Переэкспорт тест-функций профиля в пространство имён этого модуля: pytest
# собирает любые callable `test_*` из globals() модуля.
globals().update({name: obj for name, obj in vars(_mod).items()
                  if name.startswith("test_") and callable(obj)})
