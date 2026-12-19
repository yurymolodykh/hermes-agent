#!/usr/bin/env python3
"""pm-repair-guard — auto-repair the committed dependency environment on ONE deterministic error.

Incident this exists for (15.12.2026, 08:09–09:58): ``hermes-gateway.service`` failed 976 times
with the single line::

    hermes: no dependency environment is committed for this install; run `hermes pm repair`

printed by ``hermes_bootstrap`` when ``pm.environments._require_own_dependencies`` raises
``NoCommittedEnvironment``. The remedy is exactly ``hermes pm repair`` — but nothing ran it, and
systemd restarted the doomed start forever. A repair that is this deterministic should not wait
for a human; a repair that fires on anything ELSE is a liability. So this guard matches one
exact substring and nothing else.

Contract (one tick per invocation; drive it from a timer — see ops/units/pm-repair-guard.timer):

1. **Detect** the exact substring ``no dependency environment is committed for this install`` in
   FRESH log input only: the user journal of the gateway unit (tracked by journalctl cursor) and
   any ``--log-file`` (tracked by byte offset). Any other error is not our business — no repair.
2. **Gate** before acting: a planned drain (live ``.cron-maintenance-window.json`` or a fresh
   ``.gateway-planned-stop.json``) means the outage is intentional — skip. A cooldown and an
   attempt budget bound the loop: repeated failures can never become a repair loop; when the
   budget is spent the guard goes silent and exits 4 for a human.
3. **Repair** under a single-flight flock: ``hermes pm repair`` (the pm subcommand is exempt from
   the bootstrap gate, so it runs on the broken install), then best-effort
   ``systemctl --user reset-failed``/``restart`` of the unit so a start-limited unit can come back.
4. **Verify** with a real health check, not the repair's exit code: poll the gateway control
   socket (``identify``) or the api_server ``/health`` until either answers or the timeout spent.
5. **Record** every decision — reason (the matched line), gate verdicts, repair rc, health
   outcome — in a state file and an append-only JSONL audit log.

``--dry-run`` prints the plan and mutates nothing (cursors included), so an operator can see what
the next real tick would do.

Exit codes: 0 nothing to do / gates held / repair healthy; 3 a repair ran but the health check
never passed; 4 the repair budget is exhausted and a human is required; 1 the guard itself failed.

Stdlib-only on purpose: the environment this guard must repair is the environment an import of
hermes would need. It never imports project code.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

#: The one deterministic error this guard knows how to fix. Substring, case-sensitive: the line
#: hermes_bootstrap prints for NoCommittedEnvironment and nothing else may match it.
PM_ERROR = "no dependency environment is committed for this install"

DEFAULT_UNIT = "hermes-gateway.service"
DEFAULT_COOLDOWN_S = 600.0
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BUDGET_WINDOW_S = 3600.0
DEFAULT_REPAIR_TIMEOUT_S = 1800.0
DEFAULT_HEALTH_TIMEOUT_S = 120.0
DEFAULT_HEALTH_POLL_S = 5.0
DEFAULT_INITIAL_LOOKBACK_S = 600.0
#: A planned-stop marker younger than this means the gateway is coming back on purpose.
PLANNED_STOP_FRESHNESS_S = 600.0
DEFAULT_API_HEALTH_URL = "http://127.0.0.1:8642/health"

STATE_FILENAME = "pm-repair-guard.state.json"
AUDIT_FILENAME = "pm-repair-guard.jsonl"
LOCK_FILENAME = "pm-repair-guard.lock"
MAINTENANCE_WINDOW_FILE = ".cron-maintenance-window.json"
PLANNED_STOP_FILE = ".gateway-planned-stop.json"

EXIT_OK = 0
EXIT_GUARD_ERROR = 1
EXIT_UNHEALTHY = 3
EXIT_BUDGET_EXHAUSTED = 4


def root_home(home: Path) -> Path:
    """The install ROOT home: a profile home collapses to it (mirrors cron.maintenance_window)."""
    if home.parent.name == "profiles":
        return home.parent.parent
    return home


def _iso_now(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).isoformat()


def _parse_instant(raw: object) -> Optional[datetime]:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------------------------
# Fresh-log detection
# ---------------------------------------------------------------------------------------------

def scan_journal(unit: str, after_cursor: Optional[str], lookback_s: float,
                 run_cmd: Callable[..., subprocess.CompletedProcess]) -> tuple[int, list[str], Optional[str]]:
    """(match_count, sample_lines, new_cursor) for journal entries newer than *after_cursor*.

    First run (no cursor) reads only the last ``lookback_s`` seconds — "fresh" is the whole
    point: a month-old error in the journal must not trigger a repair today.
    """
    cmd = ["journalctl", "--user", "--no-pager", "-u", unit, "-o", "json"]
    if after_cursor:
        cmd += ["--after-cursor", after_cursor]
    else:
        cmd += ["--since", f"-{int(lookback_s)}s"]
    proc = run_cmd(cmd, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"journalctl failed rc={proc.returncode}: {proc.stderr.strip()[:200]}")
    matches: list[str] = []
    cursor = after_cursor
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("__CURSOR"):
            cursor = entry["__CURSOR"]
        message = entry.get("MESSAGE")
        if message is None:  # journalctl emits "MESSAGE": null for entries it cannot decode
            message = ""
        elif isinstance(message, list):  # journalctl splits multi-line entries
            message = "\n".join(str(part) for part in message if part is not None)
        elif not isinstance(message, str):
            message = str(message)
        if PM_ERROR in message:
            matches.append(message.splitlines()[0][:300])
    return len(matches), matches[:3], cursor


def scan_file(path: Path, offset: int) -> tuple[int, list[str], int]:
    """(match_count, sample_lines, new_offset) for bytes appended since *offset*.

    A file smaller than the stored offset rotated; re-read from the start rather than lose a
    fresh error that landed in the new file.
    """
    try:
        size = path.stat().st_size
    except OSError:
        return 0, [], offset
    if size < offset:
        offset = 0
    if size == offset:
        return 0, [], offset
    with path.open("rb") as fh:
        fh.seek(offset)
        chunk = fh.read().decode("utf-8", errors="replace")
    matches = [ln[:300] for ln in chunk.splitlines() if PM_ERROR in ln]
    return len(matches), matches[:3], size


# ---------------------------------------------------------------------------------------------
# Planned-drain gate
# ---------------------------------------------------------------------------------------------

def drain_reason(home: Path, now: float) -> Optional[str]:
    """Why a repair must NOT run right now, or None when nothing is deliberately taking the
    gateway out of service. A planned outage is not an incident; repairing during a drain races
    the operator's own restart."""
    window_path = root_home(home) / MAINTENANCE_WINDOW_FILE
    try:
        body = json.loads(window_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        body = None
    if isinstance(body, dict):
        deadline = _parse_instant(body.get("deadline_at"))
        if deadline is not None and deadline.timestamp() > now:
            reason = body.get("reason") if isinstance(body.get("reason"), str) else "maintenance"
            return f"maintenance_window:{reason}"
    stop_path = home / PLANNED_STOP_FILE
    try:
        stop = json.loads(stop_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        stop = None
    if isinstance(stop, dict):
        written = _parse_instant(stop.get("written_at"))
        if written is not None and (now - written.timestamp()) <= PLANNED_STOP_FRESHNESS_S:
            return "planned_stop"
    return None


# ---------------------------------------------------------------------------------------------
# Guard
# ---------------------------------------------------------------------------------------------

@dataclass
class Config:
    home: Path
    unit: str = DEFAULT_UNIT
    use_journal: bool = True
    log_files: list[Path] = field(default_factory=list)
    hermes_bin: str = "hermes"
    cooldown_s: float = DEFAULT_COOLDOWN_S
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    budget_window_s: float = DEFAULT_BUDGET_WINDOW_S
    repair_timeout_s: float = DEFAULT_REPAIR_TIMEOUT_S
    health_timeout_s: float = DEFAULT_HEALTH_TIMEOUT_S
    health_poll_s: float = DEFAULT_HEALTH_POLL_S
    initial_lookback_s: float = DEFAULT_INITIAL_LOOKBACK_S
    api_health_url: str = DEFAULT_API_HEALTH_URL
    socket_path: Optional[Path] = None

    @property
    def state_path(self) -> Path:
        return self.home / STATE_FILENAME

    @property
    def audit_path(self) -> Path:
        return self.home / "logs" / AUDIT_FILENAME

    @property
    def lock_path(self) -> Path:
        return self.home / LOCK_FILENAME

    @property
    def gateway_socket(self) -> Path:
        return self.socket_path or (self.home / "gateway.sock")


class Guard:
    """One tick of detection → gates → repair → health-check. All side effects go through
    injectable seams (``run_cmd``, ``probe_*``, ``now``) so tests can run the whole decision
    table on synthetic logs without a journal, a systemd or a hermes install."""

    def __init__(self, cfg: Config, *,
                 now: Callable[[], float] = time.time,
                 run_cmd: Callable[..., subprocess.CompletedProcess] = subprocess.run,
                 socket_probe: Optional[Callable[[Path], bool]] = None,
                 http_probe: Optional[Callable[[str], bool]] = None) -> None:
        self.cfg = cfg
        self.now = now
        self.run_cmd = run_cmd
        self.socket_probe = socket_probe or probe_gateway_socket
        self.http_probe = http_probe or probe_http_ok
        self.events: list[dict] = []
        self.recording = True  # dry-run flips this off: a plan must leave no trace on disk

    # ---- state / audit -------------------------------------------------------------------

    def load_state(self) -> dict:
        try:
            state = json.loads(self.cfg.state_path.read_text(encoding="utf-8"))
            if isinstance(state, dict):
                state.setdefault("journal_cursor", None)
                state.setdefault("file_offsets", {})
                state.setdefault("attempts", [])
                return state
        except (OSError, ValueError):
            pass
        return {"journal_cursor": None, "file_offsets": {}, "attempts": []}

    def save_state(self, state: dict) -> None:
        self.cfg.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cfg.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
        os.replace(tmp, self.cfg.state_path)

    def audit(self, event: str, **fields) -> None:
        if not self.recording:
            return
        record = {"ts": _iso_now(self.now()), "event": event, **fields}
        self.events.append(record)
        try:
            self.cfg.audit_path.parent.mkdir(parents=True, exist_ok=True)
            with self.cfg.audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass  # the audit trail must never be the reason a repair is skipped

    # ---- detection -----------------------------------------------------------------------

    def detect(self, state: dict) -> tuple[int, list[str]]:
        """Fresh matches across all sources; advances cursor/offsets in *state* (caller persists)."""
        total, samples = 0, []
        if self.cfg.use_journal:
            try:
                count, lines, cursor = scan_journal(
                    self.cfg.unit, state.get("journal_cursor"),
                    self.cfg.initial_lookback_s, self.run_cmd)
                total += count
                samples += lines
                state["journal_cursor"] = cursor
            except (FileNotFoundError, RuntimeError) as exc:
                self.audit("journal_unreadable", error=str(exc))
        for path in self.cfg.log_files:
            count, lines, offset = scan_file(Path(path), int(state["file_offsets"].get(str(path), 0)))
            total += count
            samples += lines
            state["file_offsets"][str(path)] = offset
        return total, samples

    # ---- budget ----------------------------------------------------------------------------

    def budget_verdict(self, state: dict) -> str:
        attempts = [a for a in state["attempts"]
                    if self.now() - float(a.get("ts", 0)) <= self.cfg.budget_window_s]
        if len(attempts) >= self.cfg.max_attempts:
            return "exhausted"
        if attempts and self.now() - float(attempts[-1]["ts"]) < self.cfg.cooldown_s:
            return "cooldown"
        return "ok"

    # ---- repair ----------------------------------------------------------------------------

    def run_repair(self) -> subprocess.CompletedProcess:
        return self.run_cmd([self.cfg.hermes_bin, "pm", "repair"],
                            capture_output=True, text=True, timeout=self.cfg.repair_timeout_s)

    def revive_unit(self) -> None:
        """Best-effort: clear a start-limit hit and start the unit if it is not running, so the
        repaired environment actually gets a start attempt without waiting for a human."""
        if not self.cfg.unit or not shutil.which("systemctl"):
            return
        self.run_cmd(["systemctl", "--user", "reset-failed", self.cfg.unit],
                     capture_output=True, text=True, timeout=30)
        active = self.run_cmd(["systemctl", "--user", "is-active", self.cfg.unit],
                              capture_output=True, text=True, timeout=30)
        if (active.stdout or "").strip() != "active":
            self.run_cmd(["systemctl", "--user", "restart", self.cfg.unit],
                         capture_output=True, text=True, timeout=120)

    def wait_healthy(self) -> tuple[bool, str]:
        """Poll real readiness until the timeout: control-socket identify OR api_server /health.
        The repair's exit code proves nothing about the service — only its own probes do."""
        deadline = self.now() + self.cfg.health_timeout_s
        detail = "no probe configured"
        while True:
            if self.cfg.socket_path is not None or self.cfg.gateway_socket.exists():
                if self.socket_probe(self.cfg.gateway_socket):
                    return True, f"socket identify ok: {self.cfg.gateway_socket}"
                detail = f"socket not answering: {self.cfg.gateway_socket}"
            if self.cfg.api_health_url:
                if self.http_probe(self.cfg.api_health_url):
                    return True, f"http 200: {self.cfg.api_health_url}"
                detail = f"http not ok: {self.cfg.api_health_url}"
            if self.now() >= deadline:
                return False, detail
            time.sleep(min(self.cfg.health_poll_s, max(0.0, deadline - self.now())))

    # ---- the tick --------------------------------------------------------------------------

    def tick(self, dry_run: bool = False) -> tuple[int, dict]:
        self.recording = not dry_run
        state = self.load_state()
        count, samples = self.detect(state)
        report: dict = {"detected": count, "evidence": samples[:1]}
        if count == 0:
            if not dry_run:
                self.save_state(state)
            report["action"] = "none"
            return EXIT_OK, report

        self.audit("detected", matches=count, sample=samples[0] if samples else "")
        # A skip never consumes the fresh lines: the error must still be there for the next
        # tick after the drain ends / the cooldown lifts, or a doomed-but-quiet gateway would
        # be silently forgotten. Only an actual repair attempt advances the cursors.
        drain = drain_reason(self.cfg.home, self.now())
        if drain:
            self.audit("skipped_drain", reason=drain)
            report.update(action="skipped_drain", reason=drain)
            return EXIT_OK, report

        verdict = self.budget_verdict(state)
        if verdict != "ok":
            self.audit(f"skipped_budget:{verdict}")
            report.update(action=f"budget_{verdict}",
                          attempts_in_window=len(state["attempts"]))
            return (EXIT_BUDGET_EXHAUSTED if verdict == "exhausted" else EXIT_OK), report

        plan = [f"detect: {count} fresh line(s) matching {PM_ERROR!r}",
                f"acquire single-flight lock {self.cfg.lock_path}",
                f"run: {self.cfg.hermes_bin} pm repair (timeout {self.cfg.repair_timeout_s:.0f}s)"]
        if self.cfg.unit:
            plan.append(f"systemctl --user reset-failed {self.cfg.unit}; restart if inactive")
        plan.append(f"health-check: socket {self.cfg.gateway_socket} OR {self.cfg.api_health_url} "
                    f"within {self.cfg.health_timeout_s:.0f}s")
        if dry_run:
            report.update(action="plan", plan=plan)
            return EXIT_OK, report  # dry-run persists nothing — cursors stay put

        with self._single_flight() as acquired:
            if not acquired:
                self.audit("skipped_locked")
                report.update(action="skipped_locked")
                return EXIT_OK, report
            # Re-check the budget under the lock: a parallel tick may have repaired between
            # the unlocked verdict and the flock. The reload must keep THIS tick's detection
            # progress (cursors) while taking the parallel tick's attempts.
            progress = {"journal_cursor": state.get("journal_cursor"),
                        "file_offsets": state.get("file_offsets")}
            state = self.load_state()
            state.update(progress)
            verdict = self.budget_verdict(state)
            if verdict != "ok":
                self.audit(f"skipped_budget:{verdict}")
                report.update(action=f"budget_{verdict}")
                return (EXIT_BUDGET_EXHAUSTED if verdict == "exhausted" else EXIT_OK), report

            started = self.now()
            try:
                proc = self.run_repair()
                rc, tail = proc.returncode, (proc.stdout + proc.stderr)[-500:]
            except (OSError, subprocess.TimeoutExpired) as exc:
                rc, tail = -1, str(exc)
            attempt = {"ts": started, "rc": rc, "reason": samples[0] if samples else PM_ERROR}
            if rc != 0:
                attempt["health"] = "not_checked"
                state["attempts"].append(attempt)
                self.audit("repair_failed", rc=rc, output_tail=tail)
                self.save_state(state)
                report.update(action="repair_failed", rc=rc)
                return EXIT_UNHEALTHY, report

            self.revive_unit()
            healthy, detail = self.wait_healthy()
            attempt["health"] = "healthy" if healthy else "unhealthy"
            state["attempts"].append(attempt)
            # keep the window bounded
            state["attempts"] = [a for a in state["attempts"]
                                 if started - float(a.get("ts", 0)) <= self.cfg.budget_window_s]
            self.audit("repair_done", rc=rc, healthy=healthy, health_detail=detail)
            self.save_state(state)
            report.update(action="repaired", rc=rc, healthy=healthy, health_detail=detail)
            return (EXIT_OK if healthy else EXIT_UNHEALTHY), report

    @contextlib.contextmanager
    def _single_flight(self):
        """flock held for the repair body; a second concurrent tick skips instead of waiting."""
        path = self.cfg.lock_path
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        acquired = False
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except BlockingIOError:
                acquired = False
            yield acquired
        finally:
            if acquired:
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


# ---------------------------------------------------------------------------------------------
# Real probes (stdlib only)
# ---------------------------------------------------------------------------------------------

def probe_gateway_socket(path: Path, timeout: float = 5.0) -> bool:
    """The control socket answers ``identify`` — the gateway itself, not just a listening file."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(str(path))
            sock.sendall(json.dumps({"verb": "identify", "protocol": 1}).encode() + b"\n")
            buf = b""
            while b"\n" not in buf and len(buf) < 65536:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
        reply = json.loads(buf.decode("utf-8", errors="replace").strip() or "{}")
        return reply.get("ok") is True
    except (OSError, ValueError):
        return False


def probe_http_ok(url: str, timeout: float = 5.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except OSError:
        return False


# ---------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------

def resolve_home(raw: str) -> Path:
    if raw:
        return Path(raw).expanduser()
    env = os.environ.get("HERMES_HOME", "").strip()
    return Path(env).expanduser() if env else Path.home() / ".hermes"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="auto-repair the committed dependency environment on one deterministic error")
    parser.add_argument("--hermes-home", default="", help="gateway home (default $HERMES_HOME or ~/.hermes)")
    parser.add_argument("--unit", default=os.environ.get("PM_GUARD_UNIT", DEFAULT_UNIT),
                        help=f"systemd user unit whose journal is scanned (default {DEFAULT_UNIT})")
    parser.add_argument("--no-journal", action="store_true", help="skip journalctl, scan --log-file only")
    parser.add_argument("--log-file", action="append", default=[],
                        help="extra log file to tail for the error (repeatable)")
    parser.add_argument("--hermes-bin", default=os.environ.get("PM_GUARD_HERMES_BIN") or shutil.which("hermes") or "hermes")
    parser.add_argument("--cooldown-s", type=float, default=DEFAULT_COOLDOWN_S)
    parser.add_argument("--initial-lookback-s", type=float, default=DEFAULT_INITIAL_LOOKBACK_S,
                        help="first run (no stored cursor) reads this much of the journal")
    parser.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    parser.add_argument("--budget-window-s", type=float, default=DEFAULT_BUDGET_WINDOW_S)
    parser.add_argument("--repair-timeout-s", type=float, default=DEFAULT_REPAIR_TIMEOUT_S)
    parser.add_argument("--health-timeout-s", type=float, default=DEFAULT_HEALTH_TIMEOUT_S)
    parser.add_argument("--api-health-url", default=os.environ.get("PM_GUARD_HEALTH_URL", DEFAULT_API_HEALTH_URL))
    parser.add_argument("--dry-run", action="store_true", help="print the plan; execute and persist nothing")
    parser.add_argument("--json", action="store_true", help="machine-readable tick report on stdout")
    args = parser.parse_args(argv)

    cfg = Config(
        home=resolve_home(args.hermes_home),
        unit=args.unit,
        use_journal=not args.no_journal,
        log_files=[Path(p) for p in args.log_file],
        hermes_bin=args.hermes_bin,
        cooldown_s=args.cooldown_s,
        max_attempts=args.max_attempts,
        budget_window_s=args.budget_window_s,
        repair_timeout_s=args.repair_timeout_s,
        health_timeout_s=args.health_timeout_s,
        initial_lookback_s=args.initial_lookback_s,
        api_health_url=args.api_health_url,
    )
    guard = Guard(cfg)
    try:
        code, report = guard.tick(dry_run=args.dry_run)
    except Exception as exc:  # a guard that crashes silently is worse than no guard: say so loudly
        print(f"pm-repair-guard: ERROR: {exc}", file=sys.stderr)
        return EXIT_GUARD_ERROR
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        action = report.get("action")
        if action == "none":
            print("pm-repair-guard: no fresh occurrence of the error; nothing to do")
        else:
            print(f"pm-repair-guard: {action}"
                  + (f" — {report['reason']}" if report.get("reason") else "")
                  + (f"; healthy={report['healthy']} ({report.get('health_detail','')})"
                     if "healthy" in report else "")
                  + (f"; plan: {'; '.join(report['plan'])}" if report.get("plan") else ""))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
