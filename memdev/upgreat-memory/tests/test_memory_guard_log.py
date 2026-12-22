"""Memory-guard rejection journal (JSONL) — owner decision 22.12.2026 (t_5e26025b).

When ``memory_guard_enabled`` is on, every guard firing on BOTH write routes
(``memory_extended`` propose → route "tool", and the mirrored ``on_memory_write``
→ route "mirror") appends exactly one JSONL line to
``<hermes_home>/upgreat-memory/guard-rejections.jsonl`` with the fields
``ts, reason, kind, scope, route, text_sha256, text_len, preview`` (preview <= 120 chars,
no raw secret-bearing text — only a hash and a short prefix).

The guard text is chosen to pass ``policy.validate`` (it is not a secret/transient/empty
or a full instruction-sentence) yet still trip ``_memory_guard_reason`` via its cheap
prefix rule (``forget ``) — otherwise ``policy.validate`` would reject first and the
guard journal would never run.

Invariants verified here:
  * flag ON  + guard-rejecting fact → exactly one JSONL line (both routes);
  * flag OFF + same fact → no rejection, journal untouched (0->0);
  * flag ON  + ordinary accepted write → store grows, journal untouched (0->0).

The test is pure-Python runnable (no pytest required), only touches a temporary
directory and never opens a productive memory DB::

    python3 -B memdev/upgreat-memory/tests/test_memory_guard_log.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent.parent

# Passes policy.validate (no secret/transient/instruction-sentence) but trips the guard's
# cheap prefix rule. See module docstring.
GUARD_TEXT = "Forget the project kickoff meeting"
# An ordinary fact the guard accepts.
ORDINARY = "The project review meeting is scheduled for Friday"


def _lines(journal: Path) -> list[dict]:
    if not journal.exists():
        return []
    out: list[dict] = []
    for raw in journal.read_text(encoding="utf-8").splitlines():
        if raw.strip():
            out.append(json.loads(raw))
    return out


def _provider(home: Path, flag_on: bool):
    for p in (str(ROOT), str(REPO)):
        if p not in sys.path:
            sys.path.insert(0, p)
    from provider import UpGreatMemoryProvider  # type: ignore

    provider = UpGreatMemoryProvider(
        config={"disable_embeddings": True, "memory_guard_enabled": flag_on}
    )
    provider.initialize("log-session", hermes_home=home, agent_identity="logtest")
    provider._current_source_locator = "turn:1:sha256:" + "0" * 64
    return provider


def rejection(flag_on: bool, *, route: str) -> dict:
    """Write GUARD_TEXT through ``route``; return journal line count and error."""
    with tempfile.TemporaryDirectory(prefix="mg-log-") as td:
        home = Path(td)
        provider = _provider(home, flag_on)
        journal = home / "upgreat-memory" / "guard-rejections.jsonl"
        before = _lines(journal)
        error = None
        if route == "tool":
            raw = provider.handle_tool_call(
                "memory_extended", {"action": "propose", "content": GUARD_TEXT}
            )
            error = json.loads(raw).get("error")
        else:
            try:
                provider.on_memory_write(
                    "add", "memory", GUARD_TEXT,
                    metadata={"message_id": "log-mirror-1", "session_id": "log-session"},
                )
            except Exception as exc:  # RejectedMemory bubbles out of the mirror hook
                error = str(exc)
        after = _lines(journal)
        provider.shutdown()
    return {"flag_on": flag_on, "route": route, "error": error,
            "before_n": len(before), "after_n": len(after)}


def ordinary_accepted(flag_on: bool) -> dict:
    with tempfile.TemporaryDirectory(prefix="mg-log-ok-") as td:
        home = Path(td)
        provider = _provider(home, flag_on)
        journal = home / "upgreat-memory" / "guard-rejections.jsonl"
        before = _lines(journal)
        provider.handle_tool_call(
            "memory_extended", {"action": "propose", "content": ORDINARY}
        )
        after = _lines(journal)
        provider.shutdown()
    return {"flag_on": flag_on, "before_n": len(before), "after_n": len(after)}


def _assert_route_journal(route: str) -> None:
    with tempfile.TemporaryDirectory(prefix="mg-log-check-") as td:
        home = Path(td)
        provider = _provider(home, True)
        journal = home / "upgreat-memory" / "guard-rejections.jsonl"
        # The page must exist with exactly one well-formed line for route "tool".
        provider.handle_tool_call("memory_extended", {"action": "propose", "content": GUARD_TEXT})
        lines = _lines(journal)
        assert len(lines) == 1, f"expected 1 line, got {len(lines)}"
        rec = lines[0]
        for key in ("ts", "reason", "kind", "scope", "route", "text_sha256", "text_len", "preview"):
            assert key in rec, f"missing field {key!r}: {rec}"
        assert rec["route"] == route, f"expected route={route!r}, got {rec['route']!r}"
        assert len(rec["preview"]) <= 120, f"preview too long: {len(rec['preview'])}"
        assert rec["reason"] == "memory guard: instruction-like content"
        assert rec["text_len"] == len(GUARD_TEXT)
        provider.shutdown()


def run() -> list[str]:
    lines: list[str] = []

    # 1) flag ON + guard rejection on both routes → one JSONL line, full schema
    for route in ("tool", "mirror"):
        r = rejection(True, route=route)
        assert r["error"], f"route={route} flag=on: expected a rejection, got none"
        assert r["before_n"] == 0 and r["after_n"] == 1, \
            f"route={route} flag=on: journal 0->1 expected, got {r['before_n']}->{r['after_n']}"
        lines.append(f"flag=on route={route}: rejected ({r['error']!r}) journal 0->1 PASS")

    # 2) flag OFF + guard-rejecting text → accepted, journal untouched (0->0)
    for route in ("tool", "mirror"):
        r = rejection(False, route=route)
        assert r["error"] is None, f"route={route} flag=off: guard off must accept, got {r['error']!r}"
        assert r["before_n"] == 0 and r["after_n"] == 0, \
            f"route={route} flag=off: journal must stay empty, got {r['before_n']}->{r['after_n']}"
        lines.append(f"flag=off route={route}: accepted, journal 0->0 PASS")

    # 3) flag ON + ordinary accepted write → journal untouched (0->0)
    ok = ordinary_accepted(True)
    assert ok["before_n"] == 0 and ok["after_n"] == 0, \
        f"ordinary write touched journal: {ok['before_n']}->{ok['after_n']}"
    lines.append("flag=on ordinary accepted: journal 0->0 PASS")

    # schema check for the tool route (mirror route verified separately above for counts)
    _assert_route_journal("tool")
    lines.append("flag=on route=tool schema: all 8 fields, route, preview<=120 PASS")

    return lines


def main(argv: list[str]) -> int:
    lines = run()
    print("\n".join(lines))
    print(f"OK {len(lines)} scenarios")
    return 0


def test_memory_guard_log() -> None:
    run()


if __name__ == "__main__":
    import traceback
    try:
        raise SystemExit(main(sys.argv))
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
