#!/usr/bin/env python3
"""Замер ДО, бэкап и замена SOUL профилей 01-<login> телом 01-orchestrator/SOUL.md.

Тело = всё, начиная со второй строки эталона; первая строка заменяется на `# SOUL — <login>`.
Ничего не сокращается и не переписывается.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

PROFILES = Path("/home/hermes/.hermes/profiles")
REFERENCE = PROFILES / "01-orchestrator" / "SOUL.md"
PREFIX = "01-"
SKIP = {"01-orchestrator", "01-alice", "01-bob", "01-testuser"}


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def split_header(data: bytes) -> tuple[bytes, bytes]:
    idx = data.find(b"\n")
    if idx < 0:
        return data, b""
    return data[: idx + 1], data[idx + 1:]


def main() -> int:
    stamp = datetime.now(timezone.utc).astimezone().strftime("%Y%m%dT%H%M")
    out = Path(f"/home/hermes/win-transfer/soul-backfill-{stamp}")
    out.mkdir(parents=True, exist_ok=False)

    ref = REFERENCE.read_bytes()
    ref_head, ref_body = split_header(ref)
    ref_body_sha = sha(ref_body)
    print(f"эталон: {REFERENCE} {len(ref)} Б, шапка={ref_head.decode().strip()!r}, тело sha256={ref_body_sha}")

    targets = sorted(
        d for d in PROFILES.iterdir()
        if d.is_dir() and d.name.startswith(PREFIX) and d.name not in SKIP and (d / "SOUL.md").is_file()
    )
    fragments = sorted(
        d.name for d in PROFILES.iterdir()
        if d.is_dir() and d.name.startswith(PREFIX) and not (d / "SOUL.md").is_file()
    )

    manifest = {
        "created": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "reference": {"path": str(REFERENCE), "bytes": len(ref), "body_sha256": ref_body_sha,
                      "mtime": datetime.fromtimestamp(REFERENCE.stat().st_mtime).astimezone().isoformat(timespec="seconds")},
        "before": [], "fragments_without_soul": fragments,
    }

    for d in targets:
        data = (d / "SOUL.md").read_bytes()
        dest = out / d.name
        dest.mkdir(parents=True)
        (dest / "SOUL.md").write_bytes(data)
        shutil.copystat(d / "SOUL.md", dest / "SOUL.md")
        head, body = split_header(data)
        manifest["before"].append({
            "profile": d.name, "bytes": len(data), "sha256": sha(data),
            "body_sha256": sha(body), "header": head.decode("utf-8", "replace").strip(),
            "backup": str(dest / "SOUL.md"),
        })
        print(f"backup {d.name:28s} {len(data):6d} Б  {sha(data)[:16]}")

    (out / "MANIFEST.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # ── замена ──────────────────────────────────────────────────────────────
    before_by_name = {r["profile"]: r for r in manifest["before"]}
    after_rows = []
    for d in targets:
        login = d.name[len(PREFIX):]
        new = f"# SOUL — {login}\n".encode("utf-8") + ref_body
        target = d / "SOUL.md"
        staging = target.with_name("SOUL.md.tmp-soulbackfill")
        mode = target.stat().st_mode & 0o777
        staging.write_bytes(new)
        os.chmod(staging, mode)
        os.replace(staging, target)
        written = target.read_bytes()
        head, body = split_header(written)
        after_rows.append({
            "profile": d.name, "bytes_before": before_by_name[d.name]["bytes"],
            "bytes_after": len(written), "header": head.decode().strip(),
            "sha256": sha(written), "body_sha256": sha(body),
            "body_matches_reference": sha(body) == ref_body_sha,
            "bytes_delta": len(written) - len(ref),
        })

    manifest["after"] = after_rows
    (out / "MANIFEST.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print()
    print(f"{'профиль':28s} {'до':>6s} {'после':>6s} {'Δ к эталону':>11s}  {'тело sha256':10s} OK")
    ok = 0
    for r in after_rows:
        ok += r["body_matches_reference"]
        print(f"{r['profile']:28s} {r['bytes_before']:6d} {r['bytes_after']:6d} {r['bytes_delta']:+11d}  "
              f"{r['body_sha256'][:10]} {'OK' if r['body_matches_reference'] else 'FAIL'}")
    print(f"\nвсего профилей: {len(after_rows)}, тело совпадает: {ok}, обломки без SOUL: {fragments}")
    print(f"каталог: {out}")
    return 0 if ok == len(after_rows) else 1


if __name__ == "__main__":
    sys.exit(main())
