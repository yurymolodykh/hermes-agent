"""The dispatcher tick must read profile secrets from the profile, not from the process env.

Defect found on the live board (card t_fc1d20f2 / rollout t_e5c9a281 §4): with
``gateway.multiplex_profiles`` in force, an unscoped ``get_secret`` fails closed
(``agent.secret_scope.UnscopedSecretError``). The auto-split phase runs an auxiliary
LLM call (``kanban_decompose.decompose_failed_card`` → ``call_llm``), and the aux
client resolves the provider key through ``_scoped_key_env`` → ``get_secret``. Called
from the dispatcher tick with no scope installed, that raises; ``_call_aux`` turns it
into ``reason="LLM error: UnscopedSecretError"`` and the card is "continued" instead of
split. Only the FIRST split after a gateway restart fails: the client is cached in
``auxiliary_client._client_cache`` with the key it was built with, so a later tick
inherits an already-built client.

Both tests drive the real tick (``kanban_db_dispatch.dispatch_once``) with the real
aux call path (``agent.auxiliary_client.call_llm``) and only the transport stubbed:
the key must come out of the profile's ``.env`` through the secret scope.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_cli import kanban_auto_continue as kac
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd

PROFILE_KEY = "sk-from-the-profile-env-file"

_CONFIG_YAML = """
model: {default: test-model, provider: letovo}
providers:
  letovo:
    base_url: https://llm.example.invalid/openai
    model: test-model
    key_env: LETOVO_LLM_API_KEY
auxiliary:
  kanban_decomposer:
    provider: letovo
    model: test-model
    timeout: 5
"""

_SPLIT_REPLY = json.dumps({
    "fanout": True,
    "rationale": "two halves of the burnt card",
    "tasks": [
        {"title": "finish the code", "body": "keep going", "assignee": "engineer", "parents": []},
        {"title": "write the report", "body": "report it", "assignee": "engineer", "parents": [0]},
    ],
})


@pytest.fixture
def gateway_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A profile home whose provider key exists ONLY in its ``.env`` (profile-scoped)."""
    home = tmp_path / ".hermes"
    home.mkdir()
    (home / ".env").write_text(f"LETOVO_LLM_API_KEY={PROFILE_KEY}\n", encoding="utf-8")
    (home / "config.yaml").write_text(_CONFIG_YAML, encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    # The live gateway does not carry the profile's key in the process env.
    monkeypatch.delenv("LETOVO_LLM_API_KEY", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    from hermes_cli import profiles as profiles_mod
    monkeypatch.setattr(profiles_mod, "list_profiles", lambda: [
        SimpleNamespace(
            name=n, is_default=(i == 0), description=f"desc for {n}",
            description_auto=False, model="m", provider="p", skill_count=1,
        )
        for i, n in enumerate(["orchestrator", "engineer"])
    ])
    monkeypatch.setattr(profiles_mod, "profile_exists", lambda n: n in {"orchestrator", "engineer"})
    monkeypatch.setattr(profiles_mod, "get_active_profile_name", lambda: "orchestrator")
    kb.init_db()
    return home


@pytest.fixture
def multiplex(gateway_home: Path):
    """Turn on multiplex semantics for this test and restore the process flag after."""
    import agent.secret_scope as ss

    previous = ss.is_multiplex_active()
    ss.set_multiplex_active(True)
    try:
        yield ss
    finally:
        ss.set_multiplex_active(previous)


@pytest.fixture
def cold_aux_client(monkeypatch: pytest.MonkeyPatch) -> dict:
    """A cold client cache + a transport stub that records the credentials it was built with."""
    from agent import auxiliary_client as ac

    seen: dict = {}

    def _fake_create_openai_client(**kwargs):
        seen.update(kwargs)
        client = SimpleNamespace()
        reply = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=_SPLIT_REPLY))])
        client.chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **_: reply))
        return client

    ac._client_cache.clear()
    monkeypatch.setattr(ac, "_create_openai_client", _fake_create_openai_client)
    yield seen
    ac._client_cache.clear()


def _card_awaiting_split(conn) -> str:
    """A card whose retry counter burned twice in one generation → split owed."""
    tid = kb.create_task(conn, title="big job", assignee="engineer")
    conn.execute("UPDATE tasks SET workspace_path = ? WHERE id = ?", ("/tmp/ws/" + tid, tid))
    conn.commit()
    for attempt in (1, 2, 3):
        if kb.get_task(conn, tid).status in ("todo", "blocked"):
            conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (tid,))
        kb.claim_task(conn, tid, claimer=f"{kb._claimer_id().split(':')[0]}:worker")
        kbd._set_worker_pid(conn, tid, 981_000 + attempt)
        kbd._record_task_failure(
            conn, tid, error=f"Iteration budget exhausted ({attempt}/1)", outcome="timed_out",
            release_claim=True, end_run=True,
        )
    assert kac.read_state(conn, tid).split_pending is True, "the fixture must leave the card awaiting a split"
    return tid


def test_cold_dispatcher_tick_splits_the_card_under_multiplex(gateway_home, multiplex, cold_aux_client):
    """RED on a revision that runs the split phase outside the profile secret scope.

    On 497c8986c3 the tick's decomposer cannot read ``LETOVO_LLM_API_KEY``: the key lives
    only in the profile ``.env``, multiplexing is on, no scope is installed, so
    ``_scoped_key_env`` raises ``UnscopedSecretError`` and the card is continued with
    ``reason=split_unavailable`` / ``detail="LLM error: UnscopedSecretError"`` instead of
    being split.
    """
    with kbc.connect_closing() as conn:
        tid = _card_awaiting_split(conn)
        kbd.dispatch_once(conn, spawn_fn=lambda *a, **k: None, failure_limit=1)

    # Read the outcome back on a FRESH connection: the split commits from its own
    # connection (the decomposer opens one), and the tick's connection may still hold
    # the WAL read snapshot it took during reclaim.
    with kbc.connect_closing() as conn:
        kinds = [e.kind for e in kb.list_events(conn, tid)]
        continued = [e.payload for e in kb.list_events(conn, tid) if e.kind == "auto_continued"]
        assert "auto_split" in kinds, (
            "the first split after a cold start must not die on the secret scope; "
            f"events={kinds} last_continuation={continued[-1] if continued else None}"
        )
        split_payload = [e.payload for e in kb.list_events(conn, tid) if e.kind == "auto_split"][-1]
        assert split_payload["child_ids"], "the split must name its children"
        # The graph edge points root→dependency: the root is parked in ``todo`` until the
        # children finish, so they are the root's PARENTS in ``task_links`` terms.
        children = kb.parent_ids(conn, tid)
        assert sorted(children) == sorted(split_payload["child_ids"])
        assert kb.get_task(conn, tid).status == "todo", "the root waits for its children"
        for cid in children:
            assert kb.get_task(conn, cid) is not None, "each split child must be a real card"

    assert cold_aux_client.get("api_key") == PROFILE_KEY, (
        "the aux client must be built from the profile's own credential, "
        f"got {cold_aux_client.get('api_key')!r}"
    )

    import agent.secret_scope as ss
    assert ss.current_secret_scope() is None, (
        "the tick's profile scope must not leak into the caller's context: "
        "the next gateway turn would then read the dispatcher's credentials"
    )


def test_the_tick_reads_no_profile_secret_outside_a_scope(gateway_home, multiplex, cold_aux_client, monkeypatch):
    """The whole tick, not just one line: no credential read may hit the fail-closed path.

    Covers reclaim, promotion, the split phase and the spawn-env build in one pass. A
    positively-raised ``UnscopedSecretError`` anywhere in the tick is collected and
    reported with the secret names, so a future reader added outside the scope fails
    here instead of on a live gateway.
    """
    import agent.secret_scope as ss

    real_get_secret = ss.get_secret
    unscoped: list[str] = []

    def _spy(name, default=None):
        try:
            return real_get_secret(name, default)
        except ss.UnscopedSecretError:
            unscoped.append(name)
            raise

    monkeypatch.setattr(ss, "get_secret", _spy)

    with kbc.connect_closing() as conn:
        _card_awaiting_split(conn)
        spawned: list = []
        kbd.dispatch_once(conn, spawn_fn=lambda *a, **k: spawned.append(a) or None, failure_limit=1)

    assert unscoped == [], f"dispatcher tick read profile secrets with no scope installed: {unscoped}"
