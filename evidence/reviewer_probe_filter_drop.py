"""Probe (reviewer): is a file dropped by the per-person path filter journaled anywhere?"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "/home/hermes/.hermes/kanban/workspaces/t_01ca29df")
tmp = Path(tempfile.mkdtemp())
home = tmp / ".hermes"
(home / "logs").mkdir(parents=True)
os.environ["HERMES_HOME"] = str(home)

from gateway.platforms.base import BasePlatformAdapter
from gateway.run import GatewayRunner

# A file outside every delivery root for the subject: the filter must drop it.
victim = Path("/etc/hostname")
print("file exists:", victim.exists())
kept = BasePlatformAdapter.filter_local_delivery_paths([str(victim)], subject="uid:1001")
print("filter kept:", kept)


class Adapter:
    platform = None

    def __init__(self):
        self.calls = []

    def extract_local_files(self, text):
        return [], text

    async def send_document(self, **kw):
        self.calls.append(kw)


class Task:
    id = "t_probe_filter"
    created_by = "uid:1001"
    result = ""


a = Adapter()
out = asyncio.run(GatewayRunner._deliver_kanban_artifacts(
    object.__new__(GatewayRunner), adapter=a, chat_id="local-x", metadata={},
    event_payload={"artifacts": [str(victim)]}, task=Task(), relation_task=Task(),
    event_kind="completed"))
print("outcome:", out, "| adapter calls:", len(a.calls))
for name in ("delivery-journal.log", "notify-delivery.jsonl", "delivery-policy-suppressed.log"):
    p = home / "logs" / name
    print(name, "->", p.read_text(encoding="utf-8").strip() if p.exists() else "(no file)")
