#!/usr/bin/env python3
"""Публикация проверенного кандидата v6 в канон upgreat-memory (этап 1: файлы канона).

Копирует 4 проверенных файла из candidate/ в канон, обновляет plugin.yaml (0.2.7)
и RELEASE-MANIFEST.json (sha256+size всех 17 файлов). Не трогает memory.db.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

CAND = Path(__file__).resolve().parent / "candidate" / "upgreat-memory"
CANON = Path("/home/hermes/.hermes/plugins/upgreat-memory")
FILES = ("store.py", "provider.py", "retrieval.py", "memory_operator.py")
NEW_VERSION = "0.2.7"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main() -> int:
    print("== до публикации")
    for n in FILES:
        print(f"  {n}: {sha(CANON / n)[:16]} ({sha(CAND / n)[:16]} в кандидате)")

    for n in FILES:
        shutil.copy2(CAND / n, CANON / n)

    yml = CANON / "plugin.yaml"
    text = yml.read_text(encoding="utf-8")
    old = [line for line in text.splitlines() if line.startswith("version:")]
    assert old, "version line not found"
    yml.write_text(
        text.replace(old[0], f'version: "{NEW_VERSION}"', 1), encoding="utf-8", newline="\n"
    )

    man_path = CANON / "RELEASE-MANIFEST.json"
    man = json.loads(man_path.read_text(encoding="utf-8"))
    man["version"] = NEW_VERSION
    man["generated_at"] = datetime.now(timezone.utc).isoformat()
    for entry in man["files"]:
        p = CANON / entry["path"]
        entry["sha256"] = sha(p)
        entry["size"] = p.stat().st_size
    man_path.write_text(
        json.dumps(man, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )

    print("== после публикации (канон)")
    for n in FILES:
        print(f"  {n}: {sha(CANON / n)[:16]}")
    print("  version:", NEW_VERSION, "| manifest entries:", len(man["files"]))
    # верификация манифеста по факту
    bad = []
    for entry in man["files"]:
        p = CANON / entry["path"]
        if sha(p) != entry["sha256"] or p.stat().st_size != entry["size"]:
            bad.append(entry["path"])
    print("  manifest verify:", "OK" if not bad else f"MISMATCH {bad}")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
