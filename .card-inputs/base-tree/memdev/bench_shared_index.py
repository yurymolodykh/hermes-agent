#!/usr/bin/env python3
"""Стенд «до/после»: два профиля с одинаковым содержимым памяти.

Создаёт временный корень Hermes-раскладки (profiles/p1, profiles/p2) с копиями
memory.db двух реальных профилей (01-aleksei-tumanov и 01-alexander-shashkov —
одинаковая подпись содержимого 2d5861cfb0d2), запускает reindex.py для обоих и
печатает число файлов индекса, время и строки лога.

Режим задаёт плагин, чей reindex.py запускается (старый живой или новый из
рабочей копии карточки).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

REAL_HOME = Path("/home/hermes/.hermes")
REPO = Path("/home/hermes/.hermes/hermes-agent")
WORKTREE_PLUGIN = Path(__file__).resolve().parent / "upgreat-memory"
LIVE_PLUGIN = REAL_HOME / "plugins" / "upgreat-memory"
PY = REPO / "scripts" / "hermes-python"
SOURCES = {
    "p1": "01-aleksei-tumanov",
    "p2": "01-alexander-shashkov",
}


def build_root(root: Path, plugin: Path) -> None:
    if root.exists():
        shutil.rmtree(root)
    (root / "profiles").mkdir(parents=True)
    os.symlink(str(REPO), str(root / "hermes-agent"))
    for name, src in SOURCES.items():
        d = root / "profiles" / name / "upgreat-memory"
        d.mkdir(parents=True)
        shutil.copy2(REAL_HOME / "profiles" / src / "upgreat-memory" / "memory.db", d / "memory.db")
        (root / "profiles" / name / "state").mkdir(parents=True)
    # минимальный config.yaml не нужен: reindex читает только память и state


def run_reindex(root: Path, plugin: Path, profile: str) -> tuple[str, float]:
    env = dict(os.environ)
    env["HERMES_ROOT"] = str(root)
    env["PYTHONPATH"] = f"{REPO}:{plugin}"
    t0 = time.monotonic()
    done = subprocess.run(
        [str(PY), str(plugin / "reindex.py"), "--once", "--profile", profile],
        capture_output=True, text=True, env=env, timeout=900, check=False,
    )
    dt = time.monotonic() - t0
    out = (done.stdout + done.stderr).strip()
    return out, dt


def index_files(root: Path) -> dict:
    out = {}
    for p in sorted((root / "profiles").glob("*/upgreat-memory")):
        out[p.parent.name] = sorted(f.name for f in p.glob("lsa_index_*"))
    shared = root / "upgreat-memory" / "lsa-cache"
    out["shared_lsa_cache"] = sorted(f.name for f in shared.glob("lsa_index_*")) if shared.is_dir() else []
    return out


def measure(label: str, plugin: Path, root: Path) -> dict:
    build_root(root, plugin)
    lines = {}
    times = {}
    for profile in SOURCES:
        # Первый профиль строит, второй — должен переиспользовать общий набор.
        out, dt = run_reindex(root, plugin, profile)
        lines[profile] = out
        times[profile] = round(dt, 2)
    files = index_files(root)
    ptr = {p: (root / "profiles" / p / "upgreat-memory" / "current_index.sig").read_text("utf-8").strip()
           for p in SOURCES if (root / "profiles" / p / "upgreat-memory" / "current_index.sig").is_file()}
    return {"label": label, "plugin": str(plugin), "root": str(root),
            "lines": lines, "wall_s": times, "index_files": files, "pointers": ptr}


def main() -> int:
    base = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/home/hermes/.hermes/profiles/02-hermes-platform/cache/scratch/mem-index-bench")
    base.mkdir(parents=True, exist_ok=True)
    result = {
        "before_live_plugin": measure("before", LIVE_PLUGIN, base / "root-before"),
        "after_worktree_plugin": measure("after", WORKTREE_PLUGIN, base / "root-after"),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
