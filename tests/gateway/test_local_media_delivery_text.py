"""The local desktop channel hands a file over as TEXT, never as a failed native attachment.

A local turn has no attachment transport: the desktop renders a file from the reply body
(``::preview{file="…"}``, a markdown link, or a bare path). The base adapter's "native send
unavailable" fallback used to log a warning and drop the path, so a produced file reached the
owner as an apology instead of a download (the 2026-11-28 infographic regression).
"""

from __future__ import annotations

import os

import pytest

from gateway.config import Platform
from gateway.session_local import LocalSessionAdapter, _LOCAL_PREVIEW_EXTS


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


def _adapter(sessions=None):
    return LocalSessionAdapter(_Authority(sessions))


@pytest.fixture
def deliverable(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_MEDIA_DELIVERY_STRICT", "0")
    path = tmp_path / "sno-infographic.html"
    path.write_text("<html>ok</html>", encoding="utf-8")
    return str(path)


def test_adapter_no_longer_inherits_the_native_media_fallbacks():
    from gateway.platforms.base import BasePlatformAdapter

    for name in ("send_document", "send_image_file", "send_video", "send_voice", "send_multiple_images"):
        assert getattr(LocalSessionAdapter, name) is not getattr(BasePlatformAdapter, name), name


@pytest.mark.asyncio
async def test_send_document_publishes_a_preview_card_line(deliverable):
    live = _Live()
    result = await _adapter({"local-chat": live}).send_document(
        chat_id="local-chat", file_path=deliverable)

    assert result.success is True
    assert result.error is None
    assert result.raw_response["failure_notice_sent"] is True
    (event_type, payload), = live.event_stream.frames
    assert event_type == "message.interim"
    assert f'::preview{{file="{deliverable}"}}' in payload["text"]
    assert os.path.basename(deliverable) in payload["text"]


@pytest.mark.asyncio
async def test_send_document_uses_a_markdown_link_for_a_non_preview_extension(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_MEDIA_DELIVERY_STRICT", "0")
    path = tmp_path / "report.xlsx"
    path.write_bytes(b"PK\x03\x04")
    live = _Live()

    result = await _adapter({"local-chat": live}).send_document(
        chat_id="local-chat", file_path=str(path))

    assert result.success is True
    (_event_type, payload), = live.event_stream.frames
    assert f"[report.xlsx]({path})" in payload["text"]
    assert "::preview" not in payload["text"]


@pytest.mark.asyncio
async def test_send_image_file_reports_success_and_keeps_the_path(deliverable):
    live = _Live()
    result = await _adapter({"local-chat": live}).send_image_file(
        chat_id="local-chat", image_path=deliverable)

    assert result.success is True
    (_event_type, payload), = live.event_stream.frames
    assert deliverable in payload["text"]


@pytest.mark.asyncio
async def test_a_path_outside_allowed_roots_is_a_typed_refusal(monkeypatch):
    monkeypatch.setenv("HERMES_MEDIA_DELIVERY_STRICT", "1")
    monkeypatch.setenv("HERMES_MEDIA_ALLOW_DIRS", "/home/hermes/deliverables")
    monkeypatch.setenv("HERMES_MEDIA_TRUST_RECENT_FILES", "0")
    secret = "/etc/hostname"
    live = _Live()

    result = await _adapter({"local-chat": live}).send_document(chat_id="local-chat", file_path=secret)

    assert result.success is False
    assert result.error_kind == "forbidden"
    assert live.event_stream.frames == []


@pytest.mark.asyncio
async def test_no_live_viewer_still_succeeds_without_a_failure_notice(deliverable):
    result = await _adapter().send_document(chat_id="gone", file_path=deliverable)

    assert result.success is True
    assert result.raw_response["failure_notice_sent"] is True


@pytest.mark.asyncio
async def test_send_multiple_images_hands_every_local_file_over(deliverable):
    live = _Live()
    result = await _adapter({"local-chat": live}).send_multiple_images(
        chat_id="local-chat", images=[(f"file://{deliverable}", "alt")])

    assert result.success is True
    assert len(live.event_stream.frames) == 1
    assert deliverable in live.event_stream.frames[0][1]["text"]


def test_extract_response_content_keeps_media_tags_in_the_text():
    import asyncio

    adapter = _adapter()
    raw = "Готово.\nMEDIA:/home/hermes/deliverables/sno-infographic/sno-infographic.html\n[[as_document]]"
    extracted = asyncio.run(adapter._extract_response_content(raw))

    assert extracted.media_files == []
    assert extracted.local_files == []
    assert extracted.images == []
    assert "MEDIA:/home/hermes/deliverables/sno-infographic/sno-infographic.html" in extracted.text_content
    assert "[[as_document]]" not in extracted.text_content


def test_platform_is_local():
    assert _adapter().platform is Platform.LOCAL
    assert ".html" in _LOCAL_PREVIEW_EXTS
    assert ".png" in _LOCAL_PREVIEW_EXTS
