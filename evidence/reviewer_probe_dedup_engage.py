"""Reviewer: does the recipient-based dedup actually engage on real cards?"""
import sys

sys.path.insert(0, "/home/hermes/.hermes/kanban/workspaces/t_01ca29df")
from gateway import kanban_owner_mirror as mirror

print("owner chats:", mirror.owner_telegram_chat_ids())
stamps = mirror.owner_identity_stamps()
print("owner stamps:", sorted(stamps))

for tid in ("t_11a8f89e", "t_5457afb8", "t_14962276", "t_03e9eeee"):
    subs = mirror._list_subs(board=None, task_id=tid)
    owner_subs = mirror.owner_telegram_subscription_chats(board=None, task_id=tid)
    per = [(s.get("platform"), s.get("chat_id"), s.get("user_id"),
            mirror.subscription_is_owner(s, stamps=stamps)) for s in subs]
    print(f"{tid}: subs={per} -> owner chats={owner_subs}")

print("--- with board='default'")
for tid in ("t_11a8f89e",):
    print(tid, mirror.owner_telegram_subscription_chats(board="default", task_id=tid))
