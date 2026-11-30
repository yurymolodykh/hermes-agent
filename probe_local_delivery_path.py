"""End-to-end probe on the REAL delivery path for a local (desktop) turn.

Walks gateway.session_ingress.deliver_response on a LocalSessionAdapter with a reply body that
carries a MEDIA: tag — the 2026-11-28 scenario (body held the file, the adapter had no attachment
transport, base fallback logged a warning, the owner got an apology instead of a file).

Asserted facts, each one a criterion from the card:
  * the reply is reported delivered;
  * no `[Local] ... fallback` warning and no "native file send unavailable" notice is produced;
  * the adapter keeps the path IN the text the desktop receives (it renders ::preview / links
    / bare paths), so the file stays downloadable;
  * every media sender is overridden, so the base fallback can never run again;
  * a path outside the allowed roots is a typed refusal, not a silent drop (ACL unchanged).
"""
import asyncio
import logging
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gateway.config import Platform
from gateway.session_local import LocalSessionAdapter

WARNINGS = []


class _Collector(logging.Handler):
    def emit(self, record):
        if record.levelno >= logging.WARNING:
            WARNINGS.append(record.getMessage())


logging.getLogger().addHandler(_Collector())
logging.getLogger().setLevel(logging.WARNING)

failures = []


def _write(path, data):
    """Write a fixture file; the probe is not production code, so no async I/O here."""
    with open(path, "wb") as fh:
        fh.write(data)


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

    async def _record_delivery_obligation(self, *a, **k):
        return None

    async def _finalize_delivery_obligation(self, *a, **k):
        return None


class _Source:
    platform = Platform.LOCAL
    chat_id = "local-chat"
    user_id = "owner"
    profile = "02-hermes-platform"
    chat_type = "dm"
    thread_id = None
    parent_chat_id = None

    def to_dict(self):
        return {"platform": "local", "chat_id": self.chat_id, "user_id": self.user_id}


class _Event:
    def __init__(self):
        self.source = _Source()
        self.message_id = "m-1"
        self.text = ""
        self.is_dm = True


async def main():
    from gateway.session_ingress import deliver_response

    tmp = tempfile.mkdtemp()
    html = os.path.join(tmp, "sno-infographic.html")
    _write(html, b"<html>ok</html>")
    png = os.path.join(tmp, "sno-infographic-16x9.png")
    _write(png, b"\x89PNG\r\n\x1a\n")

    # ── 1. MEDIA: tag for a document ────────────────────────────────────────────────────────────
    live = _Live()
    adapter = LocalSessionAdapter(_Authority({"local-chat": live}))
    body = f"Готово, инфографика собрана.\nMEDIA:{html}"
    delivered = await deliver_response(adapter, _Event(), "local-chat", body)
    check("document turn reported delivered", delivered is True, str(delivered))

    extracted = await adapter._extract_response_content(body, _Event(), "local-chat", is_ephemeral_response=False)
    check("document path stays in the text the desktop receives",
          html in extracted.text_content, extracted.text_content)
    check("document tag is not split into an undeliverable attachment",
          not extracted.media_files and not extracted.local_files and not extracted.images)
    check("no media fallback warning on the document turn", not WARNINGS, "; ".join(WARNINGS))
    all_text = "\n".join(p.get("text", "") for _, p in live.event_stream.frames)
    check("no 'native file send unavailable' notice", "native file send unavailable" not in all_text, all_text)

    # ── 2. MEDIA: tag for an image ──────────────────────────────────────────────────────────────
    WARNINGS.clear()
    live = _Live()
    adapter = LocalSessionAdapter(_Authority({"local-chat": live}))
    body = f"Картинка:\nMEDIA:{png}"
    delivered = await deliver_response(adapter, _Event(), "local-chat", body)
    check("image turn reported delivered", delivered is True, str(delivered))
    extracted = await adapter._extract_response_content(body, _Event(), "local-chat", is_ephemeral_response=False)
    check("image path stays in the text the desktop receives", png in extracted.text_content,
          extracted.text_content)
    check("no media fallback warning on the image turn", not WARNINGS, "; ".join(WARNINGS))

    # ── 3. Direct media sends hand the path over as a downloadable line ────────────────────────
    WARNINGS.clear()
    live = _Live()
    adapter = LocalSessionAdapter(_Authority({"local-chat": live}))
    r = await adapter.send_document(chat_id="local-chat", file_path=html)
    check("send_document succeeds", r.success is True, str(r))
    lines = [p.get("text", "") for _, p in live.event_stream.frames]
    check("send_document publishes a preview card", any(f'::preview{{file="{html}"}}' in l for l in lines),
          str(lines))
    check("send_document suppressed the failure notice", (r.raw_response or {}).get("failure_notice_sent") is True)

    r = await adapter.send_image_file(chat_id="local-chat", image_path=png)
    check("send_image_file succeeds", r.success is True, str(r))
    lines = [p.get("text", "") for _, p in live.event_stream.frames]
    check("send_image_file publishes the image path", any(png in l for l in lines), str(lines))
    check("no media fallback warning on direct sends", not WARNINGS, "; ".join(WARNINGS))

    # ── 4. ACL: a path outside the allowed roots is refused, not hoisted into the chat ────────
    for k, v in (("HERMES_MEDIA_DELIVERY_STRICT", "1"),
                 ("HERMES_MEDIA_ALLOW_DIRS", "/home/hermes/deliverables"),
                 ("HERMES_MEDIA_TRUST_RECENT_FILES", "0")):
        os.environ[k] = v
    try:
        live = _Live()
        adapter = LocalSessionAdapter(_Authority({"local-chat": live}))
        r = await adapter.send_document(chat_id="local-chat", file_path="/etc/hostname")
        check("outside-root path refused", r.success is False and r.error_kind == "forbidden", str(r))
        check("outside-root path never reaches the chat", live.event_stream.frames == [], str(live.event_stream.frames))
    finally:
        for k in ("HERMES_MEDIA_DELIVERY_STRICT", "HERMES_MEDIA_ALLOW_DIRS", "HERMES_MEDIA_TRUST_RECENT_FILES"):
            os.environ.pop(k, None)

    # ── 5. The base fallbacks can never run again on this channel ─────────────────────────────
    from gateway.platforms.base import BasePlatformAdapter
    for name in ("send_document", "send_image_file", "send_video", "send_voice", "send_multiple_images"):
        check(f"overrides {name}", getattr(LocalSessionAdapter, name) is not getattr(BasePlatformAdapter, name))

    print("\nFAILURES:", failures if failures else "none")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
