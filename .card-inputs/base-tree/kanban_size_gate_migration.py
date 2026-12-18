"""One-shot migration for kanban card t_0bb2f513.

Before the fix, a card refused by the card-size gate stayed in ``todo`` carrying the
``**card-size-gate**`` comment — indistinguishable from "an upstream parent is still
open", so nobody was ever told. The fix parks such a card ``blocked``
(``block_kind='needs_input'``, sticky). This script brings the cards already on the
board into that state, using the production helper (``park_refusal``) so the audit
events match what the engine writes.

Three outcomes per ``todo`` card carrying the tag:

* refuses and every parent is terminal -> ``park_refusal`` (status ``blocked``);
* refuses but a parent is still open -> the wait is real; the tag is retired to
  ``STALE_TAG`` (the tick parks the card the moment the parents close);
* the gate no longer refuses (body fits, or carries ``РАЗМЕР-ОБОСНОВАНИЕ:``) ->
  the tag is retired; the card stays where it is.

Run as the board owner, OUTSIDE a fenced delegate context:
    env -u HERMES_DELEGATED_CHILD_CONTEXT python3 kanban_size_gate_migration.py [--db PATH]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys

REPO = "/home/hermes/.hermes/hermes-agent/.worktrees/t_0bb2f513"
sys.path.insert(0, REPO)

from hermes_cli import kanban_db_sizing as kbs  # noqa: E402

SELECT_TAGGED = """
  select t.id, t.status, t.assignee,
    (select count(*) from task_links l join tasks p on p.id = l.parent_id
      where l.child_id = t.id and p.status not in ('done', 'archived')) open_parents
  from tasks t
  where t.status = 'todo'
    and exists(select 1 from task_comments cc
                where cc.task_id = t.id and cc.body like '%' || ? || '%')
  order by t.id
"""


def retire_tag(conn: sqlite3.Connection, task_id: str, headline: str) -> int:
    """Replace the live refusal tag with ``STALE_TAG``, keeping the measurement below."""
    n = 0
    for row in conn.execute(
        "SELECT id, body FROM task_comments WHERE task_id = ? AND body LIKE ?",
        (task_id, kbs.GATE_COMMENT_TAG + "%"),
    ).fetchall():
        _, _, rest = (row["body"] or "").partition("\n")
        conn.execute(
            "UPDATE task_comments SET body = ? WHERE id = ?",
            (f"{kbs.STALE_TAG} {headline}\n{rest}", row["id"]),
        )
        n += 1
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="/home/hermes/.hermes/kanban.db")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(args.db, timeout=30)
    conn.row_factory = sqlite3.Row
    report: dict[str, list] = {"parked": [], "retired_parent_wait": [], "retired_fits": []}
    try:
        rows = [dict(r) for r in conn.execute(SELECT_TAGGED, (kbs.GATE_COMMENT_TAG,))]
        for row in rows:
            tid = row["id"]
            refusal = kbs.promotion_refusal(conn, tid)
            if refusal is not None and row["open_parents"] == 0:
                if not args.dry_run:
                    changed = kbs.park_refusal(
                        conn, tid, author="size-gate-migration", reason=refusal,
                    )
                else:
                    changed = None
                report["parked"].append({"id": tid, "changed": changed, "reason": refusal})
            elif refusal is not None:
                if not args.dry_run:
                    with conn:
                        retire_tag(
                            conn, tid,
                            f"карточка ждёт закрытия предков ({row['open_parents']}); "
                            "размер будет проверен при их закрытии.",
                        )
                report["retired_parent_wait"].append(
                    {"id": tid, "open_parents": row["open_parents"], "reason": refusal}
                )
            else:
                if not args.dry_run:
                    with conn:
                        retire_tag(
                            conn, tid,
                            "гейт размера не применяется: тело уложилось в порог "
                            "или несёт РАЗМЕР-ОБОСНОВАНИЕ.",
                        )
                report["retired_fits"].append({"id": tid, "open_parents": row["open_parents"]})
    finally:
        conn.close()
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
