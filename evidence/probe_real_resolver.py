#!/usr/bin/env python3
"""Probe: does the mirror find the served profile's bot using the REAL gateway resolver?

`probe_mirror_adapter_scope.py` reproduces the shape with a hand-written
`_adapters_for_profile`. This one drives `GatewayAuthorizationMixin` itself — the code the
live gateway runs — so the answer does not depend on the probe's imitation of the multiplex
rule (`has_credential_platform` / `_is_shared_bot_satellite` branches included).

Live shape being reproduced (verified on the host, 2026-12-02):
  config.yaml                 gateway.multiplex_profiles: true
  root .env                   TELEGRAM_BOT_TOKEN absent
  profiles/01-orchestrator    TELEGRAM_BOT_TOKEN present, ./.env is the only one

Run from the card's worktree:
  PYTHONPATH=. .venv/bin/python3 evidence/probe_real_resolver.py
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gateway import kanban_owner_mirror as mirror
from gateway.authz_mixin import GatewayAuthorizationMixin
from gateway.config import GatewayConfig, Platform


class FakeTelegram:
    def __init__(self):
        self.documents = []

    async def send_document(self, chat_id, file_path, caption=None, **kw):
        self.documents.append({"chat_id": chat_id, "path": file_path, "caption": caption})

        class R:
            success = True
            message_id = "1"

        return R()


class FakeLocal:
    """A LOCAL adapter holds no platform credential — it must not count as "has its own bot"."""


class RealRunner(GatewayAuthorizationMixin):
    """The mixin under test, wired the way GatewayRunner wires it."""

    def __init__(self, profile_adapters):
        self.adapters = {}                       # default profile: no bot token at all
        self._profile_adapters = profile_adapters
        self._primary_profile_name = "default"
        self._profile_bot_platforms = {name: list(map_) for name, map_ in profile_adapters.items()}
        self.config = GatewayConfig(multiplex_profiles=True, profile_routes=[])

    def _active_profile_name(self):
        return "default"

    def _is_shared_bot_satellite(self, profile_name, platform=None):
        return False


class Task:
    id = "t_probe0002"
    title = "Инфографика СНО"


def main() -> int:
    telegram = FakeTelegram()
    runner = RealRunner({"01-orchestrator": {Platform.LOCAL: FakeLocal(), Platform.TELEGRAM: telegram}})

    old_style = runner._authorization_adapter(Platform.TELEGRAM, None)   # what the fix no longer relies on
    via_card_profile = runner._authorization_adapter(Platform.TELEGRAM, "01-orchestrator")
    resolved = mirror._telegram_adapter(runner, "01-orchestrator")

    tmp = Path("/home/hermes/.hermes/profiles/02-hermes-platform/cache/scratch/mirror-probe-real")
    tmp.mkdir(parents=True, exist_ok=True)
    artifact = tmp / "report.html"
    artifact.write_text("<html>СНО</html>", encoding="utf-8")
    journal = tmp / "delivery-journal.log"
    journal.unlink(missing_ok=True)

    mirror.owner_telegram_chat_ids = lambda: ["125805788"]
    mirror.owner_subject = lambda: ""
    mirror.owner_telegram_subscription_chats = lambda **kw: []

    reason = asyncio.run(mirror.mirror_final_artifacts(
        runner=runner, task=Task(), source_adapter=object(),
        source_platform="local", source_chat_id="local-f80f324f",
        event_payload={"artifacts": [str(artifact)]},
        journal=journal, notify_journal=None,
        source_profile="01-orchestrator",
        source_attachment_outcome="unconfirmed:1/1",
    ))
    print(json.dumps({
        "primary_map_telegram (old lookup, expect None)": type(old_style).__name__ if old_style else None,
        "authorization_adapter(TELEGRAM, '01-orchestrator')": type(via_card_profile).__name__ if via_card_profile else None,
        "_telegram_adapter(runner, '01-orchestrator')": type(resolved).__name__ if resolved else None,
        "mirror_reason": reason,
        "documents_sent": telegram.documents,
        "journal": [json.loads(line) for line in journal.read_text().splitlines() if line.strip()],
    }, ensure_ascii=False, indent=2))
    return 0 if reason and reason.startswith("owner-mirror:delivered") else 1


if __name__ == "__main__":
    raise SystemExit(main())
