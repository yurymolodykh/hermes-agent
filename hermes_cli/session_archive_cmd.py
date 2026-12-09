"""CLI handlers for ``hermes sessions archive-*`` retention commands.

Wraps :class:`hermes_state_archive.SessionRetentionArchiveMixin` behind the
``hermes sessions`` subcommand surface: archive old messages, restore them,
search the archive, monthly maintenance, and status/journal.
"""

from __future__ import annotations

import json
import time

RETENTION_DAYS_DEFAULT = 60


def _parse_days(args) -> int:
    """Resolve ``--days`` (default 60). Accepts a bare number of days or a duration
    like '2d'/'2w'/'1m'."""
    raw = getattr(args, "days", None)
    if raw is None or str(raw).strip() == "":
        return RETENTION_DAYS_DEFAULT
    token = str(raw).strip().lower()
    if token.endswith("d"):
        return max(1, int(float(token[:-1])))
    if token.endswith("w"):
        return max(1, int(float(token[:-1]) * 7))
    if token.endswith("m"):
        return max(1, int(float(token[:-1]) * 30))
    return max(1, int(float(token)))


def _mb(b: int | None) -> str:
    return f"{(_bytes(b) / (1024 * 1024)):.1f} MB" if isinstance(b, int) else "?"


def _bytes(b) -> int:
    return int(b or 0)


class _ArchiveProgress:
    """Tiny progress printer for the archive/restore pass (one summary line)."""

    def __call__(self, _info):
        pass


def _cmd_archive_messages(db, args):
    dry_run = bool(getattr(args, "dry_run", False))
    report = db.archive_messages_to_store(older_than_s=_parse_days(args) * 86400, dry_run=dry_run)
    verb = "Would archive" if dry_run else "Archived"
    n = report.get("candidates", 0) if dry_run else report.get("archived", 0)
    if dry_run:
        print(f"{verb} {n} message(s) older than the retention window "
              f"({_parse_days(args)} days, period {report.get('period')}).")
        return
    before = report.get("live_before_bytes")
    after = report.get("live_after_bytes")
    print(f"{verb} {n} message(s) into archive: {report.get('archive_path')} "
          f"(period {report.get('period')}).")
    if before is not None and after is not None:
        print(f"Working store size: {_mb(before)} -> {_mb(after)} "
              f"({_mb(before + (report.get('archive_bytes') or 0) - after)} added to archive).")
    print(f"Archive store: {_mb(report.get('archive_bytes'))}, "
          f"{report.get('archived', 0)} row(s).")


def _cmd_archive_restore(db, args):
    period = getattr(args, "period", None)
    result = db.restore_archive_messages(period=period, all_periods=bool(getattr(args, "all", False)))
    if not result.get("ok"):
        print(f"Archive restore: {result.get('reason', 'no archive store')}")
        return 1 if result.get("reason") else 0
    print(f"Restored {result.get('restored', 0)} archived message(s) "
          f"from {result.get('archive_path')}.")


def _cmd_archive_search(db, args):
    query = getattr(args, "query", "")
    if not query:
        print("No search query given.")
        return 1
    result = db.search_archive_messages(query, limit=getattr(args, "limit", 20))
    path = result.get("archive_path")
    if result.get("reason") == "no_archive":
        print(f"No archive store at {path} — nothing archived yet.")
        return 0
    rows = result.get("results", [])
    if not rows:
        print(f"No matches in archive{'' if result.get('reason') == 'no_archive' else f' ({path})'}.")
        return 0
    print(f"{len(rows)} result(s) in ARCHIVE ({path}):")
    for r in rows:
        ts = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["timestamp"])) if r.get("timestamp") else "?"
        print(f"  [ARCHIVE {r['period']}] {ts}  {r['session_id']}  {r['role']}  "
              f"{(r.get('snippet') or '')[:80]}")
    print("  (these rows are in the archive, not the working store)")
    return 0


def _cmd_archive_status(db, args):
    st = db.archive_status()
    if not st.get("exists"):
        print(f"No archive store at {st.get('archive_path')}.")
        return 0
    print(f"Archive store: {st.get('archive_path')}")
    print(f"  size: {_mb(st.get('total_bytes'))} total "
          f"(index {_mb(st.get('size_bytes'))}, blocks {_mb(st.get('blocks_bytes'))}); "
          f"archived messages: {st.get('archived_messages')}")
    for p in st.get("periods", []):
        print(f"  period {p['period']}: {p['message_count']} messages, "
              f"archived {time.strftime('%Y-%m-%d', time.localtime(p['archived_at']))}")
    if st.get("journal"):
        print("  journal (recent):")
        for j in st["journal"][:10]:
            print(f"    {time.strftime('%Y-%m-%d %H:%M', time.localtime(j['ran_at']))} "
                  f"{j['action']:<8} {j['message_count']} msg  "
                  f"live {_mb(j.get('live_before_bytes'))}->{_mb(j.get('live_after_bytes'))}")
    return 0


def _cmd_archive_maintenance(db, args):
    """Monthly maintenance: archive rows past retention (non-destructive), then report
    how many rows went to the archive and how much space was reclaimed. `--apply`
    performs the move; without it, reports what would happen."""
    apply = bool(getattr(args, "apply", False))
    if apply:
        report = db.archive_messages_to_store(older_than_s=_parse_days(args) * 86400)
        print(f"Monthly retention maintenance: archived "
              f"{report.get('archived', 0)} message(s) older than {_parse_days(args)} days "
              f"into {report.get('archive_path')} (period {report.get('period')}).")
        before = report.get("live_before_bytes")
        after = report.get("live_after_bytes")
        if before is not None and after is not None:
            print(f"  working store: {_mb(before)} -> {_mb(after)} "
                  f"({_mb(before - after)} freed); archive now {_mb(report.get('archive_bytes'))}.")
        return 0
    report = db.archive_messages_to_store(older_than_s=_parse_days(args) * 86400, dry_run=True)
    print(f"Monthly retention maintenance (dry run): {report.get('candidates', 0)} message(s) "
          f"would be archived (older than {_parse_days(args)} days). "
          f"Re-run with --apply to move them.")
    return 0
