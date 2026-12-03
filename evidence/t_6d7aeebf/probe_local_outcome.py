"""Which attachment outcome does the DESKTOP (local) channel produce on the fixed code?

Run from the card worktree root:
  python3.14 evidence/t_6d7aeebf/probe_local_outcome.py <artifact-path>

Uses the REAL `gateway.session_local.LocalSessionAdapter` -- the desktop channel --
and the REAL `_deliver_kanban_artifacts`. Prints the structural check and the
returned outcome. Exit 0 == the desktop channel is reported as an UNCONFIRMED
upload (the mirror's cue); exit 1 == it is reported as a delivery (silent loss).
"""
import asyncio
import sys
from types import SimpleNamespace

sys.path.insert(0, ".")

from gateway.kanban_owner_mirror import adapter_can_attach_files
from gateway.kanban_watchers import GatewayKanbanWatchersMixin
from gateway.session_local import LocalSessionAdapter


class Runner(GatewayKanbanWatchersMixin):
    pass


async def main() -> int:
    art = sys.argv[1]
    adapter = LocalSessionAdapter(SimpleNamespace(runner=None, sessions={}, db=None))
    attach = adapter_can_attach_files(adapter)
    print("adapter_can_attach_files =", attach)
    outcome = await Runner()._deliver_kanban_artifacts(
        adapter=adapter,
        chat_id="local-probe",
        metadata={},
        event_payload={"artifacts": [art]},
        task=None,
        relation_task=None,
        event_kind="completed",
    )
    print("attachment_outcome =", outcome)
    mirrors = not str(outcome).startswith(("delivered:", "refused:", "no-artifacts"))
    print("mirror_would_fire =", mirrors)
    return 0 if (mirrors and attach is False) else 1


sys.exit(asyncio.run(main()))
