#!/usr/bin/env python3
"""Независимая проверка приёмки t_be656479: перечитывает файлы с диска и сверяет с эталоном.

Не использует код backfill_soul.py — только stat/hashlib, чтобы проверка не повторяла ошибку
записи. Печатает таблицу «профиль / байт / sha / OK» и итог.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

P = Path("/home/hermes/.hermes/profiles")
REF = P / "01-orchestrator" / "SOUL.md"
FRAGMENTS = ("01-alice", "01-bob", "01-testuser")


def body(b: bytes) -> bytes:
    return b.split(b"\n", 1)[1]


def main() -> int:
    backup_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    ref = REF.read_bytes()
    ref_body_sha = hashlib.sha256(body(ref)).hexdigest()
    print(f"эталон {REF}: {len(ref)} Б, тело sha256={ref_body_sha}\n")

    rows, ok = [], 0
    for d in sorted(P.glob("01-*")):
        if d.name == "01-orchestrator" or d.name in FRAGMENTS:
            continue
        f = d / "SOUL.md"
        if not f.is_file():
            rows.append((d.name, 0, "-", "NO_SOUL"))
            continue
        data = f.read_bytes()
        bh = hashlib.sha256(body(data)).hexdigest()
        good = bh == ref_body_sha and abs(len(data) - len(ref)) <= 40
        ok += good
        rows.append((d.name, len(data), bh[:12], "OK" if good else "FAIL"))

    print(f"{'профиль':28s} {'байт':>7s} {'тело sha256':12s} OK")
    for name, size, sha, verdict in rows:
        print(f"{name:28s} {size:7d} {sha:12s} {verdict}")

    total = len(rows)
    print(f"\nпрофилей проверено: {total}, OK: {ok}, провалов: {total - ok}")
    print(f"допуск размера: {len(ref)} ± 40 Б (фактически {min(r[1] for r in rows)}…{max(r[1] for r in rows)})")
    print(f"обломки без SOUL (не трогаем): {[f for f in FRAGMENTS if (P / f).is_dir()]}")

    if backup_dir:
        manifest = json.loads((backup_dir / "MANIFEST.json").read_text(encoding="utf-8"))
        print(f"\nбэкап {backup_dir}:")
        print(f"  записей в MANIFEST.before: {len(manifest['before'])}")
        print(f"  after-записей: {len(manifest.get('after', []))}")
        bad = []
        for rec in manifest["before"]:
            path = Path(rec["backup"])
            if not path.is_file():
                bad.append((rec["profile"], "missing"))
                continue
            got = hashlib.sha256(path.read_bytes()).hexdigest()
            if got != rec["sha256"]:
                bad.append((rec["profile"], "sha mismatch"))
        print(f"  копий на диске, совпадающих по sha256: {len(manifest['before']) - len(bad)}"
              f"/{len(manifest['before'])}")
        if bad:
            print(f"  ПРОБЛЕМЫ: {bad}")
            ok = -1

    return 0 if ok == total else 1


if __name__ == "__main__":
    sys.exit(main())
