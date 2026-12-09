#!/usr/bin/env python3
"""Само-тест предкоммитной проверки секретов (критерий 2 карточки t_d62c75b9).

Проверяет на живой функции scripts/secret_scan.py два поведения:
  - файл с ключом (вне явного тестового каталога) -> код 1, сообщение с путём:строкой:типом;
  - чистый файл -> код 0.
Образцы собраны из фрагментов, поэтому ни одна строка не несёт целого ключа и
сам файл не является носителем секрета. Возвращает 0, если обе проверки прошли.
"""
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO = SCRIPTS_DIR.parent
SCANNER = SCRIPTS_DIR / "secret_scan.py"

# Образцы собраны из фрагментов: целого ключа ни на одной строке нет.
AW_S = "AKIA" + "IOSFODNN7EXAM" + "PLE"
GH_S = "ghp_0123" + "456789abcdefghijklmnopqrstuvwxyzABCD"
PK_S = "-----BEGIN PRI" + "VATE KEY-----"
AW_SAMPLE = "\n".join([AW_S, GH_S, PK_S]) + "\n"


def run_scanner(files):
    r = subprocess.run([sys.executable, str(SCANNER), "--", *map(str, files)],
                       capture_output=True, text=True, cwd=REPO, check=False)
    return r


def main():
    ok = True
    with tempfile.TemporaryDirectory() as d:
        key_file = Path(d) / "leak.txt"
        key_file.write_text(AW_SAMPLE)
        clean = REPO / "scripts" / "secret_scan.py"

        r = run_scanner([key_file])
        blocked = r.returncode == 1 and f"{key_file}:1:" in r.stdout and "aws-access-key" in r.stdout
        print(f"[1] файл с ключом вне тест-каталога -> RC={r.returncode} (нужно 1)")
        print("    STDERR:", r.stderr[:300])
        for line in r.stdout.strip().splitlines():
            print("    ", line)
        ok = ok and blocked

        c = run_scanner([clean])
        print(f"[2] чистый файл -> RC={c.returncode} (нужно 0)")
        ok = ok and c.returncode == 0

    print("ИТОГ:", "OK" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
