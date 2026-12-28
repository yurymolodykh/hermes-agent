#!/usr/bin/env python3
"""Приёмка кандидата v6 на КОПИИ прод-БД (с учётом WAL). Прод не изменяется.

Копии:
  A) backup-снимок (uv=6, checkpointed) — как прод сейчас;
  B) raw-снимок (main uv=5 + WAL) — как было в момент инцидента 11:15.
"""
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CAND = HERE / "candidate" / "upgreat-memory"
SNAP = Path("/home/hermes/.hermes/durable/rgz/memory-upgrade/incident-t_762921f1/snapshot-20261228")
WORK = HERE / "verify_candidate"
DEDUP = "/home/hermes/hermes-upgreat/scripts/upgreat_memory_dedup.py"
OP = str(CAND / "memory_operator.py")


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def run(cmd: list[str], env_extra: dict | None = None) -> tuple[int, str]:
    import os
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", **(env_extra or {}))
    r = subprocess.run(cmd, capture_output=True, text=True, env=env)
    return r.returncode, (r.stdout + r.stderr).strip()


def dbinfo(p: Path):
    c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    out = {
        "user_version": c.execute("PRAGMA user_version").fetchone()[0],
        "integrity": c.execute("PRAGMA integrity_check").fetchone()[0],
        "items": c.execute("SELECT COUNT(*) FROM memory_items").fetchone()[0],
        "recalled_nonnull": c.execute(
            "SELECT COUNT(*) FROM memory_items WHERE last_recalled_at IS NOT NULL").fetchone()[0],
        "audit_log": c.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0],
    }
    c.close()
    return out


def main() -> int:
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    fails = []

    # --- A: копия текущего прода (checkpointed, uv=6)
    a = WORK / "A" / "memory.db"
    a.parent.mkdir()
    shutil.copy2(SNAP / "backup" / "memory.db", a)
    print("A before:", json.dumps(dbinfo(a)))
    rc, out = run([sys.executable, OP, "--db", str(a), "status"])
    print("A status rc:", rc, out[:400])
    if rc != 0:
        fails.append("A status")
    st = json.loads(out) if rc == 0 else {}
    for k in ("embedder", "index_type", "vector_count"):
        if k not in st:
            fails.append(f"E4 field missing: {k}")
    rc, out = run([sys.executable, OP, "--db", str(a), "list-review", "--scope", "global"])
    print("A list-review rc:", rc, out[:200])
    if rc != 0:
        fails.append("A list-review")
    rc, out = run([sys.executable, OP, "--db", str(a), "wal-truncate"])
    print("A wal-truncate rc:", rc, out[:200])
    if rc != 0:
        fails.append("A wal-truncate")
    rc, out = run([sys.executable, DEDUP, "--db", str(a)])
    print("A dedup rc:", rc, out[:300])
    if rc != 0:
        fails.append("A dedup")

    # --- B: raw-снимок (main uv=5 + WAL) — кандидат должен открыть v6 без ошибки
    b = WORK / "B" / "memory.db"
    b.parent.mkdir()
    for n in ("memory.db", "memory.db-wal", "memory.db-shm"):
        if (SNAP / "raw" / n).exists():
            shutil.copy2(SNAP / "raw" / n, b.parent / n)
    print("B before:", json.dumps(dbinfo(b)))
    rc, out = run([sys.executable, OP, "--db", str(b), "list-review", "--scope", "global"])
    print("B list-review rc:", rc, out[:200])
    if rc != 0:
        fails.append("B list-review")
    rc, out = run([sys.executable, DEDUP, "--db", str(b)])
    print("B dedup rc:", rc, out[:300])
    if rc != 0:
        fails.append("B dedup")

    # --- C: recalled-событие: вставка памяти и recall через поиск
    c_db = WORK / "C" / "memory.db"
    c_db.parent.mkdir()
    shutil.copy2(SNAP / "backup" / "memory.db", c_db)
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(CAND))
    import store as S  # noqa: E402
    print("C schema:", S._SCHEMA_VERSION, "module:", S.__file__)
    s = S.MemoryStore(c_db)
    before = dbinfo(c_db)
    rec = s.add(
        canonical_text="Кандидат v6: пробная запись приёмки t_762921f1",
        kind="fact", scope="global", status="confirmed", confidence=0.9,
        importance=0.5,
        provenance={"write_origin": "operator", "source_session_id": "verify",
                    "source_message_id": "verify-t_762921f1"},
    )
    mid = rec["id"]
    after = dbinfo(c_db)
    print("C before:", before)
    print("C after add:", after)
    if after["items"] != before["items"] + 1:
        fails.append("C insert")
    s.record_retrieval([mid], mode="lexical", scores={mid: 0.9}, actor="verify")
    s.close()
    c = sqlite3.connect(f"file:{c_db}?mode=ro", uri=True)
    lra = c.execute("SELECT last_recalled_at FROM memory_items WHERE id=?", (mid,)).fetchone()
    ev = c.execute("SELECT event FROM audit_log ORDER BY rowid DESC LIMIT 5").fetchall()
    c.close()
    after2 = dbinfo(c_db)
    print("C last_recalled_at:", lra, "recent events:", ev, "audit_log:", after2["audit_log"])
    if not lra or not lra[0]:
        fails.append("C last_recalled_at not stamped")
    if after2["audit_log"] <= after["audit_log"]:
        fails.append("C recalled audit event missing")

    print("FAILS:", fails or "none")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
