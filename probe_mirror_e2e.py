"""End-to-end probe of the owner mirror's decision path in a PROFILE scope.

Runs the real ``mirror_final_artifacts`` against a stub Telegram adapter (records the calls,
never touches the network) with a real ``.html`` artifact and a temp journal pair, under
``HERMES_HOME`` = the profile the notifier tick actually runs in. Prints the reasons and the
journal rows so the outcome is evidence, not a claim.
"""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gateway.kanban_owner_mirror import (  # noqa: E402
    mirror_final_artifacts,
    owner_telegram_chat_id,
    owner_users_file_candidates,
)


class BaseSource:
    """A channel with NO native file transport: the desktop ``local`` channel's shape."""


class StubTelegram:
    """Records what the mirror asked for; answers success like a live Telegram send."""

    def __init__(self):
        self.calls = []

    async def send_document(self, chat_id, file_path, caption=""):
        self.calls.append(("send_document", chat_id, file_path, caption))
        return type("R", (), {"success": True, "error": None})()

    async def send_multiple_images(self, chat_id, images):
        self.calls.append(("send_multiple_images", chat_id, [i[0] for i in images]))
        return type("R", (), {"success": True, "error": None})()


class Runner:
    def __init__(self, adapter):
        self.adapters = {}
        self._tg = adapter

    def _authorization_adapter(self, platform, _unused=None):
        return self._tg


class Task:
    id = "t_probe_owner_mirror"
    title = "Контрольная десктопная карточка"


async def main():
    work = Path(tempfile.mkdtemp(prefix="mirror-probe-"))
    artifact = work / "report.html"
    artifact.write_text("<html><body>итог</body></html>", encoding="utf-8")
    journal = work / "delivery-journal.log"
    notify_journal = work / "notify-delivery.jsonl"

    adapter = StubTelegram()
    reason = await mirror_final_artifacts(
        runner=Runner(adapter),
        task=Task(),
        source_adapter=BaseSource(),
        source_platform="local",
        source_chat_id="local-probe",
        event_payload={"artifacts": [str(artifact)]},
        journal=journal,
        notify_journal=notify_journal,
    )
    print(json.dumps({
        "hermes_home": os.environ.get("HERMES_HOME", ""),
        "owner_tables": [str(p) for p in owner_users_file_candidates()],
        "owner_chat": owner_telegram_chat_id(),
        "reason": reason,
        "adapter_calls": adapter.calls,
        "delivery_journal": journal.read_text(encoding="utf-8").splitlines() if journal.exists() else [],
        "notify_journal": notify_journal.read_text(encoding="utf-8").splitlines() if notify_journal.exists() else [],
    }, ensure_ascii=False, indent=2))


asyncio.run(main())
