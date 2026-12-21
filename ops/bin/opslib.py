#!/usr/bin/env python3
"""opslib.py — общий контракт эксплуатационных скриптов ops/.

Развёрнуто в рабочей копии карточки t_1cd9adc5 для живого прогона gw-restart-ledger.
Источник-копия: /home/hermes/workspaces/01-orchestrator/ops/bin/opslib.py (без изменений).
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

OPS_ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = Path(os.environ.get("OPS_STATE_DIR") or (OPS_ROOT / "state"))
LOGS_DIR = Path(os.environ.get("OPS_LOG_DIR") or (OPS_ROOT / "logs"))
REGISTRY_PATH = OPS_ROOT / "protected-registry.yaml"
EXPECTED_JOBS_PATH = OPS_ROOT / "expected-jobs.yaml"
MAINTENANCE_FLAG = STATE_DIR / "maintenance.flag"

PROFILE_SCRIPTS = OPS_ROOT / "profile-scripts"
MSK = timezone(timedelta(hours=3))
HERMES_DATA_ROOT = Path(os.environ.get("HERMES_DATA_ROOT", Path.home() / ".hermes"))

BACKUP_OK_STATUSES = ("ok", "idle")


def utc_now() -> str:
    return datetime.now(MSK).isoformat(timespec="seconds")


def maintenance_active() -> bool:
    return MAINTENANCE_FLAG.exists()


def write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _log_path(job: str) -> Path:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    return LOGS_DIR / f"{job}.jsonl"


def log_event(job: str, event: str, **fields: Any) -> None:
    record = {"ts": utc_now(), "job": job, "event": event, **fields}
    try:
        with _log_path(job).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        print(f"opslib: не удалось записать журнал {job}: {exc}", file=sys.stderr)


def log_run_start(job: str, mode: str, argv: list[str]) -> float:
    started = time.time()
    log_event(job, "start", mode=mode, argv=argv)
    return started


def log_run_end(job: str, started: float, *, result: str, **fields: Any) -> None:
    log_event(job, "end", result=result,
              duration_s=round(time.time() - started, 3), **fields)


def pulse(job: str, **data: Any) -> dict[str, Any]:
    payload = {"ts": utc_now(), "job": job, "pid": os.getpid(), **data}
    write_json_atomic(STATE_DIR / f"{job}.pulse.json", payload)
    log_event(job, "pulse", **data)
    return payload


def read_pulse(job: str) -> dict[str, Any] | None:
    return read_json(STATE_DIR / f"{job}.pulse.json", None)
