"""A/B on ONE stand: /api/status latency with the read-handle pool ON vs bypassed.

Modes:
  pool   - the code as it is in HEAD (pooled read-only handles).
  nopool - the pre-patch path, reproduced by making the pool always miss
           (``_PooledHandle`` close/release semantics unchanged, so only
           "reuse an idle handle" is switched off: every request does
           connect + pragmas + schema probe as before).

Both modes: real uvicorn app, temp HERMES_HOME with 120 sessions x 4 messages,
15 serial requests (median), 5 bursts x 8 concurrent (worst).

Usage: python durable/t_5a9ebed1/bench_ab.py --mode pool|nopool [--errors-window N]
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("pool", "nopool"), required=True)
    ap.add_argument("--bursts", type=int, default=5)
    ap.add_argument("--serial", type=int, default=15)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix=f"t5a9-{args.mode}-"))
    home = tmp / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(
        "model:\n  default: letovo/deepseek-v4-flash\ndatabase:\n  cache_size: -8000\n"
        "  synchronous: FULL\nsessions:\n  auto_archive: false\n", encoding="utf-8")
    os.environ["HERMES_HOME"] = str(home)
    os.environ["HERMES_TEST_ISOLATION"] = "1"
    os.environ["HERMES_STATE_DB_GUARD_BYPASS"] = "1"
    sys.path.insert(0, str(REPO))

    from hermes_state import SessionDB

    db = SessionDB(db_path=home / "state.db")
    for i in range(120):
        db.create_session(session_id=f"s{i}", source="cli", model="m")
        for j in range(4):
            db.append_message(f"s{i}", role="user" if j % 2 == 0 else "assistant", content=f"m{i}-{j}")
    db.close()

    if args.mode == "nopool":
        from hermes_cli import read_handle_pool as rhp

        class _MissPool:
            """Always a miss: the caller then opens a fresh handle exactly as before the patch."""

            def acquire(self, *a, **kw):
                return None

            def release(self, *a, **kw):
                return None

            def stats(self):
                return {}

        rhp.get_pool = lambda *a, **kw: _MissPool()  # type: ignore[assignment]

    import uvicorn
    from hermes_cli import web_server

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(web_server.app, host="127.0.0.1", port=port,
                                          log_level="warning", log_config=None))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    url = f"http://127.0.0.1:{port}/api/status"
    for _ in range(200):
        try:
            urllib.request.urlopen(url, timeout=2).read()
            break
        except Exception:
            time.sleep(0.05)
    else:
        print("server never came up")
        return 1

    errors = {"count": 0}
    err_lock = threading.Lock()

    def one() -> float:
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                json.loads(r.read())
        except Exception:
            with err_lock:
                errors["count"] += 1
            return float("nan")
        return time.perf_counter() - t0

    for _ in range(5):
        one()

    serial = sorted(x for x in (one() for _ in range(args.serial)) if x == x)
    started = time.perf_counter()
    bursts = []
    for _ in range(args.bursts):
        barrier = threading.Barrier(8)
        out = [0.0] * 8

        def run(i: int) -> None:
            barrier.wait()
            out[i] = one()

        ts = [threading.Thread(target=run, args=(i,)) for i in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        bursts.append(out)
    window_s = time.perf_counter() - started

    worst = max(max(b) for b in bursts)
    total_reqs = args.serial + args.bursts * 8 + 5
    out = {
        "mode": args.mode,
        "commit": os.popen(f"git -C {REPO} rev-parse --short HEAD").read().strip(),
        "serial_median_ms": round(serial[len(serial) // 2] * 1000, 2),
        "serial_p90_ms": round(serial[int(len(serial) * 0.9)] * 1000, 2),
        "burst8_worst_ms": round(worst * 1000, 1),
        "burst8_per_burst_max_ms": [round(max(b) * 1000) for b in bursts],
        "requests": total_reqs,
        "connection_errors": errors["count"],
        "error_window_s": round(window_s, 2),
        "errors_per_min": round(errors["count"] * 60.0 / max(window_s, 0.001), 2),
    }
    print(json.dumps(out, indent=2, ensure_ascii=False))
    if args.out:
        Path(args.out).write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    server.should_exit = True
    th.join(timeout=15)
    return 0 if errors["count"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
