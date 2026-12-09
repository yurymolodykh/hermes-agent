#!/usr/bin/env python3
"""Secret leak scanner for the pre-commit hook (lefthook.yml -> secret scan).

Зачем: предкоммитная проверка долго ловила только линт и артефакты, а утечку
ключей не ловил никто. Этот сканер ищет в подготовленных к коммиту файлах
признаки секретов: ключи провайдеров, приватные ключи, токены, строки
подключения, JWT. Шум на чистом коде не даёт, на найденном секрете останавливает
коммит и сообщает путь, строку и тип — но НЕ само значение ключа.

Исключения — только явные пути тестовых образцов (--allow), чтобы рабочие правки
проходили без замечаний, а фикстуры лежали в тестовом каталоге.

Использование (лефтхук передаёт список staged-файлов):
    python3 scripts/secret_scan.py -- files... [--allow тестовый-путь]

Код возврата: 0 — секретов не найдено; 1 — найдено (коммит блокируется),
сообщение называет файл, строку и тип.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

# Тип -> регулярное выражение. Только высоко-специфичные признаки, чтобы не
# блокировать чистый код (нет голых password=... по шаблону ключ=значение).
PATTERNS: list[tuple[str, re.Pattern]] = [
    ("aws-access-key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("github-pat", re.compile(r"ghp_[0-9A-Za-z]{36}")),
    ("provider-api-key", re.compile(r"\bsk-[A-Za-z0-9]{20,}")),
    ("slack-token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("private-key-block", re.compile(r"-{5}BEGIN(?: [A-Z0-9 ]+)? PRIVATE KEY-{5}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{5,}")),
    ("conn-string-with-credentials",
     re.compile(r"(?:mysql|postgres|postgresql|mongodb|redis|amqp|sftp)://[^\s/'\":]+:[^\s/'\"@]+@")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
]

# Явные пути тестовых образцов — единственные исключения (кроме пустых/бинарных).
DEFAULT_ALLOW: tuple[str, ...] = ("scripts/secret_scan_testdata",)

MAX_BYTES = 2 * 1024 * 1024  # больше не читаем (логи/архивы не в пред-коммите)


def scan_file(path: Path, allow: set[str], root: Path) -> list[tuple[int, str]]:
    """Возвращает [(строка, тип), ...] для одного файла, без значений ключей."""
    hits: list[tuple[int, str]] = []
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        rel = path.as_posix()
    if any(rel.startswith(a.rstrip("/")) for a in allow):
        return hits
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
        if not line.strip():
            continue
        for name, rx in PATTERNS:
            if rx.search(line):
                hits.append((lineno, name))
    return hits


def main(argv: list[str]) -> int:
    files: list[str] = []
    allow = set(DEFAULT_ALLOW)
    i = 0
    # Разрешаем и `python3 script.py a b`, и лефтхуковскую форму с -- файлами.
    while i < len(argv):
        arg = argv[i]
        if arg == "--allow":
            i += 1
            if i < len(argv):
                allow.add(argv[i])
        elif arg == "--":
            files.extend(argv[i + 1:])
            break
        elif arg.startswith("-"):
            pass
        else:
            files.append(arg)
        i += 1

    root = Path.cwd()
    found = False
    for f in files:
        p = Path(f)
        if not p.is_absolute():
            p = root / p
        if not p.exists() or not p.is_file():
            continue
        for lineno, stype in scan_file(p, allow, root):
            found = True
            # Значения ключей не печатаем — только путь, строку и тип.
            try:
                rel = p.relative_to(root)
            except ValueError:
                rel = p
            print(f"{rel}:{lineno}: ОШИБКА секрет [{stype}]")

    if found:
        print("секреты в подготовленных файлах найдены; коммит заблокирован")
        return 1
    print("секретов в подготовленных файлах не найдено")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
