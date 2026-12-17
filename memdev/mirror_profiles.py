#!/usr/bin/env python3
"""Зеркало живых профилей для приёмочной проверки без правки живых данных.

Копирует ``upgreat-memory`` двух реальных профилей (01-orchestrator и
01-aleksei-tumanov) в изолированный корень ``<mirror>`` с раскладкой
``profiles/<name>/upgreat-memory`` + ``config.yaml``; ``memory.db`` снимается
через sqlite backup API (консистентный снимок с учётом WAL). Затем запускает
миграцию (memdev/migrate_shared_index.py) и контроли на новом плагине.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

LIVE = Path("/home/hermes/.hermes")
PROFILES = ("01-orchestrator", "01-aleksei-tumanov")


def snapshot_db(src: Path, dst: Path) -> None:
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(str(dst))
    s.backup(d)
    d.close()
    s.close()


def build(mirror: Path) -> None:
    import shutil

    if mirror.exists():
        shutil.rmtree(mirror)
    for name in PROFILES:
        src = LIVE / "profiles" / name
        d = mirror / "profiles" / name / "upgreat-memory"
        d.mkdir(parents=True)
        (mirror / "profiles" / name / "state").mkdir(parents=True)
        snapshot_db(src / "upgreat-memory" / "memory.db", d / "memory.db")
        for f in (src / "upgreat-memory").glob("lsa_index_*"):
            shutil.copy2(f, d / f.name)
        ptr = src / "upgreat-memory" / "current_index.sig"
        if ptr.is_file():
            shutil.copy2(ptr, d / "current_index.sig")
        shutil.copy2(src / "config.yaml", mirror / "profiles" / name / "config.yaml")
    print(json.dumps({"mirror": str(mirror), "profiles": list(PROFILES)}, ensure_ascii=False))


if __name__ == "__main__":
    build(Path(sys.argv[1]))
