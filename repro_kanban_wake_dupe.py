"""Defect proof on the CURRENT code: two identical card-event wakes are two admissions.

Run read-only against wt/t_9869dc9e BEFORE the fix. It asserts the WRONG (current) behaviour so
the duplicate is documented by a passing probe, not by prose: the same text, the same route and no
event identity give two admission rows, two transcript rows and two distinct uuid4 identities.
"""
import asyncio
import json
import os
import sys
import tempfile

sys.path.insert(0, '/home/hermes/.hermes/hermes-agent/.worktrees/t_9869dc9e')
os.environ['HERMES_HOME'] = tempfile.mkdtemp()
sys.path.insert(0, tempfile.mkdtemp())

import pytest  # noqa: E402


async def main():
    from tests.gateway.test_session_end_delegations import _local, _record_turns
    from gateway.session_automation import admit_route_wake
    from hermes_state_runtime import list_session_admissions

    class MP:
        def setenv(self, k, v):
            os.environ[k] = v

        def setattr(self, obj, name, value):
            setattr(obj, name, value)

    tmp = __import__('pathlib').Path(tempfile.mkdtemp())
    runner, authority, ref, _actor = await _local(tmp, MP())
    try:
        live = authority.sessions[ref.session_id]
        adapter = runner._delivery_adapter_for(live.source)
        text = 'Task t_286d73d4 crashed (worker exited); dispatcher will retry.'
        for _ in range(2):
            assert await admit_route_wake(runner, adapter, live.source, text, 'kanban-wake',
                                          {'notification_category': 'diagnostic'}) is True
        rows = [r for r in list_session_admissions(authority.db, session_id=ref.session_id, pending_only=False)
                if r['principal_id'].startswith('automation:')]
        identities = [json.loads(r['request_id']) for r in rows]
        seen = _record_turns(runner)
        await authority._drain(ref)
        target = runner.session_store.lookup_by_session_key(live.route).session_id
        notes = [m for m in authority.db.get_messages(target) if 'crashed' in str(m.get('content'))]
        print('admissions:', len(rows))
        print('request_ids:', identities)
        print('transcript rows:', len(notes))
        print('turns:', len(seen))
        bug = len(rows) == 2 and len(notes) == 2 and len({i[2] for i in identities}) == 2
        print('DEFECT PRESENT (2 admissions, 2 rows, 2 random identities):', bug)
        return 0 if bug else 1
    finally:
        authority.db.close()


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
