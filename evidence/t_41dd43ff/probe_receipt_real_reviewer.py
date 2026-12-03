"""Reviewer counter-pass 2: the HEADLINE path — a REAL missing receipt, with no monkeypatch.

``test_a_store_proven_refusal_reaches_the_wake_caller`` replaces ``restore_completion_route`` with a
lambda, so it proves the plumbing but not that a real empty store yields ``field=receipt_missing``
all the way to the notifier. Here a real ``SessionDB`` with no receipt row is used and nothing in the
gateway is patched.
"""
import os
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="probe-receipt-"))
os.environ.setdefault("HERMES_HOME", str(TMP / "home"))

from types import SimpleNamespace  # noqa: E402

from gateway.config import Platform  # noqa: E402
from gateway.session import SessionSource  # noqa: E402
from gateway.session_local_recovery import restore_completion_route  # noqa: E402
from hermes_state import SessionDB  # noqa: E402

db = SessionDB(db_path=Path(TMP) / "state.db")
from gateway.run import GatewayRunner  # noqa: E402

authority = SimpleNamespace(db=db, sessions={}, runner=None, profile_id="p")
runner = GatewayRunner.__new__(GatewayRunner)  # real _session_key_for_source, no init side effects
runner.session_authority = authority
runner.session_store = None
source = SessionSource(platform=Platform.LOCAL, chat_id="local-a58ad36f", chat_type="dm")

refusal = restore_completion_route(runner, f"agent:main:local:dm:{source.chat_id}")
print("refusal type              :", type(refusal).__name__ if refusal else None)
print("refusal.reason            :", getattr(refusal, "reason", None))
print("refusal.field             :", getattr(refusal, "field", None))
print("refusal.detail            :", (getattr(refusal, "detail", None) or "")[:80])

from gateway.wake import PERMANENT_REFUSAL_FIELDS  # noqa: E402
in_set = getattr(refusal, "field", None) in PERMANENT_REFUSAL_FIELDS
print("field in PERMANENT set    :", in_set)

# And the seam that decides the bound: admit_route_wake must RAISE it, not fall through.
from gateway.session_automation import admit_route_wake  # noqa: E402

raised = None
import asyncio  # noqa: E402


async def call():
    try:
        await admit_route_wake(runner, None, source, "card done", "kanban-wake")
    except Exception as exc:  # noqa: BLE001 - the refusal type is the observation
        return exc
    return None

raised = asyncio.run(call())
print("admit_route_wake raised   :", type(raised).__name__ if raised else None,
      "field=", getattr(raised, "field", None))
db.close()
ok = in_set and raised is not None and getattr(raised, "field", None) == "receipt_missing"
print("RESULT:", "PASS — a real empty store is proven permanent at the producer" if ok else "FAIL")
sys.exit(0 if ok else 1)
