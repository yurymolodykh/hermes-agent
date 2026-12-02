"""Gateway startup names every served profile whose ``acl.enabled`` is inherited from the root.

Inheritance itself is correct — a profile home must not switch owner scoping off for the store it
serves — but it is INVISIBLE: a profile that never wrote an ``acl`` block flips ``false -> true``
at the same restart, so afterwards people stop seeing rows they were used to and it reads as "the
dashboard broke". These tests pin the announcement: which profiles it names, and which it must not.
"""
import logging
import sqlite3
from types import SimpleNamespace

import pytest

import hermes_acl_scope
from gateway.run_startup import GatewayStartupMixin


def _profile(root, name: str, *, acl: str | None, sessions: int = 0):
    """Create ``profiles/<name>`` with an optional ``acl`` block and *sessions* session rows."""
    home = root / "profiles" / name
    home.mkdir(parents=True)
    body = "model:\n  name: x\n" if acl is None else f"acl:\n  enabled: {acl}\n"
    (home / "config.yaml").write_text(body, encoding="utf-8")
    if sessions:
        with sqlite3.connect(home / "state.db") as conn:
            conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY)")
            conn.executemany(
                "INSERT INTO sessions (id) VALUES (?)", [(f"s{i}",) for i in range(sessions)]
            )
    return home


@pytest.fixture
def root(tmp_path):
    """A root whose own config.yaml turns ``acl.enabled`` ON, plus the monkeypatched home."""
    home = tmp_path / "root"
    home.mkdir()
    (home / "config.yaml").write_text("acl:\n  enabled: true\n", encoding="utf-8")
    return home


def _run(tmp_path, monkeypatch, caplog, *, multiplex: bool, serve) -> list[str]:
    runner = object.__new__(GatewayStartupMixin)
    runner.config = SimpleNamespace(multiplex_profiles=multiplex)
    monkeypatch.setattr("hermes_cli.profiles.profiles_to_serve", lambda m: serve)
    # ``get_profile_dir`` is what the session probe resolves the store through in production.
    monkeypatch.setattr("hermes_cli.profiles.get_profile_dir", lambda name: dict(serve)[name])
    with caplog.at_level(logging.WARNING, logger="gateway.run"):
        runner._start_log_acl_inheritance()
    return [r.getMessage() for r in caplog.records if "Access separation (acl.enabled)" in r.getMessage()]


def test_a_silent_profile_that_holds_sessions_is_named(tmp_path, monkeypatch, root, caplog):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(root))
    silent = _profile(root, "01-maria", acl=None, sessions=3)
    warned = _run(tmp_path, monkeypatch, caplog, multiplex=True, serve=[("01-maria", silent)])
    assert len(warned) == 1
    assert "01-maria" in warned[0]
    assert "inherited from the root config.yaml" in warned[0]


def test_a_profile_that_sets_the_flag_itself_is_not_named(tmp_path, monkeypatch, root, caplog):
    """An explicit ``enabled: false`` or ``true`` is a deliberate act, not an inherited flip."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(root))
    off = _profile(root, "01-optout", acl="false", sessions=2)
    on = _profile(root, "01-explicit", acl="true", sessions=2)
    warned = _run(
        tmp_path, monkeypatch, caplog, multiplex=True,
        serve=[("01-optout", off), ("01-explicit", on)],
    )
    assert warned == []


def test_an_empty_store_is_not_named(tmp_path, monkeypatch, root, caplog):
    """A store with no rows cannot lose any, and naming those shells would bury the real list."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(root))
    empty = _profile(root, "01-empty", acl=None, sessions=0)
    real = _profile(root, "01-real", acl=None, sessions=1)
    warned = _run(tmp_path, monkeypatch, caplog, multiplex=True,
                  serve=[("01-empty", empty), ("01-real", real)])
    assert len(warned) == 1
    assert "01-real" in warned[0]
    assert "01-empty" not in warned[0].split("(and")[0]
    assert "1 more with no stored sessions" in warned[0]


def test_nothing_is_logged_when_the_root_is_silent(tmp_path, monkeypatch, caplog):
    """Nothing to inherit means nobody's behaviour changes, so the startup stays quiet."""
    home = tmp_path / "quiet-root"
    home.mkdir()
    (home / "config.yaml").write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(home))
    silent = _profile(home, "01-maria", acl=None, sessions=2)
    warned = _run(tmp_path, monkeypatch, caplog, multiplex=True, serve=[("01-maria", silent)])
    assert warned == []


def test_a_side_effect_shell_is_not_named_even_with_session_rows(tmp_path, monkeypatch, root, caplog):
    """``profiles/<service dir>`` shells carry ``SOUL.md``/``state.db`` (a home bootstrap puts them
    there), so ``named_profile_has_identity`` says "profile". They have no ``config.yaml``, no ACL
    block to inherit and no server of their own — naming them would inflate the warning's count."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(root))
    shell = root / "profiles" / "logs"
    shell.mkdir(parents=True)
    (shell / "SOUL.md").write_text("x", encoding="utf-8")
    with sqlite3.connect(shell / "state.db") as conn:
        conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO sessions (id) VALUES ('s0')")
    real = _profile(root, "01-real", acl=None, sessions=1)
    warned = _run(tmp_path, monkeypatch, caplog, multiplex=True,
                  serve=[("logs", shell), ("01-real", real)])
    assert len(warned) == 1
    assert "01-real" in warned[0]
    assert "logs" not in warned[0]
    assert "no stored sessions" not in warned[0]


def test_a_missing_state_db_does_not_raise_or_name_the_profile(tmp_path, monkeypatch, root, caplog):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(root))
    home = root / "profiles" / "01-nodb"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text("model:\n  name: x\n", encoding="utf-8")
    warned = _run(tmp_path, monkeypatch, caplog, multiplex=True, serve=[("01-nodb", home)])
    assert warned == []


def _machine_parenthetical(text: str) -> list[str]:
    """Names the notice lists as machine sources (the parenthetical after "source is a machine one")."""
    marker = "source is a machine one ("
    assert marker in text, text
    tail = text.split(marker, 1)[1]
    names = tail.split(")", 1)[0]
    return [n.strip() for n in names.split(",") if n.strip()]


def test_the_notice_takes_the_machine_source_list_from_the_policy_module(
    tmp_path, monkeypatch, root, caplog
):
    """Property, not an enumeration: the notice derives the machine list from the policy module.

    ``MACHINE_SOURCES`` grew afterwards (``probe`` joined kanban/cron), and a hand-copied
    enumeration made both the notice and this test name a stale subset. Assert the property —
    every machine source is named, and the parenthetical holds nothing that is not one — plus a
    generated case: a source the test invents must reach the text through the module alone.
    """
    import hermes_state_owner_scope

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(root))
    silent = _profile(root, "01-maria", acl=None, sessions=1)

    def notice() -> str:
        warned = _run(tmp_path, monkeypatch, caplog, multiplex=True, serve=[("01-maria", silent)])
        assert len(warned) == 1
        return warned[0]

    text = notice()
    machines = hermes_state_owner_scope.MACHINE_SOURCES
    assert len(machines) >= 2
    for name in machines:
        assert name in text, f"machine source {name!r} missing from the notice"
    listed = _machine_parenthetical(text)
    assert set(listed) == set(machines)
    # no source the policy calls human may be presented as machine/visible
    assert not set(listed) & set(hermes_state_owner_scope.HUMAN_SOURCES_NEVER_MACHINE)
    assert "api_server" in text and "stay invisible to everyone" in text

    # generated: a source invented here can only reach the text via the module
    monkeypatch.setattr(
        hermes_state_owner_scope,
        "MACHINE_SOURCES",
        (*machines, "fixture-src"),
    )
    caplog.clear()
    assert "fixture-src" in _machine_parenthetical(notice())


def test_the_probe_never_raises_on_an_unreadable_store(tmp_path, monkeypatch, root):
    """A corrupt store must not take the startup log down with it."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(root))
    home = root / "profiles" / "01-broken"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text("acl:\n  enabled: true\n", encoding="utf-8")
    (home / "state.db").write_bytes(b"not a sqlite file")
    runner = object.__new__(GatewayStartupMixin)
    assert runner._acl_home_holds_sessions.__get__(runner)("01-broken") is False
