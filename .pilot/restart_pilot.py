"""Process-level pilot: a REAL SIGTERM reaches the real kanban running-gate.

Builds a minimal gateway runner over the shared shutdown double (the same one the contract tests
use), points the gate at a REAL scratch kanban DB holding one ``running`` card that finishes after
``--card-seconds``, installs the REAL signal handler, then this process gets SIGTERM from outside.

Evidence written as JSON: how long the gate waited, whether the "card" run was interrupted, and
whether the drain ran only after the running count fell.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sqlite3
import sys
import threading
import time

import gateway.run as gw_mod
import gateway.run_shutdown_kanban_gate as gate_mod


def _set_running(db_path: str, value: int) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE tasks SET status = ? WHERE id = 'pilot-card'",
            ("running" if value else "done",),
        )
        conn.commit()
    finally:
        conn.close()


def _make_fake_gateway_class():
    """The shared shutdown double, imported without pytest on the path (a pilot, not a test run)."""
    import importlib.util
    import types

    src = open("tests/gateway/test_shutdown_executor_quiesce.py", encoding="utf-8").read()
    body = src.split("class _FakeSessionDB")[1]
    module = types.ModuleType("pilot_fake_gateway")
    module.__dict__.update({
        "asyncio": asyncio, "concurrent": __import__("concurrent.futures", fromlist=["futures"]),
        "threading": threading, "OrderedDict": __import__("collections", fromlist=["OrderedDict"]).OrderedDict,
        "gw_mod": gw_mod,
    })
    exec(compile("class _FakeSessionDB" + body.split("\nclass ")[0] + "\n", "<fake>", "exec"), module.__dict__)
    exec(compile("class _FakeGateway" + body.split("class _FakeGateway")[1].split("\nclass ")[0] + "\n",
                 "<fake>", "exec"), module.__dict__)
    return module._FakeGateway


_FakeGateway = _make_fake_gateway_class()


class PilotGateway(_FakeGateway, gate_mod.GatewayKanbanRunningGateMixin):
    _announce_termination = gw_mod.GatewayShutdownMixin._announce_termination
    _termination_initiator = gw_mod.GatewayShutdownMixin._termination_initiator
    _kanban_gate_ceiling_s = gate_mod.GatewayKanbanRunningGateMixin._kanban_gate_ceiling_s

    def __init__(self, events, db_path, card_seconds, report_path):
        super().__init__(events)
        self.db_path = db_path
        self.card_seconds = card_seconds
        self.report_path = report_path
        self.drain_at = None
        self.card_finished_at = None
        self.gate_waited_s = None
        self._card_thread = None

    # The ONE seam the gate reads: the real DB count.
    def _kanban_running_count(self):
        conn = sqlite3.connect(self.db_path)
        try:
            return int(conn.execute("SELECT COUNT(*) FROM tasks WHERE status='running'").fetchone()[0])
        finally:
            conn.close()

    async def _drain_active_agents(self, timeout, cron_timeout=None):
        self.drain_at = time.monotonic()
        return {}, False

    def start_card(self):
        """Live work already in progress BEFORE the stop arrives: it ends on its own timer."""
        def _work():
            time.sleep(self.card_seconds)
            _set_running(self.db_path, 0)
            self.card_finished_at = time.monotonic()

        self._card_thread = threading.Thread(target=_work, name="pilot-card", daemon=True)
        self._card_thread.start()

    # NB: ``_stop_impl`` calls this as ``GatewayRunner._stop_kanban_running_gate(self, ctx)``, an
    # unbound lookup on GatewayRunner — a subclass override here would be bypassed, so the timing
    # wrapper is installed on the mixin itself in main().

    def _write_report(self):
        payload = {
            "pid": os.getpid(),
            "gate_waited_s": self.gate_waited_s,
            "card_seconds": self.card_seconds,
            "drain_after_card_finished": (
                None if self.drain_at is None or self.card_finished_at is None
                else self.drain_at >= self.card_finished_at
            ),
            "card_interrupted": (
                None if self.drain_at is None or self.card_finished_at is None
                else self.drain_at < self.card_finished_at
            ),
            "events": self._events,
        }
        with open(self.report_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, default=str)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--card-seconds", type=float, default=20.0)
    ap.add_argument("--report", required=True)
    args = ap.parse_args()

    gw = PilotGateway([], args.db, args.card_seconds, args.report)
    gw.stop = lambda **kw: gw_mod.GatewayRunner.stop(gw, **kw)  # type: ignore[method-assign]
    gw.start_card()

    # Time the real gate phase as production reaches it (unbound call on GatewayRunner).
    _real_gate = gate_mod.GatewayKanbanRunningGateMixin._stop_kanban_running_gate

    async def _timed_gate(self, ctx):
        started = time.monotonic()
        try:
            return await _real_gate(self, ctx)
        finally:
            self.gate_waited_s = time.monotonic() - started

    gate_mod.GatewayKanbanRunningGateMixin._stop_kanban_running_gate = _timed_gate
    gw_mod.GatewayRunner._stop_kanban_running_gate = _timed_gate

    handler = gw_mod._start_gateway_make_shutdown_signal_handler(gw, [False])

    async def _wait():
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, handler, signal.SIGTERM)
        print(f"pilot ready pid={os.getpid()} db={args.db} card_seconds={args.card_seconds}", flush=True)
        # Wait until the stop task the handler created has finished.
        while getattr(gw, "_stop_task", None) is None:
            await asyncio.sleep(0.05)
        await gw._stop_task

    try:
        asyncio.run(_wait())
    finally:
        if gw._card_thread is not None:
            gw._card_thread.join(timeout=args.card_seconds + 10)
        gw._write_report()
        print("pilot report written", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
