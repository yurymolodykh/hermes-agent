#!/usr/bin/env python3
"""Проверка образцов секретов: ни один тестовый образец не хранится цельным литералом.

Правило (ПОЛИТИКИ-3): тестовый образец ключа НЕ хранится цельной строкой-литералом,
совпадающим с шаблоном настоящего ключа. Цельная строка, набранная как есть, совпадает
с признаком реального ключа (scripts/secret_patterns.py), и внешний сканер доставки/
публикации блокирует отправку. Образец должен собираться склейкой частей (concatenation)
так, чтобы на КАЖДОЙ отдельной строке файла не было литерала, совпадающего с шаблоном.

Этот скрипт обходит каталоги тестовых образцов (scripts/secret_scan_testdata/), применяет
к КАЖДОЙ строке единый набор признаков (единый источник secret_patterns.py — тот же,
что у предкоммитной проверки secret_scan.py) и падает (код 1), если находит цельную
строку-признак, называя файл, строку и тип. Значение ключа не печатается — только
путь, строка и тип.

Проверяемое значение образца при этом остаётся полным: склеенные части в сумме дают
полный ключ, но ни одна отдельная строка — нет.

Использование:
    python3 scripts/secret_samples_check.py [каталог-образцов ...]
Код возврата: 0 — цельных строк-образцов нет; 1 — найдена цельная строка-признак.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

# Единый источник набора признаков — scripts/secret_patterns.py (каталог скрипта в sys.path).
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from secret_patterns import SECRET_PATTERNS  # (тип, строка-регвыражения)

SECRET_RE: list[tuple[str, re.Pattern]] = [
    (name, re.compile(rx)) for name, rx in SECRET_PATTERNS
]

MAX_BYTES = 2 * 1024 * 1024
DEFAULT_DIRS: tuple[str, ...] = ("scripts/secret_scan_testdata",)


def line_hits(text: str) -> list[tuple[int, str]]:
    """[(строка, тип), ...]: цельная строка-признак на отдельной строке — это и есть нарушение."""
    hits: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for name, rx in SECRET_RE:
            if rx.search(line):
                hits.append((lineno, name))
    return hits


def scan_dir(root: Path) -> list[tuple[str, int, str]]:
    """[(relpath, строка, тип), ...] по всем файлам каталога (рекурсивно)."""
    found: list[tuple[str, int, str]] = []
    if not root.is_dir():
        return found
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        try:
            data = p.read_bytes()
        except (OSError, PermissionError):
            continue
        if b"\x00" in data[:1024] or len(data) > MAX_BYTES:
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for lineno, stype in line_hits(text):
            found.append((p.as_posix(), lineno, stype))
    return found


def main(argv: list[str]) -> int:
    dirs = argv or list(DEFAULT_DIRS)
    root = Path.cwd()
    found: list[tuple[str, int, str]] = []
    for d in dirs:
        p = Path(d) if Path(d).is_absolute() else root / d
        found.extend(scan_dir(p))
    if found:
        for rel, lineno, stype in found:
            print(f"{rel}:{lineno}: ОШИБКА цельная строка-образец [{stype}]")
        print("цельные строки-образцы найдены; образцы держать склейкой частей, а не цельной строкой")
        return 1
    print("цельных строк-образцов не найдено: образцы хранятся склейкой частей")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
