"""Probe: drive the REAL kanban restart gate with the LIVE config and scripted counts.

No gateway is restarted: ``_stop_kanban_running_gate`` only reads the counts from the runner double
and the settings from ``/home/hermes/.hermes/config.yaml``. The probe proves the point of the split —
a live chat/managed turn (``turns=1``) with the board at ``max_running`` must release the gate on the
TURN budget (~90 s), not on the card ceiling (420 s) and never on 600 s.

Usage:  HERMES_HOME=/home/hermes/.hermes python probes/gate_turn_budget_probe.py <cards> <turns>
"""
from __future__ import annotations

import asyncio
import os
import sys
import time

from gateway import run_shutdown_kanban_gate as gate_mod
from gateway.restart import restart_gate_settings

CARDS = int(sys.argv[1]) if len(sys.argv) > 1 else 1
TURNS = int(sys.argv[2]) if len(sys.argv) > 2 else 1


class _Runner(gate_mod.GatewayKanbanRunningGateMixin):
    """Just the two count probes the gate reads; nothing of the stop path runs."""

    _restart_drain_timeout = 60.0
    _stop_requested_by_signal = False

    def _kanban_running_count(self) -> int:
        return CARDS

    def _awaitable_turn_count(self) -> int:
        return TURNS


class _Ctx:
    def __init__(self) -> None:
        self.started_at = time.monotonic()
        self.gate_leftover_runs = 0
        self.gate_leftover_budget_s = 0.0

    def elapsed(self) -> float:
        return time.monotonic() - self.started_at


async def main() -> None:
    settings = restart_gate_settings()
    print(f"live settings: card_ceiling={settings.timeout_s:.0f}s "
          f"turn_budget={settings.effective_turn_timeout_s:.0f}s max_running={settings.max_running}")
    print(f"scripted snapshot: cards={CARDS} turns={TURNS}")
    gw, ctx = _Runner(), _Ctx()
    started = time.monotonic()
    count, timed_out = await gw._stop_kanban_running_gate(ctx)
    elapsed = time.monotonic() - started
    print(f"RESULT gate_elapsed={elapsed:.1f}s last_count={count} timed_out={timed_out} "
          f"drain_leftover={ctx.gate_leftover_budget_s:.0f}s runs={ctx.gate_leftover_runs}")
    card = settings.timeout_s
    turn = settings.effective_turn_timeout_s
    if TURNS and CARDS <= settings.max_running:
        ok = elapsed < card and abs(elapsed - turn) <= 15.0
        print("VERDICT", "PASS — released on the TURN budget" if ok
              else f"FAIL — expected ~{turn:.0f}s, below the card ceiling {card:.0f}s")
    else:
        ok = elapsed >= card - 5.0
        print("VERDICT", "PASS — held to the CARD ceiling" if ok else f"FAIL — expected ~{card:.0f}s")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    os.environ.setdefault("GW_RESTART_UNIT", "hermes-gateway-probe.service")
    asyncio.run(main())
