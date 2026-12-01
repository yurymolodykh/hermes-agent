"""Regression probe: what the mirror does NOT send (owner policy) and the dedupe rules."""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gateway.kanban_owner_mirror import mirror_final_artifacts  # noqa: E402


class NoFileTransport:
    """Desktop channel shape: inherits the base stub, no native file send."""


class StubTelegram:
    def __init__(self):
        self.calls = []

    async def send_document(self, chat_id, file_path, caption=""):
        self.calls.append((chat_id, file_path))
        return type("R", (), {"success": True, "error": None})()

    async def send_multiple_images(self, chat_id, images):
        self.calls.append((chat_id, [i[0] for i in images]))
        return type("R", (), {"success": True, "error": None})()


class Runner:
    def __init__(self, adapter):
        self.adapters = {}
        self._tg = adapter

    def _authorization_adapter(self, platform, _unused=None):
        return self._tg


class Task:
    id = "t_probe_regress"
    title = "Регресс политики"


async def run_case(label, artifacts, journal_dir, task_id="t_probe_regress"):
    journal = Path(journal_dir) / f"{label}-delivery.log"
    Task.id = task_id
    adapter = StubTelegram()
    reason = await mirror_final_artifacts(
        runner=Runner(adapter), task=Task(), source_adapter=NoFileTransport(),
        source_platform="local", source_chat_id="local-probe",
        event_payload={"artifacts": artifacts}, journal=journal, notify_journal=None,
    )
    rows = journal.read_text(encoding="utf-8").splitlines() if journal.exists() else []
    return {"case": label, "sent": len(adapter.calls), "reason": reason,
            "journal": rows[:2]}


async def main():
    work = Path(tempfile.mkdtemp(prefix="mirror-regress-"))
    html = work / "result.html"
    html.write_text("<html/>", encoding="utf-8")
    log = work / "run.log"
    log.write_text("log", encoding="utf-8")
    tmpf = work / "scratch.tmp"
    tmpf.write_text("tmp", encoding="utf-8")
    pyc = work / "x.pyc"
    pyc.write_bytes(b"\x00")

    out = [
        await run_case("service-extensions-only", [str(log), str(tmpf), str(pyc)], work),
        await run_case("mixed-final-plus-service", [str(html), str(log)], work),
        # dedupe: same task mirrored once, the second tick must not send again
        await run_case("repeat-tick", [str(html)], work, task_id="t_probe_dedupe"),
        await run_case("repeat-tick-second", [str(html)], work, task_id="t_probe_dedupe"),
    ]
    print(json.dumps(out, ensure_ascii=False, indent=2))


asyncio.run(main())
