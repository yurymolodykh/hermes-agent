#!/usr/bin/env python3
"""Сквозной тест набора признаков секретов для ОБЕИХ проверок утечки.

Критерии приёмки карточки t_5e826607:
  1. все положительные образцы ловятся обоими механизмами, отрицательные — нет;
  2. строка sk-proj- из раздела «Зачем» даёт код 1 в обоих механизмах;
  3. набор в двух местах один (единый источник scripts/secret_patterns.py) — тест
     сравнивает загруженные наборы механизмов посимвольно;
  4. набор лежит рядом с проверкой и запускается одной командой:
        python3 scripts/secret_patterns_selftest.py

Значения ключей не печатаются — только тип совпадения и метка образца.
Запуск одной командой (критерий 4). Код 0 — всё прошло, 1 — нашлось нарушение.
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO = SCRIPTS_DIR.parent
SCANNER = SCRIPTS_DIR / "secret_scan.py"
DELIVERY = REPO / "delivery-check-patch" / "check_deliverable.secret.py"

# Образцы — общий набор рядом с проверкой (scripts/secret_scan_testdata/samples.py).
sys.path.insert(0, str(SCRIPTS_DIR / "secret_scan_testdata"))
from samples import POSITIVE, NEGATIVE


def load_module(name: str, path: Path):
    """Загрузка модуля канонического набора (единого источника)."""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    ok = True
    positives = 0
    negatives = 0

    # Единый источник — один и тот же модуль у обоих потребителей.
    scan_mod = load_module("sp_scan", SCRIPTS_DIR / "secret_patterns.py")
    deliv_mod = load_module("sp_deliv", DELIVERY.parent / "secret_patterns.py")

    # Критерий 3: наборы тождественны (одна копия в едином источнике).
    if scan_mod.SECRET_PATTERNS != deliv_mod.SECRET_PATTERNS:
        print("FAIL: наборы двух механизмов разошлись")
        ok = False
    else:
        print(f"parity: обе проверки читают один набор из secret_patterns.py ({len(scan_mod.SECRET_PATTERNS)} признаков)")

    # Критерий 1: положительные ловятся обоими механизмами.
    with tempfile.TemporaryDirectory() as d:
        pos_file = Path(d) / "pos_sample.txt"
        neg_file = Path(d) / "neg_sample.txt"
        pos_file.write_text("\n".join(POSITIVE) + "\n")
        neg_file.write_text("\n".join(NEGATIVE) + "\n")

        # Механизм 1: secret_scan.py (как из лефтхука).
        r = subprocess.run([sys.executable, str(SCANNER), "--", str(pos_file)],
                           capture_output=True, text=True, cwd=REPO, check=False)
        pos_rc = r.returncode
        r2 = subprocess.run([sys.executable, str(SCANNER), "--", str(neg_file)],
                            capture_output=True, text=True, cwd=REPO, check=False)
        neg_rc = r2.returncode

        # Механизм 2: check_deliverable.secret.py (проверка доставки).
        r3 = subprocess.run([sys.executable, str(DELIVERY), str(pos_file)],
                            capture_output=True, text=True, check=False)
        deliv_pos_rc = r3.returncode
        r4 = subprocess.run([sys.executable, str(DELIVERY), str(neg_file)],
                            capture_output=True, text=True, check=False)
        deliv_neg_rc = r4.returncode

    # Каждый положительный образец должен давать совпадение в обеих секрет-функциях.
    for i, s in enumerate(POSITIVE, 1):
        if scan_mod_matches(scan_mod, s) and scan_mod_matches(deliv_mod, s):
            positives += 1
        else:
            print(f"FAIL: положительный #{i} не пойман обоими механизмами")
            ok = False

    for i, s in enumerate(NEGATIVE, 1):
        if not scan_mod_matches(scan_mod, s) and not scan_mod_matches(deliv_mod, s):
            negatives += 1
        else:
            print(f"FAIL: отрицательный #{i} пойман (ложное срабатывание)")
            ok = False

    # Критерий 1 по коду возврата механизмов (позитив блокирует, негатив — нет).
    s1 = pos_rc == 1 and neg_rc == 0
    s2 = deliv_pos_rc == 1 and deliv_neg_rc == 0
    print(f"secret_scan:   позитив RC={pos_rc} (нужно 1), негатив RC={neg_rc} (нужно 0) -> {'OK' if s1 else 'FAIL'}")
    print(f"check_deliver: позитив RC={deliv_pos_rc} (нужно 1), негатив RC={deliv_neg_rc} (нужно 0) -> {'OK' if s2 else 'FAIL'}")
    ok = ok and s1 and s2 and positives == len(POSITIVE) and negatives == len(NEGATIVE)

    # Критерий образцов (ПОЛИТИКИ-3): живой каталог образцов не должен содержать
    # цельной строки-литерала (проверка образцов = scripts/secret_samples_check.py).
    samples = REPO / "scripts" / "secret_samples_check.py"
    rc_s = subprocess.run(
        [sys.executable, str(samples), str(REPO / "scripts" / "secret_scan_testdata")],
        capture_output=True, text=True, check=False,
    ).returncode
    s3 = rc_s == 0
    print(f"secret_samples_check: цельных строк-образцов RC={rc_s} (нужно 0) -> {'OK' if s3 else 'FAIL'}")
    ok = ok and s3

    print(f"образцов: положительных поймано {positives}/{len(POSITIVE)}, "
          f"отрицательных не поймано {negatives}/{len(NEGATIVE)}")
    print("ИТОГ:", "OK" if ok else "FAIL")
    return 0 if ok else 1


def scan_mod_matches(mod, line: str):
    """Есть ли хоть одно совпадение любого признака модуля на строке."""
    import re
    return any(re.search(rx, line) for _, rx in mod.SECRET_PATTERNS)


if __name__ == "__main__":
    sys.exit(main())
