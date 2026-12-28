#!/usr/bin/env python3
"""Финальный протокол приёмки t_762921f1: собирает фактические выводы команд."""
from __future__ import annotations

import re
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

PROD = Path("/home/hermes/.hermes/profiles/01-orchestrator/upgreat-memory/memory.db")
CANON = Path("/home/hermes/.hermes/plugins/upgreat-memory")
OP = "/home/hermes/.hermes/profiles/01-orchestrator/plugins/upgreat-memory/memory_operator.py"
DEDUP = "/home/hermes/hermes-upgreat/scripts/upgreat_memory_dedup.py"
SYNC = "/home/hermes/.hermes/profiles/02-hermes-platform/scripts/sync_upgreat_memory_plugin.py"
OUT = Path(__file__).resolve().parent / "artifact" / "proofs" / "acceptance-protocol.txt"


def sh(cmd: str, env: str | None = None) -> str:
    r = subprocess.run(["bash", "-lc", cmd], capture_output=True, text=True,
                       env={**__import__("os").environ, **({"HERMES_HOME": env} if env else {})})
    return f"$ {cmd}\n[rc={r.returncode}]\n{(r.stdout + r.stderr).strip()}\n"


def main() -> int:
    lines = [f"Протокол приёмки t_762921f1 — {datetime.now().strftime('%Y-%m-%d %H:%M:%S %Z')}", ""]

    lines.append("## 1. PRAGMA user_version прод-БД и integrity")
    c = sqlite3.connect(f"file:{PROD}?mode=ro", uri=True)
    uv = c.execute("PRAGMA user_version").fetchone()[0]
    ic = c.execute("PRAGMA integrity_check").fetchone()[0]
    jm = c.execute("PRAGMA journal_mode").fetchone()[0]
    n_items = c.execute("SELECT COUNT(*) FROM memory_items").fetchone()[0]
    n_lra = c.execute("SELECT COUNT(*) FROM memory_items WHERE last_recalled_at IS NOT NULL").fetchone()[0]
    n_audit = c.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    n_rollup = c.execute("SELECT COUNT(*) FROM audit_rollup").fetchone()[0]
    c.close()
    lines += [f"user_version={uv}", f"integrity_check={ic}", f"journal_mode={jm}",
              f"memory_items={n_items}", f"last_recalled_at_not_null={n_lra}",
              f"audit_log={n_audit}", f"audit_rollup={n_rollup}", ""]

    lines.append("## 2. _SCHEMA_VERSION всех 40 копий store.py")
    paths = [CANON / "store.py"] + sorted(
        Path("/home/hermes/.hermes/profiles").glob("*/plugins/upgreat-memory/store.py"))
    versions = {}
    for p in paths:
        m = re.search(r"_SCHEMA_VERSION\s*=\s*(\d+)", p.read_text(encoding="utf-8"))
        versions.setdefault(m.group(1) if m else "NONE", []).append(str(p))
    lines.append(f"copies_total={len(paths)}")
    for v, ps in versions.items():
        lines.append(f"_SCHEMA_VERSION={v}: {len(ps)} copies")
    lines.append(f"all_equal_user_version={all(v == str(uv) for v in versions)}")
    lines.append("")

    lines.append("## 3. Синхронизация копий (check)")
    lines.append(sh(f"cd /tmp && HERMES_HOME=/home/hermes/.hermes python3 {SYNC} check", "/home/hermes/.hermes"))

    lines.append("## 4. memory_operator list-review на прод-БД (новый процесс)")
    lines.append(sh(f"cd /tmp && python3 {OP} --db {PROD} list-review --scope global"))

    lines.append("## 5. Ночной дедуп на прод-БД (dry-run, цель по умолчанию)")
    lines.append(sh(f"cd /tmp && python3 {DEDUP} --db {PROD}"))

    lines.append("## 6. Проверка кандидата на копии прод-БД (verify_candidate.py)")
    lines.append(sh("cd /home/hermes/.hermes/hermes-agent/.worktrees/t_762921f1 && python3 verify_candidate.py"))

    lines.append("## 7. sha256 опубликованных файлов канона")
    lines.append(sh(f"sha256sum {CANON}/store.py {CANON}/provider.py {CANON}/retrieval.py "
                    f"{CANON}/memory_operator.py {CANON}/plugin.yaml {CANON}/RELEASE-MANIFEST.json"))

    lines.append("## 8. Бэкап перед публикацией")
    lines.append(sh("ls -1 /home/hermes/.hermes/durable/rgz/memory-upgrade/incident-t_762921f1/ | tail -5"))
    lines.append(sh("cat /home/hermes/.hermes/durable/rgz/memory-upgrade/incident-t_762921f1/"
                    "pre-publish-20261228-154908/SHA256SUMS"))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
