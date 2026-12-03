"""Reviewer counter-pass: does a REAL nameless refusal become ONE bounded line?

The card's own tests inject a ``WakeNotAccepted(field=...)`` into ``handle_message``. That proves
the notifier's branch but not the composition the live card showed. Here the refusal is produced by
the real code path: a real ``LocalSessionAdapter`` (no inbound handler, as in the live gateway) is
wired into the real notifier tick, so nothing is injected and no refusal is fabricated.

Run from the card worktree:
  HERMES_HOME=<tmp> python3 evidence/t_41dd43ff/... this file
Exit 0 = one 'wake refused' line, cursor advanced, no repeat on tick 2.
"""
import asyncio
import logging
import os
import re
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="probe-compose-"))
os.environ["HERMES_KANBAN_DB"] = str(TMP / "compose.db")
os.environ.setdefault("HERMES_HOME", str(TMP / "home"))

from types import SimpleNamespace  # noqa: E402

from gateway.config import Platform  # noqa: E402
from gateway.run import GatewayRunner  # noqa: E402
from gateway.session_local import LocalSessionAdapter  # noqa: E402
from hermes_cli import kanban_db as kb  # noqa: E402
from hermes_cli import kanban_db_connect as kbc  # noqa: E402
from hermes_cli import kanban_db_notify as kbn  # noqa: E402

LINES = []


class Capture(logging.Handler):
    def emit(self, record):
        LINES.append(record.getMessage())


kb.init_db()
conn = kbc.connect()
try:
    tid = kb.create_task(conn, title="composition", assignee="worker",
                         session_id="agent:main:local:dm:local-a58ad36f")
    kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-a58ad36f",
                       chat_type="dm", delivery_mode="notify+wake")
    kb.complete_task(conn, tid, summary="done")
finally:
    conn.close()

# The live shape: a desktop local adapter with no inbound handler and no gateway_runner.
adapter = LocalSessionAdapter(SimpleNamespace(runner=None, sessions={}))
runner = GatewayRunner.__new__(GatewayRunner)
runner._running = True
runner.adapters = {Platform.LOCAL: adapter}
runner._kanban_sub_fail_counts = {}
runner._kanban_dispatcher_lock_handle = object()
runner.config = SimpleNamespace(multiplex_profiles=False)


def state():
    conn = kbc.connect()
    try:
        subs = kbn.list_notify_subs(conn, tid)
        return len(subs), (subs[0].get("last_event_id") if subs else None)
    finally:
        conn.close()


real_sleep = asyncio.sleep


def one_tick():
    async def fake_sleep(delay):
        if delay == 5:
            return
        runner._running = False
        await real_sleep(0)
    asyncio.sleep = fake_sleep
    try:
        asyncio.run(runner._kanban_notifier_watcher(interval=1))
    finally:
        asyncio.sleep = real_sleep


log = logging.getLogger("gateway.run")  # the notifier logs through gateway.run (kanban_watchers_common)
cap = Capture()
log.addHandler(cap)
log.setLevel(logging.DEBUG)

one_tick()
tick1 = [m for m in LINES if "wake refused for" in m]
deferred1 = [m for m in LINES if "wake deferred for" in m]
count1, cursor1 = state()
LINES.clear()
runner._running = True
one_tick()
tick2 = [m for m in LINES if "wake refused for" in m or "wake deferred for" in m]
count2, cursor2 = state()

print("handler is None           :", adapter._message_handler is None)
print("tick1 'wake refused'       :", len(tick1))
for line in tick1:
    print("   ", line[:200])
print("tick1 'wake deferred'      :", len(deferred1))
print("subs/cursor after tick1    :", count1, cursor1)
print("tick2 refused/deferred     :", len(tick2), tick2[:1])
print("subs/cursor after tick2    :", count2, cursor2)

ok = (len(tick1) == 1 and "field=no_message_handler" in tick1[0] and not deferred1
      and cursor1 is not None and tick2 == [] and count2 == 1 and cursor2 == cursor1)
print("RESULT:", "PASS — one line, event consumed, no repeat" if ok else "FAIL")
sys.exit(0 if ok else 1)
