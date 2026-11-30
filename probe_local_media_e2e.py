"""End-to-end probe: a local turn whose reply carries MEDIA: tags reaches the desktop as TEXT
with the path intact, and no `[Local] ... fallback` warning is produced.

This walks the REAL delivery path (gateway.session_ingress.deliver_response) on a
LocalSessionAdapter, not just the adapter's own methods, which is the 2026-11-28 scenario:
the reply body held the file, the local adapter had no attachment transport, the base
fallback logged a warning and the owner got an apology instead of a file.
"""
import asyncio
import logging
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gateway.config import Platform, PlatformConfig  # noqa: E402
from gateway.session_local import LocalSessionAdapter  # noqa: E402

WARNINGS = []


class _Collector(logging.Handler):
    def emit(self, record):
        if record.levelno >= logging.WARNING:
            WARNINGS.append(record.getMessage())


logging.getLogger().addHandler(_Collector())
logging.getLogger().setLevel(logging.WARNING)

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
        self.pending_deliveries = {}
        self.runner = None


class _Source:
    platform = Platform.LOCAL
    chat_id = "local-chat"
    user_id = "owner"
    profile = "02-hermes-platform"
    chat_type = "dm"

    def to_dict(self):
        return {"platform": "local", "chat_id": self.chat_id, "user_id": self.user_id}


class _Event:
    def __init__(self):
        self.source = _Source()
        self.message_id = "m-1"
        self.text = ""


async def main():
    from gateway.session_ingress import deliver_response

    tmp = tempfile.mkdtemp()
    html = os.path.join(tmp, "sno-infographic.html")
    with open(html, "w", encoding="utf-8") as f:
        f.write("<html>ok</html>")
    png = os.path.join(tmp, "sno-infographic-16x9.png")
    with open(png, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")

    # 1. MEDIA: tag for a document
    live = _Live()
    adapter = LocalSessionAdapter(_Authority({"local-chat": live}))
    response = f"Готово, инфографика собрана.\nMEDIA:{html}"
    delivered = await deliver_response(adapter, _Event(), "local-chat", response)

    check("document turn delivered", delivered is True, str(delivered))
    texts = [p.get("text", "") for _, p in live.event_stream.frames]
    joined = "\n".join(texts)
    check("document path survives into the delivered text", html in joined, joined)
    check("no native-attachment fallback warning", not WARNINGS, "; ".join(WARNINGS))
    check("no 'native file send unavailable' text", "native file send unavailable" not in joined, joined)

    # 2. MEDIA: tag for an image
    WARNINGS.clear()
    live = _Live()
    adapter = LocalSessionAdapter(_Authority({"local-chat": live}))
    response = f"Картинка:\nMEDIA:{png}"
    delivered = await deliver_response(adapter, _Event(), "local-chat", response)

    check("image turn delivered", delivered is True, str(delivered))
    joined = "\n".join(p.get("text", "") for _, p in live.event_stream.frames)
    check("image path survives into the delivered text", png in joined, joined)
    check("no image fallback warning", not WARNINGS, "; ".join(WARNINGS))

    # 3. A refused path must not be hoisted into the chat, and must not be silently dropped
    WARNINGS.clear()
    os.environ["HERMES_MEDIA_DELIVERY_STRICT"] = "1"
    os.environ["HERMES_MEDIA_ALLOW_DIRS"] = "/home/hermes/deliverables"
    os.environ["HERMES_MEDIA_TRUST_RECENT_FILES"] = "0"
    live = _Live()
    adapter = LocalSessionAdapter(_Authority({"local-chat": live}))
    result = await adapter.send_document(chat_id="local-chat", file_path="/etc/hostname")
    check("outside-root path refused", result.success is False and result.error_kind == "forbidden", str(result))
    for k in ("HERMES_MEDIA_DELIVERY_STRICT", "HERMES_MEDIA_ALLOW_DIRS", "HERMES_MEDIA_TRUST_RECENT_FILES"):
        os.environ.pop(k, None)

    # 4. Overrides present: the base fallbacks are what logged the warning
    from gateway.platforms.base import BasePlatformAdapter
    for name in ("send_document", "send_image_file", "send_video", "send_voice", "send_multiple_images"):
        check(f"overrides {name}", getattr(LocalSessionAdapter, name) is not getattr(BasePlatformAdapter, name))

    # 5. Config sanity: the adapter's declared platform/config are usable
    check("platform LOCAL", adapter.platform is Platform.LOCAL)
    check("config enabled", isinstance(adapter.config, PlatformConfig) and adapter.config.enabled)

    print("\nFAILURES:", failures if failures else "none")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
