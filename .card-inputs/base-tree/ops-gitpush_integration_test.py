#!/usr/bin/env python3
"""Интеграционный самотест предохранителя отправки (карточка t_2dfdf8b1).

Проверяет РЕАЛЬНЫЙ ops-gitpush-secretcheck.py (рабочая копия в этом дереве) по
критериям приёмки карточки:
  1. коммит с признаком секрета в диапазоне отправки -> ЛОКАЛЬНЫЙ отказ до сети
     с точным <путь>:<строка> и именем признака; чистый диапазон проходит;
  2. подставной ответ push с 'push protection' -> ветка 'secret' (секрет в коммите),
     с 'non-fast-forward' -> ветка 'divergent' (расхождение историй);
  3. весь самотест завершается кодом 0.
Единый набор признаков берётся импортом из scripts/secret_patterns.py (не копия).
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["SECRET_PATTERNS_DIR"] = str(HERE / "scripts")

spec = importlib.util.spec_from_file_location("gitpush_secretcheck", HERE / "ops-gitpush-secretcheck.py")
if spec is None or spec.loader is None:
    raise SystemExit("не загружается ops-gitpush-secretcheck.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def git(repo, args):
    r = subprocess.run(["git"] + args, cwd=str(repo), capture_output=True, text=True, check=False)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def main() -> int:
    ok = True

    def check(cond, msg):
        nonlocal ok
        print(("OK  " if cond else "FAIL") + "  " + msg)
        if not cond:
            ok = False

    sc = m.load_secret_patterns()
    check(sc and len(sc) > 0, "единый набор признаков загружен из scripts/secret_patterns.py")

    # --- критерий 2: разбор ответов push ---
    k1, _ = m.classify_push_failure(1,
        "remote: error: GH013: Repository rule violations (Secret detected, push protection) for refs/heads/x.\n"
        "remote:     - unblock-secret/1234\nTo https://github.com/acme/x.git")
    check(k1 == "secret", f"ответ с 'push protection' -> ветка 'secret' (получено {k1})")
    k2, _ = m.classify_push_failure(1,
        "! [rejected] main -> main (non-fast-forward)\nerror: failed to push some refs")
    check(k2 == "divergent", f"ответ с 'non-fast-forward' -> ветка 'divergent' (получено {k2})")
    k3, _ = m.classify_push_failure(128, "Permission denied (publickey).")
    check(k3 == "auth", f"отказ аутентификации -> ветка 'auth' (получено {k3})")
    k4, _ = m.classify_push_failure(128, "could not resolve host: github.com")
    check(k4 == "network", f"сетевая ошибка -> ветка 'network' (получено {k4})")

    # --- критерий 1: предохранитель на подставном репозитории ---
    with tempfile.TemporaryDirectory() as dd:
        d = Path(dd)
        origin = d / "origin.git"
        repo = d / "repo"
        git(d, ["init", "--bare", "-q", str(origin)])
        repo.mkdir()
        git(repo, ["init", "-q", "-b", "main"])
        git(repo, ["remote", "add", "origin", str(origin)])
        git(repo, ["config", "user.email", "t@t"])
        git(repo, ["config", "user.name", "T"])
        # Чистый коммит публикуем как удалённую верхушку (база диапазона).
        (repo / "clean.txt").write_text("clean\n")
        git(repo, ["add", "-A"])
        git(repo, ["commit", "-q", "-m", "clean"])
        clean_sha = git(repo, ["rev-parse", "HEAD"])[1].strip()
        git(origin, ["update-ref", "refs/heads/main", clean_sha])
        git(repo, ["update-ref", "refs/remotes/origin/main", clean_sha])

        # Чистый диапазон: предохранитель не мешает.
        assert m.scan_rev_range(repo, clean_sha, "HEAD", sc) == []
        check(True, "чистый диапазон (после публикации) — предохранитель пропускает")

        # Коммит с фикстурой признака — предохранитель БЛОКИРУЕТ локально.
        (repo / "leak.txt").write_text("key=" + m.FIXTURE_SECRET + "\n")
        git(repo, ["add", "-A"])
        git(repo, ["commit", "-q", "-m", "leak"])
        hits = m.scan_rev_range(repo, clean_sha, "HEAD", sc)
        exact = next((h for h in hits if h["path"].endswith("leak.txt")), hits[0] if hits else None)
        check(exact is not None, "коммит с признаком секрета в диапазоне пойман локально, до сети")
        refusal = m.push_fuse_refusal(repo, "main", hits) if hits else ""
        check(exact is not None and f"{exact['path']}:{exact['line']}" in refusal and "совпадение признака" in refusal.lower(),
              f"точное <путь>:<строка> и имя признака в отказе: {exact['path'] if exact else '?'}:{exact['line'] if exact else '?'}")
        check("переписать коммит или обезвредить пример" in refusal.lower(),
              "подсказка «переписать коммит или обезвредить пример» есть")

    print("ИТОГ:", "OK" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
