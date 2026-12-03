"""RED/GREEN: same probe against two revisions of `gateway/kanban_watchers.py`.

Loads `_deliver_kanban_artifacts` from an ARBITRARY revision via importlib (the
rest of the package comes from the card worktree), drives it with the REAL
desktop adapter, and prints the attachment outcome the notifier would hand to
the owner mirror.

  python3 evidence/t_6d7aeebf/probe_rev_outcome.py <rev> <artifact-abs-path>

Exit 0 == the desktop channel is reported as an UNCONFIRMED upload (mirror fires)
Exit 1 == it is reported as a DELIVERY (silent loss)
"""
import asyncio
import importlib.util
import subprocess
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, ".")

from gateway.kanban_watchers import GatewayKanbanWatchersMixin
from gateway.session_local import LocalSessionAdapter


def load_rev(rev: str):
    src = subprocess.run(
        ["git", "show", f"{rev}:gateway/kanban_watchers.py"],
        capture_output=True, text=True, check=True).stdout
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, dir=".") as fh:
        fh.write(src)
        path = fh.name
    spec = importlib.util.spec_from_file_location("kanban_watchers_at_rev", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.GatewayKanbanWatchersMixin


async def main() -> int:
    rev, art = sys.argv[1], sys.argv[2]
    mixin = load_rev(rev)
    adapter = LocalSessionAdapter(SimpleNamespace(runner=None, sessions={}, db=None))
    outcome = await mixin()._deliver_kanban_artifacts(
        adapter=adapter, chat_id="local-probe", metadata={},
        event_payload={"artifacts": [art]}, task=None, relation_task=None,
        event_kind="completed",
    )
    print(f"rev={rev}")
    print("attachment_outcome =", outcome)
    mirrors = not str(outcome).startswith(("delivered:", "refused:", "no-artifacts"))
    print("mirror_would_fire =", mirrors)
    return 0 if mirrors else 1


sys.exit(asyncio.run(main()))
