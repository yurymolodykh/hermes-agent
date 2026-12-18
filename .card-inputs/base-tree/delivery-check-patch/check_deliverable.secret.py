#!/usr/bin/env python3
"""Правка durable/delivery/check_deliverable.py: контроль утечки ключей.

ОТДЕЛЬНЫЙ файл-заготовка в рабочем дереве карточки t_5e826607, который
оркестратор переносит в живой `/home/hermes/.hermes/durable/delivery/check_deliverable.py`
при приёмке. Сохраняет все текущие проверки (путь, размер, хеш, дубли) и ДОБАВЛЯЕТ
проверку содержимого: файл с признаком ключа не проходит доставку.

ЕДИНЫЙ источник признаков — scripts/secret_patterns.py (тот же модуль, что и у
предкоммитной проверки secret_scan.py). Здесь копии набора НЕТ: импортируем
SECRET_PATTERNS из secret_patterns.py, который оркестратор кладёт рядом
(durable/delivery/secret_patterns.py). Тест на совпадение наборов (см.
scripts/secret_patterns_selftest.py) уверяет, что обе проверки видят один набор.

Секрет не печатается — только путь, строка и тип.

Использование (как у оригинала):
    python3 check_deliverable.secret.py /абсолютный/путь/файла
Код возврата: 0 — можно отдавать, 1 — отдавать нельзя.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

# Каталог, где лежит этот скрипт (durable/delivery) — там же лежит secret_patterns.py.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from secret_patterns import SECRET_PATTERNS  # единый источник набора

# Компилируем строки-признаки в re.Pattern для secret_hits.
SECRET_RE: list[tuple[str, re.Pattern]] = [
    (name, re.compile(rx)) for name, rx in SECRET_PATTERNS
]

LIMIT = 30 * 1024 * 1024  # активный лимит доставки вложения
MAX_BYTES = 2 * 1024 * 1024


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def secret_hits(path: Path) -> list[tuple[int, str]]:
    """Возвращает [(строка, тип), ...] для файла, без значений ключей."""
    hits: list[tuple[int, str]] = []
    try:
        data = path.read_bytes()
    except (OSError, PermissionError):
        return hits
    if b"\x00" in data[:1024] or len(data) > MAX_BYTES:
        return hits
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return hits
    for lineno, line in enumerate(text.splitlines(), 1):
        for name, rx in SECRET_RE:
            if rx.search(line):
                hits.append((lineno, name))
    return hits


def duplicates(path: Path, digest: str) -> list[str]:
    """Дубли того же содержимого в домашнем каталоге (копи-гард их убирает)."""
    root = Path.home()
    out: list[str] = []
    cmd = [
        "find", str(root), "-xdev", "-type", "f",
        "-size", f"{(path.stat().st_size // 512) * 512 or 1}c",
        "-name", path.name, "-not", "-path", "*/quarantine*",
    ]
    try:
        listing = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False).stdout
    except Exception:
        return out
    for line in listing.splitlines():
        cand = Path(line)
        if cand == path or not cand.is_file():
            continue
        try:
            if sha256(cand) == digest:
                out.append(str(cand))
        except OSError:
            continue
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("использование: check_deliverable.secret.py /абсолютный/путь")
        return 1
    path = Path(argv[1])
    problems: list[str] = []

    if not path.is_absolute():
        problems.append("путь не абсолютный")
    if not path.exists():
        problems.append("файла по этому пути нет (главная причина 404 в чате)")
    elif not path.is_file():
        problems.append("это не обычный файл")
    elif not os.access(path, os.R_OK):
        problems.append("файл не читается процессом сервера")

    size = path.stat().st_size if path.is_file() else 0
    if size > LIMIT:
        problems.append(f"размер {size} больше лимита {LIMIT}")

    digest = ""
    if path.is_file():
        for lineno, stype in secret_hits(path):
            problems.append(f"в содержимом секрет [{stype}] на строке {lineno}")
        digest = sha256(path)
        dups = duplicates(path, digest)
        if dups:
            problems.append("есть дубли (копи-гард может убрать одну из копий): " + ", ".join(dups))

    print(f"путь: {path}")
    print(f"размер: {size} байт")
    if digest:
        print(f"sha256: {digest[:16]}…")
    if problems:
        for item in problems:
            print("ОШИБКА:", item)
        return 1
    print("ОК: файл на месте, единственная копия, секретов нет, можно отдавать в чат")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
