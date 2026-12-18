"""Маркер окна, чей владелец умер, не должен держать крон и карточки до deadline.

Инцидент 05.12.2026 (t480s). `gw-restart-gzip.service` открыл окно и ждал простоя.
Скрипт остановили руками: SIGTERM-обработчик снял `.drain_request.json`, но окно
тогда ещё не умело сниматься (это закрыто отдельно) — и `.cron-maintenance-window.json`
жил до deadline, удерживая диспетчер карточек и такт крона при отсутствующей причине.
Даже с исправленным обработчиком остаётся SIGKILL/краш/OOM: снимать некому.

Правило: окно, объявленное ВНЕ процесса, который оно выводит из работы
(`survives_owner=False`), живо только пока живёт его автор. Окно самого шлюза
(`survives_owner=True`, дефолт) обязано пережить свой процесс — иначе оно не
покрывает промежуток, ради которого открыто.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

import pytest


@pytest.fixture()
def mw(tmp_path, monkeypatch):
    from cron import maintenance_window

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return maintenance_window


def _marker(home, *, pid, started_at, survives_owner, seconds=600, extra=None):
    now = datetime.now(timezone.utc)
    body = {
        "reason": "probe",
        "principal": "probe",
        "pid": pid,
        "started_at": (started_at or now).isoformat(),
        "deadline_at": (now + timedelta(seconds=seconds)).isoformat(),
        "survives_owner": survives_owner,
    }
    body.update(extra or {})
    (home / ".cron-maintenance-window.json").write_text(json.dumps(body), encoding="utf-8")


def test_dead_owner_releases_window(mw, tmp_path):
    """Владелец мёртв → окна нет, хотя deadline ещё в будущем."""
    _marker(tmp_path, pid=999_999, started_at=None, survives_owner=False)

    assert mw.window_active(tmp_path) is False
    assert mw.effective_hold(tmp_path) is None, "мёртвое окно не имеет права держать работу"


def test_live_owner_holds(mw, tmp_path):
    """Владелец жив → окно держит, как и раньше."""
    _marker(tmp_path, pid=os.getpid(), started_at=None, survives_owner=False)

    assert mw.window_active(tmp_path) is True
    assert mw.effective_hold(tmp_path) == "probe"


def test_recycled_pid_does_not_hold(mw, tmp_path):
    """pid переиспользован процессом, который стартовал ПОЗЖЕ маркера → владельца нет."""
    old = datetime.now(timezone.utc) - timedelta(hours=6)
    _marker(tmp_path, pid=os.getpid(), started_at=old, survives_owner=False)

    assert mw.window_active(tmp_path) is False


def test_gateway_window_survives_its_owner(mw, tmp_path):
    """Окно самого шлюза открыто процессом, который будет заменён — оно обязано жить."""
    _marker(tmp_path, pid=999_999, started_at=None, survives_owner=True)

    assert mw.window_active(tmp_path) is True
    assert mw.effective_hold(tmp_path) == "probe"


def test_expired_window_still_expires(mw, tmp_path):
    """Истечение по deadline не сломано правкой liveness."""
    _marker(tmp_path, pid=os.getpid(), started_at=None, survives_owner=True, seconds=-1)

    assert mw.window_active(tmp_path) is False


def test_marker_without_survives_owner_is_honoured(mw, tmp_path):
    """Старый маркер без нового поля читается как раньше — обратная совместимость."""
    now = datetime.now(timezone.utc)
    (tmp_path / ".cron-maintenance-window.json").write_text(json.dumps({
        "reason": "legacy",
        "principal": "old",
        "pid": 999_999,
        "started_at": now.isoformat(),
        "deadline_at": (now + timedelta(seconds=600)).isoformat(),
    }), encoding="utf-8")

    assert mw.window_active(tmp_path) is True


def test_gw_restart_planned_declares_owner_bound_window():
    """Скрипт планового рестарта обязан объявлять окно, умирающее вместе с ним."""
    from pathlib import Path

    src = Path("/home/hermes/workspaces/01-orchestrator/ops/bin/gw-restart-planned.py").read_text(
        encoding="utf-8")
    assert "survives_owner=False" in src
