#!/usr/bin/env python3
"""Запись поведения СТАРОЙ версии (installed hermes_cli) на фиксированных событиях blocked/triage.

Карточка t_ffa78f84, критерий приёмки 1. Работает ТОЛЬКО с синтетической БД в
изолированном HERMES_HOME; рабочая система не затрагивается.

Сценарии (фиксированные последовательности событий):
  S1  block(kind=source) из running            -> blocked, recurrence=1
  S2  S1 + unblock + block(kind=source)        -> triage + block_loop_detected (recurrence=2 = лимит)
  S3  block(kind=dependency) без незакрытых родителей -> rekind needs_input -> blocked
  S4  block(kind=dependency) с незакрытым родителем   -> todo + dependency_wait
  S5  block(kind=capability) -> unblock -> block(kind=capability) -> unblock -> block(kind=capability)
      (повтор того же корня через лимит -> triage; второй цикл на той же карточке)

Код старой версии: installed hermes_cli (путь и sha256 пишутся в вывод).
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

SCRATCH = Path(os.environ.get("REPLAY_HOME", Path(tempfile.gettempdir()) / "t_ffa78f84_replay"))
SCRATCH.mkdir(parents=True, exist_ok=True)
os.environ["HERMES_HOME"] = str(SCRATCH / "hermes-home")
(SCRATCH / "hermes-home").mkdir(exist_ok=True)
# Мы синтетический стенд, не воркер доски: снимаем пин доски, иначе connect()
# считает путь fenced и открывает только на чтение.
for _v in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_WORKSPACE",
           "HERMES_DELEGATED_CHILD_CONTEXT"):
    os.environ.pop(_v, None)

import hermes_cli.kanban_db as kb  # noqa: E402
from hermes_cli.kanban_db_connect import connect, init_db  # noqa: E402

VERSION = {
    "module": kb.__file__,
    "sha256": hashlib.sha256(open(kb.__file__, "rb").read()).hexdigest(),
    "BLOCK_RECURRENCE_LIMIT": kb.BLOCK_RECURRENCE_LIMIT,
}

DB = SCRATCH / "synth-kanban.db"
if DB.exists():
    DB.unlink()
init_db(DB)
conn = connect(DB)


def ev(task_id):
    return [
        {"kind": e.kind, "payload": (e.payload if isinstance(e.payload, dict) else (json.loads(e.payload) if e.payload else {}))}
        for e in kb.list_events(conn, task_id)
    ]


def st(task_id):
    t = kb.get_task(conn, task_id)
    return {"status": t.status, "block_kind": t.block_kind, "block_recurrences": t.block_recurrences}


out = {"version": VERSION, "scenarios": {}}

# S1: block(kind=source) из running
t1 = kb.create_task(conn, title="synth S1 source block", assignee="03-software-engineer",
                    created_by="t_ffa78f84-replay", initial_status="running")
kb.block_task(conn, t1, reason="синтетика: нет источника", kind="capability")
out["scenarios"]["S1_block_capability"] = {"task": t1, "state": st(t1), "events": ev(t1)}

# S2: та же карточка unblock -> повторный block того же kind -> лимит -> triage
kb.unblock_task(conn, t1)
kb.block_task(conn, t1, reason="синтетика: нет источника (повтор)", kind="capability")
out["scenarios"]["S2_same_kind_recurrence"] = {"task": t1, "state": st(t1), "events": ev(t1)}

# S3: dependency без незакрытых родителей -> rekind needs_input
t3 = kb.create_task(conn, title="synth S3 dependency no parent", assignee="03-software-engineer",
                    created_by="t_ffa78f84-replay", initial_status="running")
kb.block_task(conn, t3, reason="синтетика: зависимость", kind="dependency")
out["scenarios"]["S3_dependency_no_parent"] = {"task": t3, "state": st(t3), "events": ev(t3)}

# S4: dependency с незакрытым родителем -> todo + dependency_wait
t4p = kb.create_task(conn, title="synth S4 parent open", assignee="03-software-engineer",
                     created_by="t_ffa78f84-replay", initial_status="running")
t4 = kb.create_task(conn, title="synth S4 child", assignee="03-software-engineer",
                    created_by="t_ffa78f84-replay", parents=[t4p])
kb.block_task(conn, t4, reason="синтетика: ждёт родителя", kind="dependency")
out["scenarios"]["S4_dependency_open_parent"] = {"task": t4, "state": st(t4), "events": ev(t4)}

# S5: один и тот же технический отказ на двух карточках (старая версия: независимые счётчики)
t5a = kb.create_task(conn, title="synth S5a shared failure", assignee="03-software-engineer",
                     created_by="t_ffa78f84-replay", initial_status="running")
t5b = kb.create_task(conn, title="synth S5b shared failure", assignee="03-software-engineer",
                     created_by="t_ffa78f84-replay", initial_status="running")
kb.block_task(conn, t5a, reason="EOFError у managed worker", kind="transient")
kb.block_task(conn, t5b, reason="EOFError у managed worker", kind="transient")
kb.unblock_task(conn, t5a)
kb.block_task(conn, t5a, reason="EOFError у managed worker", kind="transient")
out["scenarios"]["S5_shared_cause_two_cards"] = {
    "card_a": {"task": t5a, "state": st(t5a), "events": ev(t5a)},
    "card_b": {"task": t5b, "state": st(t5b), "events": ev(t5b)},
}

conn.close()
_text = json.dumps(out, ensure_ascii=False, indent=2)
if len(sys.argv) > 1:
    Path(sys.argv[1]).write_text(_text, encoding="utf-8")
else:
    print(_text)
