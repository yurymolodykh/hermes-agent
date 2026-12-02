"""Read-only measurement: how much foreign-run transcript the shared profile exposes and we now hide."""
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_fdc3b66c")
from hermes_state_owner_scope import MACHINE_SOURCES  # noqa: E402

ROOT = Path("/home/hermes/.hermes")
reg = json.loads((ROOT / "acl" / "profile-bindings.json").read_text())
shared = set()
for person in reg.get("persons") or []:
    if person.get("shared"):
        shared.update(person.get("profiles") or [])
shared = sorted(p for p in shared if (ROOT / "profiles" / p).is_dir())
print("shared profiles:", len(shared), shared)
print("MACHINE_SOURCES:", sorted(MACHINE_SOURCES))

machine = tuple(sorted(MACHINE_SOURCES))
marks = ",".join("?" for _ in machine)
tot_sessions = tot_hidden_msgs = 0
human_msgs = 0
human_len = 0
per = []
for name in shared:
    db_path = ROOT / "profiles" / name / "state.db"
    if not db_path.is_file():
        continue
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        cur = conn.cursor()
        cur.execute(f"SELECT id FROM sessions WHERE source IN ({marks})", machine)
        hidden_sids = [r[0] for r in cur.fetchall()]
        tot_sessions += len(hidden_sids)
        if hidden_sids:
            cm = ",".join("?" for _ in hidden_sids)
            cur.execute(
                f"SELECT COUNT(*), COALESCE(AVG(LENGTH(content)),0) FROM messages"
                f" WHERE session_id IN ({cm}) AND role='user'", hidden_sids)
            n, avg = cur.fetchone()
            tot_hidden_msgs += n
        else:
            n, avg = 0, 0
        cur.execute(
            f"SELECT COUNT(*), COALESCE(AVG(LENGTH(content)),0) FROM messages m"
            f" JOIN sessions s ON s.id=m.session_id"
            f" WHERE m.role='user' AND COALESCE(s.source,'') NOT IN ({marks})", machine)
        hn, havg = cur.fetchone()
        human_msgs += hn
        human_len += havg * hn
        per.append((name, len(hidden_sids), n, round(avg), hn, round(havg)))
        conn.close()
    except sqlite3.Error as exc:
        per.append((name, "ERR", str(exc)[:60], 0, 0, 0))

for row in per:
    print(row)
print("TOTAL hidden sessions:", tot_sessions)
print("TOTAL hidden machine-run user messages:", tot_hidden_msgs)
print("TOTAL human user messages in shared profiles:", human_msgs)
print("AVG human message length:", round(human_len / human_msgs, 1) if human_msgs else 0)
