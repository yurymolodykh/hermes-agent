#!/usr/bin/env python3
"""Memory Guard enable: insert `memory_guard_enabled: true` under memory.upgreat_memory
in exactly the 39 profile configs that carry a copy of the upgreat-memory plugin.

Backup each config (timestamp), record sha256 before/after, insert one line,
verify YAML still parses.
"""
import hashlib, os, re, shutil, sys, time
from pathlib import Path

PROFILES_ROOT = Path("/home/hermes/.hermes/profiles")
BACKUP_ROOT = Path("/home/hermes/.hermes/profiles/02-hermes-platform/cache/scratch")
TS = time.strftime("%Y%m%dT%H%M%S")
backup_dir = BACKUP_ROOT / f"memory-guard-enable-{TS}"
backup_dir.mkdir(parents=True, exist_ok=True)

# the 39 profiles = those with a plugin copy
profiles = sorted(
    d.name for d in PROFILES_ROOT.iterdir()
    if d.is_dir() and (d / "plugins/upgreat-memory/provider.py").is_file()
)
print(f"count profiles with plugin: {len(profiles)}")

def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()

KEY = "    memory_guard_enabled: true"
PROBE = re.compile(r"^  upgreat_memory:\s*$")

report = []
n_ok = 0
for prof in profiles:
    cfg = PROFILES_ROOT / prof / "config.yaml"
    if not cfg.exists():
        report.append(f"{prof}: NO config.yaml")
        continue
    before = sha256(cfg)
    # backup
    bdir = backup_dir / prof
    bdir.mkdir(exist_ok=True)
    shutil.copy2(cfg, bdir / "config.yaml.before")

    lines = cfg.read_text().splitlines(keepends=True)
    idxs = [i for i, l in enumerate(lines) if PROBE.match(l)]
    if len(idxs) != 1:
        report.append(f"{prof}: upgreat_memory matches={len(idxs)} SKIP")
        continue
    if any("memory_guard_enabled" in l for l in lines):
        report.append(f"{prof}: key already present SKIP")
        continue
    insert_at = idxs[0] + 1
    new_lines = lines[:insert_at] + [KEY + "\n"] + lines[insert_at:]
    new_text = "".join(new_lines)
    # verify yaml parses BEFORE writing to disk (on tmp string)
    import yaml
    try:
        yaml.safe_load(new_text)
    except Exception as e:
        report.append(f"{prof}: YAML parse failed after insert: {e} SKIP")
        continue
    cfg.write_text(new_text)
    after = sha256(cfg)
    # verify on-disk YAML
    try:
        data = yaml.safe_load(cfg.read_text())
    except Exception as e:
        report.append(f"{prof}: on-disk YAML FAILED: {e}")
        continue
    # confirm key nested under memory.upgreat_memory
    ug = (data.get("memory") or {}).get("upgreat_memory")
    val = ug.get("memory_guard_enabled") if isinstance(ug, dict) else None
    if val is True:
        n_ok += 1
        report.append(f"{prof}: OK key=True before={before[:12]} after={after[:12]}")
    else:
        report.append(f"{prof}: key not True after write (val={val!r}) FAIL")

print(f"done: {n_ok} profiles set to true")
print(f"backup_dir={backup_dir}")
for line in report:
    print(line)

# summary files for the report
(backup_dir / "PROFILES.txt").write_text("\n".join(profiles))
print(f"\nBACKUP_DIR={backup_dir}")
