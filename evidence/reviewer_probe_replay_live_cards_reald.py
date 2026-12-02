"""Reviewer: replay the 49 REAL desktop completed-events through the new mirror.

No fabrication: artifacts and task ids come from the live kanban.db. The Telegram adapter is a
recorder, identity is the real owner stamps. Counts what the owner's chat would actually receive.
"""
import asyncio
import json
import sqlite3
import sys
import tempfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, "/home/hermes/.hermes/kanban/workspaces/t_01ca29df")
from gateway import kanban_owner_mirror as mirror  # noqa: E402
from gateway.platforms.base import SendResult  # noqa: E402

tmp = Path(tempfile.mkdtemp())
ALLOWED = {".pdf", ".docx", ".doc", ".xlsx", ".pptx", ".html", ".htm", ".png", ".jpg",
           ".jpeg", ".svg", ".webp", ".zip", ".csv", ".txt"}


class Rec:
    def __init__(self):
        self.docs = []

    async def send_document(self, chat_id, file_path, caption=None, **kw):
        self.docs.append(file_path)
        return SendResult(success=True)

    async def send_multiple_images(self, chat_id, images, metadata=None, **kw):
        self.docs.extend(u for u, _ in images)
        return SendResult(success=True)


rec = Rec()
real_owner = mirror.owner_telegram_chat_ids
"""real dedup: owner telegram subs from the live DB"""
real_subs = mirror.owner_telegram_subscription_chats
mirror.already_mirrored = lambda task_id, journal=None: False


class T:
    def __init__(self, i, t):
        self.id, self.title = i, t


class Runner:
    adapters = {}

    def _authorization_adapter(self, platform, profile=None):
        return rec


db = sqlite3.connect("/home/hermes/.hermes/kanban.db")
db.row_factory = sqlite3.Row
local_tasks = {r["task_id"] for r in db.execute(
    "SELECT DISTINCT task_id FROM kanban_notify_subs WHERE platform <> 'telegram'")}
events = db.execute("SELECT task_id, payload FROM task_events WHERE kind='completed' "
                    "ORDER BY created_at DESC LIMIT 800").fetchall()

totals = Counter()
per_card = []
for e in events:
    if e["task_id"] not in local_tasks:
        continue
    try:
        arts = json.loads(e["payload"] or "{}").get("artifacts") or []
    except Exception:
        continue
    paths = [a if isinstance(a, str) else (a.get("path") or "") for a in arts]
    paths = [p for p in paths if p and Path(p).is_file()]
    if not paths:
        continue
    rec.docs.clear()
    reason = asyncio.run(mirror.mirror_final_artifacts(
        runner=Runner(), task=T(e["task_id"], "card"), source_adapter=object(),
        source_platform="local", source_chat_id="local-x",
        event_payload={"artifacts": paths}, board=None,
        journal=tmp / "j.log", notify_journal=tmp / "n.jsonl", board=None,
        source_attachment_outcome="unconfirmed:1/1"))
    off = [p for p in rec.docs if Path(p).suffix.lower() not in ALLOWED]
    totals["cards"] += 1
    totals["files_sent"] += len(rec.docs)
    totals["off_whitelist_files"] += len(off)
    if off:
        totals["cards_with_off_whitelist"] += 1
        per_card.append((e["task_id"], reason, [Path(p).name for p in off][:6]))

print("replayed desktop cards with existing artifacts:", totals["cards"])
print("files the owner's Telegram would receive:", totals["files_sent"])
print("of them OFF-whitelist (service extensions):", totals["off_whitelist_files"])
print("cards affected:", totals["cards_with_off_whitelist"])
for row in per_card[:12]:
    print("  ", row)