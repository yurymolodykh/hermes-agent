"""Direct harness: exercise DurableTurnLease.refresh_tick without pytest.

Proves the two behaviours the fix claims, against the real module:
  A. a host stall (refresher did not run) re-acquires instead of killing the turn;
  B. an on-time refresher that finds the authority exhausted still stops the turn;
  C. a stall where a successor already holds the row still stops the turn.
"""
import sys, time, types

sys.path.insert(0, "/home/hermes/.hermes/kanban/workspaces/t_93130d4b")

from agent.turn_facade_lease import DurableTurnLease, LEASE_TTL_SECONDS


class FakeDb:
    def __init__(self, reacquire=True):
        self.reacquire = reacquire
        self.reacquired = 0

    def try_acquire_session_turn_lease(self, session_id, holder, **kw):
        self.reacquired += 1
        return self.reacquire

    def refresh_session_turn_lease(self, session_id, holder, **kw):
        return True

    def release_session_turn_lease(self, session_id, holder):
        pass


def make(db, *, deadline_offset, last_tick_offset):
    calls = []
    agent = types.SimpleNamespace(
        session_id="s1",
        _session_turn_lease_refresh_interval=60.0,
        interrupt=lambda msg, **kw: calls.append(msg),
    )
    lease = DurableTurnLease(agent, db, "s1", "h")
    lease.turn_active = True
    lease._authority_deadline = time.time() + deadline_offset
    lease._last_tick_at = time.time() + last_tick_offset
    return lease, calls


def case(name, expect_rc, expect_interrupt, db=None, deadline_offset=0.0, last_tick_offset=0.0):
    db = db or FakeDb()
    lease, calls = make(db, deadline_offset=deadline_offset, last_tick_offset=last_tick_offset)
    rc = lease.refresh_tick()
    ok = rc == expect_rc and (bool(calls) == expect_interrupt)
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print(f"      rc={rc!r} interrupts={calls} reacquired={db.reacquired} "
          f"deadline_extended={lease._authority_deadline > time.time()}")
    return ok


results = [
    # A: stalled (300s gap > 2*60s), row expired during the freeze -> re-acquire, no interrupt
    case("A host stall re-acquires instead of killing the run",
         expect_rc=None, expect_interrupt=False, deadline_offset=-1.0, last_tick_offset=-300.0),
    # B: on-time tick (60s gap), expired authority -> genuine loss, interrupt
    case("B exhausted authority with an on-time refresher stops the turn",
         expect_rc=False, expect_interrupt=True, deadline_offset=-1.0, last_tick_offset=-60.0),
    # C: stalled, but a successor holds the row -> re-acquire fails -> interrupt
    case("C stall where a successor holds the row still stops the turn",
         expect_rc=False, expect_interrupt=True, db=FakeDb(reacquire=False),
         deadline_offset=-1.0, last_tick_offset=-300.0),
]

# D: no stall, authority still live -> normal renewal, no interrupt
db = FakeDb()
lease, calls = make(db, deadline_offset=+120.0, last_tick_offset=-60.0)
rc = lease.refresh_tick()
ok = rc is None and calls == [] and db.reacquired == 0
print(f"{'PASS' if ok else 'FAIL'}  D healthy renewal path unchanged (no re-acquire)")
results.append(ok)

print()
print("ALL PASS" if all(results) else "SOME FAILED")
sys.exit(0 if all(results) else 1)
