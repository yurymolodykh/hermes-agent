"""Gate timeout releases running cards to the queue and tells the owner (t_2a93da51).

15.12.2026 19:55: the card ceiling expired with 4 live jobs, the stop proceeded anyway, the drain
killed the workers and the post-restart crash sweep booked the cards as plain host interrupts —
no explicit reason on the card, no word to the owner, and the retry budget was one step closer to
the limit. The timeout branch now acts while the gateway still knows WHY the work dies: every
running card goes back to the queue (``ready``/``review``) stamped with the shutdown-interruption
reason and NO failure charged, and the owner gets the count plus the titles.

Three contracts proven here:
* release — running cards → queue with the reason, ``consecutive_failures`` untouched, run closed
  ``interrupted`` with an ``interrupted`` event (the crash-sweep host-interrupt booking, earlier);
* notice — the owner sees how many works were interrupted and WHICH (titles), and how many went
  back to the queue;
* ceiling — a planned activation (drain marker / in-band restart) waits up to
  ``restart_gate_timeout_planned``; an emergency stop keeps the short ``restart_gate_timeout``.

A real executor failure is NOT softened here: that path lives in the crash sweep and its tests
(``tests/hermes_cli/test_kanban_code_skew_requeue.py`` and friends) keep charging it.
"""
from __future__ import annotations

import itertools
import json
import time

import pytest

import gateway.run_shutdown_kanban_gate as gate_mod
from gateway.config import Platform
from gateway.delivery import DeliveryTransport
from gateway.restart import RestartGateSettings
from gateway.run_notifications import GatewayNotificationsMixin
from hermes_cli import kanban_db_connect as kbc

NOW = int(time.time())
_PID = itertools.count(3_950_100)


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    """Isolated board root (the board does NOT follow HERMES_HOME — tests/AGENTS.md)."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    return home


def _seed_running_card(conn, tid: str, title: str, *, consecutive_failures: int = 2) -> int:
    """A claimed, running card with a live-looking claim and a pre-existing failure count."""
    lock = f"host:{900000 + next(_PID)}"
    pid = next(_PID)
    run = conn.execute(
        "INSERT INTO task_runs (task_id, profile, status, claim_lock, claim_expires, worker_pid, started_at) "
        "VALUES (?, 'default', 'running', ?, ?, ?, ?)",
        (tid, lock, NOW + 3600, pid, NOW - 600),
    ).lastrowid
    conn.execute(
        "INSERT INTO tasks (id, title, assignee, status, created_at, claim_lock, claim_expires, "
        "worker_pid, worker_started_at, current_run_id, started_at, priority, consecutive_failures) "
        "VALUES (?, ?, 'default', 'running', ?, ?, ?, ?, ?, ?, ?, 5, ?)",
        (tid, title, NOW - 86400, lock, NOW + 3600, pid, f"{lock}:1|1", run, NOW - 600,
         consecutive_failures),
    )
    conn.execute(
        "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
        "VALUES (?,?,'claimed',?,?)",
        (tid, run, json.dumps({"source_status": "ready"}), NOW - 600),
    )
    conn.commit()
    return run


def _task(conn, tid: str) -> dict:
    return dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone())


def _last_run(conn, tid: str) -> dict:
    return dict(conn.execute(
        "SELECT * FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 1", (tid,)
    ).fetchone())


def _events(conn, tid: str, kind: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM task_events WHERE task_id = ? AND kind = ?", (tid, kind)
    ).fetchall()]


# ─── release: the queue, not the freezer ───

def test_gate_timeout_releases_running_cards_without_charging_them(kanban_home):
    """Running cards land in the queue with the shutdown reason and an untouched failure count."""
    conn = kbc.connect(board="default")
    _seed_running_card(conn, "t_rel_a", "Собрать отчёт", consecutive_failures=2)
    _seed_running_card(conn, "t_rel_b", "Проверить данные", consecutive_failures=0)

    requeued = gate_mod.requeue_running_cards_on_timeout()

    assert {r["task_id"] for r in requeued} == {"t_rel_a", "t_rel_b"}
    assert {r["title"] for r in requeued} == {"Собрать отчёт", "Проверить данные"}
    for tid, fails in (("t_rel_a", 2), ("t_rel_b", 0)):
        row = _task(conn, tid)
        assert row["status"] == "ready", "back to the queue, NOT blocked"
        assert int(row["consecutive_failures"]) == fails, (
            "an interruption by the host never spends the card's retry budget")
        assert row["claim_lock"] is None and row["worker_pid"] is None, "claim released"
        assert gate_mod.GATE_INTERRUPT_REASON in (row["last_failure_error"] or ""), (
            "the card itself must carry the explicit shutdown-interruption reason")
        run = _last_run(conn, tid)
        assert run["status"] == "interrupted" and run["outcome"] == "interrupted"
        assert gate_mod.GATE_INTERRUPT_REASON in (run["error"] or "")
        events = _events(conn, tid, "interrupted")
        assert len(events) == 1
        payload = json.loads(events[0]["payload"])
        assert payload["host_interrupted"] is True
        assert payload["requeued_by"] == "shutdown-gate-timeout"
        assert gate_mod.GATE_INTERRUPT_REASON in payload["interrupt_message"]
    conn.close()


def test_release_is_idempotent_and_leaves_finished_cards_alone(kanban_home):
    """A second pass finds nothing (cards are no longer running); done cards are never touched."""
    conn = kbc.connect(board="default")
    _seed_running_card(conn, "t_rel_c", "Живая")
    conn.execute(
        "INSERT INTO tasks (id, title, assignee, status, created_at) VALUES (?, 'Готовая', "
        "'default', 'done', ?)",
        ("t_rel_done", NOW - 86400),
    )
    conn.commit()

    assert {r["task_id"] for r in gate_mod.requeue_running_cards_on_timeout()} == {"t_rel_c"}
    assert gate_mod.requeue_running_cards_on_timeout() == [], (
        "released cards are out of running; a second pass must be a no-op")
    assert _task(conn, "t_rel_done")["status"] == "done"
    conn.close()


# ─── notice: the owner sees what was interrupted ───

def test_notice_text_carries_counts_and_titles():
    text = gate_mod.gate_interrupt_notice_text(
        3, 1,
        [{"task_id": "t_a", "title": "Собрать отчёт"}, {"task_id": "t_b", "title": "Проверить данные"}],
    )
    assert "прервано работ: 4" in text
    assert "карточек: 3" in text and "диалогов: 1" in text
    assert "Возвращено в очередь: 2" in text
    assert "Собрать отчёт" in text and "Проверить данные" in text
    assert gate_mod.GATE_INTERRUPT_REASON in text
    assert gate_mod.gate_interrupt_notice_text(0, 0, []) == ""


def test_notice_lists_every_title_up_to_the_cap_then_counts():
    items = [{"task_id": f"t_{i}", "title": f"Работа {i}"} for i in range(13)]
    text = gate_mod.gate_interrupt_notice_text(13, 0, items)
    assert "Работа 9" in text and "Работа 10" not in text
    assert "и ещё 3" in text


# ─── the gate end-to-end: timeout → release → notice ───

class _NoticeAdapter:
    """Records what reached the wire; mirrors the real adapter ``send`` contract."""

    def __init__(self):
        self.sent: list[tuple] = []

    async def send(self, chat_id, content, metadata=None):
        self.sent.append((chat_id, content, metadata))

        class _R:
            success = True

        return _R()


class _Home:
    chat_id = "111222"
    thread_id = "42"  # forum-topic home: the notice must carry its thread metadata


class _GateRunner(GatewayNotificationsMixin, gate_mod.GatewayKanbanRunningGateMixin):
    """Minimal runner: scripted live count, the REAL canonical sender (GatewayNotificationsMixin)
    over the REAL ``DeliveryTransport`` (gateway/delivery.py) wrapping a recording adapter.
    The transport contract is not faked: ``DeliveryTransport.send`` requires ``metadata``, so a
    caller that bypasses the canonical sender or forgets the metadata fails HERE, not silently
    in production (the D1 defect the reviewer caught)."""

    def __init__(self, running: int):
        self._running = running
        self.adapter = _NoticeAdapter()
        self.transport = DeliveryTransport(self.adapter, None, Platform.TELEGRAM)

    def _kanban_running_count(self) -> int:
        return self._running

    def _thread_metadata_for_target(self, platform, chat_id, thread_id, *,
                                    chat_type=None, reply_to_message_id=None, adapter=None):
        return {"thread_id": thread_id} if thread_id else None

    def _home_channel_transports(self):
        yield (Platform.TELEGRAM, {}, _Home(), self.transport)


class _Ctx:
    def __init__(self):
        self.t0 = time.monotonic()

    def elapsed(self) -> float:
        return time.monotonic() - self.t0


@pytest.mark.asyncio
async def test_gate_timeout_end_to_end_requeues_and_notifies(kanban_home, monkeypatch):
    """The acceptance shape: ceiling expires with live cards → queue + owner notice, one stop."""
    conn = kbc.connect(board="default")
    _seed_running_card(conn, "t_e2e_a", "Собрать отчёт", consecutive_failures=1)
    _seed_running_card(conn, "t_e2e_b", "Проверить данные", consecutive_failures=0)
    conn.close()

    monkeypatch.setattr(
        "gateway.restart.restart_gate_settings",
        lambda cfg=None: RestartGateSettings(
            max_running=0, timeout_s=0.2, poll_interval_s=0.05, turn_timeout_s=0.0,
        ),
    )
    runner = _GateRunner(running=2)
    result = await runner._stop_kanban_running_gate(_Ctx())

    assert result[1] is True, "the gate reports the timeout and the stop proceeds"
    conn = kbc.connect(board="default")
    for tid, fails in (("t_e2e_a", 1), ("t_e2e_b", 0)):
        row = _task(conn, tid)
        assert row["status"] == "ready"
        assert int(row["consecutive_failures"]) == fails
        assert gate_mod.GATE_INTERRUPT_REASON in (row["last_failure_error"] or "")
    conn.close()
    assert len(runner.adapter.sent) == 1
    chat_id, text, metadata = runner.adapter.sent[0]
    assert chat_id == "111222"
    assert metadata == {"thread_id": "42"}, "a forum-topic home must receive its thread metadata"
    assert "прервано работ: 2" in text
    assert "Собрать отчёт" in text and "Проверить данные" in text
    assert "Возвращено в очередь: 2" in text


@pytest.mark.asyncio
async def test_gate_timeout_survives_a_broken_transport(kanban_home, monkeypatch):
    """An undeliverable notice never wedges the stop: the release still happened, no raise."""
    conn = kbc.connect(board="default")
    _seed_running_card(conn, "t_e2e_c", "Единственная")
    conn.close()
    monkeypatch.setattr(
        "gateway.restart.restart_gate_settings",
        lambda cfg=None: RestartGateSettings(
            max_running=0, timeout_s=0.2, poll_interval_s=0.05, turn_timeout_s=0.0,
        ),
    )

    class _Boom(_GateRunner):
        def _home_channel_transports(self):
            raise RuntimeError("telegram is down")

    runner = _Boom(running=1)
    result = await runner._stop_kanban_running_gate(_Ctx())
    assert result[1] is True
    conn = kbc.connect(board="default")
    assert _task(conn, "t_e2e_c")["status"] == "ready"
    conn.close()


# ─── ceiling: planned activation vs emergency stop ───

class _CeilingRunner(gate_mod.GatewayKanbanRunningGateMixin):
    pass


@pytest.fixture
def ceiling_env(monkeypatch):
    """Neutralise every leash so the ceiling equals the configured half being tested."""
    monkeypatch.setattr(
        "gateway.restart.restart_gate_settings",
        lambda cfg=None: RestartGateSettings(
            max_running=1, timeout_s=420.0, poll_interval_s=5.0,
            turn_timeout_s=90.0, planned_timeout_s=1500.0,
        ),
    )
    monkeypatch.setattr(gate_mod, "_owner_wait_ceiling_s", lambda self, ctx: None)
    monkeypatch.setattr(gate_mod, "_owner_silence_budget_s", lambda: None)
    monkeypatch.setattr(gate_mod, "_systemd_stop_envelope_s", lambda: None)
    import gateway.run_shutdown as rs
    monkeypatch.setattr(rs, "_effective_watchdog_leash", lambda self: 100_000.0)


def test_emergency_stop_keeps_the_short_ceiling(ceiling_env):
    runner = _CeilingRunner()
    ceiling, configured = runner._kanban_gate_ceiling_s(_Ctx())
    assert (ceiling, configured) == (420.0, 420.0)


def test_planned_activation_gets_the_long_ceiling(ceiling_env):
    runner = _CeilingRunner()
    runner._external_drain_active = True  # the marker gw-restart-planned writes before stopping
    assert runner._kanban_gate_ceiling_s(_Ctx()) == (1500.0, 1500.0)
    in_band = _CeilingRunner()
    in_band._restart_requested = True  # hermes update / /restart
    assert in_band._kanban_gate_ceiling_s(_Ctx()) == (1500.0, 1500.0)


def test_planned_ceiling_is_parsed_and_clamped():
    """``restart_gate_timeout_planned``: default 1500, never below the emergency ceiling, ≤1800."""
    from gateway.restart import restart_gate_settings

    s = restart_gate_settings({"kanban": {"restart_gate_timeout": 420}})
    assert s.planned_timeout_s == 1500.0
    assert 1200 <= s.planned_timeout_s <= 1800, "the card's documented band"
    assert restart_gate_settings(
        {"kanban": {"restart_gate_timeout": 420, "restart_gate_timeout_planned": 3600}},
    ).planned_timeout_s == 1800.0, "hard cap: the wait itself must not become the incident"
    assert restart_gate_settings(
        {"kanban": {"restart_gate_timeout": 420, "restart_gate_timeout_planned": 60}},
    ).planned_timeout_s == 420.0, "a planned stop never waits LESS than an emergency one"
    assert restart_gate_settings(
        {"kanban": {"restart_gate_timeout": 0}},
    ).planned_timeout_s == 0.0, "timeout 0 disables the gate — both halves honour it"
