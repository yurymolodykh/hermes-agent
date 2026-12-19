"""pm-repair-guard fires on ONE deterministic line and never loops.

Incident 15.12.2026: ``hermes-gateway.service`` restarted 976 times on
``no dependency environment is committed for this install`` — a failure whose only remedy is
``hermes pm repair`` — while nothing ran the remedy. The guard must close that gap without
opening a worse one: repairing on any *other* error, repairing during a planned drain, or
turning a persistent failure into an endless repair loop are all worse than the outage.

These tests run the whole decision table on synthetic logs (no journal, no systemd, no hermes):
the guard takes its clock, subprocess runner and health probes as injectable seams.
"""
from __future__ import annotations

import fcntl
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "ops" / "bin" / "pm-repair-guard.py"

ERROR_LINE = ("hermes: no dependency environment is committed for this install; "
              "run `hermes pm repair`")
OTHER_ERROR = "ModuleNotFoundError: No module named 'gateway'"


@pytest.fixture(scope="module")
def guard_mod():
    assert SCRIPT.is_file(), f"the guard must exist at {SCRIPT}"
    spec = importlib.util.spec_from_file_location("pm_repair_guard", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[spec.name] = module  # @dataclass resolves annotations via sys.modules
    spec.loader.exec_module(module)
    return module


class Clock:
    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def cp(stdout="", stderr="", rc=0):
    return subprocess.CompletedProcess(args=[], returncode=rc, stdout=stdout, stderr=stderr)


class Recorder:
    """Fake subprocess runner: records every argv, answers repair with *repair_rc*."""

    def __init__(self, repair_rc=0, journal_lines=None):
        self.calls: list[list[str]] = []
        self.repair_rc = repair_rc
        self.journal_lines = journal_lines or []

    def __call__(self, cmd, **kw):
        self.calls.append(list(cmd))
        if cmd[:2] == ["journalctl", "--user"]:
            if "--after-cursor" in cmd:
                return cp(stdout="")  # nothing new past the stored cursor
            return cp(stdout="\n".join(json.dumps(e) for e in self.journal_lines))
        if cmd[-2:] == ["pm", "repair"]:
            return cp(stdout="rebuilding environment\n", rc=self.repair_rc)
        return cp(stdout="inactive\n")

    @property
    def repairs(self):
        return [c for c in self.calls if c[-2:] == ["pm", "repair"]]


def make(guard_mod, tmp_path, *, lines=(), clock=None, rec=None, journal=False, **cfg_kw):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    log = tmp_path / "gateway.log"
    log.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    clock = clock or Clock()
    socket_ok = cfg_kw.pop("socket_ok", False)
    http_ok = cfg_kw.pop("http_ok", False)
    repair_rc = cfg_kw.pop("repair_rc", 0)
    if rec is None:
        rec = Recorder(repair_rc=repair_rc)
    if socket_ok:
        # an explicit socket_path makes the guard consult the (fake) probe even though no
        # real socket file exists in the temp home
        cfg_kw.setdefault("socket_path", home / "gateway.sock")
    cfg_kw.setdefault("unit", "")  # no systemctl in tests unless the test wants it
    cfg_kw.setdefault("health_timeout_s", 0.0)
    cfg = guard_mod.Config(home=home, use_journal=journal, log_files=[log],
                           hermes_bin="hermes", **cfg_kw)
    g = guard_mod.Guard(
        cfg, now=clock, run_cmd=rec,
        socket_probe=lambda p: socket_ok,
        http_probe=lambda u: http_ok)
    return g, rec, clock, log, home


def append(log: Path, line: str) -> None:
    with log.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


# ---- detection: only THE line triggers; anything else is not our business ---------------------

def test_other_errors_never_trigger_repair(guard_mod, tmp_path):
    g, rec, *_ = make(guard_mod, tmp_path, lines=[
        OTHER_ERROR,
        "dependency environment is committed",          # substring shifted — must not match
        "No Dependency Environment Is Committed For This Install",  # case differs
        "no dependency environment is committed for this instal",   # truncated
    ])
    code, report = g.tick()
    assert code == 0 and report["action"] == "none"
    assert rec.repairs == []


def test_exact_error_triggers_exactly_one_repair_per_window(guard_mod, tmp_path):
    g, rec, clock, log, _ = make(guard_mod, tmp_path, lines=[ERROR_LINE],
                                 socket_ok=True, cooldown_s=600.0)
    code, report = g.tick()
    assert code == 0 and report["action"] == "repaired" and report["healthy"] is True
    assert len(rec.repairs) == 1

    # the doomed start keeps failing: the same line lands again and again within the window
    for _ in range(5):
        append(log, ERROR_LINE)
        clock.advance(30)
        code, report = g.tick()
        assert code == 0 and report["action"] == "budget_cooldown"
    assert len(rec.repairs) == 1  # exactly one repair for the whole episode


def test_freshness_old_lines_are_not_redetected(guard_mod, tmp_path):
    g, rec, *_ = make(guard_mod, tmp_path, lines=[ERROR_LINE])
    assert g.tick()[1]["action"] == "repaired"
    # nothing new appended: the consumed line must never re-trigger
    _code, report = g.tick()
    assert report["action"] == "none" and len(rec.repairs) == 1


def test_rotated_log_re_reads_from_start(guard_mod, tmp_path):
    g, _, _, log, _ = make(guard_mod, tmp_path, lines=["n" * 300])
    assert g.tick()[1]["action"] == "none"
    # rotation: the new file is smaller than the stored offset — re-read from the start
    log.write_text(ERROR_LINE + "\n", encoding="utf-8")
    assert g.tick()[1]["action"] == "repaired"


# ---- gates: drain, budget, lock -----------------------------------------------------------------

def test_maintenance_window_blocks_repair(guard_mod, tmp_path):
    g, rec, clock, _, home = make(guard_mod, tmp_path, lines=[ERROR_LINE])
    deadline = guard_mod._iso_now(clock() + 300)
    (home / ".cron-maintenance-window.json").write_text(
        json.dumps({"deadline_at": deadline, "reason": "planned-restart"}), encoding="utf-8")
    code, report = g.tick()
    assert code == 0 and report["action"] == "skipped_drain"
    assert rec.repairs == []


def test_planned_stop_marker_blocks_repair(guard_mod, tmp_path):
    g, rec, clock, _, home = make(guard_mod, tmp_path, lines=[ERROR_LINE])
    (home / ".gateway-planned-stop.json").write_text(
        json.dumps({"written_at": guard_mod._iso_now(clock())}), encoding="utf-8")
    assert g.tick()[1]["action"] == "skipped_drain"
    assert rec.repairs == []
    # a stale marker is not a drain: the repair proceeds
    (home / ".gateway-planned-stop.json").write_text(
        json.dumps({"written_at": guard_mod._iso_now(clock() - 3600)}), encoding="utf-8")
    assert g.tick()[1]["action"] == "repaired"


def test_budget_exhaustion_stops_the_loop(guard_mod, tmp_path):
    g, rec, clock, log, _ = make(guard_mod, tmp_path, lines=[ERROR_LINE],
                                 socket_ok=True, cooldown_s=0.0,
                                 max_attempts=2, budget_window_s=3600.0)
    assert g.tick()[1]["action"] == "repaired"
    append(log, ERROR_LINE)
    clock.advance(1)
    assert g.tick()[1]["action"] == "repaired"
    # the repair did not stick: keep ticking past the budget — the guard must stop trying
    for _ in range(10):
        append(log, ERROR_LINE)
        clock.advance(1)
        code, report = g.tick()
        assert code == guard_mod.EXIT_BUDGET_EXHAUSTED
        assert report["action"] == "budget_exhausted"
    assert len(rec.repairs) == 2  # capped, never a repair loop


def test_lock_held_skips_without_repair(guard_mod, tmp_path):
    g, rec, *_ = make(guard_mod, tmp_path, lines=[ERROR_LINE])
    g.cfg.lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(g.cfg.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        code, report = g.tick()
        assert code == 0 and report["action"] == "skipped_locked"
        assert rec.repairs == []
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    # once the lock frees, the same tick source still triggers (nothing was consumed)
    assert g.tick()[1]["action"] == "repaired"


# ---- repair + real health check -----------------------------------------------------------------

def test_repair_exit_code_alone_is_not_health(guard_mod, tmp_path):
    """rc=0 from pm repair with a gateway that never answers must NOT count as recovery."""
    g, rec, *_ = make(guard_mod, tmp_path, lines=[ERROR_LINE],
                      socket_ok=False, http_ok=False, socket_path=None)
    code, report = g.tick()
    assert code == guard_mod.EXIT_UNHEALTHY
    assert report["action"] == "repaired" and report["healthy"] is False
    assert len(rec.repairs) == 1


def test_repair_failure_is_recorded_and_counts_against_budget(guard_mod, tmp_path):
    g, _, *_ = make(guard_mod, tmp_path, lines=[ERROR_LINE], repair_rc=1)
    code, report = g.tick()
    assert code == guard_mod.EXIT_UNHEALTHY and report["action"] == "repair_failed"
    state = json.loads(g.cfg.state_path.read_text(encoding="utf-8"))
    assert state["attempts"][-1]["rc"] == 1
    assert state["attempts"][-1]["health"] == "not_checked"


def test_state_and_audit_record_reason_and_result(guard_mod, tmp_path):
    g, _, *_ = make(guard_mod, tmp_path, lines=[ERROR_LINE], socket_ok=True)
    assert g.tick()[0] == 0
    state = json.loads(g.cfg.state_path.read_text(encoding="utf-8"))
    attempt = state["attempts"][-1]
    assert attempt["rc"] == 0 and attempt["health"] == "healthy"
    assert "no dependency environment is committed" in attempt["reason"]
    events = [json.loads(ln)["event"] for ln in
              g.cfg.audit_path.read_text(encoding="utf-8").splitlines()]
    assert "detected" in events and "repair_done" in events


# ---- dry-run: a plan, and nothing else ------------------------------------------------------------

def test_dry_run_shows_plan_and_persists_nothing(guard_mod, tmp_path):
    g, rec, *_ = make(guard_mod, tmp_path, lines=[ERROR_LINE])
    code, report = g.tick(dry_run=True)
    assert code == 0 and report["action"] == "plan"
    assert any("pm repair" in step for step in report["plan"])
    assert any("health-check" in step for step in report["plan"])
    assert rec.repairs == []
    assert not g.cfg.state_path.exists() and not g.cfg.audit_path.exists()
    # cursors were not consumed: the next real tick still sees the error
    assert g.tick()[1]["action"] == "repaired"


# ---- journal source: cursor freshness ---------------------------------------------------------------

def test_journal_cursor_advances_and_dedupes(guard_mod, tmp_path):
    entry = {"__CURSOR": "s1", "MESSAGE": ERROR_LINE}
    rec = Recorder(journal_lines=[entry])
    g, *_ = make(guard_mod, tmp_path, lines=[], journal=True, rec=rec, socket_ok=True)
    _code, report = g.tick()
    assert report["detected"] == 1 and report["action"] == "repaired"
    state = json.loads(g.cfg.state_path.read_text(encoding="utf-8"))
    assert state["journal_cursor"] == "s1"
    # second tick reads only past the cursor: the old line is never re-detected
    _code, report = g.tick()
    assert report["action"] == "none"
    last_journal = [c for c in rec.calls if c[:2] == ["journalctl", "--user"]][-1]
    assert last_journal[last_journal.index("--after-cursor") + 1] == "s1"


def test_journal_null_and_non_string_messages_do_not_crash(guard_mod, tmp_path):
    """journalctl -o json emits "MESSAGE": null (and list entries with null); a guard that
    crashes on them never repairs anything. Regression for 543 failed ticks from 18.12."""
    entries = [
        {"__CURSOR": "s1", "MESSAGE": None},
        {"__CURSOR": "s2", "MESSAGE": [None, ERROR_LINE]},
        {"__CURSOR": "s3", "MESSAGE": ["other", None, "line"]},
        {"__CURSOR": "s4"},  # MESSAGE key absent altogether
        {"__CURSOR": "s5", "MESSAGE": ERROR_LINE},
    ]
    rec = Recorder(journal_lines=entries)
    g, *_ = make(guard_mod, tmp_path, lines=[], journal=True, rec=rec, socket_ok=True)
    count, samples, cursor = guard_mod.scan_journal("hermes-gateway.service", None, 600.0, rec)
    assert count == 2 and samples[0].startswith("hermes: no dependency environment")
    assert cursor == "s5"
    _code, report = g.tick()
    assert report["detected"] == 2 and report["action"] == "repaired"
    state = json.loads(g.cfg.state_path.read_text(encoding="utf-8"))
    assert state["journal_cursor"] == "s5"


def test_journal_only_null_messages_are_no_detection(guard_mod, tmp_path):
    entries = [{"__CURSOR": "s1", "MESSAGE": None}, {"__CURSOR": "s2", "MESSAGE": [None, "x"]}]
    rec = Recorder(journal_lines=entries)
    g, *_ = make(guard_mod, tmp_path, lines=[], journal=True, rec=rec)
    code, report = g.tick()
    assert code == 0 and report["detected"] == 0 and report["action"] == "none"
    assert rec.repairs == []


def test_unreadable_journal_degrades_to_other_sources(guard_mod, tmp_path):
    rec = Recorder()

    def broken_journal(cmd, **kw):
        if cmd[:2] == ["journalctl", "--user"]:
            raise FileNotFoundError("journalctl not available")
        return rec(cmd, **kw)

    g, *_ = make(guard_mod, tmp_path, lines=[ERROR_LINE], journal=True, rec=broken_journal)
    _code, report = g.tick()
    assert report["action"] == "repaired"  # the file source still did its job
    assert len(rec.repairs) == 1
