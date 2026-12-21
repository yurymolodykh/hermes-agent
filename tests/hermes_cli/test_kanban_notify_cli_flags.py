"""Explicit ``--notify-*`` flags satisfy the creation-time delivery gate.

``hermes kanban create`` from a process without chat context (cron, script)
must pass ``ensure_delivery_route`` when the address is given explicitly in the
same command, and must still refuse a silent card when no address exists.
"""

import argparse

import pytest

from hermes_cli import kanban as kc
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    # The board root does NOT follow ``HERMES_HOME`` (shared across profiles by
    # design), so pin it to a temp dir ourselves and drop any inherited DB/board
    # pins. Without this the test resolves to the operator's live board whenever
    # the outer ``tests/conftest.py`` sandbox is absent (sparse checkout, ad-hoc
    # probe) and writes rows there (t_e0c9e1ce / 20.12 "CLI notify probe").
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path / "kanban"))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    monkeypatch.setenv("HERMES_MEDIA_ALLOW_DIRS", str(tmp_path))
    kb.init_db()
    return home


@pytest.fixture
def no_session_context(monkeypatch):
    for var in (
        "HERMES_SESSION_PLATFORM", "HERMES_SESSION_CHAT_ID", "HERMES_SESSION_KEY",
    ):
        monkeypatch.delenv(var, raising=False)


def _cli_create(argv):
    """Drive the real ``hermes kanban create`` parser into ``_cmd_create``."""
    root = argparse.ArgumentParser(prog="hermes")
    kc.build_parser(root.add_subparsers())
    args = root.parse_args(["kanban", "create", *argv])
    return kc._cmd_create(args)


def test_cli_create_explicit_notify_flags_satisfy_live_delivery_gate(
    kanban_home, no_session_context, monkeypatch, capsys,
):
    """A sessionless process (cron, script) creating a card with explicit
    ``--notify-platform/--notify-chat-id`` passes the live creation gate:
    the flags are the setting-chat binding stamped before ``ensure_delivery_route``
    and the card gets that subscription. Without the flags the same call keeps
    refusing with the old error text."""
    monkeypatch.setattr(kb, "path_is_live_board", lambda *a, **kw: True)
    # Positive: explicit flags on a live board from a sessionless process.
    rc = _cli_create([
        "CLI notify probe", "--assignee", "worker1",
        "--notify-platform", "telegram", "--notify-chat-id", "125805788",
        "--notify-thread-id", "42",
    ])
    out = capsys.readouterr()
    assert rc == 0, f"create failed: {out.err}"
    conn = kbc.connect()
    try:
        tasks = kb.list_tasks(conn, include_archived=True)
        task = next(t for t in tasks if t.title == "CLI notify probe")
        subs = kbn.list_notify_subs(conn, task.id)
        assert [(s["platform"], s["chat_id"], s["thread_id"]) for s in subs] == [
            ("telegram", "125805788", "42"),
        ]
        assert (task.origin_platform, task.origin_chat_id) == ("telegram", "125805788")
    finally:
        conn.close()
    # Negative control: same sessionless live-board call without the flags is refused.
    with pytest.raises(ValueError, match="refusing to create a card with no delivery route"):
        _cli_create(["CLI notify probe without flags", "--assignee", "worker1"])
