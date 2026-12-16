"""Форма карточки в самом пути постановки — тот же порог, что `card-fit.py`, но автоматически.

Решение владельца 05.12.2026: «дописывай проверку формы карточки». До этого порог жил только
в CLI-скрипте `card-fit.py` и в обёртке `kanban-create-fit.sh`, то есть срабатывал лишь у того,
кто о нём помнил. Замер 05.12.2026 на живой доске: восемь карточек, созданных 02–03.12, стояли
в `todo` с вердиктами split/trim и нулём пунктов приёмки — тело не проходило порог, но доска
об этом молчала, потому что постановка шла мимо проверки.

Политика повторяет `card-fit.py` дословно:
  * PASS  (код 0) — создать;
  * TRIM  (код 1) — создать и вернуть замечание: карточка крупнее одного прогона. Это совет,
                     а не отказ: час — цель, а не потолок (жёсткий предохранитель 7200 с);
  * SPLIT (код 2) — отказать: тело требует деления на поставки, а не одного прогона;
  * NO_AC (код 3) — отказать: нет раздела критериев приёмки, проверять нечего.

Обход делается явно — `force_form=True` в инструменте `kanban_create` или `--force-form`
в `hermes kanban create`. Обход не молчит: на карточке остаётся событие
`form_gate_overridden` с вердиктом и текстом замечания.

Fail-open: если скрипт проверки не найден, не запускается или упал — карточка создаётся,
а вызывающий получает `warning`. Порог формы не должен становиться единой точкой отказа
постановки: недоступная проверка хуже, чем её отсутствие.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

#: Явный путь к скрипту проверки (для проб и нестандартных установок).
SCRIPT_ENV = "HERMES_CARD_FIT_SCRIPT"
#: `off`/`0` — выключить порог целиком (аварийный рубильник, а не ежедневный режим).
MODE_ENV = "HERMES_CARD_FORM_GATE"

VERDICTS = {0: "PASS", 1: "TRIM", 2: "SPLIT", 3: "NO_AC"}
#: Коды, при которых карточка НЕ создаётся без явного обхода.
BLOCKING = {2, 3}
_TIMEOUT_SECONDS = 20


def _hermes_home() -> Path:
    """Корень данных Hermes: `HERMES_HOME` (изолированный стенд), иначе `~/.hermes`."""
    env = (os.environ.get("HERMES_HOME") or "").strip()
    if env:
        return Path(env).expanduser()
    return Path.home() / ".hermes"


def _candidate_scripts() -> list[Path]:
    """Где искать `card-fit.py`, в порядке предпочтения.

    `HERMES_HOME` в живой сессии указывает на каталог профиля, а в стенде — на корень
    данных, поэтому проверяются оба прочтения: `<HERMES_HOME>/scripts/card-fit.py`
    и `<HERMES_HOME>/profiles/*/scripts/card-fit.py`. Явный `HERMES_CARD_FIT_SCRIPT`
    отменяет поиск целиком: стенд не должен наткнуться на проверку из чужого профиля.
    """
    explicit = (os.environ.get(SCRIPT_ENV) or "").strip()
    if explicit:
        return [Path(explicit).expanduser()]
    home = _hermes_home()
    out: list[Path] = [home / "scripts" / "card-fit.py"]
    roots = [home, home / ".hermes"]
    if not (os.environ.get("HERMES_HOME") or "").strip():
        # Без явного HERMES_HOME единственная опора — домашний каталог по умолчанию.
        roots.append(Path.home() / ".hermes")
    for root in roots:
        try:
            out.extend(sorted(root.glob("profiles/*/scripts/card-fit.py")))
        except OSError:
            pass
        out.append(root / "shared-skills" / "operations"
                   / "kanban-card-creation" / "scripts" / "card-fit.py")
    # Ровно тот скрипт, о котором говорит навык: библиотека профиля оркестратора.
    out.append(home / "profiles" / "01-orchestrator" / "scripts" / "card-fit.py")
    return out


def find_script() -> Optional[Path]:
    for path in _candidate_scripts():
        if path.is_file():
            return path
    return None


def gate_disabled() -> bool:
    return (os.environ.get(MODE_ENV) or "").strip().lower() in {"off", "0", "false", "no"}


#: Пометки проб/маркеров — заголовок без смысла, только чтобы «попробовать» канал.
_PROBE_TITLE = re.compile(r"(?i)\[?\s*(?:проб[а-я]*|probe|test|тест|провер)[а-я]*\s*\]?")
#: «Словечко»: одна лексема, которая ничего не называет без цифры/номера (big, c, cli).
_TOKEN = re.compile(r"^[^\W\d_]+$", re.UNICODE)


def check_title(title: str) -> Optional[str]:
    """Замечание к заголовку-мусору (неблокирующее) или ``None``.

    Аудит платформы (12.2026) зафиксировал мусорные заголовки «big», «c», «cli big»,
    «[ПРОБА]» — карточки-пробы без смысла, которые только шумят в очереди. Это совет,
    а не отказ: бэк-стоп формы не должен рушить постановку из-за одной строки. Пустой
    заголовок (``""``/whitespace) тоже помечается — он бесполезен на доске.

    Честное правило, без ложных срабатываний на рабочие короткие заголовки («Д5»,
    «Р14»): помечается либо явная проба/`[ПРОБА]`, либо «словечко» без цифры длиной
    ≤4 (big, c, cli), либо пустой заголовок.
    """
    t = (title or "").strip()
    if not t:
        return "заголовок пуст — назови поставку (что и для кого), а не оставляй пустую строку"
    if _PROBE_TITLE.fullmatch(t):
        return (f"заголовок {t!r} выглядит пробой/пометкой канала, а не поставкой — "
                "назови проверяемую поставку, иначе карточка уйдёт в автоархив как "
                "нестартованная (мусор «создано-не-стартовало»)")
    # «Словечко/набор словечек» без цифры и без разделителей поставки (big, c, cli,
    # «cli big») — заголовок без смысла, только шум. «Д5», «Р14 — исправить X» не ловятся:
    # в них есть цифра или длинное слово.
    if len(t) <= 12 and len(words := [w for w in re.split(r"[\s/|,;:«»\"'`()\[\]]+", t) if w]) <= 3:
        if all(len(w) <= 4 and _TOKEN.fullmatch(w) for w in words):
            return (f"заголовок {t!r} — короткие слова без номера/контекста; добавь, что именно "
                    "делаем (аудит платформы: «big», «c», «cli big» — мусор, засорял очередь)")
    return None


def check_card_form(
    title: str,
    body: str,
    assignee: Optional[str] = None,
    *,
    timeout: int = _TIMEOUT_SECONDS,
) -> dict:
    """Проверить тело перед постановкой.

    Возвращает словарь:
      ``rc``       — код проверки (0..3) или ``None``, если проверить не удалось;
      ``verdict``  — PASS / TRIM / SPLIT / NO_AC / UNCHECKED;
      ``blocked``  — True, если постановку нужно отклонить;
      ``text``     — вывод проверки (для сообщения об отказе/замечания);
      ``warning``  — почему проверить не удалось (при ``UNCHECKED``);
      ``script``   — путь к использованному скрипту.
    """
    if gate_disabled():
        return {"rc": None, "verdict": "PASS", "blocked": False, "text": "",
                "warning": f"порог формы выключен переменной {MODE_ENV}", "script": None}

    script = find_script()
    if script is None:
        return {"rc": None, "verdict": "UNCHECKED", "blocked": False, "text": "",
                "warning": "card-fit.py не найден — тело не проверено", "script": None}

    cmd = [sys.executable or shutil.which("python3") or "python3", str(script), "-"]
    if title:
        cmd += ["--title", str(title)]
    if assignee:
        cmd += ["--assignee", str(assignee)]
    try:
        proc = subprocess.run(
            cmd, input=str(body or ""), capture_output=True, text=True, timeout=timeout, check=False,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"rc": None, "verdict": "UNCHECKED", "blocked": False, "text": "",
                "warning": f"проверка формы не запустилась ({type(exc).__name__}: {exc})",
                "script": str(script)}

    rc = int(proc.returncode)
    text = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if rc not in VERDICTS:
        return {"rc": None, "verdict": "UNCHECKED", "blocked": False, "text": text[:4000],
                "warning": f"проверка формы вернула неизвестный код {rc}", "script": str(script)}
    _remark = check_title(title)
    return {"rc": rc, "verdict": VERDICTS[rc], "blocked": rc in BLOCKING,
            "text": text, "warning": "", "script": str(script),
            "title_remark": _remark}


def rejection_message(result: dict, *, tool: str = "kanban_create") -> str:
    """Готовый текст отказа: что не так и что делать дальше (без догадок)."""
    verdict = result.get("verdict") or "UNCHECKED"
    head = {
        "SPLIT": "тело требует деления на несколько поставок — это не одна карточка",
        "NO_AC": "в теле нет раздела критериев приёмки — проверять нечего",
    }.get(verdict, "тело не проходит порог формы")
    body = (result.get("text") or "").strip()
    override = ("Обход возможен и виден на доске: передай force_form=True"
                if tool == "kanban_create" else "Обход возможен: --force-form")
    return (
        f"Карточка не создана: {head} (вердикт {verdict}).\n\n"
        f"{body}\n\n"
        f"Правь тело: раздел приёмки — обязателен (1–4 проверяемых пункта), форма — по навыку "
        f"acceptance-driven-delivery. {override} — только если тело сознательно оставлено как есть, "
        f"с причиной в теле."
    )


__all__ = [
    "BLOCKING",
    "VERDICTS",
    "check_card_form",
    "check_title",
    "find_script",
    "gate_disabled",
    "rejection_message",
]
