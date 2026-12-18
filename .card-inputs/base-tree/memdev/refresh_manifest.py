#!/usr/bin/env python3
"""Обновляет RELEASE-MANIFEST.json после правки shared-index (lsa_semantic, reindex).

Пересчитывает sha256/size для перечисленных файлов, поднимает версию плагина.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent / "upgreat-memory"
MANIFEST = PLUGIN / "RELEASE-MANIFEST.json"


def main() -> int:
    data = json.loads(MANIFEST.read_text("utf-8"))
    for entry in data["files"]:
        p = PLUGIN / entry["path"]
        if p.is_file():
            entry["sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
            entry["size"] = p.stat().st_size
    data["version"] = "0.2.7"
    data["generated_at"] = "2026-12-17T13:00:00Z"
    MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", "utf-8")
    print(json.dumps({e["path"]: e["sha256"][:12] for e in data["files"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
