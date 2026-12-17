#!/usr/bin/env python3
"""Инвентарь каталогов upgreat-memory по единственному хранилищу Hermes.

Пишет JSON со всеми фактами: размеры, mtime индексов, sha256 memory.db,
подпись содержимого (content_signature) и группировку по подписи.
Только чтение; ничего не меняет.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path("/home/hermes/.hermes")
PROFILES = ROOT / "profiles"
PLUGIN = Path("/home/hermes/.hermes/profiles/01-orchestrator/plugins/upgreat-memory")

sys.path.insert(0, str(PLUGIN))


def db_info(db: Path) -> dict:
    h = hashlib.sha256(db.read_bytes()).hexdigest() if db.is_file() else None
    n_items = None
    if db.is_file():
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            n_items = con.execute("select count(*) from memory_items").fetchone()[0]
        except Exception as exc:
            n_items = f"ERR:{exc}"
        con.close()
    return {"sha256": h, "items": n_items,
            "size": db.stat().st_size if db.is_file() else None}


def main(out_path: str) -> int:
    from lsa_semantic import content_signature
    from provider import _search_text_of
    from store import MemoryStore

    rows = []
    for p in sorted(PROFILES.iterdir()):
        d = p / "upgreat-memory"
        if not d.is_dir():
            continue
        db = d / "memory.db"
        idx = sorted(d.glob("lsa_index_*"))
        sig_file = d / "current_index.sig"
        gen_sig = sig_file.read_text("utf-8").strip() if sig_file.is_file() else None
        content_sig = None
        searchable = None
        if db.is_file():
            try:
                st = MemoryStore(db)
                items = st.searchable_items_all()
                st.close()
                searchable = len(items)
                content_sig = content_signature(items, _search_text_of)
            except Exception as exc:
                content_sig = f"ERR:{exc}"
        mtimes = [f.stat().st_mtime for f in idx]
        rows.append({
            "profile": p.name,
            "dir": str(d),
            "index_files": len(idx),
            "index_bytes": sum(f.stat().st_size for f in idx),
            "index_mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(max(mtimes))) if mtimes else None,
            "gen_sig": gen_sig,
            "content_sig": content_sig,
            "searchable": searchable,
            "db": db_info(db),
            "total_bytes": sum(f.stat().st_size for f in d.rglob("*") if f.is_file()),
        })
    # корневой (общий) каталог ~/.hermes/upgreat-memory
    shared = ROOT / "upgreat-memory"
    extra = {"root_shared_dir": str(shared), "exists": shared.is_dir()}
    if shared.is_dir():
        idx = sorted(shared.glob("lsa_index_*"))
        extra["index_files"] = len(idx)
        extra["index_bytes"] = sum(f.stat().st_size for f in idx)
        extra["gen_sig"] = (shared / "current_index.sig").read_text("utf-8").strip() if (shared / "current_index.sig").is_file() else None
        extra["db"] = db_info(shared / "memory.db")

    by_content: dict = {}
    by_book_hash: dict = {}
    for r in rows:
        by_content.setdefault(str(r["content_sig"]), []).append(r["profile"])
        by_book_hash.setdefault(str(r["db"]["sha256"]), []).append(r["profile"])

    summary = {
        "profiles_with_upgreat_memory": len(rows),
        "profiles_with_index": sum(1 for r in rows if r["index_files"]),
        "index_files_total": sum(r["index_files"] for r in rows),
        "index_MB_total": round(sum(r["index_bytes"] for r in rows) / 1e6, 2),
        "content_sig_groups": {k: {"count": len(v), "profiles": v} for k, v in by_content.items()},
        "content_sig_group_count": len(by_content),
        "memory_db_sha_groups_count": len(by_book_hash),
        "memory_db_unique_sha": len(by_book_hash) == len(rows),
    }
    payload = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "summary": summary,
               "profiles": rows, "root_shared": extra}
    Path(out_path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else "inventory.json"))
