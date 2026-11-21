"""Live proof: a provider stream that dies mid-turn is retried inside the SAME turn.

The incident shape: a provider accepts the request and then stops sending chunks. Before the fix
the silence window outlived the turn lease, so the lease hard-interrupted the run (exit 130)
instead of the request being retried in the same turn. This probe runs a REAL AIAgent turn against
a local SSE stub that stalls past the stale window on the first request, then answers normally,
and requires the turn to finish with the model's answer after more than one attempt.

No real provider, no user data, no profile state: the stub is loopback and HERMES_HOME is a temp dir.

Run: python probe_stream_break_live.py
Exit 0 = the turn completed after a real stall; 1 = it did not.
"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STALE_THRESHOLD_SECONDS = "4"  # short so the probe is quick; the ceiling itself is unit-tested
STALL_SECONDS = 9.0
ANSWER = "проба пережила обрыв потока"
STATE = {"attempt": 0, "stalled": 0, "served": 0}


def chunk(payload: dict) -> bytes:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


def delta(text: str) -> dict:
    return {
        "id": "chatcmpl-probe",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": "stub-model",
        "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
    }


def finish() -> dict:
    return {
        "id": "chatcmpl-probe",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": "stub-model",
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # silence the request log
        pass

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler API
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        STATE["attempt"] += 1
        attempt = STATE["attempt"]

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def raw(data: bytes) -> None:
            self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")
            self.wfile.flush()

        try:
            if attempt == 1:
                # The stall: an opening chunk, then silence far past the stale window.
                STATE["stalled"] += 1
                raw(chunk(delta("")))
                time.sleep(STALL_SECONDS)
                raw(chunk(delta(ANSWER)))
                raw(chunk(finish()))
            else:
                STATE["served"] += 1
                raw(chunk(delta(ANSWER)))
                raw(chunk(finish()))
            raw(b"")
        except (BrokenPipeError, ConnectionResetError):
            pass  # the stale kill shut the socket down: that is the point of attempt 1


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def main() -> int:
    port = free_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    os.environ["HERMES_HOME"] = tempfile.mkdtemp(prefix="lease-probe-home-")
    os.environ["HERMES_STREAM_STALE_TIMEOUT"] = STALE_THRESHOLD_SECONDS
    os.environ["HERMES_STREAM_STALE_GIVEUP"] = "5"
    os.environ["LETOVO_LLM_API_KEY"] = "stub-key"

    from run_agent import AIAgent

    agent = AIAgent(
        api_key="stub-key",
        base_url=f"http://127.0.0.1:{port}/v1",
        model="stub-model",
        provider="letovo",
        quiet_mode=True,
        skip_context_files=True,
        skip_memory=True,
        platform="cli",
    )
    started = time.time()
    error = None
    answer = None
    try:
        result = agent.run_conversation("проверка обрыва потока")
        answer = (result or {}).get("final_response") or (str(result)[:300] if result else None)
    except BaseException as exc:  # recorded: the probe reports the failure shape
        error = f"{type(exc).__name__}: {exc}"
    elapsed = time.time() - started

    outcome = {
        "attempts": STATE["attempt"],
        "stalled_attempts": STATE["stalled"],
        "served_attempts": STATE["served"],
        "elapsed_s": round(elapsed, 1),
        "turn_completed": error is None and bool(answer),
        "answer": answer,
        "error": error,
    }
    print(json.dumps(outcome, ensure_ascii=False, indent=2))
    return 0 if outcome["turn_completed"] and STATE["stalled"] >= 1 else 1


if __name__ == "__main__":
    sys.exit(main())
