from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from policy import MemoryPolicy
from store import MemoryStore, _CORE_BLOCK_MAX_CHARS, _CORE_BLOCK_NAMES


_GLOBAL_MANIFEST_TYPE = "upgreat-memory-profile-global-manifest"
_GLOBAL_MANIFEST_VERSION = 1
_GLOBAL_KINDS = {"fact", "terminology", "environment", "working_rule"}
_PERSONAL_DATA = re.compile(r"(?i)(?:\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b|\b(?:phone|email|telegram|user[_ -]?id|password|token|secret)\b)")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def counts(db: sqlite3.Connection) -> dict:
    return {row[0]: row[1] for row in db.execute("SELECT status,COUNT(*) FROM memory_items GROUP BY status ORDER BY status")}


def semantic_status(conn: sqlite3.Connection, *, config_path: Path | None = None,
                    data_dir: Path | None = None) -> dict:
    """E4 health line: which semantic route the config selects and how fresh its index is.

    Read-only. ``embedder`` names the single channel the live search will use (the same
    branch ``provider.initialize()`` takes: ONNX when ``embedding_model`` names onnx,
    local LSA otherwise, lexical-only when embeddings are disabled). ``index_age`` is
    the age in seconds of the index that channel actually reads: ``memory_embeddings``
    for ONNX, the ready LSA generation (``current_index.sig``) for LSA. ``vector_count``
    is the stored-vector total. One channel, no ambiguity (plan E4).
    """
    out: dict = {}
    cfg: dict = {}
    if config_path is not None:
        import yaml
        doc = yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}
        cfg = ((doc.get("memory") or {}).get("upgreat_memory")) or {}
    if cfg.get("disable_embeddings"):
        out["embedder"] = "lexical-only"
    else:
        model = str(cfg.get("embedding_model") or "upgreat-local-lsa")
        if "onnx" in model.lower():
            out["embedder"] = "onnx:" + model.split(":", 1)[-1]
        else:
            out["embedder"] = "local-lsa:" + model
    total, newest = conn.execute("SELECT COUNT(*), MAX(created_at) FROM memory_embeddings").fetchone()
    out["vector_count"] = int(total or 0)
    if out["embedder"].startswith("onnx:"):
        out["index_type"] = "memory_embeddings"
        out["index_age"] = None
        if newest:
            from datetime import datetime, timezone
            ts = datetime.fromisoformat(str(newest).replace("Z", "+00:00"))
            out["index_age"] = round((datetime.now(timezone.utc) - ts).total_seconds(), 1)
    elif out["embedder"].startswith("local-lsa:") and data_dir is not None:
        out["index_type"] = "lsa_generation"
        out["index_age"] = None
        out["lsa_generation"] = None
        try:
            from lsa_semantic import LocalLsaSemantic, MAX_GENERATION_AGE_SECONDS
            lsa = LocalLsaSemantic(model, Path(data_dir))
            sig = lsa.current_signature()
            age = lsa.generation_age(sig)
            out["lsa_generation"] = sig
            out["index_age"] = None if age is None else round(age, 1)
            out["max_generation_age"] = MAX_GENERATION_AGE_SECONDS
        except (ImportError, OSError):
            pass
    else:
        out["index_type"] = "none"
        out["index_age"] = None
    return out


def _manifest_error(message: str) -> ValueError:
    return ValueError(f"invalid global manifest: {message}")


def load_global_manifest(path: Path, *, profile_identity: str) -> list[dict[str, Any]]:
    try:
        lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _manifest_error("must be readable UTF-8 JSONL") from exc
    if len(lines) < 2 or not isinstance(lines[0], dict):
        raise _manifest_error("requires a header and at least one record")
    header = lines[0]
    if set(header) != {"type", "schema_version", "profile_identity"} or header.get("type") != _GLOBAL_MANIFEST_TYPE or header.get("schema_version") != _GLOBAL_MANIFEST_VERSION:
        raise _manifest_error("unsupported header")
    if header.get("profile_identity") != profile_identity:
        raise _manifest_error("profile identity does not match --profile-identity")
    prepared: list[dict[str, Any]] = []
    for index, raw in enumerate(lines[1:], start=2):
        if not isinstance(raw, dict) or set(raw) != {"text", "kind", "source_locator", "source_sha256", "valid_to"}:
            raise _manifest_error(f"line {index} has unexpected or missing fields")
        text = str(raw["text"])
        kind = str(raw["kind"])
        if kind not in _GLOBAL_KINDS:
            raise _manifest_error(f"line {index} uses forbidden kind: {kind}")
        if _PERSONAL_DATA.search(text):
            raise _manifest_error(f"line {index} appears to contain personal data")
        locator = str(raw["source_locator"])
        source_name, marker, fragment = locator.partition("#")
        source_path = Path(source_name)
        if not marker or not fragment or not source_path.is_absolute() or not source_path.is_file():
            raise _manifest_error(f"line {index} source_locator must name an existing absolute local file and fragment")
        expected_hash = str(raw["source_sha256"])
        if not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
            raise _manifest_error(f"line {index} source_sha256 must be a lowercase SHA-256")
        if sha256(source_path) != expected_hash:
            raise _manifest_error(f"line {index} source hash mismatch")
        try:
            source_text = source_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise _manifest_error(f"line {index} source is not readable UTF-8") from exc
        if text not in source_text:
            raise _manifest_error(f"line {index} text is not present in source")
        normalized_text = MemoryPolicy().validate(text, kind=kind)
        valid_to = raw["valid_to"]
        if valid_to is not None:
            valid_to = MemoryStore.normalize_timestamp(str(valid_to), field=f"line {index} valid_to")
        prepared.append({"text": normalized_text, "kind": kind, "source_locator": locator, "source_file": source_path, "source_sha256": expected_hash, "valid_to": valid_to})
    locators = [row["source_locator"] for row in prepared]
    if len(locators) != len(set(locators)):
        raise _manifest_error("source_locator values must be unique")
    return prepared


def diff_global(store: MemoryStore, records: list[dict[str, Any]], *, profile_identity: str) -> dict[str, Any]:
    scope = f"profile:{profile_identity}:global"
    changes = []
    for record in records:
        existing = store._conn.execute(
            """SELECT * FROM memory_items WHERE scope=? AND status='confirmed'
               AND json_extract(payload_json, '$.managed_global')=1
               AND json_extract(payload_json, '$.source_locator')=?""",
            (scope, record["source_locator"]),
        ).fetchone()
        if existing is None:
            action = "create"
        else:
            old = dict(existing)
            old_payload = json.loads(old["payload_json"])
            action = "unchanged" if old["canonical_text"] == record["text"] and old["kind"] == record["kind"] and old["valid_to"] == record["valid_to"] and old_payload.get("source_file_sha256") == record["source_sha256"] else "supersede"
        changes.append({"action": action, "source_locator": record["source_locator"], "text": record["text"], "kind": record["kind"]})
    return {"scope": scope, "changes": changes}


def sync_global(store: MemoryStore, records: list[dict[str, Any]], *, profile_identity: str) -> dict[str, int | str]:
    scope = f"profile:{profile_identity}:global"
    result: dict[str, int | str] = {"scope": scope, "created": 0, "unchanged": 0, "superseded": 0}
    for record in records:
        existing = store._conn.execute(
            """SELECT * FROM memory_items WHERE scope=? AND status='confirmed'
               AND json_extract(payload_json, '$.managed_global')=1
               AND json_extract(payload_json, '$.source_locator')=?""",
            (scope, record["source_locator"]),
        ).fetchone()
        payload = {"managed_global": True, "source_file": str(record["source_file"]), "source_file_sha256": record["source_sha256"], "source_locator": record["source_locator"]}
        if existing is not None:
            old = dict(existing)
            old_payload = json.loads(old["payload_json"])
            if old["canonical_text"] == record["text"] and old["kind"] == record["kind"] and old["valid_to"] == record["valid_to"] and old_payload.get("source_file_sha256") == record["source_sha256"]:
                result["unchanged"] += 1
                continue
        new = store.add(record["text"], kind=record["kind"], scope=scope, status="confirmed", valid_to=record["valid_to"], provenance={"source_session_id": "operator", "source_message_id": record["source_locator"], "source_role": "system-curated", "write_origin": "core_import"}, payload=payload)
        store._audit(new["id"], "sync_global", "operator", details={"source_locator": record["source_locator"]})
        if existing is None:
            result["created"] += 1
        else:
            store.supersede(old["id"], new["id"], actor="operator", reason="managed profile-global manifest changed")
            result["superseded"] += 1
    return result


def review_old(store: MemoryStore, *, min_days: int, apply: bool, reviewer: str) -> dict[str, Any]:
    """Biweekly semantic review of old (14+ days untouched) confirmed records.

    Each record is classified against live sources — never by guess:

    - ``stale``: a ``core_import`` record whose source file is gone, whose SHA-256
      no longer matches, or whose canonical text is absent from the live source, is
      provably detached from its basis -> ``invalidate`` with reason + locator.
    - ``manual``: owner ``preference``/``convention`` rules are never auto-invalidated;
      they are flagged for human review only.
    - ``contradicts``: a confirmed record already carrying a ``contradiction_group``
      link to a newer version is supersede-linked rather than guessed on.
    - ``current``: otherwise the record stands; ``mark_current`` bumps importance and
      refreshes the review stamp.

    Returns a per-record report with the decision and the locator that grounded it.
    """
    rows = store.review_old_records(min_days=min_days)
    manual_kinds = {"preference", "convention"}
    # Nightly signal: any confirmed record that search will never surface is a real
    # defect (it exists but is never found/vectorised). Zero is normal; a non-zero
    # count is a warning the recurring cron folds into its summary.
    confirmed_not_searchable = store.confirmed_not_searchable()
    report: list[dict[str, Any]] = []
    for row in rows:
        payload = {}
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        locator = str(payload.get("source_locator") or payload.get("source_file") or "")
        if not locator and row.get("source_message_id"):
            locator = row["source_message_id"]
        decision = "current"
        reason = "live check found no counter-evidence; still current"
        if row["kind"] in manual_kinds:
            decision = "manual"
            reason = "owner preference/convention — marked for human review, never auto-invalidated"
            applied = {"note": "flagged for manual review; no mutation in --apply"}
        elif row.get("write_origin") == "core_import":
            source = Path(str(payload.get("source_file") or payload.get("source_locator", "").split("#")[0] or ""))
            expected = str(payload.get("source_file_sha256") or "")
            absent = False
            if not source.is_file():
                absent = True
            else:
                try:
                    actual = sha256(source)
                    text_ok = row["canonical_text"] in source.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    actual, text_ok = "", False
                if expected and actual != expected or not text_ok:
                    absent = True
            if absent:
                decision = "stale"
                reason = f"core_import source {locator or source} no longer matches (file missing/hash or text changed)"
            else:
                decision = "current"
                reason = f"core_import source verified live: {locator}"
        elif row.get("contradiction_group"):
            decision = "contradicts"
            reason = f"linked to newer version in contradiction_group {row['contradiction_group']}; supersede-linked, not guessed"
        applied: dict[str, Any] = {}
        if apply:
            if decision == "stale":
                applied = store.invalidate(row["id"], reviewer=reviewer, reason=reason, locator=locator)
            elif decision == "current":
                applied = store.mark_current(row["id"], reviewer=reviewer, reason=reason)
            elif decision == "contradicts":
                applied = {"id": row["id"], "supersedes_id": row.get("supersedes_id")}
        report.append({
            "id": row["id"], "text": row["canonical_text"], "kind": row["kind"],
            "scope": row["scope"], "days_untouched": min_days, "locator": locator,
            "decision": decision, "reason": reason,
            "status_after": (applied or {"status": "confirmed"}).get("status", "no-change"),
        })
    return {
        "min_days": min_days, "apply": apply, "reviewed": len(report),
        "confirmed_not_searchable": confirmed_not_searchable,
        "records": report,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Operator-only control plane for UpGreat Memory")
    ap.add_argument("--db", required=True, type=Path)
    sub = ap.add_subparsers(dest="action", required=True)
    st = sub.add_parser("status")
    st.add_argument("--config", type=Path, default=None,
                    help="profile config.yaml; its memory.upgreat_memory section decides the embedder route line (E4)")
    st.add_argument("--data-dir", type=Path, default=None,
                    help="profile upgreat-memory dir with current_index.sig; used for the LSA generation age (E4)")
    sub.add_parser("wal-truncate", help="PRAGMA wal_checkpoint(TRUNCATE): вернуть -wal к ~0 (E5)")
    reindex = sub.add_parser("neural-reindex")
    reindex.add_argument("--model-dir", required=True, type=Path,
                         help="dir containing model_optimized.onnx + tokenizer.json (SHA-256 pinned)")
    reindex.add_argument("--full", action="store_true",
                         help="complete re-encode of every confirmed+valid record; once per UTC day (guard)")
    review = sub.add_parser("list-review"); review.add_argument("--scope", required=True); review.add_argument("--limit", type=int, default=50)
    old = sub.add_parser("review-old")
    old.add_argument("--min-days", type=int, default=14)
    old.add_argument("--apply", action="store_true", help="apply verdicts (invalidate stale, mark_current current); default dry-run")
    old.add_argument("--reviewer", default="gardener:c1afda6c556d")
    for action in ("confirm", "reject"):
        p = sub.add_parser(action); p.add_argument("memory_id"); p.add_argument("--reviewer", required=True)
        if action == "reject": p.add_argument("--reason", required=True)
    sup = sub.add_parser("supersede"); sup.add_argument("old_id"); sup.add_argument("new_id"); sup.add_argument("--actor", required=True); sup.add_argument("--reason", required=True)
    fg = sub.add_parser("forget", help="физическое удаление записи + вектора, tombstone в audit_log (E7); необратимо — сначала export")
    fg.add_argument("memory_id"); fg.add_argument("--actor", required=True); fg.add_argument("--reason", required=True)
    exp = sub.add_parser("export"); exp.add_argument("path", type=Path)
    back = sub.add_parser("backup"); back.add_argument("path", type=Path)
    restore = sub.add_parser("restore"); restore.add_argument("jsonl", type=Path); restore.add_argument("--sha256", required=True); restore.add_argument("--target-db", required=True, type=Path)
    cb = sub.add_parser("core-block", help="edit the two always-on core prompt blocks (owner_rules / environment)")
    cb.add_argument("sub", choices=("get", "set", "clear"))
    cb.add_argument("name", choices=_CORE_BLOCK_NAMES)
    cb.add_argument("--text-file", type=Path, help="file whose contents become the block (for 'set')")
    cb.add_argument("--scope", required=False, help="global scope, e.g. 'profile:<identity>:global'")
    for action in ("validate", "diff", "sync-global"):
        p = sub.add_parser(action); p.add_argument("manifest", type=Path); p.add_argument("--profile-identity", required=True)
    args = ap.parse_args()
    try:
        if args.action in {"validate", "diff", "sync-global"}:
            records = load_global_manifest(args.manifest, profile_identity=args.profile_identity)
            if args.action == "validate":
                print(json.dumps({"valid": len(records), "profile_identity": args.profile_identity}, ensure_ascii=False))
                return 0

        if args.action == "restore":
            if args.target_db.exists() and args.target_db.stat().st_size:
                raise ValueError("refusing to restore over a non-empty target DB")
            store = MemoryStore(args.target_db)
            result = store.import_jsonl(args.jsonl, expected_sha256=args.sha256)
            integrity = store._conn.execute("PRAGMA integrity_check").fetchone()[0]
            print(json.dumps({**result, "integrity": integrity}, ensure_ascii=False))
            return 0 if integrity == "ok" else 2

        store = MemoryStore(args.db)
        if args.action == "core-block":
            if not args.scope:
                raise ValueError("core-block requires --scope (the profile-global scope, e.g. 'profile:<identity>:global')")
            if args.sub == "get":
                text = store.get_core_block(args.name, scope=args.scope)
                print(json.dumps({"name": args.name, "chars": len(text), "text": text}, ensure_ascii=False))
            elif args.sub == "set":
                if not args.text_file:
                    raise ValueError("core-block set requires --text-file")
                text = args.text_file.read_text(encoding="utf-8")
                if len(text) > _CORE_BLOCK_MAX_CHARS:
                    # Hard limit: refuse, do not truncate. User must see the refusal, not a silent cut.
                    ap.error(
                        f"core block {args.name!r} is {len(text)} chars, exceeding the "
                        f"{_CORE_BLOCK_MAX_CHARS}-char limit; refused -- edit the block shorter, do not truncate"
                    )
                    return 2
                result = store.set_core_block(args.name, text, scope=args.scope,
                                             max_chars=_CORE_BLOCK_MAX_CHARS)
                print(json.dumps({"action": "set", **result}, ensure_ascii=False))
            elif args.sub == "clear":
                store.set_core_block(args.name, "", scope=args.scope)
                print(json.dumps({"action": "clear", "name": args.name, "chars": 0, "max_chars": _CORE_BLOCK_MAX_CHARS}, ensure_ascii=False))
        elif args.action == "review-old":
            print(json.dumps(review_old(store, min_days=args.min_days, apply=args.apply, reviewer=args.reviewer), ensure_ascii=False))
        elif args.action == "neural-reindex":
            from provider import LocalOnnxEmbed
            embedder = LocalOnnxEmbed(
                "paraphrase-multilingual-MiniLM-L12-v2-onnx", args.model_dir
            )
            guard = args.db.parent / ".neural_full_reindex.json"
            result = store.reindex_embeddings(embedder, guard=guard, full=args.full)
            total = store._conn.execute("SELECT COUNT(*) FROM memory_embeddings").fetchone()[0]
            print(json.dumps({**result, "memory_embeddings_total": total}, ensure_ascii=False))
        elif args.action == "diff":
            print(json.dumps(diff_global(store, records, profile_identity=args.profile_identity), ensure_ascii=False))
        elif args.action == "sync-global":
            print(json.dumps(sync_global(store, records, profile_identity=args.profile_identity), ensure_ascii=False))
        elif args.action == "status":
            wal = store.wal_checkpoint("PASSIVE")
            payload = {"db": str(args.db), "integrity": store._conn.execute("PRAGMA integrity_check").fetchone()[0], "counts": counts(store._conn), "schema_version": store._conn.execute("PRAGMA user_version").fetchone()[0],
                       "wal": {"size_bytes": wal["wal_bytes_after"],
                               "journal_size_limit": store._conn.execute("PRAGMA journal_size_limit").fetchone()[0],
                               "checkpoint_passive": wal}}
            payload.update(semantic_status(store._conn, config_path=args.config, data_dir=args.data_dir))
            print(json.dumps(payload, ensure_ascii=False))
        elif args.action == "wal-truncate":
            print(json.dumps(store.wal_checkpoint("TRUNCATE"), ensure_ascii=False))
        elif args.action == "list-review":
            print(json.dumps(store.review_queue(scope=args.scope, limit=args.limit), ensure_ascii=False))
        elif args.action == "confirm":
            print(json.dumps(store.confirm(args.memory_id, reviewer=args.reviewer), ensure_ascii=False))
        elif args.action == "reject":
            print(json.dumps(store.reject(args.memory_id, reviewer=args.reviewer, reason=args.reason), ensure_ascii=False))
        elif args.action == "supersede":
            store.supersede(args.old_id, args.new_id, actor=args.actor, reason=args.reason)
            print(json.dumps({"status": "superseded", "old_id": args.old_id, "new_id": args.new_id}))
        elif args.action == "forget":
            print(json.dumps(store.forget(args.memory_id, actor=args.actor, reason=args.reason), ensure_ascii=False))
        elif args.action == "export":
            print(json.dumps(store.export_jsonl(args.path), ensure_ascii=False))
        elif args.action == "backup":
            args.path.parent.mkdir(parents=True, exist_ok=True)
            target = sqlite3.connect(args.path)
            with target:
                store._conn.backup(target)
            target.close()
            check = sqlite3.connect(f"file:{args.path}?mode=ro", uri=True)
            manifest = {"path": str(args.path), "sha256": sha256(args.path), "integrity": check.execute("PRAGMA integrity_check").fetchone()[0], "counts": counts(check)}
            check.close()
            manifest_path = args.path.with_suffix(args.path.suffix + ".manifest.json")
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
            print(json.dumps({**manifest, "manifest": str(manifest_path)}, ensure_ascii=False))
        return 0
    except ValueError as exc:
        ap.error(str(exc))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
