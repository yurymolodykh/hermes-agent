#!/usr/bin/env python3
"""Воспроизведение механизма миграции прод-БД в v6 на КОПИИ (прод не трогается).

Запускает v6-код из рабочей копии E6 (t_e6_memory/plugin) против копии
raw-снимка прод-БД, снятого ДО миграции (main uv=5 + WAL).
"""
import shutil
import sqlite3
import sys
from pathlib import Path

SNAP = Path("/home/hermes/.hermes/durable/rgz/memory-upgrade/incident-t_762921f1/snapshot-20261228/raw")
E6 = Path("/home/hermes/.hermes/kanban/workspaces/t_e6_memory/plugin")
WORK = Path(__file__).resolve().parent / "incident_repro"


def main() -> int:
    home = WORK / "home" / "profiles" / "01-orchestrator" / "upgreat-memory"
    if WORK.exists():
        shutil.rmtree(WORK)
    home.mkdir(parents=True)
    # raw-снимок: main (uv=5) + WAL (там уже коммит v6) — как было в 11:15
    for name in ("memory.db", "memory.db-wal"):
        shutil.copy2(SNAP / name, home / name)

    c = sqlite3.connect(str(home / "memory.db"))
    print("before uv:", c.execute("PRAGMA user_version").fetchone()[0],
          "items:", c.execute("SELECT COUNT(*) FROM memory_items").fetchone()[0])
    c.close()

    sys.dont_write_bytecode = True
    for p in ("/home/hermes/.hermes/lib/runtime-pylibs",
              "/home/hermes/.hermes/hermes-agent", str(E6)):
        if p not in sys.path:
            sys.path.insert(0, p)
    import store as S  # noqa: E402
    print("store module:", S.__file__, "SCHEMA_VERSION:", S._SCHEMA_VERSION)
    s = S.MemoryStore(home / "memory.db")
    s.close()

    c = sqlite3.connect(str(home / "memory.db"))
    print("after  uv:", c.execute("PRAGMA user_version").fetchone()[0])
    cols = [r[1] for r in c.execute("PRAGMA table_info(memory_items)")]
    print("last_recalled_at present:", "last_recalled_at" in cols)
    print("last_recalled_at filled:", c.execute(
        "SELECT COUNT(*) FROM memory_items WHERE last_recalled_at IS NOT NULL").fetchone()[0])
    print("audit_rollup rows:", c.execute("SELECT COUNT(*) FROM audit_rollup").fetchone()[0])
    print("integrity:", c.execute("PRAGMA integrity_check").fetchone()[0])
    c.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
