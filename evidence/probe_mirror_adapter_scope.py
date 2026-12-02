#!/usr/bin/env python3
"""Probe: under multiplex, does the mirror find the Telegram adapter at all?

Live evidence this reproduces: profiles/01-orchestrator/logs/delivery-journal.log
2026-12-02T01:03:50Z {task t_e24ad6c7, event completed, reason
owner-mirror:skipped:telegram-adapter-unavailable}. That card was born in a desktop
(`local`) session, so its only subscription is `local`; the mirror is the only path
to the owner's Telegram.

Multiplex shape of the live gateway (default-profile process, PID 1266743):
  runner.adapters            -> the DEFAULT profile's map (default has NO
                                TELEGRAM_BOT_TOKEN: only profiles/01-orchestrator/.env has one)
  runner._profile_adapters   -> {"01-orchestrator": {TELEGRAM: <the real bot>}, ...}
  subscription.notifier_profile -> "01-orchestrator"

`_telegram_adapter()` looks only at runner.adapters and at
`_authorization_adapter(TELEGRAM, None)` — and `_adapters_for_profile(None)` is
`_primary_adapters()`. So in the serving profile's scope the answer is None while the
bot is right there under `_profile_adapters["01-orchestrator"]`.

Run from the card's worktree:
  .venv/bin/python3 evidence/probe_mirror_adapter_scope.py
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gateway import kanban_owner_mirror as mirror
from gateway.config import GatewayConfig, Platform


class FakeTelegram:
    """A real Telegram-shaped transport (has its own send_document)."""

    def __init__(self):
        self.documents = []

    async def send_document(self, chat_id, file_path, caption=None, **kw):
        self.documents.append({"chat_id": chat_id, "path": file_path, "caption": caption})

        class R:
            success = True
            message_id = "1"

        return R()


class MultiplexRunner:
    """The live gateway's adapter layout: default map empty, the bot under a profile."""

    def __init__(self, telegram):
        self.adapters = {}                                  # default profile has no bot
        self._profile_adapters = {"01-orchestrator": {Platform.TELEGRAM: telegram}}
        self._primary_profile_name = "default"
        self.config = GatewayConfig(multiplex_profiles=True, profile_routes=[])

    def _adapters_for_profile(self, profile):
        if not profile or profile == "default":
            return self.adapters
        return self._profile_adapters.get(profile, {})

    def _authorization_adapter(self, platform, profile=None):
        if not platform:
            return None
        return self._adapters_for_profile(profile).get(platform)


class Task:
    id = "t_probe0001"
    title = "Инфографика СНО"


def main() -> int:
    telegram = FakeTelegram()
    runner = MultiplexRunner(telegram)

    actual = mirror._telegram_adapter(runner)
    via_profile = runner._authorization_adapter(Platform.TELEGRAM, "01-orchestrator")
    print(json.dumps({
        "runner.adapters_keys": [str(k) for k in runner.adapters],
        "profile_adapters_keys": {p: [str(k) for k in m] for p, m in runner._profile_adapters.items()},
        "_telegram_adapter(runner)": type(actual).__name__ if actual is not None else None,
        "_authorization_adapter(TELEGRAM, '01-orchestrator')": (
            type(via_profile).__name__ if via_profile is not None else None),
    }, ensure_ascii=False, indent=2))

    # Drive the REAL mirror to see the live outcome, in a temp journal.
    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix="mirror-probe-"))
    artifact = tmp / "report.html"
    artifact.write_text("<html>СНО</html>", encoding="utf-8")
    journal = tmp / "delivery-journal.log"

    mirror.owner_telegram_chat_ids = lambda: ["125805788"]
    mirror.owner_subject = lambda: ""
    mirror.owner_telegram_subscription_chats = lambda **kw: []

    reason = asyncio.run(mirror.mirror_final_artifacts(
        runner=runner, task=Task(), source_adapter=object(),
        source_platform="local", source_chat_id="local-f80f324f",
        event_payload={"artifacts": [str(artifact)]},
        journal=journal, notify_journal=None,
        source_profile="01-orchestrator",
        source_attachment_outcome="unconfirmed:1/1",   # kanban_notify_subs.notifier_profile of the card
    ))
    print(json.dumps({
        "mirror_reason": reason,
        "documents_sent": telegram.documents,
        "journal": [json.loads(l) for l in journal.read_text().splitlines() if l.strip()],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
