"""Drift guard: the CLI dispatch path must honour the same hold predicate as the gateway.

Why this exists (t480s, 05.12.2026). A planned restart opened the maintenance
window and wrote ``.drain_request.json``; the gateway's embedded dispatcher
correctly refused new cards (``_kanban_dispatch_allowed`` → ``effective_hold``),
but ``hermes kanban dispatch`` — called by hand and by the ``kanban-dispatch-backstop``
cron job — claimed cards anyway. Live runs therefore never reached zero, the
restart waited its full window, and the "drain" only ever held the chat path.
That is a pseudo-drain: the marker says quiescing, one road keeps taking work.
"""

from __future__ import annotations

import argparse


def _args(**kw):
    base = {"dry_run": False, "max": None, "failure_limit": None, "ignore_load": False,
            "json": False, "ignore_hold": False}
    base.update(kw)
    return argparse.Namespace(**base)


def test_dispatch_refused_while_window_open(monkeypatch, capsys):
    from hermes_cli import kanban_db_dispatch as kbd
    from hermes_cli import kanban_ops

    called = {"n": 0}

    def boom(*a, **kw):
        called["n"] += 1
        raise AssertionError("dispatch_once must not run under a hold")

    monkeypatch.setattr(kanban_ops, "_dispatch_hold", lambda: "gateway_draining")
    monkeypatch.setattr(kbd, "dispatch_once", boom)

    rc = kanban_ops._cmd_dispatch(_args())

    assert rc == 2, "a held dispatch must report a distinct, non-zero status"
    assert called["n"] == 0
    out = capsys.readouterr()
    assert "gateway_draining" in out.err


def test_ignore_hold_reaches_dispatch_once(monkeypatch):
    from hermes_cli import kanban_db_dispatch as kbd
    from hermes_cli import kanban_ops

    seen = {}

    def fake(conn, **kw):
        seen.update(kw)
        return kbd.DispatchResult()

    monkeypatch.setattr(kanban_ops, "_dispatch_hold", lambda: "gateway_draining")
    monkeypatch.setattr(kanban_ops.kbc, "connect_closing", _null_cm)
    monkeypatch.setattr(kbd, "dispatch_once", fake)

    rc = kanban_ops._cmd_dispatch(_args(ignore_hold=True))

    assert rc == 0
    assert seen, "the explicit escape hatch must still perform the pass"


def test_no_hold_runs_normally(monkeypatch):
    from hermes_cli import kanban_db_dispatch as kbd
    from hermes_cli import kanban_ops

    seen = {}

    def fake(conn, **kw):
        seen.update(kw)
        return kbd.DispatchResult()

    monkeypatch.setattr(kanban_ops, "_dispatch_hold", lambda: None)
    monkeypatch.setattr(kanban_ops.kbc, "connect_closing", _null_cm)
    monkeypatch.setattr(kbd, "dispatch_once", fake)

    assert kanban_ops._cmd_dispatch(_args()) == 0
    assert seen


class _null_cm:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False
