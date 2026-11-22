"""Who POSTs to the model endpoint during one AIAgent turn? One turn, bodies logged."""
import json, os, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {"n": 0}
BODIES = []


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        STATE["n"] += 1
        try:
            body = json.loads(raw or b"{}")
        except Exception:
            body = {"_raw": raw[:200].decode("utf-8", "replace")}
        msgs = body.get("messages") or []
        last = msgs[-1] if msgs else {}
        BODIES.append({
            "n": STATE["n"], "path": self.path, "stream": body.get("stream"),
            "tools": len(body.get("tools") or []),
            "last_role": last.get("role"), "last_text": str(last.get("content"))[:120],
            "model": body.get("model"),
        })
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def raw_chunk(payload):
            data = f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()
            self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")
            self.wfile.flush()

        try:
            for _ in range(3):
                raw_chunk({"id": "x", "object": "chat.completion.chunk", "created": int(time.time()),
                           "model": "stub", "choices": [{"index": 0, "delta": {"content": "ок"},
                                                          "finish_reason": None}]})
            raw_chunk({"id": "x", "object": "chat.completion.chunk", "created": int(time.time()),
                       "model": "stub", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except Exception:
            pass


port = 0
with __import__("socket").socket() as s:
    s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
srv = ThreadingHTTPServer(("127.0.0.1", port), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()

home = tempfile.mkdtemp(prefix="who-")
os.environ["HERMES_HOME"] = home
open(os.path.join(home, "config.yaml"), "w").write(
    "model:\n  api_mode: openai\n  provider: letovo\n  default: stub-model\n"
    "providers:\n  letovo:\n    base_url: http://127.0.0.1:%d/v1\n    model: stub-model\n"
    "    request_timeout_seconds: 60\n    stale_timeout_seconds: 30\n"
    "    key_env: LETOVO_LLM_API_KEY\n    discover_models: false\n" % port)
os.environ["LETOVO_LLM_API_KEY"] = "k"

from run_agent import AIAgent
agent = AIAgent(api_key="k", base_url=f"http://127.0.0.1:{port}/v1", model="stub-model",
                provider="letovo", quiet_mode=True, skip_context_files=True, skip_memory=True,
                platform="cli")
res = agent.run_conversation("soak turn 1: проверка обрыва потока")
print("final:", bool((res or {}).get("final_response")))
for b in BODIES:
    print(json.dumps(b, ensure_ascii=False))
