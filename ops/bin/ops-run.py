#!/usr/bin/env python3
"""ops-run.py — обёртка запуска ops-задания (живой прогон в рабочей копии t_1cd9adc5).

Копия логики /home/hermes/workspaces/01-orchestrator/ops/bin/ops-run.py: запускает
bin/ops-<job>.py, ведёт failstreak (consecutive_failures), пишет end-запись в
logs/<job>.jsonl с result/exit. Использует OPS_STATE_DIR/OPS_LOG_DIR рабочей копии.
"""
from __future__ import annotations

import fcntl
import os.path
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import opslib

BIN_DIR = Path(__file__).resolve().parent
PYTHON = sys.executable or "/usr/bin/python3"


def failstreak_path(job: str) -> Path:
    return opslib.STATE_DIR / f"{job}.failstreak.json"


def read_failstreak(job: str) -> dict:
    return opslib.read_json(failstreak_path(job), {}) or {}


def update_failstreak(job: str, *, result: str) -> dict:
    record = read_failstreak(job)
    previous = int(record.get("consecutive_failures") or 0)
    now = opslib.utc_now()
    if result == "ok":
        failures = 0
        last_success = now
    else:
        failures = previous + 1
        last_success = record.get("last_success_ts") or ""
    updated = {
        "job": job,
        "consecutive_failures": failures,
        "last_success_ts": last_success,
        "last_result": result,
        "last_run_ts": now,
    }
    opslib.write_json_atomic(failstreak_path(job), updated)
    return updated


def _pulse_with(job: str, *, result: str, exit_code: int | None, extra: dict | None = None) -> None:
    streak = read_failstreak(job)
    payload = dict(extra or {})
    payload.update({
        "result": result,
        "exit": exit_code,
        "last_success_ts": streak.get("last_success_ts") or "",
        "consecutive_failures": int(streak.get("consecutive_failures") or 0),
        "runner": "systemd",
    })
    opslib.pulse(job, **payload)


def main(argv: list[str]) -> int:
    if not argv:
        return 78
    job = argv[0].strip()
    script = BIN_DIR / f"ops-{job}.py"
    if not script.is_file():
        return 78
    opslib.STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = opslib.STATE_DIR / f"{job}.lock"
    lock_fh = lock_path.open("a+")
    try:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 75
        extra = [a for a in argv[1:]]
        started = opslib.log_run_start(job, "systemd", [str(script), *extra])
        try:
            done = subprocess.run([PYTHON, str(script), *extra], capture_output=True,
                                  text=True, timeout=1800, check=False)
        except subprocess.TimeoutExpired:
            streak = update_failstreak(job, result="timeout")
            _pulse_with(job, result="timeout", exit_code=124, extra={"script": str(script)})
            opslib.log_run_end(job, started, result="timeout", exit=124,
                               consecutive_failures=streak["consecutive_failures"])
            return 124
        out = (done.stdout or "").strip()
        err = (done.stderr or "").strip()
        if out:
            print(out)
        if err:
            print(err, file=sys.stderr)
        if done.returncode == 0:
            streak = update_failstreak(job, result="ok")
            opslib.log_run_end(job, started, result="ok", exit=0,
                               consecutive_failures=streak["consecutive_failures"],
                               stdout=out[-2000:], stderr=err[-2000:])
        else:
            streak = update_failstreak(job, result="fail")
            opslib.log_run_end(job, started, result="fail", exit=done.returncode,
                               consecutive_failures=streak["consecutive_failures"],
                               stdout=out[-2000:], stderr=err[-2000:])
        return done.returncode
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        finally:
            lock_fh.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
