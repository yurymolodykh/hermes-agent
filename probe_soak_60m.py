"""60-minute soak of the PATCHED code: do card-like turns survive stream breaks and lost receipts?

Criterion from the card: over a window of >= 60 minutes, zero "Session turn lease could not be
refreshed" events and zero turns lost to a stream break, with at least one turn completing normally.

A gateway restart is out of this card's bounds, and the running gateway executes the shared tree, so
the deployed process cannot be the subject of this window yet. This soak therefore runs the PATCHED
code in this checkout — real AIAgent turns, real session persistence in a temp HERMES_HOME, the real
lease refresher with the real 300s TTL / 60s interval — and injects the incident's two failure
shapes:

  * every third turn's first request is accepted and then goes silent past the stale threshold
    (the provider break of 21.11), followed by a normal answer on the retry;
  * every Nth lease renewal comes back with no receipt (``worker_receipt_timeout``), which is the
    20s-vs-60s receipt budget of the neighbouring card.

Each normal answer takes longer than one 60s refresh interval, so the lease MUST renew while the
stream is open — that is exactly the window the incident lost. Timing is NOT compressed: real 300s
TTL, real 60s refresh interval, real stale watchdog.

Every turn's outcome is appended to soak_turns.jsonl; the summary counts lease-failure log records,
completed turns, stall recoveries and injected faults.

Usage: python probe_soak_60m.py [--minutes 62] [--answer-seconds 75] [--receipt-fault-every 3]
Exit 0 = the window held (no lease failure, no lost turn, >= 1 completion, >= 1 survived stall).
"""
import argparse
import json
import logging
import os
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# The stale threshold must come from the REAL path the profiles use: an explicit
# ``providers.letovo.stale_timeout_seconds`` in the home's config.yaml. An env var would bypass the
# lease bound (an explicit env value is treated as the operator's own deadline), so the probe writes
# a config file instead — 900s, exactly what the profiles configure. On the patched tree the bound
# cuts it to 240s and the same turn retries in place; on the base tree 900 > the 300s lease TTL, so
# the lease (or an unhandled receipt timeout) kills the run first.
CONFIGURED_STALE_SECONDS = 900
STALL_SECONDS = 320.0  # silence long enough to outlive the 240s bound the patch applies
ANSWER = "прогон пережил обрыв потока"
ANSWER_CHUNKS = 25
CHUNK_DELAY_S = 3.0
STATE = {"attempt": 0, "stalled": 0, "served": 0, "stall_this_turn": False}
LEASE_FAILURES: list[str] = []
INTERRUPTS: list[str] = []
TURN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "soak_turns.jsonl")


def chunk(payload: dict) -> bytes:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


def _payload(text: str, finish_reason=None) -> dict:
    return {
        "id": "chatcmpl-soak", "object": "chat.completion.chunk", "created": int(time.time()),
        "model": "stub-model",
        "choices": [{"index": 0, "delta": ({"content": text} if text else {}),
                     "finish_reason": finish_reason}],
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: N802 - BaseHTTPRequestHandler API
        pass

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler API
        body_raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        # Model discovery posts to /api/show before the first turn, and auxiliary title generation
        # posts with no tools; only a tool-bearing chat request is a card-turn attempt.
        if not self.path.rstrip("/").endswith("chat/completions"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")
            return
        try:
            body = json.loads(body_raw or b"{}")
        except Exception:
            body = {}
        if not body.get("tools"):
            # Auxiliary (title generation) request: answer briefly, never a turn attempt.
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            data = f"data: {json.dumps(_payload('ok', 'stop'))}\n\n".encode()
            try:
                self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        STATE["attempt"] += 1
        # Only the FIRST request of a stall turn goes silent; the retry is served, exactly like the
        # provider break of 21.11 (connection accepted, no chunks, a fresh request works).
        stall = STATE["stall_this_turn"] and STATE["attempt"] == 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def raw(data: bytes) -> None:
            self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")
            self.wfile.flush()

        try:
            if stall:
                STATE["stalled"] += 1
                raw(chunk(_payload("")))  # accepted, then silence
                time.sleep(STALL_SECONDS)
                return  # the client has already killed this connection
            STATE["served"] += 1
            # A long answer in slow chunks: the turn lasts longer than one lease refresh interval,
            # so the lease must renew while the stream is open (the window the incident lost).
            for _ in range(ANSWER_CHUNKS):
                raw(chunk(_payload(ANSWER)))
                time.sleep(CHUNK_DELAY_S)
            raw(chunk(_payload("", "stop")))
            raw(b"")
        except (BrokenPipeError, ConnectionResetError):
            pass


class _LeaseFailureCatcher(logging.Handler):
    def emit(self, record):
        try:
            message = record.getMessage()
        except Exception:
            return
        if "could not be refreshed" in message or "refresh stayed locked" in message:
            LEASE_FAILURES.append(message)
        if "Interrupted during API call" in message or "Session turn lease lost" in message:
            INTERRUPTS.append(message)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _ReceiptFaultDb:
    """Wrap a real SessionDB: every Nth renewal comes back with no receipt, like the incident.

    Only the ambiguous shape is injected (``worker_receipt_timeout``): the store never actually
    refuses, so a correct lease implementation must carry on instead of killing the turn.
    """

    def __init__(self, inner, every):
        self._inner = inner
        self._every = max(1, every)
        self._renewals = 0
        self.injected = 0

    # Defined on the CLASS on purpose: admission checks ``type(db).acquire_session_turn_lease``, so a
    # wrapper that only forwards via __getattr__ would silently skip the lease path entirely.
    def acquire_session_turn_lease(self, session_id, holder, **kwargs):
        return self._inner.acquire_session_turn_lease(session_id, holder, **kwargs)

    def try_acquire_session_turn_lease(self, session_id, holder, **kwargs):
        return self._inner.try_acquire_session_turn_lease(session_id, holder, **kwargs)

    def release_session_turn_lease(self, session_id, holder):
        return self._inner.release_session_turn_lease(session_id, holder)

    def session_turn_lease_expires_at(self, session_id, holder):
        return self._inner.session_turn_lease_expires_at(session_id, holder)

    def refresh_session_turn_lease(self, session_id, holder, **kwargs):
        self._renewals += 1
        if self._renewals % self._every == 0:
            self.injected += 1
            raise TimeoutError("worker_receipt_timeout")
        return self._inner.refresh_session_turn_lease(session_id, holder, **kwargs)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class _InterruptCounter:
    """Count real hard-interrupt calls on the agent: that is exactly how a run dies in the incident
    ("Session turn lease could not be refreshed" → interrupt → rc=130). Log lines are unreliable
    (the warning text is printed to the console), so the call itself is counted."""

    def __init__(self, agent):
        self.calls: list[str] = []
        self._inner = agent.interrupt
        self._agent = agent
        agent.interrupt = self  # type: ignore[assignment]

    def __call__(self, message=None, **kwargs):
        self.calls.append(f"{message} {kwargs or ''}".strip())
        return self._inner(message, **kwargs)


def main() -> int:
    global CHUNK_DELAY_S, STALL_SECONDS
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=62.0)
    ap.add_argument("--answer-seconds", type=float, default=75.0,
                    help="duration of one normal streamed answer; must exceed the 60s refresh interval")
    ap.add_argument("--receipt-fault-every", type=int, default=3)
    ap.add_argument("--stall-every", type=int, default=3)
    ap.add_argument("--idle-seconds", type=float, default=2.0)
    ap.add_argument("--stale-configured", type=int, default=CONFIGURED_STALE_SECONDS,
                    help="providers.letovo.stale_timeout_seconds written into the temp home")
    ap.add_argument("--stall-seconds", type=float, default=STALL_SECONDS)
    args = ap.parse_args()
    CHUNK_DELAY_S = max(0.0, args.answer_seconds / ANSWER_CHUNKS)
    STALL_SECONDS = args.stall_seconds

    if os.path.exists(TURN_FILE):
        os.unlink(TURN_FILE)
    port = free_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    home = tempfile.mkdtemp(prefix="soak-home-")
    os.environ["HERMES_HOME"] = home
    # Real config path (not an env override): the profile's own provider block, stale 900s.
    with open(os.path.join(home, "config.yaml"), "w", encoding="utf-8") as fh:
        fh.write(
            "model:\n"
            "  api_mode: openai\n"
            "  provider: letovo\n"
            "  default: stub-model\n"
            "providers:\n"
            "  letovo:\n"
            f"    base_url: http://127.0.0.1:{port}/v1\n"
            "    model: stub-model\n"
            "    request_timeout_seconds: 600\n"
            f"    stale_timeout_seconds: {args.stale_configured}\n"
            "    key_env: LETOVO_LLM_API_KEY\n"
            "    discover_models: false\n"
            "agent:\n"
            f"  local_stream_stale_timeout: {args.stale_configured}\n"
        )
    os.environ["HERMES_STREAM_STALE_GIVEUP"] = "5"
    os.environ["LETOVO_LLM_API_KEY"] = "stub-key"

    logging.getLogger().addHandler(_LeaseFailureCatcher())
    logging.getLogger().setLevel(logging.WARNING)

    from run_agent import AIAgent
    from agent import turn_facade_lease as lease_mod

    lease_ttl = lease_mod.LEASE_TTL_SECONDS
    stale_ceiling = getattr(lease_mod, "MAX_STREAM_STALE_SECONDS", None)
    if stale_ceiling is None:
        # Unpatched base: the silence watchdog has no lease bound, so a provider break of more than
        # the lease TTL must kill the run. That is exactly what this A/B is meant to show.
        print("base tree: MAX_STREAM_STALE_SECONDS absent — the stale watchdog is NOT lease-bounded",
              flush=True)
        stale_ceiling = float("inf")
    elif not stale_ceiling < lease_ttl:
        raise SystemExit("patched module present but its ceiling does not sit under the lease TTL")
    print(f"lease_ttl={lease_ttl:.0f}s stale_ceiling={stale_ceiling} "
          f"stale_configured={args.stale_configured}s stall={STALL_SECONDS}s "
          f"answer={args.answer_seconds}s", flush=True)

    agent = AIAgent(
        api_key="stub-key", base_url=f"http://127.0.0.1:{port}/v1", model="stub-model",
        provider="letovo", quiet_mode=True, skip_context_files=True, skip_memory=True,
        platform="cli",
    )
    if not getattr(agent, "_session_db", None):
        agent._get_session_db_for_recall()  # open the temp-HERMES_HOME state DB now, not lazily mid-turn
    if not getattr(agent, "_session_db", None):
        raise SystemExit("no session db: the lease path would not run")
    # Real refresh interval / real TTL: only the receipt fault is injected.
    agent._session_db = _ReceiptFaultDb(agent._session_db, args.receipt_fault_every)
    interrupts = _InterruptCounter(agent)

    deadline = time.time() + args.minutes * 60.0
    turns = completed = 0
    failures: list[dict] = []
    stall_turns = stall_turns_completed = 0
    started = time.time()
    while time.time() < deadline:
        turns += 1
        STATE["stall_this_turn"] = (turns % args.stall_every == 0)  # every third turn meets a break
        STATE["attempt"] = 0
        renewals_before = agent._session_db._renewals
        injected_before = agent._session_db.injected
        failures_before = len(LEASE_FAILURES)
        interrupts_before = len(interrupts.calls)
        began = time.time()
        error = None
        try:
            result = agent.run_conversation(f"soak turn {turns}: проверка обрыва потока")
            ok = bool((result or {}).get("final_response"))
        except BaseException as exc:
            ok, error = False, f"{type(exc).__name__}: {exc}"
        elapsed = time.time() - began
        if ok:
            completed += 1
        else:
            failures.append({"turn": turns, "error": error})
        if STATE["stall_this_turn"]:
            stall_turns += 1
            if ok:
                stall_turns_completed += 1
        row = {
            "turn": turns, "elapsed_s": round(elapsed, 1), "ok": ok,
            "attempts": STATE["attempt"], "stall_this_turn": STATE["stall_this_turn"],
            "renewals": agent._session_db._renewals - renewals_before,
            "receipt_faults": agent._session_db.injected - injected_before,
            "new_lease_failures": len(LEASE_FAILURES) - failures_before,
            "new_interrupts": len(interrupts.calls) - interrupts_before,
            "error": error,
        }
        with open(TURN_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(json.dumps(row, ensure_ascii=False), flush=True)
        remaining = deadline - time.time()
        if remaining <= 0:
            break
        time.sleep(min(args.idle_seconds, remaining))

    summary = {
        "window_minutes": round((time.time() - started) / 60.0, 1),
        "turns": turns,
        "completed": completed,
        "failed": len(failures),
        "stall_turns": stall_turns,
        "stall_turns_completed": stall_turns_completed,
        "stalls_served": STATE["stalled"],
        "renewals_total": agent._session_db._renewals,
        "receipt_faults_injected": agent._session_db.injected,
        "lease_failures": len(LEASE_FAILURES),
        "interrupts": len(INTERRUPTS),
        "hard_interrupts": len(interrupts.calls),
        "hard_interrupt_samples": interrupts.calls[:5],
        "failures_sample": failures[:5],
        "lease_failure_samples": LEASE_FAILURES[:5],
    }
    print(json.dumps({"summary": summary}, ensure_ascii=False, indent=2), flush=True)
    held = (
        summary["lease_failures"] == 0
        and summary["hard_interrupts"] == 0
        and summary["failed"] == 0
        and summary["completed"] >= 1
        and summary["stall_turns_completed"] >= 1
        and summary["receipt_faults_injected"] >= 1
        and summary["window_minutes"] >= 60.0
    )
    return 0 if held else 1


if __name__ == "__main__":
    sys.exit(main())
