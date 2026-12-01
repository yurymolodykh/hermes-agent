"""An emptied profile config must cost ONE attempt, not nine.

01.12.2026: ``profiles/03-software-engineer/config.yaml`` was replaced by ``{}``. Every managed
worker spawn died in agent construction on ``AuthError: Unknown provider 'custom:letovo'`` and the
dispatcher booked ``exit_code=1`` — an ordinary crash — so the card was requeued immediately: nine
runs (2179-2188) in nine minutes, each ~62 s, all identical.

The card chose ONE attempt over exponential backoff: the failure is data (an operator must restore
the file), not contention, so the worker classifies it as terminal provider exit (78) and the
dispatcher parks it on the first death. This test measures that number end to end through the real
booking path and goes red if that classification is removed.
"""

import json
import os

import pytest

from gateway import session_kanban
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_dispatch as _kbd
from hermes_cli.kanban_db_connect import connect_closing


@pytest.fixture()
def kanban_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.setenv("HERMES_KANBAN_CRASH_GRACE_SECONDS", "0")
    kb.init_db()
    return tmp_path


def _empty_profile_config_error(tmp_path, monkeypatch):
    """The exact error ``worker_route`` raises when the profile's config.yaml is ``{}``."""
    home = tmp_path / "profile"
    home.mkdir()
    (home / "config.yaml").write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))

    from gateway.session_policy import build_policy
    from gateway.session_worker_construct import worker_route

    config = {
        "model": {"provider": "custom:letovo", "default": "deepseek-v4-flash"},
        "providers": {},
        "custom_providers": [],
    }
    policy = build_policy(
        {
            "source": "cli",
            "cwd": "/tmp",
            "model": "deepseek-v4-flash",
            "provider": "custom:letovo",
        },
        config,
        private_secrets={},
    )
    with pytest.raises(Exception) as caught:
        worker_route(
            policy,
            {
                "api_key": None,
                "fallback_model": None,
                "ephemeral_system_prompt": None,
                "prefill_messages": None,
            },
        )
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))  # back to the board home
    return caught.value


def test_empty_profile_config_parks_the_card_after_one_attempt(
    kanban_home, monkeypatch
):
    error = _empty_profile_config_error(kanban_home, monkeypatch)

    from hermes_cli.auth import AuthError

    assert isinstance(error, AuthError)
    assert error.code == "empty_profile_config"
    assert "Unknown provider" not in str(error)

    monkeypatch.setattr(kb, "_pid_alive", lambda _pid: False)

    with connect_closing(kb.kanban_db_path()) as conn:
        tid = kb.create_task(conn, title="empty config", assignee="a", max_retries=9)
        task = kb.claim_task(
            conn, tid, claimer=f"{kb._claimer_id().split(':', 1)[0]}:w0"
        )
        assert task is not None
        run_id, claim_lock = task.current_run_id, task.claim_lock
        # The dispatcher's spawned submitter is the run's pid; the bound interpreter (this one)
        # is what books the start failure, exactly as in a managed run.
        conn.execute("UPDATE tasks SET worker_pid=? WHERE id=?", (72000, tid))
        conn.commit()
        with kb.write_txn(conn):
            kb._append_event(
                conn,
                tid,
                "worker_bound",
                {"pid": os.getpid(), "claim_lock": claim_lock},
                run_id=run_id,
            )

        frame = {
            "policy": {
                "kanban_json": json.dumps(
                    {
                        "db": str(kb.kanban_db_path()),
                        "task_id": tid,
                        "run_id": run_id,
                        "claim_lock": claim_lock,
                    }
                )
            }
        }
        # The worker dies in agent construction: this is the booking the crash sweep reads.
        session_kanban.record_start_failure(frame, error)
        booked = session_kanban.worker_exit_code(
            kb.kanban_db_path(), json.loads(frame["policy"]["kanban_json"])
        )
        assert booked == kb.KANBAN_TERMINAL_PROVIDER_EXIT_CODE

        crashed = _kbd.detect_crashed_workers(conn)
        assert tid in crashed, "the dead managed worker is swept"
        parked = kb.get_task(conn, tid)
        assert parked is not None
        assert parked.status == "blocked", (
            "an emptied config cannot heal between spawns: park, do not requeue"
        )
        assert parked.consecutive_failures == 1, (
            f"measured attempts before the stop: {parked.consecutive_failures} (must be 1, "
            "the incident was 9)"
        )
        assert "terminal provider error" in (parked.last_failure_error or "")

        # Sticky: a plain ``recompute_ready`` must not resume it into the same wall.
        kb.recompute_ready(conn)
        still = kb.get_task(conn, tid)
        assert still is not None
        assert still.status == "blocked"

        runs = conn.execute(
            "SELECT COUNT(*) FROM task_runs WHERE task_id=?", (tid,)
        ).fetchone()[0]
        assert runs == 1, f"exactly one attempt was spent, got {runs}"
