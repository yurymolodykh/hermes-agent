"""Standalone-цикл диспетчера (`hermes kanban daemon --force`) обязан спрашивать hold.

Четвёртая дверь того же псевдодрейна 05.12.2026: CLI-проход guard получил, embedded
диспетчер шлюза проверял окно всегда, а standalone-цикл `--force` продолжал клеймить
карточки во время окна обслуживания. Пока хоть одна дверь открыта, окно не наступит
никогда — счётчик живых прогонов не дойдёт до нуля.

Все циклы здесь ОГРАНИЧЕНЫ: `stop_event` взводится из самого probe, а не из
`dispatch_once`, иначе ветка «под hold» не завершится никогда (поймано при первом
прогоне: pytest висел до таймаута).
"""

from __future__ import annotations

import threading
from pathlib import Path

OPS_SRC = Path("/home/hermes/.hermes/hermes-agent/hermes_cli/kanban_ops.py")


def _conn():
    class _Conn:
        def close(self):
            pass

    return _Conn()


def test_run_daemon_skips_ticks_while_held(monkeypatch):
    """Под hold тик не клеймит: dispatch_once не вызывается вовсе."""
    from hermes_cli import kanban_db_dispatch as kbd

    calls = {"dispatch": 0, "on_tick": 0, "hold_probes": 0}
    stop = threading.Event()

    def fake_dispatch(conn, **kw):
        calls["dispatch"] += 1
        return kbd.DispatchResult()

    def hold():
        calls["hold_probes"] += 1
        if calls["hold_probes"] >= 3:
            stop.set()          # выходим из цикла изнутри probe, а не из spawn
        return True

    monkeypatch.setattr(kbd, "dispatch_once", fake_dispatch)
    monkeypatch.setattr(kbd, "_kbc", type("X", (), {"connect": staticmethod(_conn)}))

    kbd.run_daemon(
        interval=0.01,
        stop_event=stop,
        should_hold=hold,
        on_tick=lambda res: calls.__setitem__("on_tick", calls["on_tick"] + 1),
    )

    assert calls["hold_probes"] >= 2, "guard обязан спрашиваться каждый тик"
    assert calls["dispatch"] == 0, "под hold ни один тик не должен клеймить карточки"
    assert calls["on_tick"] == 0


def test_run_daemon_dispatches_when_free(monkeypatch):
    """Без hold цикл работает как раньше — guard не глушит диспетчер."""
    from hermes_cli import kanban_db_dispatch as kbd

    calls = {"dispatch": 0, "on_tick": 0}
    stop = threading.Event()

    def fake_dispatch(conn, **kw):
        calls["dispatch"] += 1
        stop.set()
        return kbd.DispatchResult()

    monkeypatch.setattr(kbd, "dispatch_once", fake_dispatch)
    monkeypatch.setattr(kbd, "_kbc", type("X", (), {"connect": staticmethod(_conn)}))

    kbd.run_daemon(interval=0.01, stop_event=stop, should_hold=lambda: False,
                   on_tick=lambda res: calls.__setitem__("on_tick", calls["on_tick"] + 1))

    assert calls["dispatch"] == 1
    assert calls["on_tick"] == 1


def test_should_hold_failure_fails_open(monkeypatch):
    """Сломанный probe не должен останавливать доску: ошибка = «не держим»."""
    from hermes_cli import kanban_db_dispatch as kbd

    calls = {"dispatch": 0}
    stop = threading.Event()

    def fake_dispatch(conn, **kw):
        calls["dispatch"] += 1
        stop.set()
        return kbd.DispatchResult()

    def boom():
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(kbd, "dispatch_once", fake_dispatch)
    monkeypatch.setattr(kbd, "_kbc", type("X", (), {"connect": staticmethod(_conn)}))

    kbd.run_daemon(interval=0.01, stop_event=stop, should_hold=boom)

    assert calls["dispatch"] == 1, "ошибка probe — не повод держать доску"


def test_cli_daemon_wires_the_guard():
    """`_cmd_daemon` обязан передавать guard в run_daemon (иначе правка мертва)."""
    src = OPS_SRC.read_text(encoding="utf-8")
    assert "should_hold=_tick_guard" in src
    assert "_dispatch_hold()" in src
