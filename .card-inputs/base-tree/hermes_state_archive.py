"""Message retention archive for SessionDB.

Owner policy (2026-12-08): conversation history is kept for at most 60 days in the
working store. Rows older than the cutoff are MOVED into a separate archive store
beside the profile (never deleted without trace) and are restorable with one
command. The working FTS index drops archived rows automatically (its
external-content triggers fire on DELETE), so hot search stays exactly the indexed
live set; archive search is a separate read against the archive store and
explicitly marks results as archival.

Storage shape (``<profile>/messages-archive/``)::

    archive.db              index + journal + archive FTS (no full row payload)
    blocks/<period>.jsonl.gz one gzip member per archived batch (concatenated
                            members of one period form that period's block)

The message payload lives only in the compressed per-period block, so the archive
costs compressed bytes rather than a second full copy of the table rows. Each row
carries a ``row_sha256`` over the exact working-store column set, which is how a
restore proves the set is byte-identical (count + hash) instead of assumed.

``archive.db`` keeps just enough to find, count and journal the rows: id, session,
role, timestamp, tool_name, period, block file and the row hash, plus an FTS5 index
over the archived text so ``archive-search`` answers from the archive itself.

Design notes
------------
* The archive is per-profile: ``<hermes-db-parent>/messages-archive/``.
* Periods are monthly UTC blocks, so an operator restores one month or everything.
* A restore recreates a placeholder ``sessions`` row when the parent session has
  since been pruned (messages are archived at 60 days, sessions at 90), so the
  history stays recoverable instead of failing a foreign-key check.
* Archiving then reclaims space: SQLite never shrinks on its own (and this store is
  not ``auto_vacuum``), so the delete is followed by a checkpoint + VACUUM. That is
  the whole point of the exercise for the disk-wear mission.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import sqlite3
import time
from pathlib import Path

logger = __import__("logging").getLogger("hermes_state")

# Default retention: 60 days.
RETENTION_DAYS_DEFAULT = 60
_SECONDS_PER_DAY = 86400
_BLOCK_VERSION = 1

# The working `messages` columns, in schema order, mirrored into the archive so a
# restore is verbatim (id included). Kept literal to match hermes_state_common.
_MESSAGES_COLUMNS = (
    "id", "session_id", "role", "content", "tool_call_id", "tool_calls", "tool_name",
    "effect_disposition", "timestamp", "token_count", "finish_reason", "reasoning",
    "reasoning_content", "reasoning_details", "codex_reasoning_items", "codex_message_items",
    "platform_message_id", "observed", "_compressed_summary", "active", "compacted",
    "api_content", "display_kind", "display_metadata", "display_identity", "display_order",
    "message_uid", "absorbed_message_uids", "tool_call_uids", "tool_call_uid",
)
_COLUMNS_SQL = ", ".join(_MESSAGES_COLUMNS)
_PLACEHOLDERS = ", ".join("?" * len(_MESSAGES_COLUMNS))
# Columns whose working-store type is BLOB; they travel base64-wrapped through JSON.
_BLOB_COLUMNS = frozenset({"display_identity"})


def default_archive_dir(home: Path) -> Path:
    """The per-profile archive directory (never created by a pure read)."""
    return Path(home) / "messages-archive"


def _period_for(timestamp: float) -> str:
    """Monthly archive block label, e.g. ``2026-12`` (UTC)."""
    import datetime
    return datetime.datetime.fromtimestamp(timestamp, tz=datetime.UTC).strftime("%Y-%m")


def _canonical_row_sha256(row) -> str:
    """Stable hash over a full message row in `_MESSAGES_COLUMNS` order (BLOB-safe)."""
    h = hashlib.sha256()
    for col in _MESSAGES_COLUMNS:
        value = row[col]
        if isinstance(value, bytes):
            h.update(len(value).to_bytes(8, "big"))
            h.update(value)
        else:
            payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            h.update(payload)
    return h.hexdigest()


def _encode_value(col: str, value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"__b64__": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, str) and col in _BLOB_COLUMNS:
        return {"__b64__": base64.b64encode(value.encode("utf-8")).decode("ascii")}
    return value


def _decode_value(value):
    if isinstance(value, dict) and "__b64__" in value:
        return base64.b64decode(value["__b64__"])
    return value


def _archive_schema_sql() -> str:
    """DDL for the sidecar archive index (metadata + periods + journal + FTS)."""
    return """
    CREATE TABLE IF NOT EXISTS archived_messages (
        id INTEGER PRIMARY KEY,
        session_id TEXT NOT NULL,
        role TEXT NOT NULL,
        timestamp REAL NOT NULL,
        tool_name TEXT,
        period TEXT NOT NULL,
        block TEXT NOT NULL,
        row_sha256 TEXT NOT NULL,
        archived_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS archived_messages_period ON archived_messages(period, id);
    CREATE TABLE IF NOT EXISTS archive_periods (
        period TEXT PRIMARY KEY,
        archived_at REAL NOT NULL,
        message_count INTEGER NOT NULL,
        cutoff REAL NOT NULL,
        block TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS archive_journal (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ran_at REAL NOT NULL,
        period TEXT,
        action TEXT NOT NULL,
        message_count INTEGER NOT NULL,
        live_before_bytes INTEGER,
        live_after_bytes INTEGER,
        archive_bytes INTEGER,
        detail TEXT
    );
    CREATE VIRTUAL TABLE IF NOT EXISTS archived_messages_fts USING fts5(
        content, tool_name, tool_calls
    );
    """


class SessionRetentionArchiveMixin:
    """Archiving/restore/search of >60-day message history into the sidecar store."""

    def _archive_home(self) -> Path:
        """The profile home that owns this SessionDB (state.db's parent)."""
        return Path(self.db_path).parent

    @staticmethod
    def archive_db_path(home) -> Path:
        return default_archive_dir(home) / "archive.db"

    @staticmethod
    def _open_archive(path: Path) -> sqlite3.Connection:
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(path))
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        return con

    @staticmethod
    def _ensure_archive_schema(con: sqlite3.Connection) -> None:
        con.executescript(_archive_schema_sql())
        con.commit()

    # ── compressed block I/O ───────────────────────────────────────────────

    @staticmethod
    def _block_path(archive_path: Path, period: str) -> Path:
        return archive_path.parent / "blocks" / f"{period}.jsonl.gz"

    @classmethod
    def _append_block(cls, archive_path: Path, period: str, home: Path, rows) -> str:
        """Append one gzip member with *rows* to the period block; returns the block name.

        Concatenated gzip members are legal and read transparently by ``gzip.open``,
        so a monthly append never rewrites (and recompresses) the whole block.
        """
        block = cls._block_path(archive_path, period)
        block.parent.mkdir(parents=True, exist_ok=True)
        header = {
            "v": _BLOCK_VERSION, "period": period, "profile": home.name,
            "columns": list(_MESSAGES_COLUMNS), "written_at": time.time(),
        }
        with gzip.open(block, "at", encoding="utf-8") as fh:
            fh.write(json.dumps(header, ensure_ascii=False) + "\n")
            for row in rows:
                fh.write(json.dumps([_encode_value(c, row[c]) for c in _MESSAGES_COLUMNS],
                                    ensure_ascii=False) + "\n")
        return block.name

    @classmethod
    def _read_block(cls, archive_path: Path, block_name: str):
        """Yield ``(id, values_dict)`` from a compressed block, skipping headers."""
        block = archive_path.parent / "blocks" / block_name
        if not block.exists():
            return
        with gzip.open(block, "rt", encoding="utf-8") as fh:
            columns = list(_MESSAGES_COLUMNS)
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if isinstance(obj, dict):  # block header
                    columns = obj.get("columns") or columns
                    continue
                values = [_decode_value(v) for v in obj]
                row = dict(zip(columns, values))
                yield row["id"], row

    @classmethod
    def _rewrite_block_without(cls, archive_path: Path, period: str, keep_ids: set) -> int:
        """Rewrite a period block keeping only rows whose id is in *keep_ids*.

        Returns the number of rows left. The block is deleted when nothing remains.
        """
        block = cls._block_path(archive_path, period)
        if not block.exists():
            return 0
        remaining = [(mid, row) for mid, row in cls._read_block(archive_path, block.name)]
        remaining = [(mid, row) for mid, row in remaining if mid in keep_ids]
        if not remaining:
            block.unlink()
            return 0
        tmp = block.with_suffix(".jsonl.gz.tmp")
        header = {"v": _BLOCK_VERSION, "period": period,
                  "columns": list(_MESSAGES_COLUMNS), "written_at": time.time()}
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            fh.write(json.dumps(header, ensure_ascii=False) + "\n")
            for _mid, row in remaining:
                fh.write(json.dumps([_encode_value(c, row[c]) for c in _MESSAGES_COLUMNS],
                                    ensure_ascii=False) + "\n")
        tmp.replace(block)
        return len(remaining)

    # ── archive ────────────────────────────────────────────────────────────

    def archive_messages_to_store(self, *, older_than_s: int | None = None,
                                 dry_run: bool = False, vacuum: bool = True) -> dict:
        """Move working-store message rows older than the cutoff into the archive.

        Returns a report: counts, period, sizes before/after (bytes). ``dry_run``
        writes nothing. ``vacuum`` reclaims the freed pages afterwards (SQLite does
        not shrink on delete), which is where the disk win comes from.
        """
        if older_than_s is None:
            older_than_s = RETENTION_DAYS_DEFAULT * _SECONDS_PER_DAY
        cutoff = time.time() - older_than_s
        archive_path = self.archive_db_path(self._archive_home())
        period = _period_for(cutoff)

        live_before = self.logical_size_bytes() or 0
        with self._read_ctx() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS_SQL} FROM messages WHERE timestamp < ? ORDER BY id",
                (cutoff,),
            ).fetchall()

        if dry_run:
            return {
                "dry_run": True, "candidates": len(rows), "archived": 0,
                "cutoff": cutoff, "period": period,
                "live_before_bytes": live_before, "archive_path": str(archive_path),
            }

        if rows:
            block_name = self._append_block(archive_path, period, self._archive_home(), rows)
            acon = self._open_archive(archive_path)
            try:
                self._ensure_archive_schema(acon)
                now = time.time()
                for row in rows:
                    acon.execute(
                        "INSERT OR REPLACE INTO archived_messages "
                        "(id, session_id, role, timestamp, tool_name, period, block, row_sha256, archived_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (row["id"], row["session_id"], row["role"], row["timestamp"], row["tool_name"],
                         period, block_name, _canonical_row_sha256(row), now),
                    )
                    acon.execute(
                        "INSERT OR REPLACE INTO archived_messages_fts (rowid, content, tool_name, tool_calls) "
                        "VALUES (?, ?, ?, ?)",
                        (row["id"], row["content"], row["tool_name"], row["tool_calls"]),
                    )
                acon.execute(
                    "INSERT INTO archive_periods (period, archived_at, message_count, cutoff, block) "
                    "VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(period) DO UPDATE SET "
                    "message_count = (SELECT COUNT(*) FROM archived_messages WHERE period = excluded.period), "
                    "archived_at = excluded.archived_at, cutoff = excluded.cutoff, block = excluded.block",
                    (period, now, len(rows), cutoff, block_name),
                )
                acon.commit()
            finally:
                acon.close()

        if rows:
            with self._lock:
                self._conn.execute("BEGIN IMMEDIATE")
                try:
                    self._conn.executemany("DELETE FROM messages WHERE id = ?", ((r["id"],) for r in rows))
                    self._conn.commit()
                except BaseException:
                    self._conn.rollback()
                    raise

        vacuumed = False
        if rows and vacuum:
            # Reclaim the freed pages: a delete alone leaves the file (and the WAL)
            # exactly the size it was, which would make the retention change a no-op
            # for the disk-wear mission.
            try:
                self.vacuum()
                vacuumed = True
            except Exception as exc:
                logger.warning("VACUUM after message archive failed: %s", exc)

        live_after = self.logical_size_bytes() or 0
        if not archive_path.exists():
            # Nothing was archived and no archive store exists: do not create one just to
            # log an empty pass (archiving is opt-in by data, not by invocation).
            return {
                "dry_run": False, "archived": 0, "period": period,
                "live_before_bytes": live_before, "live_after_bytes": live_after,
                "archive_bytes": 0, "archive_path": str(archive_path), "vacuumed": False,
            }
        archive_bytes = archive_path.stat().st_size

        acon = self._open_archive(archive_path)
        try:
            self._ensure_archive_schema(acon)
            acon.execute(
                "INSERT INTO archive_journal (ran_at, period, action, message_count, "
                "live_before_bytes, live_after_bytes, archive_bytes, detail) "
                "VALUES (?, ?, 'archive', ?, ?, ?, ?, ?)",
                (time.time(), period, len(rows), live_before, live_after, archive_bytes,
                 "vacuum" if vacuumed else "no-vacuum"),
            )
            acon.commit()
        finally:
            acon.close()

        return {
            "dry_run": False, "archived": len(rows), "period": period,
            "live_before_bytes": live_before, "live_after_bytes": live_after,
            "archive_bytes": archive_bytes, "archive_path": str(archive_path),
            "vacuumed": vacuumed,
        }

    # ── restore ───────────────────────────────────────────────────────────

    def restore_archive_messages(self, *, period: str | None = None,
                                 all_periods: bool = False) -> dict:
        """Restore archived rows back into the working store (rollback) and verify.

        With ``period`` restore one monthly block; with ``all_periods`` every block.
        Restored rows are re-inserted verbatim and re-hashed; a mismatch aborts the
        whole restore (nothing is removed from the archive in that case).
        """
        archive_path = self.archive_db_path(self._archive_home())
        if not archive_path.exists():
            return {"ok": False, "reason": f"no archive store at {archive_path}", "restored": 0}
        acon = sqlite3.connect(str(archive_path))
        try:
            self._ensure_archive_schema(acon)
            if all_periods:
                meta = acon.execute(
                    "SELECT id, period, block, row_sha256 FROM archived_messages ORDER BY id"
                ).fetchall()
                blocks = sorted({r[2] for r in meta})
            else:
                meta = acon.execute(
                    "SELECT id, period, block, row_sha256 FROM archived_messages "
                    "WHERE period = ? ORDER BY id", (period,)
                ).fetchall()
                blocks = sorted({r[2] for r in meta})
            if not meta:
                return {"ok": True, "restored": 0, "archive_path": str(archive_path),
                        "reason": "empty"}
            want_sha = {r[0]: r[3] for r in meta}
            by_id = {}
            for block in blocks:
                for mid, row in self._read_block(archive_path, block):
                    if mid in want_sha:
                        by_id[mid] = row
            missing = [mid for mid in want_sha if mid not in by_id]
            if missing:
                return {"ok": False, "restored": 0, "archive_path": str(archive_path),
                        "reason": f"{len(missing)} archived row(s) missing from block payload "
                                  f"(ids {missing[:5]})"}

            restored = 0
            with self._lock:
                self._conn.execute("BEGIN IMMEDIATE")
                try:
                    for mid, row in by_id.items():
                        if _canonical_row_sha256(row) != want_sha[mid]:
                            raise RuntimeError(f"row {mid} hash mismatch: archive payload is not "
                                               f"byte-identical to what was archived")
                        self._ensure_session_row(row["session_id"])
                        self._conn.execute(
                            f"INSERT OR IGNORE INTO messages ({_COLUMNS_SQL}) VALUES ({_PLACEHOLDERS})",
                            tuple(row[c] for c in _MESSAGES_COLUMNS),
                        )
                        # AFTER-INSERT triggers mint message_uid and display_order for a NULL
                        # binding. A row archived from an older build carries the exact NULLs
                        # that build wrote, so re-apply the archived values (an UPDATE of these
                        # two columns fires no trigger) to keep the restored row byte-identical.
                        self._conn.execute(
                            "UPDATE messages SET message_uid = ?, display_order = ?, display_identity = ? "
                            "WHERE id = ?",
                            (row["message_uid"], row["display_order"], row["display_identity"], mid),
                        )
                        restored += 1
                    self._conn.commit()
                except BaseException:
                    self._conn.rollback()
                    raise

            periods = sorted({r[1] for r in meta})
            for per in periods:
                keep = {r[0] for r in acon.execute(
                    "SELECT id FROM archived_messages WHERE period = ?", (per,))} - set(by_id)
                left = self._rewrite_block_without(archive_path, per, keep)
                if left == 0:
                    acon.execute("DELETE FROM archive_periods WHERE period = ?", (per,))
                else:
                    acon.execute("UPDATE archive_periods SET message_count = ? WHERE period = ?", (left, per))
            acon.executemany("DELETE FROM archived_messages WHERE id = ?", ((mid,) for mid in by_id))
            acon.executemany("DELETE FROM archived_messages_fts WHERE rowid = ?", ((mid,) for mid in by_id))
            acon.commit()
            acon.execute(
                "INSERT INTO archive_journal (ran_at, period, action, message_count, detail) "
                "VALUES (?, ?, 'restore', ?, ?)",
                (time.time(), period if period else "*", restored, f"{len(periods)} block(s)"),
            )
            acon.commit()
        finally:
            acon.close()
        return {"ok": True, "restored": restored, "archive_path": str(archive_path),
                "periods": periods}

    def _ensure_session_row(self, session_id: str) -> None:
        """Insert a placeholder session row when the parent was pruned after archiving.

        Messages are archived at 60 days but sessions are pruned at 90; by the time an
        operator rolls the archive back the parent row may be gone. Without this a
        foreign-key check turns a recoverable archive into a dead one.
        """
        exists = self._conn.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if exists:
            return
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(sessions)").fetchall()}
        values = {"id": session_id, "source": "archive-restore", "started_at": time.time()}
        if "hidden" in cols:
            values["hidden"] = 1
        if "title" in cols:
            # `sessions.title` sits under a partial UNIQUE index (idx_sessions_title_unique,
            # WHERE title IS NOT NULL). A fixed label would make the SECOND placeholder for a
            # different pruned session collide on that index: INSERT OR IGNORE swallows it, the
            # session row is never created, and the restore then dies with
            # `FOREIGN KEY constraint failed`. session_id is the primary key, so embedding it
            # keeps every placeholder distinct while staying human-readable for an operator.
            values["title"] = f"Restored from message archive ({session_id})"
        names = ", ".join(values)
        marks = ", ".join("?" * len(values))
        self._conn.execute(f"INSERT OR IGNORE INTO sessions ({names}) VALUES ({marks})",
                           tuple(values.values()))

    # ── archive search ────────────────────────────────────────────────────

    def search_archive_messages(self, query: str, *, limit: int = 20) -> dict:
        """Full-text search over the archive store. Results carry an ``archived`` flag
        and the store path so they cannot be mistaken for live history."""
        archive_path = self.archive_db_path(self._archive_home())
        if not archive_path.exists():
            return {"archived": True, "results": [], "archive_path": str(archive_path),
                    "query": query, "reason": "no_archive"}
        acon = sqlite3.connect(str(archive_path))
        try:
            self._ensure_archive_schema(acon)
            try:
                rows = acon.execute(
                    "SELECT m.id, m.session_id, m.role, m.timestamp, m.tool_name, m.period, m.row_sha256, "
                    "snippet(archived_messages_fts, 0, '[', ']', '…', 32) AS snippet "
                    "FROM archived_messages_fts "
                    "JOIN archived_messages m ON m.id = archived_messages_fts.rowid "
                    "WHERE archived_messages_fts MATCH ? ORDER BY m.timestamp DESC LIMIT ?",
                    (query, int(limit)),
                ).fetchall()
            except sqlite3.OperationalError:
                # FTS5 unavailable or the query syntax is rejected: fall back to a LIKE scan
                # so archive search still answers (functionality not silently reduced).
                like = f"%{query}%"
                rows = acon.execute(
                    "SELECT m.id, m.session_id, m.role, m.timestamp, m.tool_name, m.period, m.row_sha256, "
                    "substr(f.content, 1, 120) AS snippet "
                    "FROM archived_messages_fts f JOIN archived_messages m ON m.id = f.rowid "
                    "WHERE f.content LIKE ? OR f.tool_name LIKE ? "
                    "ORDER BY m.timestamp DESC LIMIT ?",
                    (like, like, int(limit)),
                ).fetchall()
        finally:
            acon.close()
        results = [
            {
                "id": r[0], "session_id": r[1], "role": r[2], "timestamp": r[3],
                "tool_name": r[4], "period": r[5], "row_sha256": r[6], "snippet": r[7],
                "archived": True, "archive_path": str(archive_path),
            }
            for r in rows
        ]
        return {"archived": True, "results": results, "archive_path": str(archive_path), "query": query}

    def search_archive_matches_count(self, query: str) -> int:
        """Count archive rows matching ``query``, for the LIVE search path.

        The live store's FTS no longer contains archived rows, so a live search on a phrase
        that only lives in the archive would silently return nothing. The live search surface
        calls this to tell the user that some matches only exist in the archive. Best-effort
        and fail-open: no archive store or an FTS error yields 0 (the live path must never
        break or leak on an unreadable archive — it only annotates its own answer)."""
        archive_path = self.archive_db_path(self._archive_home())
        if not archive_path.exists():
            return 0
        try:
            acon = sqlite3.connect(str(archive_path))
            try:
                self._ensure_archive_schema(acon)
                try:
                    count = acon.execute(
                        "SELECT COUNT(*) FROM archived_messages_fts WHERE archived_messages_fts MATCH ?",
                        (query,),
                    ).fetchone()[0]
                except sqlite3.OperationalError:
                    # FTS5 unavailable or rejected syntax: fall back to a LIKE scan so the
                    # live path still reports archive hits, matching archive search's fallback.
                    like = f"%{query}%"
                    count = acon.execute(
                        "SELECT COUNT(*) FROM archived_messages_fts "
                        "WHERE content LIKE ? OR tool_name LIKE ?",
                        (like, like),
                    ).fetchone()[0]
            finally:
                acon.close()
            return int(count or 0)
        except Exception:  # health: allow BLE001 -- best-effort annotation; never fault the live search on a broken archive
            return 0

    # ── status / journal ──────────────────────────────────────────────────

    def archive_status(self) -> dict:
        """Size/count summary of the archive store and the recent journal."""
        archive_path = self.archive_db_path(self._archive_home())
        if not archive_path.exists():
            return {"archive_path": str(archive_path), "exists": False, "archived_messages": 0,
                    "periods": [], "journal": [], "blocks_bytes": 0}
        acon = sqlite3.connect(str(archive_path))
        try:
            self._ensure_archive_schema(acon)
            _cols = ("period", "archived_at", "message_count", "cutoff", "block")
            periods = [
                dict(zip(_cols, r)) for r in acon.execute(
                    f"SELECT {', '.join(_cols)} FROM archive_periods ORDER BY period"
                ).fetchall()
            ]
            _jcols = ("id", "ran_at", "period", "action", "message_count", "live_before_bytes",
                      "live_after_bytes", "archive_bytes", "detail")
            journal = [
                dict(zip(_jcols, r)) for r in acon.execute(
                    f"SELECT {', '.join(_jcols)} FROM archive_journal ORDER BY id DESC LIMIT 50"
                ).fetchall()
            ]
            total = acon.execute("SELECT COUNT(*) FROM archived_messages").fetchone()[0]
        finally:
            acon.close()
        blocks_dir = archive_path.parent / "blocks"
        blocks_bytes = sum(p.stat().st_size for p in blocks_dir.glob("*.gz")) if blocks_dir.exists() else 0
        return {"archive_path": str(archive_path), "exists": True, "archived_messages": total,
                "periods": periods, "journal": journal, "size_bytes": archive_path.stat().st_size,
                "blocks_bytes": blocks_bytes,
                "total_bytes": archive_path.stat().st_size + blocks_bytes}
