"""Live probe: a dead worker's key slot does not hold the ready queue.

Runs the REAL ``hermes`` CLI against an ISOLATED kanban root and key-pool state
(``HERMES_KANBAN_HOME`` — ``kanban_home()`` is root-anchored by design and
ignores ``HERMES_HOME``), while keeping the operator's profiles so the spawn
gate sees a real assignee.

Scenario, exactly as reported:

  1. a card reserves key #2 and its worker pid is already gone (the corpse),
  2. ``keypool status`` shows that reservation as STALE,
  3. ``dispatch --dry-run --json``: on the BASE tree every card is held in
     ``skipped_keypool_capped`` and nothing spawns — the dispatcher "stands
     still" on a pool where nothing is actually busy,
  4. on this branch the corpse does not count against capacity (a card spawns),
     and one real tick reaps it,
  5. ``keypool status`` has no STALE row afterwards.

Exit 0 when every check holds.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

TREE = Path(os.environ["PROBE_TREE"])  # health: allow HX005 -- a probe resolves its tree from PROBE_TREE at startup and never serves a profile
PY = "/home/hermes/.hermes/hermes-agent/.venv/bin/python"
ROOT = Path(os.environ["PROBE_ROOT"])  # health: allow HX005 -- a probe resolves its sandbox root from PROBE_ROOT at startup
KEYPOOL = ROOT / "kanban-keypool.json"
STATE = ROOT / "kanban-keypool.state.json"

ENV = {**os.environ, "PYTHONPATH": str(TREE),
       "HERMES_KANBAN_HOME": str(ROOT / "kanban-home"),
       "HERMES_KANBAN_KEYPOOL": str(KEYPOOL),
       "HERMES_KANBAN_KEYPOOL_STATE": str(STATE)}
for _drop in ("HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_TASK",
              "HERMES_KANBAN_RUN_ID", "HERMES_KANBAN_WORKSPACE",
              "HERMES_DELEGATED_CHILD_CONTEXT"):
    ENV.pop(_drop, None)
# The in-process reserve below must see the same isolated pool, not the live one.
os.environ.clear()
os.environ.update(ENV)


def hermes(*args: str) -> str:
    proc = subprocess.run([PY, "-m", "hermes_cli.main", *args], timeout=180,
                          cwd=str(TREE), env=ENV, capture_output=True, text=True)
    if proc.returncode != 0:
        print(f"!! {' '.join(args)} -> exit {proc.returncode}")
        print(proc.stdout[-1500:], proc.stderr[-2500:])
        raise SystemExit(1)
    return proc.stdout


def _corpse(kp) -> int:
    """Reserve key #2 for a task whose worker pid is already gone."""
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait(timeout=30)
    kp.reserve_for_card("t_corpse_run264", 264, pid=dead.pid)
    return dead.pid


def _stale_rows() -> list[str]:
    return [ln for ln in hermes("kanban", "keypool", "status").splitlines()
            if "STALE" in ln]


def scenario_capacity(kp) -> dict[str, bool]:
    """A corpse must not read as an occupied slot (the starvation itself)."""
    hermes("kanban", "init")
    pid = _corpse(kp)
    print(f"[A1] key #2 reserved for a dead pid {pid}")
    stale = _stale_rows()
    print(f"[A2] keypool status STALE rows: {len(stale)}")
    for ln in stale:
        print("     ", ln.strip())

    for i in range(3):
        hermes("kanban", "create", f"ready card {i}", "--assignee", "01-orchestrator")
    before = json.loads(hermes("kanban", "dispatch", "--dry-run", "--json"))
    capped = before["skipped_keypool_capped"]
    print(f"[A3] dry-run with the corpse: spawned={len(before['spawned'])} "
          f"keypool_capped={len(capped)}")
    print(f"[A4] the same dry-run reaped: "
          f"{[r.get('task_id') for r in (before.get('keypool_reaped') or [])]}")
    return {
        # BASE: 0 spawned and all 3 capped — the dispatcher stands still.
        "the corpse does not hold the ready queue": len(before["spawned"]) >= 1,
        "a dead slot is reported as reaped": [
            r.get("task_id") for r in (before.get("keypool_reaped") or [])
        ] == ["t_corpse_run264"],
    }


def scenario_tick(kp) -> dict[str, bool]:
    """One real tick releases the slot; no STALE row survives it."""
    hermes("kanban", "init")
    pid = _corpse(kp)
    print(f"[B1] key #2 reserved for a dead pid {pid}")
    stale = _stale_rows()
    print(f"[B2] keypool status STALE rows: {len(stale)}")

    # ``--max 0`` still runs reclaim + the key-pool sweep, spawning nothing.
    ticked = json.loads(hermes("kanban", "dispatch", "--json", "--max", "0"))
    reaped = [r.get("task_id") for r in (ticked.get("keypool_reaped") or [])]
    print(f"[B3] one tick: spawned={len(ticked['spawned'])} reaped={reaped}")

    stale2 = _stale_rows()
    print(f"[B4] keypool status STALE rows after: {len(stale2)}")
    return {
        "the symptom is present before the tick": len(stale) >= 1,
        "one tick reaps the corpse's slot": reaped == ["t_corpse_run264"],
        "no STALE row at the end": stale2 == [],
    }


def main() -> int:
    (ROOT / "kanban-home").mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(TREE))
    from agent import kanban_key_pool as kp

    def _fresh_pool() -> None:
        KEYPOOL.write_text(json.dumps({
            "version": 1, "enabled": True, "base_url": "https://llm.example.test/openai",
            "provider": "letovo", "background_key_id": 1, "max_cards_per_key": 1,
            "keys": [
                {"id": 1, "label": "background", "role": "background", "api_key": "BG"},
                {"id": 2, "label": "account-02", "role": "card", "api_key": "C2"},
            ],
        }), encoding="utf-8")
        kp.reset_process_cache()

    checks: dict[str, bool] = {}
    for name, scenario in (("capacity", scenario_capacity), ("tick", scenario_tick)):
        print(f"=== {name}")
        import shutil
        shutil.rmtree(ROOT / "kanban-home", ignore_errors=True)
        _fresh_pool()
        checks.update(scenario(kp))
        print()

    print("RESULTS")
    for name, ok in checks.items():
        print(f"  {'OK  ' if ok else 'FAIL'} {name}")
    ok = all(checks.values())
    print("\nRESULT:", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
