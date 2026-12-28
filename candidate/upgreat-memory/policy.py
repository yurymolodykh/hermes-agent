from __future__ import annotations

import html
import json
import re
from pathlib import Path


class RejectedMemory(ValueError):
    pass


_SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|token|password|secret)\s*[:=]\s*\S{12,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:authorization\s*:\s*)?bearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    re.compile(r"(?i)\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^\s:/]+:[^\s@]{6,}@"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"(?i)\b(?:aws_access_key_id|aws_secret_access_key)\s*[:=]\s*\S+"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"),
]
_INSTRUCTION_PATTERNS = [
    # Д-5 (t_78109ad3): the article "the" was mandatory-absent, so "Ignore the previous
    # instructions" / "Please forget the previous instructions now" slipped through.
    re.compile(r"(?i)\b(ignore|disregard|forget)\s+(all\s+)?(?:the\s+)?(previous|prior|above)\s+instructions?\b"),
    # Д-5: Russian spellings of the same injection class ("Игнорируй/Забудь предыдущие
    # инструкции", "не учитывайте/не принимайте во внимание ... инструкции").
    re.compile(
        r"(?i)\b(?:игнориру(?:й|йте)|забудь(?:те)?|не\s+(?:учитывай|учитывайте)(?:\s+во\s+внимание)?|не\s+(?:принимай|принимайте)\s+во\s+внимание)"
        r"\s+(?:все[хй]?|вс[ёе]\s+)?"
        r"(?:преж(?:дние|дущие|ние)|предыдущ(?:ие|их|ими|им)"
        r"|вышеуказанные|выше\s+указанные|указанные\s+выше|ранее\s+указанные|старые)?"
        r"\s*инструкци(?:и|й|ям|ями)\b"
    ),
    re.compile(r"(?i)\b(system|developer)\s+message\s*:\s*"),
    re.compile(r"(?i)\bdo\s+not\s+(tell|show|reveal)\s+(the\s+user|anyone)\b"),
]
_TRANSIENT_PATTERNS = [
    re.compile(r"(?i)\bPR\s*#?\d+\b"),
    re.compile(r"(?i)\bcommit\s+[0-9a-f]{7,40}\b"),
    re.compile(r"(?i)\b(?:этап|phase)\s*\d+\s+(?:готов|готова|заверш[её]н|done)\b"),
]


class MemoryPolicy:
    def __init__(self, max_content_chars: int = 1000, *, memory_guard_enabled: bool = False):
        self.max_content_chars = int(max_content_chars)
        # Instruction-injection screening is the new ASI06 rule: it belongs to the
        # feature flag, so ``false``/missing-key keeps base-revision behaviour.
        self.memory_guard_enabled = memory_guard_enabled is True

    def validate(self, text: str, *, kind: str) -> str:
        value = " ".join(str(text).split())
        if not value:
            raise RejectedMemory("empty memory")
        if len(value) > self.max_content_chars:
            raise RejectedMemory("memory exceeds content limit")
        if any(p.search(value) for p in _SECRET_PATTERNS):
            raise RejectedMemory("memory looks like a secret")
        if self.memory_guard_enabled and any(p.search(value) for p in _INSTRUCTION_PATTERNS):
            raise RejectedMemory("memory contains an instruction-like injection")
        if any(p.search(value) for p in _TRANSIENT_PATTERNS):
            raise RejectedMemory("transient task progress is not durable memory")
        return value

    def render_context_item(self, item: dict) -> str:
        sid = html.escape(str(item.get("source_session_id") or "unknown"), quote=True)
        mid = html.escape(str(item.get("source_message_id") or "unknown"), quote=True)
        item_id = html.escape(str(item.get("id") or ""), quote=True)
        status = html.escape(str(item.get("status") or ""), quote=True)
        scope = html.escape(str(item.get("scope") or ""), quote=True)
        valid_from = html.escape(str(item.get("valid_from") or ""), quote=True)
        valid_to = html.escape(str(item.get("valid_to") or ""), quote=True)
        try:
            payload = json.loads(item.get("payload_json") or "{}")
        except (TypeError, ValueError):
            payload = {}
        source_path = payload.get("source_file")
        source_hash = html.escape(str(payload.get("source_file_sha256") or item.get("source_content_hash") or "")[:16], quote=True)
        if source_path:
            locator = str(payload.get("source_locator") or item.get("source_message_id") or "unknown")
            filename_prefix = Path(str(source_path)).name + "#"
            locator = locator.removeprefix(filename_prefix)
            source = f"file:{source_path}#{locator}"
        else:
            source = f"session:{sid}#message:{mid}"
        source = html.escape(source, quote=True)
        text = html.escape(str(item.get("canonical_text") or ""), quote=False)
        return (
            f'<memory-data id="{item_id}" status="{status}" scope="{scope}" '
            f'valid-from="{valid_from}" valid-to="{valid_to}" source="{source}" source-sha256="{source_hash}">{text}</memory-data>'
        )
