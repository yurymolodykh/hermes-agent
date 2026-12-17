#!/usr/bin/env python3
"""Миграция индекса памяти на ОДИН общий content-addressed кэш.

Раскладка ``<root>``: ``profiles/<name>/upgreat-memory/{memory.db,current_index.sig}``.
Правка кода (lsa_semantic.py) читает набор ``lsa_index_<sig>.{npz,json,pkl}`` из
``<root>/upgreat-memory/lsa-cache``, а ``current_index.sig`` остаётся в профиле.

Что делает скрипт (идемпотентно):
  1. БЭКАП: копирует все ``lsa_index_*`` и ``current_index.sig`` профилей в
     ``<root>/backups/t_0ab9f308-shared-index-<UTC-ts>/`` + manifest.json с sha256.
  2. Для каждого профиля с ``current_index.sig``: находит локальный набор
     ``lsa_index_<sig>.*``, переносит его в общий кэш (если такого набора там ещё нет)
     и сверяет sha256; затем удаляет локальные файлы набора.
     Если локального набора нет, но он уже в общем кэше — просто удаляет мусор.
  3. Пишет отчёт before/after (число файлов, байты, группы подписей).

``--dry-run`` только печатает план, ничего не пишет.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import time
from pathlib import Path

FILES = ("npz", "json", "pkl")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def inventory(root: Path) -> dict:
    profiles = {}
    for p in sorted((root / "profiles").iterdir()):
        d = p / "upgreat-memory"
        if not d.is_dir():
            continue
        idx = sorted(f.name for f in d.glob("lsa_index_*"))
        ptr_file = d / "current_index.sig"
        profiles[p.name] = {
            "index_files": idx,
            "index_bytes": sum((d / f).stat().st_size for f in idx),
            "pointer": ptr_file.read_text("utf-8").strip() if ptr_file.is_file() else None,
        }
    shared = root / "upgreat-memory" / "lsa-cache"
    shared_files = sorted(f.name for f in shared.glob("lsa_index_*")) if shared.is_dir() else []
    return {
        "profiles": profiles,
        "profiles_with_index": sum(1 for v in profiles.values() if v["index_files"]),
        "index_files_total": sum(len(v["index_files"]) for v in profiles.values()),
        "index_MB_total": round(sum(v["index_bytes"] for v in profiles.values()) / 1e6, 2),
        "shared_cache_files": shared_files,
        "shared_cache_MB": round(sum((shared / f).stat().st_size for f in shared_files) / 1e6, 2) if shared_files else 0.0,
    }


def backup(root: Path, backup_dir: Path) -> dict:
    backup_dir.mkdir(parents=True, exist_ok=True)
    manifest = {}
    for p in sorted((root / "profiles").iterdir()):
        d = p / "upgreat-memory"
        if not d.is_dir():
            continue
        dst = backup_dir / p.name
        for f in sorted(d.glob("lsa_index_*")) + ([d / "current_index.sig"] if (d / "current_index.sig").is_file() else []):
            dst.mkdir(parents=True, exist_ok=True)
            target = dst / f.name
            shutil.copy2(f, target)
            manifest[f"{p.name}/{f.name}"] = sha256(target)
    (backup_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8")
    return manifest


def migrate(root: Path, backup_dir: Path | None, dry_run: bool, copy_only: bool = False) -> dict:
    before = inventory(root)
    if not dry_run and backup_dir is not None:
        backup(root, backup_dir)
    shared = root / "upgreat-memory" / "lsa-cache"
    if not dry_run:
        shared.mkdir(parents=True, exist_ok=True)

    moved = []
    for p in sorted((root / "profiles").iterdir()):
        d = p / "upgreat-memory"
        if not d.is_dir():
            continue
        ptr_file = d / "current_index.sig"
        if not ptr_file.is_file():
            continue
        sig = ptr_file.read_text("utf-8").strip()
        if not sig:
            continue
        local = {ext: d / f"lsa_index_{sig}.{ext}" for ext in FILES}
        present = [ext for ext, f in local.items() if f.is_file()]
        if not present:
            continue
        if len(present) != len(FILES):
            raise SystemExit(f"{p.name}: неполный локальный набор для {sig}: {present}")
        for ext in FILES:
            src = local[ext]
            dst = shared / src.name
            if dst.is_file():
                if sha256(dst) != sha256(src):
                    raise SystemExit(f"{p.name}: конфликт содержимого {dst} — sha256 различается")
            elif not dry_run:
                tmp = dst.with_name(dst.name + ".incoming")
                shutil.copy2(src, tmp)
                tmp.replace(dst)
                if sha256(dst) != sha256(src):
                    raise SystemExit(f"{p.name}: sha256 не совпал после копирования {dst}")
        if not dry_run and not copy_only:
            for ext in FILES:
                local[ext].unlink()
        moved.append({"profile": p.name, "sig": sig, "files": len(present)})
    after = inventory(root)
    return {"before": before, "after": after, "migrated_profiles": len(moved), "moved": moved,
            "dry_run": dry_run, "backup_dir": str(backup_dir) if backup_dir else None}


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 and not argv[1].startswith("-") else Path("/home/hermes/.hermes")
    dry_run = "--dry-run" in argv
    copy_only = "--copy-only" in argv
    ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup_dir = root / "backups" / f"t_0ab9f308-shared-index-{ts}"
    report = migrate(root, backup_dir, dry_run, copy_only=copy_only)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
