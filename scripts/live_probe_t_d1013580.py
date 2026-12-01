"""Live probe: a real notifier collect on a temp board with two duplicate DM
subs of one person must yield exactly ONE delivery for one crashed event."""
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

REPO = Path("/home/hermes/.hermes/hermes-agent/.worktrees/t_notify_dedupe")
sys.path.insert(0, str(REPO))

home = Path(tempfile.mkdtemp(prefix="probe-dedupe-"))
os.environ["HERMES_HOME"] = str(home)
os.environ["HERMES_KANBAN_DB"] = str(home / "kanban.db")

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc

conn = kbc.connect()
tid = kb.create_task(conn, title="probe crash", assignee="worker1")
with kb.write_txn(conn):
    conn.execute(
        "INSERT INTO kanban_notify_subs (task_id, platform, chat_id, thread_id, user_id, "
        "chat_type, notifier_profile, delivery_mode, created_at, last_event_id, last_ping_event_id) "
        "VALUES (?, 'local', ?, '', 'uid:1001', 'dm', 'default', 'notify+wake', ?, 0, 0)", (tid, "local-s1", 1000))
    conn.execute(
        "INSERT INTO kanban_notify_subs (task_id, platform, chat_id, thread_id, user_id, "
        "chat_type, notifier_profile, delivery_mode, created_at, last_event_id, last_ping_event_id) "
        "VALUES (?, 'local', ?, '', 'uid:1001', 'dm', 'default', 'notify+wake', ?, 0, 0)", (tid, "local-s2", 2000))
kb._append_event(conn, tid, "crashed", {"reason": "worker exited"})
conn.close()

from gateway.kanban_watchers_notifier import _notifier_collect


class _Adapter:
    platform = "local"


class _Runner:  # minimal stand-in: only what _Collector reads
    config = None
    _profile_adapters = {}
    _kanban_notifier_profile = None
    _primary_profile_name = None

    def __init__(self):
        self._adapter = _Adapter()
        self.adapters = {"local": self._adapter}

    def _owns_kanban_dispatcher_lock(self):
        return True

    def _authorization_adapter(self, platform, owner_profile):
        return self._adapter

    def _active_profile_name(self):
        return None


deliveries = _notifier_collect(_Runner(), kb, notifier_profile='default', gc_due=False,
                               gc_retention_days=0)
mine = [d for d in deliveries if (d.get("sub") or {}).get("task_id") == tid]
print(json.dumps({
    "task": tid,
    "dm_rows_created": 2,
    "deliveries_for_task": len(mine),
    "chats": [d["sub"]["chat_id"] for d in mine],
    "events": [e.get("kind") if isinstance(e, dict) else str(e)
               for d in mine for e in (d.get("events") or [])],
}, ensure_ascii=False, indent=1))

# ── diagnostics ──
import logging
logging.basicConfig(level=logging.DEBUG)
from gateway import kanban_watchers_notifier as n
print("boards:", [(b.get("slug"), b.get("db_path")) for b in n._list_boards(kb)])
c = n._Collector(_Runner(), kb, notifier_profile='default', gc_due=False, gc_retention_days=0)
print("active_platforms:", c.active_platforms, "profiles:", c.notifier_profiles)
cc = kbc.connect()
print("subs:", [(s["task_id"], s["platform"], s["chat_id"], s["notifier_profile"]) for s in
                n._kbn().list_notify_subs(cc, notifier_profiles=c.notifier_profiles, include_unowned=False)])
print("count:", n._kbn().count_notify_subs(notifier_profiles=c.notifier_profiles, include_unowned=False))
cc.close()
