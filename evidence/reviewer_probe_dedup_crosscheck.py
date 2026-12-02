"""Reviewer: cross-check dedup against the raw DB for cards that DO have telegram subs."""
import sys

sys.path.insert(0, "/home/hermes/.hermes/kanban/workspaces/t_01ca29df")
from gateway import kanban_owner_mirror as mirror

import sqlite3
db = sqlite3.connect("/home/hermes/.hermes/kanban.db")
db.row_factory = sqlite3.Row

both = db.execute("""
  SELECT task_id FROM kanban_notify_subs WHERE platform='telegram'
  INTERSECT SELECT task_id FROM kanban_notify_subs WHERE platform<>'telegram'
""").fetchall()
print("cards with both telegram and local subs:", len(both))
for r in both[:6]:
    tid = r["task_id"]
    raw = [dict(x) for x in db.execute(
        "SELECT platform, chat_id, user_id, board_slug FROM kanban_notify_subs WHERE task_id=?", (tid,))]
    print(f"  {tid} raw={raw}")
    print(f"    mirror(owner chats, board=None)={mirror.owner_telegram_subscription_chats(board=None, task_id=tid)}")
    print(f"    mirror(owner chats, board='default')={mirror.owner_telegram_subscription_chats(board='default', task_id=tid)}")
