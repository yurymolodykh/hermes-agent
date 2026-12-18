#!/usr/bin/env python3
"""ops-gitpush-secretcheck.py — предохранитель перед отправкой кода.

Один модуль, который ops-gitpush.py использует ДО сетевого вызова push, чтобы
увидеть, что именно уйдёт, и отделить отказ GitHub по защите секретов от
настоящего расхождения историй.

ПОЧЕМУ ОТДЕЛЬНЫЙ МОДУЛЬ: ops-gitpush.py — большой файл фиксации и отправки.
Предохранитель — это проверка содержимого (сканирование диапазона коммитов по
признакам секретов) и разбор ответа транспорта (классификация отказа). Обе вещи
не зависят от бюджета сети, снимков и реестра, поэтому вынесены сюда со своей
приёмкой (``--selftest``). Единственный источник признаков — единый набор
``scripts/secret_patterns.py`` платформы: импортируется, а НЕ копируется.

Три обязанности:

1. scan_rev_range — прогнать диапазон ``base..head`` по единому набору признаков и
   вернуть совпадения ``[{path, line, type, ...}]``. Проверяются ИМЕННО коммиты
   диапазона (то, что уйдёт), а не рабочее дерево и не только подготовленные
   файлы: ``git diff --no-renames base..head`` даёт патч из новизны, а не из дерева.
2. push_fuse_refusal — сформулировать отказ отправки с точным ``<путь>:<строка>`` и
   указанием «переписать коммит или обезвредить пример»; сам признак и значение
   ключа НЕ печатаются (только тип и место).
3. classify_push_failure — различать отказ защиты от секретов GitHub
   (``secret``: текст ``push protection``), настоящее расхождение историй
   (``divergent``: ``non-fast-forward``), отказ доступа (``auth``), обрыв связи
   (``network``) и неразбираемый случай (``unknown``). Возвращает
   ``(kind, detail)`` для старого транспортного кода и уведомлений.

Политика не меняется: при расхождении историй скрипт по-прежнему НЕ перезаписывает
историю и НЕ делает rebase. Предохранитель лишь добавляет проверку содержимого и
честный разбор отказа защитой.
"""
from __future__ import annotations

import importlib.util
import os
import re
import sys
import tempfile
import subprocess
from pathlib import Path

# ------------------------------------------------------------- признаки секретов
#
# Единый источник — scripts/secret_patterns.py платформы. Не дублируем набор:
# импортируем. ops-gitpush.py живёт в профиле оркестратора, а набор — в дереве
# hermes-agent, поэтому путь к скриптам платформы добавляется в sys.path.


#: Боевой каталог набора признаков — последний рубеж, когда рядом с модулем
#: каталога scripts/ нет (каталог доставки профиля: модуль лежит там без scripts/).
PRODUCTION_SCRIPTS_DIR = Path("/home/hermes/.hermes/hermes-agent/scripts")


def _platform_scripts_dir() -> Path:
    """Каталог scripts/, в котором РЕАЛЬНО лежит secret_patterns.py.

    Порядок поиска:
      1. явная переменная SECRET_PATTERNS_DIR — только если в ней есть файл набора;
      2. ``scripts/`` рядом с самим модулем (дерево hermes-agent);
      3. боевой каталог ``/home/hermes/.hermes/hermes-agent/scripts``.

    Проверяется наличие ФАЙЛА набора, а не каталога: пустая переменная давала
    ``Path("") == Path(".")`` и ``.is_dir() == True``, поэтому возвращался текущий
    каталог, где ``secret_patterns.py`` нет, и набор «недоступен» на живой голове
    (карточка t_6077a057). Пустое значение переменной — это НЕ задание каталога.
    """
    raw = (os.environ.get("SECRET_PATTERNS_DIR") or "").strip()
    if raw:
        from_env = Path(raw).expanduser()
        if (from_env / "secret_patterns.py").is_file():
            return from_env
    beside_module = Path(__file__).resolve().parent / "scripts"
    if (beside_module / "secret_patterns.py").is_file():
        return beside_module
    return PRODUCTION_SCRIPTS_DIR


def load_secret_patterns() -> list[tuple[str, re.Pattern]] | None:
    """Загрузить набор признаков из единого источника; None — набор недоступен.

    Возвращает [(имя, скомпилированный re.Pattern)] либо None (каталог/файл не
    найден — предохранитель не может проверять и должен сказать об этом честно).
    """
    scripts = _platform_scripts_dir()
    src = scripts / "secret_patterns.py"
    if not src.is_file():
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("gitpush_secret_patterns", src)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return [(name, re.compile(rx)) for name, rx in getattr(mod, "SECRET_PATTERNS", [])]


def _git(repo: Path, args: list[str], *, timeout: float = 120) -> tuple[int, str]:
    """Локальная git-команда в репозитории. Бюджета сети не касается."""
    try:
        p = subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                           text=True, timeout=timeout, check=False)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, f"таймаут {timeout:g}s"


# Пустой дерева-объект git — база для ветки без общего предка (весь её диф уйдёт).
_EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def push_range_base(repo: Path, remote_tip: str, local_tip: str) -> str:
    """База диапазона: верхушка, что УЖЕ на удалённом, иначе пустое дерево.

    Если удалённой ветки ещё нет (``remote_tip`` пуст) — база пустое дерево: уходит
    весь контент ветки, и именно его надо проверить. Если есть — база её верхушка.
    """
    if remote_tip and remote_tip.strip():
        return remote_tip.strip()
    return _EMPTY_TREE


def scan_rev_range(repo: Path, base: str, head: str,
                   patterns: list[tuple[str, re.Pattern]] | None = None) -> list[dict]:
    """Совпадения признаков секретов в диффе ``base..head``.

    Возвращает ``[{path, line, type}]``. Пустой список — чисто. Проверяются
    ИМЕННО коммиты диапазона (``git diff --no-renames base..head``, контент нового),
    а не рабочее дерево и не только подготовленные файлы.

    Значения ключей не возвращаются и не печатаются — только путь, строка и тип.
    Бинарные файлы и файлы с NUL в начале пропускаются (в диффе они не дают текста).
    """
    if patterns is None:
        patterns = load_secret_patterns()
    if not patterns:
        raise RuntimeError("набор признаков секретов недоступен (secret_patterns.py не найден)")
    rc, out = _git(repo, ["diff", "--no-renames", "-U0", f"{base}..{head}"])
    if rc != 0:
        raise RuntimeError(f"git diff {base}..{head} rc={rc}: {out.strip()[:200]}")

    hits: list[dict] = []
    cur_path: str | None = None
    line_no: int = 0
    for raw in out.splitlines():
        if raw.startswith("+++ "):
            cur_path = raw[4:].split("\t")[0]
            cur_path = cur_path.lstrip("b/") if cur_path.startswith("b/") else cur_path
            cur_path = "/dev/null" if cur_path == "/dev/null" else cur_path
            continue
        if raw.startswith("@@") and not raw.startswith("@@@"):
            # Номер строки нового файла из хунка: @@ -a,b +c,d @@
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", raw)
            line_no = int(m.group(1)) if m else line_no
            continue
        if raw.startswith(("+++", "---", "diff ", "index ", "new file", "deleted file")):
            continue
        if raw.startswith("+"):
            content = raw[1:]
            if content.startswith("+++"):
                continue
            if cur_path and cur_path != "/dev/null":
                for name, rx in patterns:
                    if rx.search(content):
                        hits.append({"path": cur_path, "line": line_no, "type": name})
                        break
                line_no += 1
    return hits


def push_fuse_refusal(repo: Path, branch: str, hits: list[dict]) -> str:
    """Сообщение-отказ предохранителя: точный путь, строка и тип признака.

    Перечисляются все совпадения; подсказка «переписать коммит или обезвредить
    пример». Значения ключей не печатаются.
    """
    lines = "\n".join(f"• {h['path']}:{h['line']} — совпадение признака {h['type']}"
                     for h in hits)
    return (f"❌ Предохранитель: в отправляемых коммитах ветки {branch} найдены "
            f"признаки секретов ({len(hits)}):\n{lines}\n"
            f"Отправка НЕ выполнена. Переписать коммит или обезвредить пример "
            f"(убрать реальное значение / заменить на фикстуру), затем повторить.")


#: Переменная-ключ явного обхода предохранителя. Предохранитель — отказ ДО сети;
#: без набора он НЕ должен молча пропускать отправку. Единственный разрешающий
#: обход — явная ``OPS_GITPUSH_ALLOW_UNSCANNED=1``, и он пишет событие в журнал.
FUSE_BYPASS_ENV = "OPS_GITPUSH_ALLOW_UNSCANNED"
#: Имя журнального события явного обхода (карточка t_6077a057).
FUSE_BYPASS_EVENT = "secret-fuse-bypassed"


def secret_fuse(repo: Path, branch: str, base: str, head: str,
                sc: list[tuple[str, re.Pattern]] | None = None) -> tuple[bool, str]:
    """Решение предохранителя перед push: ``(разрешить?, сообщение)``.

    Порядок (отказ ДО сети — смысл предохранителя):
      * Набор признаков недоступен (``sc`` пуст) — по умолчанию **запрет**:
        ``(False, ...)`` с инструкцией. Раньше такое разрешало отправку, и отказ
        приходил от GitHub уже после неё (карточка t_6077a057).
      * Обход — ТОЛЬКО ``OPS_GITPUSH_ALLOW_UNSCANNED=1``: ``(True, ...)`` с событием
        ``secret-fuse-bypassed`` и записью в журнал.
      * Набор загружен и в диапазоне ``base..head`` найдены признаки — ``(False, ...)``
        с точным ``<путь>:<строка>`` (см. ``push_fuse_refusal``).
      * Набор загружен и диапазон чист — ``(True, "")``.

    ``base`` — верхушка удалённого (``push_range_base``), ``head`` — локальная
    верхушка. Возвращаемый кортеж совместим с вызывающим кодом ``ops-gitpush.py``:
    первый элемент — разрешать ли отправку.
    """
    if sc is None:
        sc = load_secret_patterns()
    if not sc:
        if os.environ.get(FUSE_BYPASS_ENV) == "1":
            _log_fuse_event(FUSE_BYPASS_EVENT,
                           f"предохранитель обойдён явно ({FUSE_BYPASS_ENV}=1): отправка не проверена")
            return True, (f"предохранитель обойдён по явному разрешению "
                         f"({FUSE_BYPASS_ENV}=1) — сканирование не выполнялось")
        return False, ("предохранитель не может проверить: набор признаков недоступен "
                      "(secret_patterns.py не найден). Отправка НЕ выполнена. Почините загрузку "
                      "набора: восстановите scripts/secret_patterns.py рядом с модулем или в "
                      "/home/hermes/.hermes/hermes-agent/scripts, либо задайте "
                      "SECRET_PATTERNS_DIR на каталог с набором. Осознанный обход — только "
                      f"{FUSE_BYPASS_ENV}=1.")
    hits = scan_rev_range(repo, base, head, sc)
    if hits:
        return False, push_fuse_refusal(repo, branch, hits)
    return True, ""


def _log_fuse_event(event: str, detail: str) -> None:
    """Запись журнального события предохранителя (без зависимостей от ops-gitpush.py).

    Использует тот же аппарат журнала, если он доступен (``log_event`` на случай
    вызова из ops-gitpush.py), иначе не мешает работе: журнальная запись — не
    критичный путь решения, сам отказ/обход возвращается в кортеже.
    """
    try:
        from hermes_ops import log_event  # type: ignore
        log_event(event, detail)
    except Exception:
        try:
            import opslib  # type: ignore  # ops-gitpush.py кладёт opslib в sys.path
            opslib.log_event(event, detail)
        except Exception:
            pass


# ------------------------------------------------------------ разбор отказа push
#
# Отказ GitHub по защите секретов приходит из push-protection с текстом
# ``push protection`` и ссылкой …/security/secret-scanning/unblock-secret/<id>.
# Раньше такой ответ уходил в неразбираемый случай и печатался как
# «non-fast-forward … нужно решение человека» — уводя разбор в сторону. Теперь
# он узнаётся отдельно.
PUSH_PROTECTION_RE = re.compile(
    r"(?i)push protection|secret scanning|unblock-secret|блокировк[а-я]* секрет")
NON_FAST_FORWARD_RE = re.compile(r"(?i)non-fast-forward|не-fast-forward|"
                                 r"rejected.*fetch first|\[rejected\]")
NETWORK_RE = re.compile(
    r"(?i)could not resolve host|connection (?:timed out|reset|refused|aborted)"
    r"|network is unreachable|no route to host|temporary failure in name resolution"
    r"|failed to connect|operation timed out|early eof|rpc failed|ssl_error"
    r"|gnutls_handshake|remote end hung up")
AUTH_RE = re.compile(
    r"(?i)permission denied \(publickey\)|no supported authentication methods"
    r"|authentication failed|could not read from remote repository")


def classify_push_failure(rc: int, text: str) -> tuple[str, str]:
    """``secret`` | ``divergent`` | ``auth`` | ``network`` | ``unknown``.

    Порядок важен: отказ protection — ПЕРВЫЙ, он не должен сойти за расхождение.
    Возвращает (kind, detail-строка-для-журнала).
    """
    text = text or ""
    if PUSH_PROTECTION_RE.search(text):
        return "secret", "github заблокировал push: защита секретов (push protection, см. unblock-secret)"
    if NON_FAST_FORWARD_RE.search(text):
        return "divergent", "расхождение историй: non-fast-forward — решение человека/оркестратора"
    if AUTH_RE.search(text):
        return "auth", "отказ аутентификации ssh"
    if rc == 124 or NETWORK_RE.search(text):
        return "network", "обрыв/отсутствие связи"
    return "unknown", text.strip()[:300]


# Фикстура-признак собирается из двух частей, чтобы в исходнике не было
# неразрывной строки формы sk-proj-… (иначе предкоммитный сканер ловит сам модуль).
# В рантайме значение совпадает с набором признаков secret_patterns.py.
FIXTURE_SECRET = "sk-proj-" + "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789x"


# ---------------------------------------------------------------- self-test
#
# Критерии приёмки карточки:
#   1. коммит с образцом из scripts/secret_scan_testdata в диапазоне отправки даёт
#      отказ локально, до сети, с точным <путь>:<строка>; чистый диапазон проходит;
#   2. подставной ответ с ``push protection`` даёт ветку «секрет в коммите», а с
#      ``non-fast-forward`` — ветку «расхождение историй»;
#   3. selftest вызывается в 1 и 2 и завершается кодом 0.
def _run_selftest() -> int:
    ok = True

    def check(cond: bool, msg: str) -> None:
        nonlocal ok
        print(("OK  " if cond else "FAIL") + "  " + msg)
        if not cond:
            ok = False

    patterns = load_secret_patterns()
    check(patterns is not None and len(patterns) > 0,
          "единый набор признаков загружен из secret_patterns.py")

    # --- критерий t_6077a057: пустая/чужая переменная не подменяет каталог набора ---
    # ``Path("") == Path(".")`` и ``.is_dir()`` истинно: старая версия возвращала
    # текущий каталог, набор не находился, и живой предохранитель молча пропускал
    # отправку. Проверяется именно путь, а не «получилось загрузить».
    saved = os.environ.get("SECRET_PATTERNS_DIR")
    try:
        os.environ["SECRET_PATTERNS_DIR"] = ""
        empty_dir = _platform_scripts_dir()
        check((empty_dir / "secret_patterns.py").is_file(),
              f"пустая SECRET_PATTERNS_DIR -> каталог с набором ({empty_dir})")
        os.environ["SECRET_PATTERNS_DIR"] = "/nonexistent-t6077-patterns"
        missing_dir = _platform_scripts_dir()
        check((missing_dir / "secret_patterns.py").is_file(),
              f"несуществующая SECRET_PATTERNS_DIR -> откат на каталог с набором ({missing_dir})")
    finally:
        if saved is None:
            os.environ.pop("SECRET_PATTERNS_DIR", None)
        else:
            os.environ["SECRET_PATTERNS_DIR"] = saved

    # --- критерий 2 (t_6077a057): без набора — ОТКАЗ, обход только ALLOW_UNSCANNED ---
    # Проверяем сам решающий выключатель secret_fuse на пустом наборе (sc=[] —
    # «набор недоступен»), не завися от резервного каталога: пустой набор даёт
    # (False, ...), а OPS_GITPUSH_ALLOW_UNSCANNED=1 — (True, ...) + событие.
    deny, deny_msg = secret_fuse(Path("."), "main", _EMPTY_TREE, "HEAD", sc=[])
    check(deny is False and "набор признаков недоступен" in deny_msg,
          "пустой набор -> secret_fuse ЗАПРЕЩАЕТ отправку (False, ...)")
    os.environ[FUSE_BYPASS_ENV] = "1"
    allow, allow_msg = secret_fuse(Path("."), "main", _EMPTY_TREE, "HEAD", sc=[])
    check(allow is True and "обойдён по явному разрешению" in allow_msg,
          f"{FUSE_BYPASS_ENV}=1 -> secret_fuse разрешает (True, ...)")
    os.environ.pop(FUSE_BYPASS_ENV, None)

    # --- критерий 2: разбор ответов (без сети) ---
    kind1, _ = classify_push_failure(1,
        "remote: error: GH013: Repository rule violations found for refs/heads/x.\n"
        "remote:  - Secret detected (push protection) - unblock-secret/abc123\n"
        "To https://github.com/...")
    check(kind1 == "secret", f"ответ с 'push protection' -> ветка 'secret' (получено {kind1})")
    kind2, _ = classify_push_failure(1,
        "! [rejected] main -> main (non-fast-forward)\n"
        "error: failed to push some refs\n"
        "hint: Updates were rejected because the tip of your current branch is behind")
    check(kind2 == "divergent",
          f"ответ с 'non-fast-forward' -> ветка 'divergent' (получено {kind2})")

    # --- критерий 1: предохранитель на подставном репозитории ---
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        origin = d / "origin.git"
        repo = d / "repo"
        _git(d, ["init", "--bare", "-q", str(origin)])
        repo.mkdir()
        _git(repo, ["init", "-q", "-b", "main"])
        _git(repo, ["remote", "add", "origin", str(origin)])
        _git(repo, ["config", "user.email", "t@t"])
        _git(repo, ["config", "user.name", "T"])
        # Чистый первый коммит, публикуем верхушку на удалённом.
        (repo / "clean.txt").write_text("clean line\n", encoding="utf-8")
        _git(repo, ["add", "-A"])
        _git(repo, ["commit", "-q", "-m", "clean"])
        clean_sha = _git(repo, ["rev-parse", "HEAD"])[1].strip()
        # Удалённая верхушка = чистый коммит: база, от которой пойдёт диапазон
        # (в живом прогоне её даёт ls-remote/remote-tracking ref; здесь — прямо).
        _git(origin, ["update-ref", "refs/heads/main", clean_sha])
        _git(repo, ["update-ref", "refs/remotes/origin/main", clean_sha])
        remote_tip = clean_sha

        # Чистый диапазон (ничего нового) — должен пройти.
        clean_hits = scan_rev_range(repo, remote_tip, "HEAD", patterns)
        check(clean_hits == [], "чистый диапазон (после публикации) без совпадений")

        # Коммит с признаком секрета (вымышленная строка формы sk-proj-) —
        # должен пойматься локально, до сети.
        (repo / "leak.txt").write_text(
            "API key: " + FIXTURE_SECRET + "\n", encoding="utf-8")
        _git(repo, ["add", "-A"])
        _git(repo, ["commit", "-q", "-m", "leak"])
        hits = scan_rev_range(repo, remote_tip, "HEAD", patterns)
        has_leak = any(h["path"].endswith("leak.txt") for h in hits)
        check(has_leak, "коммит с секретом пойман в диапазоне (локально, до сети)")
        if hits:
            refusal = push_fuse_refusal(repo, "main", hits)
            exact = next((h for h in hits if h["path"].endswith("leak.txt")), hits[0])
            check(f"{exact['path']}:{exact['line']}" in refusal and "совпадение признака" in refusal,
                  f"точное <путь>:<строка> и имя признака в отказе: {exact['path']}:{exact['line']} ({exact['type']})")
            check("переписать коммит или обезвредить пример" in refusal.lower(),
                  "подсказка «переписать коммит или обезвредить пример» есть")

    print("ИТОГ:", "OK" if ok else "FAIL")
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        return _run_selftest()
    if "-h" in argv or "--help" in argv:
        print(__doc__)
        return 0
    print("использование: ops-gitpush-secretcheck.py --selftest", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
