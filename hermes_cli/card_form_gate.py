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

    Дефект Д6 (приёмка волны 2, 12.2026): при постановке из профиля без собственного
    скрипта поиск от `HERMES_HOME` не доставал до корня данных и гейт молча fail-open
    («card-fit.py не найден — тело не проверено»). Если `HERMES_HOME` похож на каталог
    профиля (`<корень>/profiles/<имя>`), корень данных двумя уровнями выше тоже
    становится корнем поиска: актуальный скрипт оркестратора находится из любого
    профиля, а `<корень>/scripts/card-fit.py` — штатное место общей копии.
    """
    explicit = (os.environ.get(SCRIPT_ENV) or "").strip()
    if explicit:
        return [Path(explicit).expanduser()]
    home = _hermes_home()
    roots: list[Path] = [home]
    if home.parent.name == "profiles":
        # HERMES_HOME — каталог профиля; корень данных — на уровень выше `profiles/`.
        roots.append(home.parent.parent)
    roots.append(home / ".hermes")
    if not (os.environ.get("HERMES_HOME") or "").strip():
        # Без явного HERMES_HOME единственная опора — домашний каталог по умолчанию.
        roots.append(Path.home() / ".hermes")
    out: list[Path] = []
    for root in roots:
        out.append(root / "scripts" / "card-fit.py")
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


# ---------------------------------------------------------------------------
# Смысловые предупреждения (серия «Нарезка задач», 23.12.2026): машинная опора правилам
# «Замысел и границы», «Факты и источник», разделению исследования и производства и
# карточке проверяющего с дословным заказом. Совет, а не отказ: вердикты и ``blocked``
# этих правил не касаются. До этого правила жили только в личном ``card-sanity.py``
# оркестратора (урок 22.12.2026 — пресс-релиз СНО без блоков дошёл до владельца);
# в общем слое они срабатывают у всех оркестраторов — и в инструменте ``kanban_create``,
# и в CLI. Для документных карточек сверх совета действует блокирующий смысловой порог
# ниже (``card_semantic_blockers``).
# ---------------------------------------------------------------------------
DOC_PROFILE = "07-document-producer"
REVIEWER_PROFILE = "09-independent-reviewer"
#: Заголовки-маркеры внешнего текста: карточка прозы даже без признака профиля.
_DOC_TITLE_MARKERS = ("пресс-релиз", "релиз", "статья", "доклад", "требования заказчика", "методика")
_DOC_BLOCK_HEADS = {
    "Замысел и границы": re.compile(r"^\s*#{1,6}\s*Замысел\s+и\s+границы\b", re.IGNORECASE | re.MULTILINE),
    "Факты и источник": re.compile(r"^\s*#{1,6}\s*Факты\s+и\s+источник\b", re.IGNORECASE | re.MULTILINE),
}
_TODO_HEAD = re.compile(r"^\s*#{1,6}\s*Что\s+сделать\b.*$", re.IGNORECASE | re.MULTILINE)
_SOURCE_VERB = re.compile(
    r"(?i)\b(?:прочит\w*|свер(?:ь|ить|ивши|яй)|выпиш\w*|собер\w*|собрать|собира\w*|проанализ\w*)")
_SOURCE_PATH = re.compile(
    r"((?:/|~/|[\w.~-]+/)[\w./~<>-]{2,200}?\.(?:docx|doc|pdf|md|txt))(?![./\w-])", re.IGNORECASE)
_OUTPUT_LINE = re.compile(r"^\s*(?:ВЫХОД|OUTPUT)\s*:(.*)$", re.MULTILINE)
#: Карточка проверяющего: дословный заказ владельца (допустимы синонимичные заголовки).
_REVIEWER_ORDER_HEADS = (
    re.compile(r"^\s*#{1,6}\s*Заказ\s+владельц\w*\b", re.IGNORECASE | re.MULTILINE),
    re.compile(r"^\s*#{1,6}\s*Дословн\w*\s+заказ\w*\b", re.IGNORECASE | re.MULTILINE),
    re.compile(r"^\s*#{1,6}\s*Исходн\w*\s+заказ\w*\b", re.IGNORECASE | re.MULTILINE),
)


def _section_text(body: str, head_re: re.Pattern[str]) -> str:
    """Текст раздела от заголовка *head_re* до следующего заголовка любого уровня."""
    m = head_re.search(body)
    if not m:
        return ""
    rest = body[m.end():]
    nxt = re.search(r"^\s*#{1,6}\s+\S", rest, re.MULTILINE)
    return rest[:nxt.start()] if nxt else rest


def _quality_warnings(title: str, body: str, assignee: str) -> list[str]:
    out: list[str] = []
    # (а) карточка внешнего текста: обязательные смысловые блоки.
    if assignee == DOC_PROFILE or any(k in title.lower() for k in _DOC_TITLE_MARKERS):
        for name, head_re in _DOC_BLOCK_HEADS.items():
            if not head_re.search(body):
                out.append(f"нет блока „{name}“ — карточка внешнего текста: "
                           "заполни его до постановки")
    # (б) исследование и производство в одной карточке: 07 читает/сверяет 2+ файла-источника.
    if assignee == DOC_PROFILE:
        todo = _section_text(body, _TODO_HEAD)
        if todo and _SOURCE_VERB.search(todo):
            declared = {p.strip().strip("`").strip()
                        for m in _OUTPUT_LINE.finditer(body)
                        for p in re.split(r"[|,]", m.group(1)) if p.strip()}
            srcs = set()
            for m in _SOURCE_PATH.finditer(body):
                p = m.group(1).rstrip(".,;:)")
                if p.strip("`") in declared:
                    continue  # объявленный выход (сам документ), а не источник
                srcs.add(p)
            if len(srcs) >= 2:
                out.append("похоже на исследование и производство в одной карточке: "
                           "выделить факт-лист (06/04/05) и документ (07)")
    # (в) карточка проверяющего: дословный заказ и матрица «пункт заказа → доказательство».
    if assignee == REVIEWER_PROFILE:
        if not any(rx.search(body) for rx in _REVIEWER_ORDER_HEADS):
            out.append("нет блока „Заказ владельца“ с дословным текстом заказа — "
                       "приёмка сверит карточку, а не заказ")
        low = body.lower()
        if not ("пункт заказа" in low and "доказательств" in low):
            out.append("нет матрицы „пункт заказа → доказательство“ — "
                       "приёмке нечего предъявить по каждому пункту заказа")
    return out


def card_quality_warnings(title: str, body: str, assignee: Optional[str] = None) -> list[str]:
    """Смысловые предупреждения постановки: список строк, пустой если чисто.

    Чистая функция по тексту (без БД и файлов). Любое исключение внутри — пустой
    список: совет не имеет права ломать постановку (тот же fail-open, что и у
    порога формы).
    """
    try:
        return _quality_warnings(str(title or ""), str(body or ""), str(assignee or ""))
    except Exception:  # health: allow BLE001 -- an advisory check must never break filing
        return []


# ---------------------------------------------------------------------------
# Смысловой ПОРОГ внешнего текста (решение владельца 23.12.2026): те же дефекты,
# что выше советом, для документных карточек становятся отказом. Разбор владельца:
# пресс-релиз СНО — 6 редакций за 29,5 ч (тело карточки предписало структуру
# справки и вписало непроверенные факты); презентации Up Great — 4 круга за 7 ч
# («бренд-материалов нет» без источника); ТЗ «Гибридный полёт» — карточка
# стартовала до ответов на 7 вопросов. Смысловой дефект постановки ловится
# машиной до создания карточки, а не владельцем после кругов правок. Отказ идёт
# через ``blocked``/``verdict="NO_SEMANTICS"``: ``kanban_create`` и CLI возвращают
# его без обхода; ``force_form`` обходит с событием на карточке. Аварийный
# рубильник и недоступная проверка размера (UNCHECKED) не блокируют: fail-open
# порога сохранён.
# ---------------------------------------------------------------------------

#: Профили, чьи карточки — внешний текст: для них смысловой порог блокирующий.
DOC_PROFILES = (DOC_PROFILE, "06-contest-methodologist", "08-visual-media-designer")

#: Маркеры в заголовке: карточка прозы распознаётся и без признака профиля.
#: Границы слов обязательны: «дека» не должна ловить «декабрь», «статьи» — «застать».
_DOC_BLOCKING_TITLE_RE = re.compile(
    r"пресс-релиз|\bстать[яюи]\b|\bдоклад|требования заказчика|\bметодик|\bпрезентац"
    r"|\bдек[ауе]\b|сводная таблица",
    re.IGNORECASE)

#: Поля блока «Замысел и границы»: у каждого должно быть непустое значение.
_INTENT_FIELDS = ("Жанр", "Читатель", "Назначение", "Анти-цели")

_AC_HEAD_RE = re.compile(r"^\s*#{1,6}\s*Критерии\s+при[ёе]мк", re.IGNORECASE | re.MULTILINE)

#: Пункт критериев приёмки: нумерованная или маркированная строка.
_AC_ITEM_RE = re.compile(r"^\s*(?:\d+[.)]|[-*])\s+\S")

#: Путь с расширением — наблюдаемый признак критерия (файл — осязаемый выход).
_PATH_EXT_RE = re.compile(
    r"\S+\.(?:py|sh|md|json|ya?ml|csv|tsv|txt|pdf|docx?|xlsx?|pptx?|html?)\b", re.IGNORECASE)

#: Значения колонки источника, означающие «источника нет».
_EMPTY_SOURCE = {"", "—", "–", "-", "?", "—/?", "?/—"}


def _is_doc_card(title: str, assignee: str) -> bool:
    if (assignee or "").strip().lower() in DOC_PROFILES:
        return True
    return bool(_DOC_BLOCKING_TITLE_RE.search(title or ""))


def _intent_field_re(field: str) -> re.Pattern:
    """Строка поля: обычная, маркированная или заголовок; значение может быть в **bold**."""
    name = re.escape(field).replace("\\-", r"[-\s]")
    return re.compile(
        rf"^\s*(?:#{{1,6}}\s*)?(?:[-*]\s*)?(?:\*\*)?\s*{name}\s*(?:\*\*)?\s*[::]\s*(.*)$",
        re.IGNORECASE | re.MULTILINE)


def _empty_intent_fields(section: str) -> list[str]:
    """Поля «Замысел и границы» без значения (или без строки поля вовсе)."""
    empty = []
    for field in _INTENT_FIELDS:
        m = _intent_field_re(field).search(section)
        value = "" if m is None else m.group(1).replace("*", "").strip()
        if not value:
            empty.append(field)
    return empty


def _fact_rows_without_source(section: str) -> list[str]:
    """Строки таблицы «Факты и источник» с пустой третьей колонкой (или «—»/«?»)."""
    rows: list[tuple[str, list[str]]] = []
    for line in section.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if cells and all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
            continue  # разделитель шапки таблицы
        rows.append((line, cells))
    return [line for line, cells in rows[1:]  # первая строка — шапка таблицы
            if len(cells) >= 3 and cells[2] in _EMPTY_SOURCE]


def _observable_item(item: str) -> bool:
    """Наблюдаемый признак пункта приёмки: команда, путь с расширением или «→ ожидаемое»."""
    return ("`" in item or "→" in item or "->" in item or "rc=" in item or "YES" in item
            or bool(_PATH_EXT_RE.search(item)))


def _semantic_blockers(title: str, body: str, assignee: str) -> list[str]:
    if not _is_doc_card(title, assignee):
        return []
    out: list[str] = []
    intent_head = _DOC_BLOCK_HEADS["Замысел и границы"]
    facts_head = _DOC_BLOCK_HEADS["Факты и источник"]
    if not intent_head.search(body):
        out.append("нет блока «Замысел и границы» — допиши жанр, читателя, назначение, анти-цели")
    else:
        empty = _empty_intent_fields(_section_text(body, intent_head))
        if empty:
            out.append("в блоке «Замысел и границы» пусто: "
                       + ", ".join(f"«{f}»" for f in empty)
                       + " — заполни каждое поле (Жанр:, Читатель:, Назначение:, Анти-цели:)")
    if not facts_head.search(body):
        out.append("нет раздела «Факты и источник» — у каждой строки факта должен быть локатор источника")
    else:
        bad = _fact_rows_without_source(_section_text(body, facts_head))
        if bad:
            out.append(f"в «Факты и источник» {len(bad)} стр. без источника (пусто или «—»/«?»): "
                       + "; ".join(row[:80] for row in bad[:3]))
    unobserved = [ln.strip() for ln in _section_text(body, _AC_HEAD_RE).splitlines()
                  if _AC_ITEM_RE.match(ln) and not _observable_item(ln)]
    if unobserved:
        out.append("критерий приёмки без наблюдаемого признака (нет команды в обратных "
                   "апострофах, пути с расширением, «→», «rc=», «YES») — перепиши в "
                   "«действие → наблюдаемое»: " + "; ".join(it[:80] for it in unobserved[:3]))
    return out


def card_semantic_blockers(title: str, body: str, assignee: Optional[str] = None) -> list[str]:
    """Смысловые дефекты документной карточки: список причин отказа, пустой если чисто.

    Чистая функция по тексту (без БД и файлов). Любое исключение внутри — пустой
    список: недоступная проверка хуже, чем её отсутствие (тот же fail-open, что и
    у порога формы). Нетоковые карточки возвращают пустой список всегда.
    """
    try:
        return _semantic_blockers(str(title or ""), str(body or ""), str(assignee or ""))
    except Exception:  # health: allow BLE001 -- a semantic gate must never break filing
        return []


# ---------------------------------------------------------------------------
# Контракт карточки проверяющего (решение владельца 23.12.2026, разбор по пресс-
# релизу СНО): приёмка ред. 5 выдала 3 дефекта, 2 из них не воспроизводились в
# артефакте («около года», «наибольшим потенциалом» — 0 вхождений в ред. 5), а
# приёмка ред. 4 завершилась 13:40, когда ред. 5 уже существовала, и была закрыта
# как «перекрыто» только в 16:49. Гейт требует пять блоков в теле карточки для
# 09-independent-reviewer до её создания: (а) каждый дефект = дословная цитата из
# артефакта + команда проверки (grep) или номер строки; (б) отметка «редакция
# заморожена»; (в) правило снятия приёмки при появлении новой редакции;
# (г) вердикт — файл вердикта VERDICT-<предмет>.md, передаваемый в артефактах
# завершения; (д) при утверждающем вердикте в артефактах завершения передаётся
# принятая редакция файла-результата (sha256 совпадает) — решение владельца
# 24.12.2026: вердикт t_7a38d454 ушёл completed без артефактов и не дошёл файлом.
# Отказ через blocked/verdict="NO_REVIEWER"; force_form обходит с событием на карточке.
# Аварийный рубильник и недоступная проверка размера (UNCHECKED) не блокируют:
# fail-open порога сохранён (тот же закон, что у смыслового порога).
# ---------------------------------------------------------------------------

REVIEWER_VERDICT = "NO_REVIEWER"

_REVIEWER_CMD_RE = re.compile(r"grep|\bномер\s+стр[оа]к", re.IGNORECASE)

# Доставка вердикта владельцу (решение владельца 24.12.2026, сбой t_7a38d454:
# приёмка завершилась completed без артефактов — вердикт не дошёл файлом).
# Проверка (д) принимает именительный («принятая редакция», «принятый файл») и
# косые падежи («принятую редакцию») — шаблон ниже написан в косом падеже,
# скопированная строка обязана закрывать проверку сама.
_REVIEWER_DELIVERY_RE = re.compile(r"принят\w*\s+ред\w*|принятый\s+файл", re.IGNORECASE)
_REVIEWER_DELIVERY_TEMPLATE = (
    "Вердикт — файл вердикта VERDICT-<предмет>.md; в артефактах завершения "
    "передать файл вердикта и принятую редакцию файла-результата, если он есть "
    "(sha256 совпадает)")


def _reviewer_blockers(title: str, body: str, assignee: str) -> list[str]:
    if (assignee or "").strip().lower() != REVIEWER_PROFILE:
        return []
    low = (body or "").lower()
    out: list[str] = []
    if "дословная цитата" not in low:
        out.append("нет требования «дословная цитата» к каждому дефекту — добавь строку: "
                   "«Каждый дефект: дословная цитата из артефакта и команда проверки "
                   "(grep -n «фрагмент» файл) или номер строки»")
    elif not _REVIEWER_CMD_RE.search(low):
        out.append("нет команды проверки дефекта — добавь «grep» или «номер строки»: "
                   "«Каждый дефект: дословная цитата из артефакта и команда проверки "
                   "(grep -n «фрагмент» файл) или номер строки»")
    if "редакция заморожена" not in low and "предмет заморожен" not in low:
        out.append("нет отметки о заморозке — добавь строку: «Редакция заморожена: "
                   "приёмка идёт по указанной редакции»")
    if not ("при появлении новой редакции" in low and "снимается" in low):
        out.append("нет правила снятия приёмки — добавь строку: «При появлении новой "
                   "редакции приёмка снимается и перепроводится по новой редакции»")
    if not (("файл вердикта" in low or "verdict-" in low) and "артефакт" in low):
        out.append("нет требования файла вердикта в артефактах завершения — "
                   f"добавь строку: «{_REVIEWER_DELIVERY_TEMPLATE}»")
    if not (_REVIEWER_DELIVERY_RE.search(low) and "sha256" in low):
        out.append("нет требования передать принятую редакцию файла-результата "
                   "(нужны «принятая редакция» или «принятый файл» и «sha256») — "
                   f"добавь строку: «{_REVIEWER_DELIVERY_TEMPLATE}»")
    return out


def card_reviewer_blockers(title: str, body: str,
                           assignee: Optional[str] = None) -> list[str]:
    """Дефекты контракта карточки проверяющего: список причин отказа, пустой если чисто.

    Только для карточек с assignee 09-independent-reviewer. Чистая функция по
    тексту (без БД и файлов). Любое исключение внутри — пустой список: недоступная
    проверка хуже, чем её отсутствие (тот же fail-open, что у порога формы).
    """
    try:
        return _reviewer_blockers(str(title or ""), str(body or ""), str(assignee or ""))
    except Exception:  # health: allow BLE001 -- a reviewer-contract gate must never break filing
        return []


def _apply_blockers(result: dict, semantic: list[str], reviewer: list[str]) -> dict:
    """Слить блокеры (смысловые и контракт проверяющего) в вердикт проверки размера.

    SPLIT/NO_AC (дефекты размера) не перекрываются. При обеих группах вердикт
    NO_SEMANTICS (смысловой порог документной карточки первичен), причины
    прикладываются обе.
    """
    if not semantic and not reviewer:
        return result
    result = dict(result)
    result["blocked"] = True
    parts = []
    if semantic:
        parts.append("смысловой порог внешнего текста:\n"
                     + "\n".join(f"— {s}" for s in semantic))
    if reviewer:
        parts.append("контракт карточки проверяющего:\n"
                     + "\n".join(f"— {r}" for r in reviewer))
    block_text = "\n\n".join(parts)
    result["text"] = (str(result.get("text") or "") + "\n\n" + block_text).strip() or block_text
    if result["verdict"] not in ("SPLIT", "NO_AC"):
        result["verdict"] = "NO_SEMANTICS" if semantic else REVIEWER_VERDICT
    return result


def check_card_form(
    title: str,
    body: str,
    assignee: Optional[str] = None,
    *,
    timeout: int = _TIMEOUT_SECONDS,
) -> dict:
    """Проверить тело перед постановкой.

    Возвращает словарь:
      ``rc``          — код проверки (0..3) или ``None``, если проверить не удалось;
      ``verdict``     — PASS / TRIM / SPLIT / NO_AC / NO_SEMANTICS / UNCHECKED;
      ``blocked``     — True, если постановку нужно отклонить;
      ``text``        — вывод проверки (для сообщения об отказе/замечания);
      ``warning``     — почему проверить не удалось (при ``UNCHECKED``);
      ``script``      — путь к использованному скрипту;
      ``advisories``  — смысловые предупреждения (:func:`card_quality_warnings`),
                        на всех ветках возврата; вердикт и ``blocked`` не меняют.

    Смысловые отказы (:func:`card_semantic_blockers`) и отказы контракта
    проверяющего (:func:`card_reviewer_blockers`) добавляются к вердикту размера:
    ``blocked=True``, вердикт ``NO_SEMANTICS`` / ``NO_REVIEWER`` (SPLIT/NO_AC не
    перекрываются). Выключенный порог и недоступная проверка (UNCHECKED)
    не блокируют: fail-open порога сохранён.
    """
    advisories = card_quality_warnings(title, body, assignee)
    semantic = card_semantic_blockers(title, body, assignee)
    reviewer = card_reviewer_blockers(title, body, assignee)
    if gate_disabled():
        return {"rc": None, "verdict": "PASS", "blocked": False, "text": "",
                "warning": f"порог формы выключен переменной {MODE_ENV}", "script": None,
                "advisories": advisories}

    script = find_script()
    if script is None:
        return {"rc": None, "verdict": "UNCHECKED", "blocked": False, "text": "",
                "warning": "card-fit.py не найден — тело не проверено", "script": None,
                "advisories": advisories}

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
                "script": str(script), "advisories": advisories}

    rc = int(proc.returncode)
    text = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if rc not in VERDICTS:
        return {"rc": None, "verdict": "UNCHECKED", "blocked": False, "text": text[:4000],
                "warning": f"проверка формы вернула неизвестный код {rc}", "script": str(script),
                "advisories": advisories}
    _remark = check_title(title)
    return _apply_blockers(
        {"rc": rc, "verdict": VERDICTS[rc], "blocked": rc in BLOCKING,
         "text": text, "warning": "", "script": str(script),
         "title_remark": _remark, "advisories": advisories},
        semantic, reviewer)


def rejection_message(result: dict, *, tool: str = "kanban_create") -> str:
    """Готовый текст отказа: что не так и что делать дальше (без догадок)."""
    verdict = result.get("verdict") or "UNCHECKED"
    head = {
        "SPLIT": "тело требует деления на несколько поставок — это не одна карточка",
        "NO_AC": "в теле нет раздела критериев приёмки — проверять нечего",
        "NO_SEMANTICS": "документная карточка не проходит смысловой порог — "
                        "не заполнен замысел, локаторы фактов или наблюдаемые критерии",
        "NO_REVIEWER": "карточка проверяющего не проходит контракт приёмки — нет "
                       "требования дословной цитаты с командой проверки, отметки "
                       "«редакция заморожена», правила снятия приёмки, требования "
                       "файла вердикта в артефактах завершения или требования "
                       "принятой редакции файла-результата (sha256)",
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
    "DOC_PROFILES",
    "VERDICTS",
    "card_quality_warnings",
    "card_reviewer_blockers",
    "card_semantic_blockers",
    "check_card_form",
    "check_title",
    "find_script",
    "gate_disabled",
    "rejection_message",
]
