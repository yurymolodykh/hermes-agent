#!/usr/bin/env python3
"""One query over the delivery journal: what went where, when, and whether it arrived.

Reads the unified journal ``<hermes-root>/logs/delivery-events.jsonl`` (written by
``gateway.owner_delivery_policy.record_delivered`` / ``record_suppressed``) and prints one
line per event: time, event, channel, chat, outcome, reason.

``--legacy`` folds the two legacy journals — ``delivery-journal.log`` (delivered) and
``delivery-policy-suppressed.log`` (suppressed) — from the root home AND every profile home
into the same schema instead of reading the unified file: the manual three-way join this
tool replaces, kept until the unified journal covers the whole history.

Examples:
    scripts/delivery_audit.py --task t_bee1c965
    scripts/delivery_audit.py --chat 125805788 --since 24h
    scripts/delivery_audit.py --legacy --outcome suppressed --since 7d --limit 50
    scripts/delivery_audit.py --legacy --since 24h --json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterator, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_COLUMNS = ("ts", "event_kind", "platform", "chat_id", "outcome", "reason")


def _hermes_root() -> Path:
    from hermes_constants import get_default_hermes_root

    return get_default_hermes_root()


def unified_log_path() -> Path:
    """The unified journal path, resolved exactly like the writer does."""
    from gateway.owner_delivery_policy import delivery_events_log_path

    return delivery_events_log_path()


def legacy_log_files(root: Optional[Path] = None) -> list[tuple[Path, str, str]]:
    """``(path, outcome, notifier_profile)`` for every legacy journal that exists on disk.

    The root home is profile ``default``; every ``<root>/profiles/<name>/logs`` journal
    carries its own ``notifier_profile`` — the per-profile split the unified journal removes
    going forward, folded here so history answers the same query as new rows.
    """
    root = root or _hermes_root()
    found: list[tuple[Path, str, str]] = []
    homes = [(root, "default")]
    profiles = root / "profiles"
    if profiles.is_dir():
        homes.extend((child, child.name) for child in sorted(profiles.iterdir())
                     if child.is_dir() and not child.name.startswith("."))
    for home, profile in homes:
        logs = home / "logs"
        for name, outcome in (("delivery-journal.log", "delivered"),
                              ("delivery-policy-suppressed.log", "suppressed")):
            path = logs / name
            if path.is_file():
                found.append((path, outcome, profile))
    return found


def _iter_rows(path: Path) -> Iterator[dict]:
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict) and row.get("ts"):
                    yield row
    except OSError:
        return


def load_unified_counted(path: Optional[Path] = None) -> tuple[list[dict], int]:
    target = path if path is not None else unified_log_path()
    rows: list[dict] = []
    skipped = 0
    try:
        with target.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    skipped += 1
                    continue
                if not isinstance(row, dict) or not row.get("ts"):
                    skipped += 1
                    continue
                row.setdefault("category", str(row.get("reason", "")).split(":", 1)[0])
                row.setdefault("outcome", "delivered")
                row.setdefault("notifier_profile", "default")
                rows.append(row)
    except FileNotFoundError:
        pass
    except OSError as exc:
        print(f"delivery_audit: cannot read {target}: {exc}", file=sys.stderr)
    return rows, skipped


def load_legacy(root: Optional[Path] = None) -> list[dict]:
    """Legacy journals normalised into the unified schema, sorted by ``ts``."""
    from gateway.owner_delivery_policy import unified_outcome, OUTCOME_DELIVERED

    rows: list[dict] = []
    for path, file_outcome, profile in legacy_log_files(root):
        for row in _iter_rows(path):
            reason = str(row.get("reason", ""))
            outcome = file_outcome
            if file_outcome == "delivered":
                outcome = unified_outcome(OUTCOME_DELIVERED, reason)
            rows.append({
                "ts": row["ts"],
                "task_id": row.get("task_id", ""),
                "event_kind": row.get("event_kind", ""),
                "category": reason.split(":", 1)[0],
                "platform": row.get("platform", ""),
                "chat_id": str(row.get("chat_id", "")),
                "notifier_profile": profile,
                "outcome": outcome,
                "reason": reason,
                **({"detail": row["outcome"]} if row.get("outcome") else {}),
                **({"artifacts": row["artifacts"]} if row.get("artifacts") else {}),
            })
    rows.sort(key=lambda r: str(r.get("ts", "")))
    return rows


def parse_since(value: str) -> str:
    """``--since`` to an ISO-UTC cutoff string comparable with row ``ts``.

    Accepts ``Nh`` / ``Nm`` / ``Nd`` (relative to now, UTC) or an ISO date/datetime
    (``2026-12-23``, ``2026-12-23T10:00`` — read as UTC).
    """
    value = value.strip()
    if not value:
        return ""
    unit = {"h": 3600, "m": 60, "d": 86400}
    if value[-1:] in unit and value[:-1].isdigit():
        cutoff = time.time() - int(value[:-1]) * unit[value[-1]]
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(cutoff))
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"--since must be Nh/Nm/Nd or an ISO date, got {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def filter_rows(rows: list[dict], *, task: str = "", chat: str = "", outcome: str = "",
                platform: str = "", category: str = "", profile: str = "",
                reason_contains: str = "", since: str = "", until: str = "") -> list[dict]:
    def keep(row: dict) -> bool:
        if task and row.get("task_id") != task:
            return False
        if chat and str(row.get("chat_id")) != chat:
            return False
        if outcome and row.get("outcome") != outcome:
            return False
        if platform and str(row.get("platform", "")).lower() != platform.lower():
            return False
        if category and row.get("category") != category:
            return False
        if profile and row.get("notifier_profile") != profile:
            return False
        if reason_contains and reason_contains not in str(row.get("reason", "")):
            return False
        ts = str(row.get("ts", ""))
        if since and ts < since:
            return False
        if until and ts > until:
            return False
        return True

    return [row for row in rows if keep(row)]


def format_line(row: dict, *, wide: bool = False) -> str:
    cols = [str(row.get(col, "")) for col in _COLUMNS]
    if wide:
        cols.extend([str(row.get("notifier_profile", "")), str(row.get("task_id", ""))])
    return "  ".join(cols)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--task", default="", help="exact task_id")
    parser.add_argument("--chat", default="", help="exact chat_id")
    parser.add_argument("--since", type=parse_since, default="",
                        help="cutoff: Nh/Nm/Nd or ISO date (UTC)")
    parser.add_argument("--until", type=parse_since, default="",
                        help="cutoff: Nh/Nm/Nd or ISO date (UTC)")
    parser.add_argument("--outcome", default="", choices=["", "delivered", "suppressed", "failed"])
    parser.add_argument("--platform", default="", help="exact platform (case-insensitive)")
    parser.add_argument("--category", default="", help="reason prefix, e.g. service, stale, final")
    parser.add_argument("--profile", default="", help="exact notifier_profile")
    parser.add_argument("--reason", default="", dest="reason_contains",
                        help="substring of reason")
    parser.add_argument("--path", default=None,
                        help="unified journal path override (default: <hermes-root>/logs/delivery-events.jsonl)")
    parser.add_argument("--legacy", action="store_true",
                        help="read the two legacy journals (root + every profile home) instead of the unified file")
    parser.add_argument("--limit", type=int, default=0, help="keep at most N newest rows")
    parser.add_argument("--wide", action="store_true", help="append notifier_profile and task_id columns")
    parser.add_argument("--json", action="store_true", dest="as_json", help="emit full JSON rows")
    args = parser.parse_args(argv)

    if args.legacy:
        rows = load_legacy()
        skipped = 0
    else:
        rows, skipped = load_unified_counted(Path(args.path) if args.path else None)
    rows = filter_rows(
        rows, task=args.task, chat=args.chat, outcome=args.outcome, platform=args.platform,
        category=args.category, profile=args.profile, reason_contains=args.reason_contains,
        since=args.since, until=args.until)
    rows.sort(key=lambda r: str(r.get("ts", "")))
    if args.limit and len(rows) > args.limit:
        rows = rows[-args.limit:]
    if skipped:
        print(f"delivery_audit: {skipped} malformed line(s) skipped", file=sys.stderr)
    for row in rows:
        if args.as_json:
            print(json.dumps(row, ensure_ascii=False))
        else:
            print(format_line(row, wide=args.wide))
    print(f"delivery_audit: {len(rows)} row(s)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
