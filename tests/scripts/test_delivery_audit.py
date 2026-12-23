"""delivery_audit: one query over the unified journal, plus the folded legacy journals.

The script (``scripts/delivery_audit.py``) answers "did the owner get their result, question
or file" without a manual join; these tests pin its filters, the legacy fold (root home +
every profile home) and its malformed-line tolerance.
"""
import importlib.util
import json
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("delivery_audit", ROOT / "scripts" / "delivery_audit.py")
assert _spec is not None and _spec.loader is not None
delivery_audit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(delivery_audit)


def _row(ts, task_id, outcome="delivered", reason="final:summary", **extra):
    row = {"ts": ts, "task_id": task_id, "event_kind": "completed", "category": reason.split(":", 1)[0],
           "platform": "telegram", "chat_id": "chat-1", "notifier_profile": "default",
           "outcome": outcome, "reason": reason}
    row.update(extra)
    return row


def _write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_filters_unified_rows_by_task_and_outcome(tmp_path, capsys):
    journal = tmp_path / "delivery-events.jsonl"
    _write(journal, [
        _row("2026-12-23T10:00:00Z", "t_a", reason="final:a-summary"),
        _row("2026-12-23T10:01:00Z", "t_b", outcome="suppressed", reason="service:commented"),
        _row("2026-12-23T10:02:00Z", "t_b", reason="final:b-summary"),
    ])
    assert delivery_audit.main(["--path", str(journal), "--task", "t_b"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 2
    assert sorted(line.split()[-1] for line in out) == ["final:b-summary", "service:commented"]

    capsys.readouterr()
    assert delivery_audit.main(["--path", str(journal), "--outcome", "suppressed"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 1 and "service:commented" in out[0]


def test_since_keeps_only_recent_rows(tmp_path, capsys):
    now = time.time()
    recent = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 3600))
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 30 * 3600))
    journal = tmp_path / "delivery-events.jsonl"
    _write(journal, [_row(old, "t_old"), _row(recent, "t_new")])
    assert delivery_audit.main(["--path", str(journal), "--since", "24h"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert [recent] == [line.split()[0] for line in out]


def test_malformed_lines_are_skipped_and_reported(tmp_path, capsys):
    journal = tmp_path / "delivery-events.jsonl"
    journal.write_text("not json\n" + json.dumps(_row("2026-12-23T10:00:00Z", "t_a")) + "\n",
                       encoding="utf-8")
    assert delivery_audit.main(["--path", str(journal)]) == 0
    captured = capsys.readouterr()
    assert "final:summary" in captured.out
    assert "malformed" in captured.err


def test_legacy_folds_root_and_profile_homes(tmp_path, monkeypatch, capsys):
    root = tmp_path / ".hermes"
    (root / "logs").mkdir(parents=True)
    (root / "config.yaml").write_text("kanban: {}\n", encoding="utf-8")  # marks a real hermes root
    _write(root / "logs" / "delivery-journal.log", [
        {"ts": "2026-12-23T10:01:00Z", "task_id": "t_a", "event_kind": "completed",
         "platform": "telegram", "chat_id": "chat-1", "reason": "owner-mirror:delivered:1_artifact(s)"},
        {"ts": "2026-12-23T10:03:00Z", "task_id": "t_f", "event_kind": "mission_terminal",
         "platform": "telegram", "chat_id": "chat-1", "reason": "mission_terminal:fail",
         "outcome": "wake refused"},
    ])
    profile_logs = root / "profiles" / "alpha" / "logs"
    _write(profile_logs / "delivery-policy-suppressed.log", [
        {"ts": "2026-12-23T10:02:00Z", "task_id": "t_b", "event_kind": "commented",
         "platform": "telegram", "chat_id": "chat-2", "reason": "service:commented"},
    ])
    monkeypatch.setenv("HERMES_HOME", str(root))
    assert delivery_audit.main(["--legacy", "--wide"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert [line.split()[1] for line in out] == ["completed", "commented", "mission_terminal"], \
        "rows from every home merge sorted by time"
    assert any("alpha" in line and "suppressed" in line for line in out)
    fail_row = next(line for line in out if "mission_terminal:fail" in line)
    assert "failed" in fail_row, "a legacy fail row is failed, not delivered"


def test_parse_since_accepts_relative_and_iso():
    assert delivery_audit.parse_since("24h").endswith("Z")
    assert delivery_audit.parse_since("2026-12-23") == "2026-12-23T00:00:00Z"
    with pytest.raises(Exception):
        delivery_audit.parse_since("yesterday")
