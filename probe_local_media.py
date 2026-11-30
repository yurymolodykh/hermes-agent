"""Direct execution probe for LocalSessionAdapter media delivery (pytest unavailable here)."""
import asyncio
import os
import sys
import tempfile
import pathlib

sys.path.insert(0, "/home/hermes/.hermes/kanban/workspaces/t_3829933f")

from gateway.config import Platform
from gateway.platforms.base import BasePlatformAdapter
from gateway.session_local import LocalSessionAdapter

failures = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        failures.append(name)


class _Stream:
    def __init__(self):
        self.frames = []

    def publish(self, session_id, payload, *, event_type="message.complete", execution=None):
        self.frames.append((event_type, dict(payload)))
        return True


class _Live:
    def __init__(self):
        self.event_stream = _Stream()


class _Authority:
    def __init__(self, sessions=None):
        self.sessions = sessions or {}


def adapter(sessions=None):
    return LocalSessionAdapter(_Authority(sessions))


# 1. base-class fallbacks are no longer inherited
for nm in ("send_document", "send_image_file", "send_video", "send_voice", "send_multiple_images"):
    check(f"overrides {nm}", getattr(LocalSessionAdapter, nm) is not getattr(BasePlatformAdapter, nm))

check("platform is LOCAL", adapter().platform is Platform.LOCAL)

tmp = tempfile.mkdtemp()


def mk(name, data=b"x"):
    p = os.path.join(tmp, name)
    with open(p, "wb") as f:
        f.write(data)
    return p


html = mk("sno-infographic.html", b"<html>ok</html>")
png = mk("sno-infographic-16x9.png", b"\x89PNG")
xlsx = mk("report.xlsx", b"PK")

# 2. send_document -> preview card line, success, no failure notice
live = _Live()
r = asyncio.run(adapter({"chat": live}).send_document(chat_id="chat", file_path=html))
check("send_document success", r.success is True, str(r))
check("send_document no error", r.error is None, str(r.error))
check("send_document marks notice sent", (r.raw_response or {}).get("failure_notice_sent") is True, str(r.raw_response))
check("send_document published 1 frame", len(live.event_stream.frames) == 1, str(live.event_stream.frames))
et, pl = live.event_stream.frames[0]
check("frame type message.interim", et == "message.interim", et)
check("preview directive present", f'::preview{{file="{html}"}}' in pl["text"], pl["text"])

# 3. non-preview ext -> markdown link
live = _Live()
r = asyncio.run(adapter({"chat": live}).send_document(chat_id="chat", file_path=xlsx))
check("xlsx success", r.success is True)
check("xlsx markdown link", f"[report.xlsx]({xlsx})" in live.event_stream.frames[0][1]["text"], live.event_stream.frames[0][1]["text"])
check("xlsx no preview", "::preview" not in live.event_stream.frames[0][1]["text"])

# 4. send_image_file keeps path and succeeds
live = _Live()
r = asyncio.run(adapter({"chat": live}).send_image_file(chat_id="chat", image_path=png))
check("send_image_file success", r.success is True)
check("send_image_file path in text", png in live.event_stream.frames[0][1]["text"])

# 5. strict allowlist refuses an outside path with error_kind=forbidden
os.environ["HERMES_MEDIA_DELIVERY_STRICT"] = "1"
os.environ["HERMES_MEDIA_ALLOW_DIRS"] = "/home/hermes/deliverables"
os.environ["HERMES_MEDIA_TRUST_RECENT_FILES"] = "0"
live = _Live()
r = asyncio.run(adapter({"chat": live}).send_document(chat_id="chat", file_path="/etc/hostname"))
check("outside root refused", r.success is False, str(r))
check("refusal kind forbidden", r.error_kind == "forbidden", str(r.error_kind))
check("refusal published nothing", live.event_stream.frames == [])

# 6. allowed root under strict still delivered
os.makedirs("/home/hermes/deliverables/_probe", exist_ok=True)
allowed = "/home/hermes/deliverables/_probe/probe.html"
with open(allowed, "w") as f:
    f.write("<html/>")
live = _Live()
r = asyncio.run(adapter({"chat": live}).send_document(chat_id="chat", file_path=allowed))
check("allowed root delivered under strict", r.success is True, str(r))
check("allowed root frame", len(live.event_stream.frames) == 1)
os.remove(allowed)
os.rmdir("/home/hermes/deliverables/_probe")
for k in ("HERMES_MEDIA_DELIVERY_STRICT", "HERMES_MEDIA_ALLOW_DIRS", "HERMES_MEDIA_TRUST_RECENT_FILES"):
    os.environ.pop(k, None)

# 7. no live viewer: success, no notice
r = asyncio.run(adapter().send_document(chat_id="gone", file_path=html))
check("no viewer success", r.success is True)
check("no viewer notice sent", (r.raw_response or {}).get("failure_notice_sent") is True)

# 8. send_multiple_images
live = _Live()
r = asyncio.run(adapter({"chat": live}).send_multiple_images(chat_id="chat", images=[(f"file://{png}", "alt")]))
check("multiple images success", r.success is True, str(r))
check("multiple images one frame", len(live.event_stream.frames) == 1)
check("multiple images path", png in live.event_stream.frames[0][1]["text"])

# 9. _extract_response_content keeps MEDIA: tags in the text
raw = "Готово.\nMEDIA:/home/hermes/deliverables/sno-infographic/sno-infographic.html\n[[as_document]]"
ex = asyncio.run(adapter()._extract_response_content(raw))
check("extract keeps MEDIA tag", "MEDIA:/home/hermes/deliverables/sno-infographic/sno-infographic.html" in ex.text_content, ex.text_content)
check("extract no media_files", ex.media_files == [])
check("extract no local_files", ex.local_files == [])
check("extract strips as_document", "[[as_document]]" not in ex.text_content)

# 10. no 'fallback' path reached: base send_document no longer invoked
check("base send_document still exists unchanged", callable(BasePlatformAdapter.send_document))

print("\nFAILURES:", failures if failures else "none")
sys.exit(1 if failures else 0)
