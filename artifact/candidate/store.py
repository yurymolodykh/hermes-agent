"""UpGreat Memory canonical store — the SINGLE writer API for ``memory.db`` (E5).

Writer contract (план улучшения памяти, §2.1/§3 E5, карточка t_17c2f60d):
  1. Every write to ``memory.db`` goes through ``MemoryStore`` — the live
     provider (``provider.py``), the nightly gardener promoter
     (``scripts/memory_gardener/proposals.py promote --auto``), the dedup cron,
     the reindexer and the operator console. No caller opens raw ``sqlite3``
     for writes; read-only probes may use ``mode=ro`` URIs.
  2. Cross-process concurrency is serialized by the documented shared lock:
     SQLite WAL write-lock + ``PRAGMA busy_timeout=5000`` set on every
     connection here. A second writer waits up to 5 s instead of failing with
     ``database is locked``; within one process an ``RLock`` per DB path
     serializes threads.
  3. WAL growth is bounded: ``PRAGMA journal_size_limit=_WAL_SIZE_LIMIT_BYTES``
     (32 MiB, equal to ``ops-wal-truncate`` DEFAULT_LIMIT) truncates the
     ``-wal`` file back at each checkpoint that exceeds the limit.
  4. Maintenance checkpoints: the nightly contour and the operator console call
     ``wal_checkpoint("TRUNCATE")`` (``memory_operator.py wal-truncate``) so the
     ``-wal`` file returns to ~0 after a burst; ``status`` runs PASSIVE.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from policy import MemoryPolicy, RejectedMemory


_SCHEMA_VERSION = 6
# E5 WAL cap: the -wal file is truncated back to this size at checkpoint time.
# 32 MiB — equal to ops/bin/ops-wal-truncate.py DEFAULT_LIMIT and the platform
# _WAL_SIZE_LIMIT_BYTES, so the hourly ops watchdog and the writer agree.
_WAL_SIZE_LIMIT_BYTES = 33554432
_WAL_CHECKPOINT_MODES = ("PASSIVE", "FULL", "RESTART", "TRUNCATE")
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()
_POLICY = MemoryPolicy()
_ITEM_STATUSES = {"candidate", "confirmed", "superseded", "rejected", "expired", "invalidated"}
# audit_log.memory_id is NOT NULL but has no FK; abstention carries no item, so it
# uses a fixed sentinel. It never collides with a real uuid4 hex id.
_ABSTAINED_ID = "__abstained__"
# Canonical memory_items columns — the export contract. A live DB may carry legacy
# columns written by an abandoned host-local provider variant (owner_profile);
# export emits only these columns and import requires them and ignores extras, so
# legacy-shaped DBs and legacy exports still round-trip without leaking the relic.
_MEMORY_ITEM_COLUMNS = (
    "id", "canonical_text", "kind", "scope", "status", "confidence", "importance",
    "source_session_id", "source_message_id", "source_role", "write_origin",
    "platform", "user_id_hash", "source_content_hash", "valid_from", "valid_to",
    "supersedes_id", "contradiction_group", "retrieval_count", "helpful_count",
    "unhelpful_count", "payload_json", "created_at", "updated_at", "revision",
    "reviewed_by", "reviewed_at", "schema_version", "invalid_at", "invalidated_by",
    "last_recalled_at",
)
_AUDIT_ROLLUP_COLUMNS = ("day", "event", "memory_id", "count")
# Volatile journal events: high-volume retrieval noise that may be rotated into
# ``audit_rollup`` daily counters. Every other event is a status event and is
# kept in ``audit_log`` indefinitely (governance Hermes, plan §2.4 p.4).
_VOLATILE_AUDIT_EVENTS = ("recalled", "recall_abstained")

# "Core" prompt blocks (owner rules / environment) ride in the always-on system
# prompt as editable, hard-limited blocks instead of a frozen per-turn snapshot.
# Each block is a single global-scope confirmed record tagged in payload by
# ``core_block=<name>``. A write longer than ``_CORE_BLOCK_MAX_CHARS`` is REFUSED
# (never truncated) -- the block is a governed resource, not a free-text buffer.
_CORE_BLOCK_MAX_CHARS = 800
_CORE_BLOCK_NAMES = ("owner_rules", "environment")
_CORE_BLOCK_LABELS = {"owner_rules": "Правила владельца", "environment": "Окружение"}


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _model_base(tag: str) -> str:
    """Base name of an embedding-model tag: '' for any spelling of the same model.

    ``onnx:sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2|symmetric-embed-v1``
    and ``paraphrase-multilingual-MiniLM-L12-v2-onnx|symmetric-embed-v1`` both reduce to
    ``paraphrase-multilingual-minilm-l12-v2``.
    """
    name = str(tag or "").split("|")[0].rsplit("/", 1)[-1].lower()
    name = name.removesuffix("-onnx")
    name = name.removeprefix("onnx:")
    return name


def _search_text_of(row: dict) -> str:
    return str(row.get("search_text") or row.get("canonical_text") or "")


def _searchable_item_dicts(store: MemoryStore, rows) -> list[dict[str, Any]]:
    """Turn raw memory_items rows into searchable dicts (adds ``search_text``, drops
    unverifiable core_import rows). Shared by scope-filtered and all-scope queries."""
    result: list[dict[str, Any]] = []
    for raw in rows:
        item = dict(raw)
        try:
            payload = json.loads(item.get("payload_json") or "{}")
        except (TypeError, ValueError):
            payload = {}
        aliases = payload.get("aliases") or []
        if item.get("write_origin") == "core_import":
            source_path = Path(str(payload.get("source_file") or ""))
            expected_hash = str(payload.get("source_file_sha256") or "")
            try:
                source_bytes = source_path.read_bytes()
                source_ok = bool(expected_hash) and hashlib.sha256(source_bytes).hexdigest() == expected_hash
                source_ok = source_ok and item["canonical_text"] in source_bytes.decode("utf-8")
            except (OSError, UnicodeDecodeError):
                source_ok = False
            if not source_ok:
                continue
        if isinstance(aliases, str):
            aliases = [aliases]
        clean_aliases = [str(a).strip() for a in aliases if str(a).strip()]
        item["search_text"] = " ".join([item["canonical_text"], *clean_aliases])
        result.append(item)
    return result


def _parse_timestamp(value: str, *, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a timezone")
    return parsed.astimezone(UTC)


def _normalize_timestamp(value: str, *, field: str) -> str:
    return _parse_timestamp(value, field=field).isoformat()


def _normalize_legacy_timestamp(value: str) -> str:
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


def _validate_string_tree(value: Any, *, field: str) -> None:
    if isinstance(value, str) and value:
        _POLICY.validate(value, kind=field)
    elif isinstance(value, list):
        for child in value:
            _validate_string_tree(child, field=field)
    elif isinstance(value, dict):
        for child in value.values():
            _validate_string_tree(child, field=field)


def _lock_for(path: Path) -> threading.RLock:
    key = str(path.resolve()).lower()
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


class MemoryStore:
    """Profile-local, auditable SQLite storage for governed memory items.

    This class is the single writer API for ``memory.db`` (module docstring
    carries the full E5 writer contract).
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = _lock_for(self.path)
        self._conn = sqlite3.connect(str(self.path), timeout=5, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout=5000")
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
            # E5: bound -wal growth; SQLite truncates the -wal file back to
            # this size whenever a checkpoint runs while it is larger.
            self._conn.execute(f"PRAGMA journal_size_limit={_WAL_SIZE_LIMIT_BYTES}")
        except sqlite3.DatabaseError:
            self._conn.execute("PRAGMA journal_mode=DELETE")
        self._migrate()

    def _migrate(self) -> None:
        with self._lock, self._conn:
            version = self._conn.execute("PRAGMA user_version").fetchone()[0]
            if version > _SCHEMA_VERSION:
                raise RuntimeError(f"unsupported memory schema {version}")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS memory_items (
                    id TEXT PRIMARY KEY,
                    canonical_text TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('candidate','confirmed','superseded','rejected','expired','invalidated')),
                    confidence REAL NOT NULL CHECK(confidence >= 0 AND confidence <= 1),
                    importance REAL NOT NULL CHECK(importance >= 0 AND importance <= 1),
                    source_session_id TEXT,
                    source_message_id TEXT,
                    source_role TEXT,
                    write_origin TEXT,
                    platform TEXT,
                    user_id_hash TEXT,
                    source_content_hash TEXT NOT NULL,
                    valid_from TEXT NOT NULL,
                    valid_to TEXT,
                    supersedes_id TEXT,
                    contradiction_group TEXT,
                    retrieval_count INTEGER NOT NULL DEFAULT 0,
                    helpful_count INTEGER NOT NULL DEFAULT 0,
                    unhelpful_count INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_memory_recall
                  ON memory_items(scope, status, valid_to);
                CREATE TABLE IF NOT EXISTS memory_embeddings (
                    memory_id TEXT PRIMARY KEY REFERENCES memory_items(id) ON DELETE CASCADE,
                    model TEXT NOT NULL,
                    vector_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_log (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    memory_id TEXT NOT NULL,
                    event TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    reason TEXT,
                    at TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS audit_rollup (
                    day TEXT NOT NULL,
                    event TEXT NOT NULL,
                    memory_id TEXT NOT NULL,
                    count INTEGER NOT NULL CHECK(count > 0),
                    PRIMARY KEY (day, event, memory_id)
                );
                """
            )
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(memory_items)")}
            additions = {
                "revision": "INTEGER NOT NULL DEFAULT 1",
                "reviewed_by": "TEXT",
                "reviewed_at": "TEXT",
                # v6: recall timestamp separated from updated_at (plan E3/P3).
                # ``updated_at`` means "the fact changed"; ``last_recalled_at``
                # means "the record was issued by retrieval". NULL = never recalled.
                "last_recalled_at": "TEXT",
                # The default must track _SCHEMA_VERSION: a stale literal left the
                # rows written after migration below the version import_jsonl
                # requires, breaking export→restore. add() stamps explicitly too.
                "schema_version": f"INTEGER NOT NULL DEFAULT {_SCHEMA_VERSION}",
            }
            for name, declaration in additions.items():
                if name not in columns:
                    self._conn.execute(f"ALTER TABLE memory_items ADD COLUMN {name} {declaration}")
            if version < 3:
                timestamp_fields = ("valid_from", "valid_to", "created_at", "updated_at", "reviewed_at")
                rows = self._conn.execute(
                    f"SELECT id,{','.join(timestamp_fields)} FROM memory_items"
                ).fetchall()
                for row in rows:
                    normalized = [
                        _normalize_legacy_timestamp(row[field]) if row[field] is not None else None
                        for field in timestamp_fields
                    ]
                    self._conn.execute(
                        f"UPDATE memory_items SET {','.join(field + '=?' for field in timestamp_fields)}, schema_version=? WHERE id=?",
                        (*normalized, _SCHEMA_VERSION, row["id"]),
                    )
            if version < 4:
                audits = self._conn.execute("SELECT seq,at FROM audit_log").fetchall()
                for audit in audits:
                    self._conn.execute(
                        "UPDATE audit_log SET at=? WHERE seq=?",
                        (_normalize_legacy_timestamp(audit["at"]), audit["seq"]),
                    )
                self._conn.execute("UPDATE memory_items SET schema_version=?", (_SCHEMA_VERSION,))
            if version < 5:
                # v5: add invalidation fields and widen the status CHECK to allow
                # 'invalidated'. SQLite cannot ALTER a CHECK, so an existing table
                # carrying the legacy CHECK is rebuilt in place, preserving data.
                cols = {row[1] for row in self._conn.execute("PRAGMA table_info(memory_items)")}
                for name, decl in (("invalid_at", "TEXT"), ("invalidated_by", "TEXT")):
                    if name not in cols:
                        self._conn.execute(f"ALTER TABLE memory_items ADD COLUMN {name} {decl}")
                sql = self._conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='memory_items'"
                ).fetchone()["sql"]
                if "invalidated" not in sql:
                    self._conn.executescript(
                        f"""
                        ALTER TABLE memory_items RENAME TO memory_items__v5;
                        CREATE TABLE memory_items (
                            id TEXT PRIMARY KEY,
                            canonical_text TEXT NOT NULL,
                            kind TEXT NOT NULL,
                            scope TEXT NOT NULL,
                            status TEXT NOT NULL CHECK(status IN ('candidate','confirmed','superseded','rejected','expired','invalidated')),
                            confidence REAL NOT NULL CHECK(confidence >= 0 AND confidence <= 1),
                            importance REAL NOT NULL CHECK(importance >= 0 AND importance <= 1),
                            source_session_id TEXT,
                            source_message_id TEXT,
                            source_role TEXT,
                            write_origin TEXT,
                            platform TEXT,
                            user_id_hash TEXT,
                            source_content_hash TEXT NOT NULL,
                            valid_from TEXT NOT NULL,
                            valid_to TEXT,
                            supersedes_id TEXT,
                            contradiction_group TEXT,
                            retrieval_count INTEGER NOT NULL DEFAULT 0,
                            helpful_count INTEGER NOT NULL DEFAULT 0,
                            unhelpful_count INTEGER NOT NULL DEFAULT 0,
                            payload_json TEXT NOT NULL DEFAULT '{{}}',
                            created_at TEXT NOT NULL,
                            updated_at TEXT NOT NULL,
                            revision INTEGER NOT NULL DEFAULT 1,
                            reviewed_by TEXT,
                            reviewed_at TEXT,
                            schema_version INTEGER NOT NULL DEFAULT {_SCHEMA_VERSION},
                            invalid_at TEXT,
                            invalidated_by TEXT
                        );
                        INSERT INTO memory_items SELECT * FROM memory_items__v5;
                        DROP TABLE memory_items__v5;
                        """
                    )
                self._conn.execute("UPDATE memory_items SET schema_version=?", (_SCHEMA_VERSION,))
            if version < 6:
                # v6: split recall telemetry from fact-change time. The column is
                # added by the additive loop above; here backfill it from the
                # journal — the last ``recalled`` event per item is its true last
                # issuance time (retrieval_count bumps were journaled as
                # ``recalled`` events since the journal existed). Items with no
                # recalled event keep NULL = "never recalled".
                self._conn.execute(
                    """UPDATE memory_items
                          SET last_recalled_at = (
                              SELECT MAX(a.at) FROM audit_log a
                               WHERE a.memory_id = memory_items.id AND a.event = 'recalled')
                        WHERE last_recalled_at IS NULL
                          AND EXISTS (SELECT 1 FROM audit_log a
                                       WHERE a.memory_id = memory_items.id AND a.event = 'recalled')"""
                )

            # Repair rows left by the pre-fix writer: add() used to omit
            # schema_version, so rows created after the v5 migration inherited
            # the stale column DEFAULT (4) and import_jsonl rejected the whole
            # export. Rows that survived the migrations above are on the current
            # schema, so stamping them up is safe and makes old DBs restorable.
            self._conn.execute(
                "UPDATE memory_items SET schema_version=? WHERE schema_version<?",
                (_SCHEMA_VERSION, _SCHEMA_VERSION),
            )

            # Legacy writers could stamp valid_to at second precision inside the
            # creation second, leaving valid_to <= valid_from (a negative-lifetime
            # row). add()/confirm() require valid_to > valid_from, so import_jsonl
            # would reject the whole export. Clamp such rows to valid_from + 1µs:
            # the fact stays expired, the invariant holds, the repair is journaled.
            for row in self._conn.execute(
                "SELECT id, valid_from, valid_to FROM memory_items "
                "WHERE valid_to IS NOT NULL AND valid_from IS NOT NULL"
            ).fetchall():
                try:
                    start = _parse_timestamp(row["valid_from"], field="valid_from")
                    end = _parse_timestamp(row["valid_to"], field="valid_to")
                except ValueError:
                    continue
                if end <= start:
                    self._conn.execute(
                        "UPDATE memory_items SET valid_to=? WHERE id=?",
                        ((start + timedelta(microseconds=1)).isoformat(), row["id"]),
                    )
                    self._audit(row["id"], "repaired", "migration",
                                "valid_to <= valid_from legacy artifact clamped to valid_from+1us")

            # Writers that bypassed add()/confirm() normalization (host-local
            # variants) left non-UTC timestamps (e.g. +03:00); import requires
            # UTC-normalized item timestamps, so normalize every row on open.
            ts_fields = ("valid_from", "valid_to", "created_at", "updated_at", "reviewed_at")
            for row in self._conn.execute(
                f"SELECT id,{','.join(ts_fields)} FROM memory_items"
            ).fetchall():
                normalized = []
                changed = False
                for field in ts_fields:
                    value = row[field]
                    if value is None:
                        normalized.append(None)
                        continue
                    try:
                        fixed = _normalize_legacy_timestamp(value)
                    except ValueError:
                        normalized.append(value)
                        continue
                    changed = changed or fixed != value
                    normalized.append(fixed)
                if changed:
                    self._conn.execute(
                        f"UPDATE memory_items SET {','.join(field + '=?' for field in ts_fields)} WHERE id=?",
                        (*normalized, row["id"]),
                    )

            self._conn.executescript(
                """
                CREATE TRIGGER IF NOT EXISTS confirmed_requires_provenance_insert
                BEFORE INSERT ON memory_items
                WHEN NEW.status='confirmed'
                  AND COALESCE(NEW.source_message_id,'')=''
                  AND COALESCE(NEW.write_origin,'')!='core_import'
                BEGIN SELECT RAISE(ABORT, 'confirmed memory requires provenance locator'); END;
                CREATE TRIGGER IF NOT EXISTS confirmed_requires_provenance_update
                BEFORE UPDATE OF status ON memory_items
                WHEN NEW.status='confirmed'
                  AND COALESCE(NEW.source_message_id,'')=''
                  AND COALESCE(NEW.write_origin,'')!='core_import'
                BEGIN SELECT RAISE(ABORT, 'confirmed memory requires provenance locator'); END;
                """
            )
            self._conn.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def wal_size_bytes(self) -> int:
        """Size of the ``-wal`` sidecar file in bytes (0 when absent)."""
        wal = self.path.with_name(self.path.name + "-wal")
        try:
            return wal.stat().st_size
        except FileNotFoundError:
            return 0

    def wal_checkpoint(self, mode: str = "TRUNCATE") -> dict[str, Any]:
        """Run a WAL checkpoint and report the outcome (E5 maintenance hook).

        Modes: PASSIVE (never blocks, default SQLite behaviour), FULL, RESTART,
        TRUNCATE (additionally truncates ``-wal`` back to
        ``journal_size_limit``). Nightly contour and the operator console use
        TRUNCATE so the ``-wal`` file returns to ~0 after a burst of writes;
        ``status`` uses PASSIVE. Returns ``{"busy", "log_frames",
        "checkpointed_frames", "wal_bytes_before", "wal_bytes_after"}`` —
        ``busy`` is 1 when another reader prevented the checkpoint.
        """
        mode = mode.upper()
        if mode not in _WAL_CHECKPOINT_MODES:
            raise ValueError(f"unknown checkpoint mode {mode!r}")
        with self._lock:
            before = self.wal_size_bytes()
            row = self._conn.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
            return {
                "mode": mode,
                "busy": int(row[0]) if row else 0,
                "log_frames": int(row[1]) if row and row[1] is not None else 0,
                "checkpointed_frames": int(row[2]) if row and row[2] is not None else 0,
                "wal_bytes_before": before,
                "wal_bytes_after": self.wal_size_bytes(),
            }

    @staticmethod
    def parse_timestamp(value: str, *, field: str = "timestamp") -> datetime:
        return _parse_timestamp(value, field=field)

    @staticmethod
    def normalize_timestamp(value: str, *, field: str = "timestamp") -> str:
        return _normalize_timestamp(value, field=field)

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    def _audit(self, memory_id: str, event: str, actor: str, reason: str = "", details: dict | None = None) -> None:
        self._conn.execute(
            "INSERT INTO audit_log(memory_id,event,actor,reason,at,details_json) VALUES(?,?,?,?,?,?)",
            (memory_id, event, actor, reason, _utcnow(), json.dumps(details or {}, ensure_ascii=False, sort_keys=True)),
        )

    def add(
        self,
        canonical_text: str,
        *,
        kind: str = "fact",
        scope: str,
        status: str = "candidate",
        confidence: float = 0.5,
        importance: float = 0.5,
        provenance: dict[str, Any] | None = None,
        valid_from: str | None = None,
        valid_to: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        text = _POLICY.validate(canonical_text, kind=kind)
        provenance = dict(provenance or {})
        payload = dict(payload or {})
        _validate_string_tree(provenance, field="provenance")
        _validate_string_tree(payload, field="payload")
        # A core_import claim is only meaningful when it names a verifiable live source
        # file. Without payload.source_file + source_file_sha256 the record would be
        # silently dropped from _searchable_item_dicts (never found, never vectorised),
        # so it must be refused at the write point instead. Operator-curated writes use
        # write_origin='operator' and need no file source.
        if provenance.get("write_origin") == "core_import" and not (
            payload.get("source_file") and payload.get("source_file_sha256")
        ):
            raise ValueError(
                "core_import requires payload.source_file + source_file_sha256; "
                "use write_origin='operator' for curated writes"
            )
        has_locator = bool(provenance.get("source_message_id")) or provenance.get("write_origin") == "core_import"
        if status == "confirmed" and not has_locator:
            raise ValueError("confirmed memory requires provenance locator")
        now = _utcnow()
        start = _normalize_timestamp(valid_from or now, field="valid_from")
        end = _normalize_timestamp(valid_to, field="valid_to") if valid_to is not None else None
        if end is not None and _parse_timestamp(end, field="valid_to") <= _parse_timestamp(start, field="valid_from"):
            raise ValueError("valid_to must be after valid_from")
        memory_id = uuid.uuid4().hex
        content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        values = (
            memory_id, text, kind, scope, status, float(confidence), float(importance),
            provenance.get("source_session_id"), provenance.get("source_message_id"),
            provenance.get("source_role"), provenance.get("write_origin"), provenance.get("platform"),
            provenance.get("user_id_hash"), content_hash, start, end,
            json.dumps(payload, ensure_ascii=False, sort_keys=True), now, now,
            _SCHEMA_VERSION,
        )
        with self._lock, self._conn:
            duplicate = self._conn.execute(
                "SELECT id FROM memory_items WHERE scope=? AND source_content_hash=? AND status IN ('candidate','confirmed')",
                (scope, content_hash),
            ).fetchone()
            if duplicate:
                return self.get(duplicate["id"])
            self._conn.execute(
                """INSERT INTO memory_items(
                id,canonical_text,kind,scope,status,confidence,importance,
                source_session_id,source_message_id,source_role,write_origin,platform,user_id_hash,
                source_content_hash,valid_from,valid_to,payload_json,created_at,updated_at,schema_version)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                values,
            )
            self._audit(memory_id, "created", provenance.get("write_origin") or "system", details={"status": status})
        return self.get(memory_id)

    def get(self, memory_id: str) -> dict[str, Any]:
        row = self._conn.execute("SELECT * FROM memory_items WHERE id=?", (memory_id,)).fetchone()
        if row is None:
            raise KeyError(memory_id)
        return dict(row)

    def confirm(self, memory_id: str, *, reviewer: str) -> dict[str, Any]:
        with self._lock, self._conn:
            row = self.get(memory_id)
            if row["status"] != "candidate":
                raise ValueError(f"invalid transition {row['status']} -> confirmed")
            if not row.get("source_message_id") and row.get("write_origin") != "core_import":
                raise ValueError("confirmed memory requires provenance locator")
            if row["scope"].endswith(":global") and reviewer == "auto_confirm":
                raise ValueError("auto_confirm cannot confirm profile-global memory")
            if row.get("valid_to") and _parse_timestamp(row["valid_to"], field="candidate valid_to") <= datetime.now(UTC):
                raise ValueError("candidate expired before confirmation")
            now = _utcnow()
            try:
                payload = json.loads(row.get("payload_json") or "{}")
            except (TypeError, ValueError):
                payload = {}
            requested_valid_to = payload.get("requested_valid_to")
            if requested_valid_to is not None:
                requested_valid_to = _normalize_timestamp(requested_valid_to, field="requested_valid_to")
                requested_dt = _parse_timestamp(requested_valid_to, field="requested_valid_to")
                if requested_dt <= datetime.now(UTC):
                    raise ValueError("requested_valid_to must be in the future")
                if requested_dt <= _parse_timestamp(row["valid_from"], field="valid_from"):
                    raise ValueError("requested_valid_to must be after valid_from")
            self._conn.execute(
                "UPDATE memory_items SET status='confirmed', confidence=MAX(confidence,0.9), valid_to=?, reviewed_by=?, reviewed_at=?, updated_at=? WHERE id=?",
                (requested_valid_to, reviewer, now, now, memory_id),
            )
            self._audit(memory_id, "confirmed", reviewer)
        return self.get(memory_id)

    def reject(self, memory_id: str, *, reviewer: str, reason: str) -> dict[str, Any]:
        with self._lock, self._conn:
            row = self.get(memory_id)
            if row["status"] != "candidate":
                raise ValueError(f"invalid transition {row['status']} -> rejected")
            now = _utcnow()
            self._conn.execute(
                "UPDATE memory_items SET status='rejected', reviewed_by=?, reviewed_at=?, updated_at=? WHERE id=?",
                (reviewer, now, now, memory_id),
            )
            self._audit(memory_id, "rejected", reviewer, reason)
        return self.get(memory_id)

    def supersede(self, old_id: str, new_id: str, *, reason: str, actor: str = "user") -> None:
        if old_id == new_id:
            raise ValueError("cannot supersede a memory with itself")
        group = uuid.uuid4().hex
        with self._lock, self._conn:
            old = self.get(old_id); new = self.get(new_id)
            if old["status"] != "confirmed" or new["status"] != "confirmed":
                raise ValueError("invalid transition: supersede requires two confirmed records")
            if old["scope"] != new["scope"]:
                raise ValueError("cannot supersede across scopes")
            self._conn.execute(
                "UPDATE memory_items SET status='superseded', supersedes_id=?, contradiction_group=?, updated_at=? WHERE id=?",
                (new_id, group, _utcnow(), old_id),
            )
            self._conn.execute("UPDATE memory_items SET contradiction_group=?, updated_at=? WHERE id=?", (group, _utcnow(), new_id))
            self._audit(old_id, "superseded", actor, reason, {"by": new_id})
            self._audit(new_id, "supersedes", actor, reason, {"old": old_id})

    def record_retrieval(self, ids: list[str], *, mode: str, scores: dict[str, float] | None = None, actor: str = "prefetch") -> None:
        """Count a real issuance and write one ``recalled`` audit event per issued id.

        ``mode`` is the retrieval reason (hybrid/semantic/lexical) and ``scores`` maps
        each issued id to its score, so the journal shows per-id mode+score without
        reading telemetry back through the vector pipeline. Abstention never reaches
        this method, so it cannot inflate ``retrieval_count``.

        v6: a recall stamps ``last_recalled_at`` and bumps ``retrieval_count`` but
        never touches ``updated_at`` — recall is telemetry, not a fact change, and
        bumping ``updated_at`` starved the revision queue (plan P3).
        """
        if not ids:
            return
        scores = dict(scores or {})
        marks = ",".join("?" for _ in ids)
        with self._lock, self._conn:
            self._conn.execute(
                f"UPDATE memory_items SET last_recalled_at=?, retrieval_count = retrieval_count + 1 WHERE id IN ({marks})",
                (_utcnow(), *ids),
            )
            for memory_id in ids:
                self._audit(
                    memory_id, "recalled", actor,
                    details={"mode": str(mode), "score": float(scores.get(memory_id, 0.0))},
                )

    def record_recall_abstained(self, *, best_score: float, mode: str, actor: str = "prefetch") -> None:
        """Journal an abstention (a prefetch that returned nothing) so a silent memory
        is visibly deliberate rather than just absent. No counter is touched.
        """
        with self._lock, self._conn:
            self._audit(
                _ABSTAINED_ID, "recall_abstained", actor,
                details={"mode": str(mode), "best_score": float(best_score)},
            )

    def record_feedback(self, memory_id: str, *, helpful: bool, reviewer: str = "user") -> None:
        """Record a helpful/unhelpful vote for a previously issued id."""
        column = "helpful_count" if helpful else "unhelpful_count"
        event = "feedback_helpful" if helpful else "feedback_unhelpful"
        with self._lock, self._conn:
            self._conn.execute(
                f"UPDATE memory_items SET {column} = {column} + 1, updated_at=? WHERE id=?",
                (_utcnow(), memory_id),
            )
            self._audit(memory_id, event, reviewer)

    def weekly_unused_retrieval(self, *, since: str) -> dict[str, Any]:
        """Top retrieved and top never-retrieved over the week window, for the digest.

        "Retrieved this week" is authoritative from the journal: one ``recalled`` event
        per issued id, so the top list counts events in ``[since, now]``. "Never retrieved
        this week" is the oldest items (by created_at) with no ``recalled`` event in the
        window — the candidate dead entries that nothing found useful.
        """
        self.expire_due()
        with self._lock, self._conn:
            top_retrieved = [dict(r) for r in self._conn.execute(
                """SELECT m.id, m.canonical_text, m.kind, m.scope, m.helpful_count,
                          m.unhelpful_count, m.updated_at, COUNT(a.memory_id) AS week_retrieved
                   FROM memory_items m
                   JOIN audit_log a ON a.memory_id = m.id AND a.event = 'recalled'
                    AND a.at >= ?
                   GROUP BY m.id
                   ORDER BY week_retrieved DESC, m.updated_at DESC
                   LIMIT 10""",
                (since,),
            )]
            never_retrieved = [dict(r) for r in self._conn.execute(
                """SELECT m.id, m.canonical_text, m.kind, m.scope, m.retrieval_count, m.created_at
                   FROM memory_items m
                   LEFT JOIN audit_log a ON a.memory_id = m.id AND a.event = 'recalled'
                    AND a.at >= ?
                   WHERE a.memory_id IS NULL
                   ORDER BY m.created_at
                   LIMIT 10""",
                (since,),
            )]
        return {"since": since, "top_retrieved": top_retrieved, "never_retrieved": never_retrieved}

    def expire_due(self) -> int:
        now = _utcnow()
        with self._lock, self._conn:
            rows = self._conn.execute(
                "SELECT id FROM memory_items WHERE status IN ('candidate','confirmed') AND valid_to IS NOT NULL AND valid_to<=?",
                (now,),
            ).fetchall()
            for row in rows:
                self._conn.execute("UPDATE memory_items SET status='expired', updated_at=? WHERE id=?", (now, row["id"]))
                self._audit(row["id"], "expired", "system", "valid_to elapsed")
        return len(rows)

    def invalidate(self, memory_id: str, *, reviewer: str, reason: str, locator: str = "") -> dict[str, Any]:
        """Invalidate a confirmed record as outdated: no delete, no destruction.

        Only a confirmed record can be invalidated; the fact is kept with
        ``status='invalidated'``, ``invalid_at`` and ``invalidated_by`` recorded and a
        journal entry. ``reviewer`` should name the actor (e.g. ``"gardener:c1afda6c556d"``),
        and ``reason`` the live-source finding that made it stale.
        """
        if not reason.strip():
            raise ValueError("invalidate requires a reason")
        now = _utcnow()
        with self._lock, self._conn:
            row = self.get(memory_id)
            if row["status"] != "confirmed":
                raise ValueError(f"invalid transition {row['status']} -> invalidated")
            self._conn.execute(
                "UPDATE memory_items SET status='invalidated', invalid_at=?, invalidated_by=?, updated_at=? WHERE id=?",
                (now, reviewer, now, memory_id),
            )
            self._audit(memory_id, "invalidated", reviewer, reason, {"locator": locator})
        return self.get(memory_id)

    def mark_current(self, memory_id: str, *, reviewer: str, reason: str = "") -> dict[str, Any]:
        """Record a biweekly review verdict that the record is still current.

        Bumps ``revision``, nudges ``importance`` up slightly (capped at 1.0) and
        refreshes ``updated_at`` so it will not be re-reviewed for another window.
        """
        now = _utcnow()
        with self._lock, self._conn:
            row = self.get(memory_id)
            if row["status"] != "confirmed":
                raise ValueError(f"mark_current requires a confirmed record, got {row['status']}")
            self._conn.execute(
                "UPDATE memory_items SET importance=MIN(importance+0.05,1.0), revision=revision+1, reviewed_by=?, reviewed_at=?, updated_at=? WHERE id=?",
                (reviewer, now, now, memory_id),
            )
            self._audit(memory_id, "reviewed_current", reviewer, reason)
        return self.get(memory_id)

    def forget(self, memory_id: str, *, actor: str, reason: str) -> dict[str, Any]:
        """Physically delete a record — the E7 governance "right to be forgotten".

        Deliberately irreversible: the ``memory_items`` row and its
        ``memory_embeddings`` vector are removed in one transaction and a
        ``forgotten`` tombstone stays in ``audit_log`` carrying a content
        snapshot (kind/scope/status/created_at and the SHA-256 of the canonical
        text — proof of what was deleted without re-exposing the text). The
        documented procedure is ``export_jsonl`` first: recovery afterwards is
        only possible from that export or a DB backup.

        ``memory_embeddings`` is deleted explicitly, not via ON DELETE CASCADE:
        the writer path does not enable ``PRAGMA foreign_keys``, so the FK
        cascade never fires (E7 finding). Records whose ``supersedes_id``
        pointed at the forgotten row keep a dangling reference — ``import_jsonl``
        already counts those as ``dangling_supersessions`` — and each of them
        gets a ``reference_dangling`` audit mark (the cascade annotation of
        plan §E7).
        """
        if not reason.strip():
            raise ValueError("forget requires a reason")
        with self._lock, self._conn:
            row = self.get(memory_id)
            snapshot = {
                "kind": row["kind"],
                "scope": row["scope"],
                "status": row["status"],
                "created_at": row["created_at"],
                "canonical_text_sha256": hashlib.sha256(row["canonical_text"].encode("utf-8")).hexdigest(),
            }
            dangling = [r["id"] for r in self._conn.execute(
                "SELECT id FROM memory_items WHERE supersedes_id=?", (memory_id,)).fetchall()]
            embeddings_removed = self._conn.execute(
                "DELETE FROM memory_embeddings WHERE memory_id=?", (memory_id,)).rowcount
            self._conn.execute("DELETE FROM memory_items WHERE id=?", (memory_id,))
            self._audit(memory_id, "forgotten", actor, reason, snapshot)
            for ref_id in dangling:
                self._audit(ref_id, "reference_dangling", actor, reason, {"forgotten_id": memory_id})
        return {
            "id": memory_id,
            "forgotten": True,
            "embeddings_removed": embeddings_removed,
            "tombstone": True,
            "dangling_references": dangling,
        }

    def review_old_records(
        self,
        *,
        min_days: int = 14,
        kinds: set[str] | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Selectors/summary for the biweekly "review of old facts" pass.

        Returns the confirmed records not semantically reviewed for ``min_days`` or
        longer, oldest-first. v6 selector (plan E3/Б-3): the sole criterion is
        ``reviewed_at <= cutoff`` — the last *semantic* review — with the NULL
        policy ``OR (reviewed_at IS NULL AND updated_at <= cutoff)`` for records
        that were never reviewed at all. ``updated_at`` alone is NOT the selector:
        pre-v6 recall bumps starved this queue (70 vs 348 on the 27.12 slice).
        ``COALESCE(last_recalled_at, updated_at)`` was rejected (Б-3): after the
        backfill it re-introduces recall noise. The caller decides per record
        against live sources: ``current`` (bump importance + touch revision),
        ``stale`` (invalidate with reason/locator) or ``manual``
        (preference/convention flagged for human review, never auto-invalidated).
        This is the read + classification basis the gardener cron feeds on;
        mutation happens through ``invalidate`` / ``confirm``.
        """
        self.expire_due()
        cutoff = (datetime.now(UTC) - timedelta(days=min_days)).isoformat()
        clauses = ["status='confirmed'", "(reviewed_at <= ? OR (reviewed_at IS NULL AND updated_at <= ?))"]
        params: list[Any] = [cutoff, cutoff]
        if kinds is not None and kinds:
            marks = ",".join("?" for _ in kinds)
            clauses.append(f"kind IN ({marks})")
            params.extend(sorted(kinds))
        sql = (
            f"SELECT * FROM memory_items WHERE {' AND '.join(clauses)} "
            "ORDER BY COALESCE(reviewed_at, updated_at)"
        )
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def index_signature(self, scopes: list[str]) -> tuple[int, int, int, str]:
        self.expire_due()
        if not scopes:
            return (0, self._conn.total_changes, 0, "")
        marks = ",".join("?" for _ in scopes)
        row = self._conn.execute(
            f"SELECT COUNT(*),COALESCE(MAX(updated_at),'') FROM memory_items WHERE scope IN ({marks}) AND status='confirmed'",
            tuple(scopes),
        ).fetchone()
        data_version = int(self._conn.execute("PRAGMA data_version").fetchone()[0])
        return (data_version, int(self._conn.total_changes), int(row[0]), str(row[1]))

    def searchable_items(self, *, scope: str) -> list[dict[str, Any]]:
        self.expire_due()
        now = _utcnow()
        rows = self._conn.execute(
            """SELECT * FROM memory_items
              WHERE scope=? AND status='confirmed' AND valid_from<=? AND (valid_to IS NULL OR valid_to>?)
              ORDER BY importance DESC, updated_at DESC""",
            (scope, now, now),
        ).fetchall()
        return _searchable_item_dicts(self, rows)

    def searchable_items_all(self) -> list[dict[str, Any]]:
        """All searchable (confirmed, valid) items across the WHOLE profile, any scope.

        The semantic index is built over the profile in full; per-scope filtering
        happens at search time on the ready index (so the asking identity never
        changes the signature or spurs a rebuild). Content is the same regardless of
        which user/session queries.
        """
        self.expire_due()
        now = _utcnow()
        rows = self._conn.execute(
            """SELECT * FROM memory_items
              WHERE status='confirmed' AND valid_from<=? AND (valid_to IS NULL OR valid_to>?)
              ORDER BY scope, importance DESC, updated_at DESC""",
            (now, now),
        ).fetchall()
        return _searchable_item_dicts(self, rows)

    def confirmed_not_searchable(self) -> list[dict[str, Any]]:
        """Confirmed records that will never be found by search, with the exclusion reason.

        A confirmed record is excluded from ``searchable_items_all()`` when a
        ``core_import`` record's source file is missing/unchanged-hash-absent, or when
        it is outside its validity window. Any such record is a real defect (it exists in
        the DB but is never retrieved), so the nightly review surfaced it as a signal
        instead of a silent gap. Returns ``[]`` in the normal case.
        """
        self.expire_due()
        now = _utcnow()
        rows = self._conn.execute(
            "SELECT * FROM memory_items WHERE status='confirmed'"
        ).fetchall()
        searchable_ids = {item["id"] for item in self.searchable_items_all()}
        missing: list[dict[str, Any]] = []
        for raw in rows:
            row = dict(raw)
            if row["id"] in searchable_ids:
                continue
            valid_to = row.get("valid_to")
            if valid_to and valid_to <= now:
                reason = f"expired (valid_to {valid_to})"
            elif row.get("valid_from", now) > now:
                reason = f"not yet valid (valid_from {row.get('valid_from')})"
            elif row.get("write_origin") == "core_import":
                reason = "core_import without verifiable source_file + source_file_sha256"
            else:
                reason = f"write_origin={row.get('write_origin')} without verifiable source_file + source_file_sha256"
            missing.append(
                {"id": row["id"], "canonical_text": row["canonical_text"], "kind": row["kind"],
                 "scope": row["scope"], "reason": reason}
            )
        return missing

    # --- Core prompt blocks -------------------------------------------------
    def get_core_block(self, name: str, *, scope: str) -> str:
        """Current text of a single core block (``owner_rules`` / ``environment``).

        A core block is the canonical_text of its global-scope confirmed record
        tagged ``payload.core_block == name``. Returns "" when it is not set.
        """
        if name not in _CORE_BLOCK_NAMES:
            raise ValueError(f"unknown core block: {name!r} (expected one of {_CORE_BLOCK_NAMES})")
        row = self._conn.execute(
            "SELECT canonical_text FROM memory_items"
            " WHERE scope=? AND status='confirmed' AND json_extract(payload_json, '$.core_block')=?"
            " ORDER BY updated_at DESC LIMIT 1",
            (scope, name),
        ).fetchone()
        return str(row["canonical_text"]) if row else ""

    def set_core_block(
        self,
        name: str,
        text: str,
        *,
        scope: str,
        max_chars: int = _CORE_BLOCK_MAX_CHARS,
    ) -> dict[str, Any]:
        """Set a core block, REFUSING (not truncating) a value over ``max_chars``.

        ``text`` is validated by the same MemoryPolicy that guards every record and
        clamped to ``max_chars`` *without* silent truncation: an oversized value
        raises ``RejectedMemory`` with the measured length instead.
        """
        if name not in _CORE_BLOCK_NAMES:
            raise ValueError(f"unknown core block: {name!r} (expected one of {_CORE_BLOCK_NAMES})")
        if not " ".join(str(text).split()):
            # Clearing the block: invalidate any live core record so the provider
            # stops rendering it (no delete, provenance kept).
            with self._lock, self._conn:
                existing = self._conn.execute(
                    "SELECT id FROM memory_items WHERE scope=? AND status='confirmed'"
                    " AND json_extract(payload_json, '$.core_block')=?",
                    (scope, name),
                ).fetchone()
                if existing is not None:
                    self.invalidate(existing["id"], reviewer="operator", reason="core block cleared")
            return {"name": name, "chars": 0, "max_chars": max_chars, "cleared": True}
        value = _POLICY.validate(text, kind=f"core_block:{name}")
        if len(value) > max_chars:
            raise RejectedMemory(
                f"core block {name!r} is {len(value)} chars, exceeding the {max_chars}-char limit; "
                "refused -- edit the block shorter, do not truncate"
            )
        payload = {"core_block": name, "managed_core": True, "core_block_max_chars": max_chars}
        with self._lock, self._conn:
            existing = self._conn.execute(
                "SELECT id FROM memory_items WHERE scope=? AND status='confirmed'"
                " AND json_extract(payload_json, '$.core_block')=?",
                (scope, name),
            ).fetchone()
            record = self.add(
                value, kind="convention" if name == "owner_rules" else "environment",
                scope=scope, status="confirmed",
                provenance={"source_session_id": "operator", "source_message_id": f"core_block:{name}",
                            "source_role": "system-curated", "write_origin": "operator"},
                payload=payload,
            )
            if existing is not None and existing["id"] != record["id"]:
                self.supersede(existing["id"], record["id"], actor="operator", reason=f"core block {name} replaced")
            self._audit(record["id"], "core_block_set", "operator",
                       details={"core_block": name, "chars": len(value), "limit": max_chars})
        return {"name": name, "chars": len(value), "max_chars": max_chars, "id": record["id"]}

    def review_queue(self, *, scope: str, limit: int = 50) -> list[dict[str, Any]]:
        self.expire_due()
        rows = self._conn.execute(
            "SELECT * FROM memory_items WHERE scope=? AND status='candidate' ORDER BY created_at LIMIT ?",
            (scope, int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]

    def put_embedding(self, memory_id: str, model: str, vector: list[float]) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO memory_embeddings(memory_id,model,vector_json,created_at) VALUES(?,?,?,?)",
                (memory_id, model, json.dumps(vector), _utcnow()),
            )

    def get_embeddings(self, ids: list[str], model: str) -> dict[str, list[float]]:
        """Stored vectors for ``ids`` written under ``model``.

        The model tag is compared on its *base name* (scheme prefix and ``-onnx``
        suffix ignored, everything before ``|`` kept) and only after an exact-tag
        lookup came back empty: the encoder that WRITES vectors (neural-reindex) and
        the one that READS them (hot search path) may spell the same model
        differently ("…MiniLM-L12-v2-onnx" vs "onnx:sentence-transformers/…").
        Without that, a spelling drift silently empties the dense channel and makes
        every veto call re-encode the candidate set per query.
        """
        if not ids:
            return {}
        marks = ", ".join("?" for _ in ids)
        rows = self._conn.execute(
            f"SELECT memory_id,vector_json FROM memory_embeddings WHERE model=? AND memory_id IN ({marks})",
            (model, *ids),
        ).fetchall()
        if rows:
            return {r["memory_id"]: json.loads(r["vector_json"]) for r in rows}
        base = _model_base(model)
        rows = self._conn.execute(
            f"SELECT memory_id,model,vector_json FROM memory_embeddings WHERE memory_id IN ({marks})",
            tuple(ids),
        ).fetchall()
        return {
            r["memory_id"]: json.loads(r["vector_json"])
            for r in rows
            if _model_base(r["model"]) == base
        }

    def reindex_embeddings(
        self,
        embedder: Any,
        *,
        guard: str | Path,
        full: bool = False,
    ) -> dict[str, Any]:
        """Incrementally encode confirmed+valid items into ``memory_embeddings``.

        Only records that have no vector, or whose stored vector belongs to a different
        model, are encoded (one ``embed_documents`` call per new/changed record — the
        ONNX encoder does not learn on the corpus, so a single new fact = one encode).

        ``full=True`` forces a complete re-encode of every confirmed+valid item, but at
        most ONCE per UTC day per model: ``guard`` names the marker file whose (date,
        model) is compared, so a repeated full pass the same day is a no-op. This is the
        nightly-window safety net; it never runs on the hot search path.

        Returns counts for the acceptance line "добавлено N, пересчитано N, полный проход:
        да/нет". ``added`` = records that had no vector row before; ``recalculated`` =
        records re-encoded because their stored model changed (count(*) unchanged).
        """
        model = str(getattr(embedder, "model_name", "") or "unknown")
        today = datetime.now(UTC).date().isoformat()
        guard_path = Path(guard)
        items = self.searchable_items_all()
        rows = self._conn.execute(
            "SELECT memory_id,model FROM memory_embeddings"
        ).fetchall()
        current = {r["memory_id"]: r["model"] for r in rows}
        if full:
            state: dict[str, Any] = {}
            if guard_path.is_file():
                try:
                    state = json.loads(guard_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    state = {}
            if state.get("date") == today and state.get("model") == model:
                return {
                    "added": 0, "recalculated": 0, "full_pass": "no (already today)",
                    "model": model, "need": 0,
                }
            work = [(item["id"], _search_text_of(item), item["id"] not in current) for item in items]
            full_pass = "yes"
        else:
            full_pass = "no"
            work = [
                (item["id"], _search_text_of(item), item["id"] not in current)
                for item in items
                if item["id"] not in current or current.get(item["id"]) != model
            ]
        added = sum(1 for _id, _text, is_new in work if is_new)
        recalculated = len(work) - added
        for start in range(0, len(work), 64):
            chunk = work[start:start + 64]
            vectors = embedder.embed_documents([text for _id, text, _is_new in chunk])
            for (_id, _text, _is_new), vector in zip(chunk, vectors):
                self.put_embedding(_id, model, vector)
        if full and full_pass == "yes":
            guard_path.write_text(
                json.dumps({"date": today, "model": model}), encoding="utf-8"
            )
        return {
            "added": added, "recalculated": recalculated, "full_pass": full_pass,
            "model": model, "need": len(work),
        }

    def audit_events(self, memory_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self._conn.execute("SELECT * FROM audit_log WHERE memory_id=? ORDER BY seq", (memory_id,))]

    def rotate_audit_log(self, *, retention_days: int = 90, batch: int = 5000) -> dict[str, Any]:
        """Bound the journal: fold volatile events older than ``retention_days`` into
        ``audit_rollup`` daily counters, then delete them in bounded batches.

        Only ``recalled`` / ``recall_abstained`` are volatile. Every status event
        (created/confirmed/rejected/superseded/invalidated/reviewed_current/...)
        stays in ``audit_log`` forever — governance Hermes requires the status
        history (plan §2.4 p.4, E3). The rotation itself is journaled as one
        ``audit_rotated`` status event with the measured counts, so the operation
        is auditable and idempotent (a second run finds nothing to rotate).
        """
        if retention_days < 1:
            raise ValueError("retention_days must be >= 1")
        if batch < 1:
            raise ValueError("batch must be >= 1")
        cutoff = (datetime.now(UTC) - timedelta(days=retention_days)).isoformat()
        events = ",".join(f"'{event}'" for event in _VOLATILE_AUDIT_EVENTS)
        with self._lock, self._conn:
            before = self._conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
            cur = self._conn.execute(
                f"""INSERT INTO audit_rollup(day, event, memory_id, count)
                    SELECT substr(at,1,10), event, memory_id, COUNT(*)
                      FROM audit_log
                     WHERE event IN ({events}) AND at < ?
                     GROUP BY 1,2,3
                    ON CONFLICT(day, event, memory_id) DO UPDATE SET count = count + excluded.count""",
                (cutoff,),
            )
            rollup_groups = max(cur.rowcount, 0)
            deleted = 0
            while True:
                cur = self._conn.execute(
                    f"""DELETE FROM audit_log WHERE seq IN (
                            SELECT seq FROM audit_log
                             WHERE event IN ({events}) AND at < ?
                             LIMIT ?)""",
                    (cutoff, batch),
                )
                deleted += max(cur.rowcount, 0)
                if cur.rowcount < batch:
                    break
            self._audit(
                _ABSTAINED_ID, "audit_rotated", "operator",
                f"volatile events older than {cutoff} folded into audit_rollup",
                {"retention_days": retention_days, "deleted": deleted,
                 "rollup_groups": rollup_groups},
            )
            remaining = self._conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
        return {
            "cutoff": cutoff, "retention_days": retention_days,
            "audit_before": before, "audit_after": remaining,
            "deleted": deleted, "rollup_groups": rollup_groups,
            "status_events_kept": True,
        }

    def export_jsonl(self, path: str | Path) -> dict[str, Any]:
        path = Path(path)
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                rows = [dict(r) for r in self._conn.execute(
                    f"SELECT {','.join(_MEMORY_ITEM_COLUMNS)} FROM memory_items ORDER BY created_at,id")]
                audits = [dict(r) for r in self._conn.execute("SELECT memory_id,event,actor,reason,details_json,at FROM audit_log ORDER BY seq")]
                rollups = [dict(r) for r in self._conn.execute(
                    f"SELECT {','.join(_AUDIT_ROLLUP_COLUMNS)} FROM audit_rollup ORDER BY day,event,memory_id")]
            finally:
                self._conn.rollback()
        records = ([{"type": "metadata", "data": {"schema_version": _SCHEMA_VERSION}}]
                   + [{"type": "memory_item", "data": row} for row in rows]
                   + [{"type": "audit_event", "data": row} for row in audits]
                   + [{"type": "audit_rollup", "data": row} for row in rollups])
        data = "".join(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n" for record in records)
        path.write_text(data, encoding="utf-8", newline="\n")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return {"path": str(path), "count": len(rows), "audit_count": len(audits), "rollup_count": len(rollups), "sha256": digest}

    def import_jsonl(self, path: str | Path, *, expected_sha256: str, dry_run: bool = False) -> dict[str, Any]:
        path = Path(path)
        raw = path.read_bytes()
        actual = hashlib.sha256(raw).hexdigest()
        if actual != expected_sha256:
            raise ValueError("checksum mismatch")
        records = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
        allowed_types = {"metadata", "memory_item", "audit_event", "audit_rollup"}
        if any(record.get("type") not in allowed_types for record in records):
            raise ValueError("unsupported record type")
        if not records or records[0].get("type") != "metadata" or records[0].get("data", {}).get("schema_version") != _SCHEMA_VERSION:
            raise ValueError("unsupported or missing export schema version")
        if len([record for record in records if record.get("type") == "metadata"]) != 1 or set(records[0].get("data", {})) != {"schema_version"}:
            raise ValueError("invalid metadata fields")
        item_records = [record for record in records if record.get("type") == "memory_item"]
        audit_records = [record for record in records if record.get("type") == "audit_event"]
        rollup_records = [record for record in records if record.get("type") == "audit_rollup"]
        item_ids = [str(record.get("data", {}).get("id") or "") for record in item_records]
        item_id_set = set(item_ids)
        if any(not memory_id for memory_id in item_ids) or len(item_ids) != len(item_id_set):
            raise ValueError("invalid or duplicate memory item id")
        # audit_log is an append-only journal with no FK: items can legitimately
        # disappear behind purge/rescope paths of older writer variants, and the
        # __abstained__ sentinel (record_recall_abstained) never has an item row.
        # Orphan references are preserved and counted, not rejected — a restore
        # must reproduce the source DB, and the export is already hash-pinned.
        audits_orphaned = 0
        for record in audit_records:
            memory_id = str(record.get("data", {}).get("memory_id") or "")
            if not memory_id:
                raise ValueError("audit event requires memory_id")
            if memory_id != _ABSTAINED_ID and memory_id not in item_id_set:
                audits_orphaned += 1
        columns = [r[1] for r in self._conn.execute("PRAGMA table_info(memory_items)")]
        required_fields = set(_MEMORY_ITEM_COLUMNS)
        rows_by_id: dict[str, dict[str, Any]] = {}
        for record in item_records:
            row = record.get("data")
            # Canonical fields must all be present; extra fields (legacy columns
            # like owner_profile from an abandoned host-local variant) are ignored.
            if not isinstance(row, dict) or not required_fields <= set(row):
                raise ValueError("memory item has unexpected or missing fields")
            if row.get("status") not in _ITEM_STATUSES or int(row.get("schema_version", 0)) != _SCHEMA_VERSION:
                raise ValueError("memory item has invalid status or schema version")
            if not row.get("scope"):
                raise ValueError("memory item scope is required")
            if row.get("status") == "confirmed" and not row.get("source_message_id") and row.get("write_origin") != "core_import":
                raise ValueError("confirmed memory requires provenance locator")
            for field in ("valid_from", "created_at", "updated_at"):
                if _normalize_timestamp(row[field], field=field) != row[field]:
                    raise ValueError(f"{field} must be normalized to UTC")
            if row.get("valid_to") is not None:
                if _normalize_timestamp(row["valid_to"], field="valid_to") != row["valid_to"]:
                    raise ValueError("valid_to must be normalized to UTC")
                if _parse_timestamp(row["valid_to"], field="valid_to") <= _parse_timestamp(row["valid_from"], field="valid_from"):
                    raise ValueError("valid_to must be after valid_from")
            for field in ("reviewed_at",):
                if row.get(field) is not None and _normalize_timestamp(row[field], field=field) != row[field]:
                    raise ValueError(f"{field} must be normalized to UTC")
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, ValueError) as exc:
                raise ValueError("payload_json must be valid JSON") from exc
            if not isinstance(payload, dict):
                raise ValueError("payload_json must contain an object")
            _POLICY.validate(row["canonical_text"], kind=str(row["kind"]))
            _validate_string_tree(payload, field="payload")
            _validate_string_tree({key: row.get(key) for key in ("source_session_id", "source_message_id", "source_role", "write_origin", "platform")}, field="provenance")
            rows_by_id[row["id"]] = row
        dangling_supersessions = 0
        for row in rows_by_id.values():
            target_id = row.get("supersedes_id")
            if row["status"] == "superseded":
                if not target_id:
                    raise ValueError("invalid supersession relationship")
                target = rows_by_id.get(str(target_id))
                if target is None:
                    # Purge relic: older writer variants deleted the replacement
                    # item but left the superseded row and its reference. Keep the
                    # historical reference and report it, like orphan audit events.
                    dangling_supersessions += 1
                elif target["scope"] != row["scope"] or target["id"] == row["id"]:
                    raise ValueError("invalid supersession relationship")
                # The target's status is historical: after supersede() it may
                # legitimately become superseded (chain), invalidated or expired.
            elif target_id is not None:
                raise ValueError("invalid supersession relationship")
        audit_fields = {"memory_id", "event", "actor", "reason", "details_json", "at"}
        seen_audits: set[tuple[Any, ...]] = set()
        for record in audit_records:
            row = record.get("data")
            if not isinstance(row, dict) or set(row) != audit_fields:
                raise ValueError("audit event has unexpected or missing fields")
            if not row.get("event") or not row.get("actor"):
                raise ValueError("audit event and actor are required")
            _parse_timestamp(row["at"], field="audit at")
            try:
                details = json.loads(row["details_json"] or "{}")
            except (TypeError, ValueError) as exc:
                raise ValueError("audit details_json must be valid JSON") from exc
            if not isinstance(details, dict):
                raise ValueError("audit details_json must contain an object")
            signature = tuple(row.get(field) for field in sorted(audit_fields))
            if signature in seen_audits:
                raise ValueError("duplicate audit event")
            seen_audits.add(signature)
        rollup_fields = set(_AUDIT_ROLLUP_COLUMNS)
        seen_rollups: set[tuple[Any, ...]] = set()
        for record in rollup_records:
            row = record.get("data")
            if not isinstance(row, dict) or set(row) != rollup_fields:
                raise ValueError("audit rollup has unexpected or missing fields")
            if not str(row.get("day") or "") or not str(row.get("event") or ""):
                raise ValueError("audit rollup day and event are required")
            if not isinstance(row.get("count"), int) or int(row["count"]) <= 0:
                raise ValueError("audit rollup count must be a positive integer")
            signature = (row.get("day"), row.get("event"), row.get("memory_id"))
            if signature in seen_rollups:
                raise ValueError("duplicate audit rollup group")
            seen_rollups.add(signature)
        if dry_run:
            return {"validated": len(records), "imported": 0, "audits_orphaned": audits_orphaned, "supersessions_dangling": dangling_supersessions, "sha256": actual}
        imported = 0
        audits_imported = 0
        rollups_imported = 0
        with self._lock, self._conn:
            existing = self._conn.execute(
                "SELECT (SELECT COUNT(*) FROM memory_items), (SELECT COUNT(*) FROM audit_log), (SELECT COUNT(*) FROM audit_rollup)"
            ).fetchone()
            if existing[0] or existing[1] or existing[2]:
                raise ValueError("target store must be empty")
            for record in records:
                if record.get("type") != "memory_item":
                    continue
                row = record["data"]
                # Target columns may include legacy extras (owner_profile); fields
                # absent from the export become NULL instead of failing the restore.
                vals = [row.get(c) for c in columns]
                self._conn.execute(
                    f"INSERT INTO memory_items({','.join(columns)}) VALUES({','.join('?' for _ in columns)})",
                    vals,
                )
                imported += 1
            for record in records:
                if record.get("type") != "audit_event":
                    continue
                row = record["data"]
                self._conn.execute(
                    "INSERT INTO audit_log(memory_id,event,actor,reason,details_json,at) VALUES(?,?,?,?,?,?)",
                    (row.get("memory_id"), row.get("event"), row.get("actor"), row.get("reason"), row.get("details_json") or "{}", row.get("at") or _utcnow()),
                )
                audits_imported += 1
            for record in rollup_records:
                row = record["data"]
                self._conn.execute(
                    "INSERT INTO audit_rollup(day,event,memory_id,count) VALUES(?,?,?,?)",
                    (row["day"], row["event"], row.get("memory_id"), int(row["count"])),
                )
                rollups_imported += 1
        return {"validated": len(records), "imported": imported, "audits_imported": audits_imported,
                "rollups_imported": rollups_imported, "audits_orphaned": audits_orphaned,
                "supersessions_dangling": dangling_supersessions, "sha256": actual}
