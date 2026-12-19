#!/usr/bin/env python3
"""Гейт выпуска документов: сверка с редполитикой проекта.

Процедура из навыка `document-quality` (гейт «сверено с редполитикой проекта»):

 1. Найти политику в каталоге документа и выше до заданного --project.
    Без --project поиск ограничен каталогом документа; общий файл не читается.
 2. Сверить четыре вещи: обращение и подпись, стоп-слова, регистр/оформление,
    правила площадки (подпись об ИИ, МСК, марки).
 3. Выдать строку отчёта о выпуске:
      редполитика: <путь к файлу> — сверено
      редполитика: файла нет — работа по ядру

Отсутствие файла политики НЕ блокирует выпуск: это сигнал завести политику,
а не дефект документа. Код возврата 1 — только прямой конфликт с найденным
файлом (запрещённая форма присутствует, марка искажена, форма противоречит
правилу политики). Отсутствие требуемого элемента (подпись об ИИ, МСК) —
замечание к исправлению, не блокер.

Область действия: гейт применяется к документу, который выпускается сейчас. Прогон на уже
выпущенном файле — проба процедуры (--probe): файл не правится, и вывод не является требованием
перевыпуска. Ретро-проверка архива гейтом не выполняется.

Использование:
    python3 redpolitika_gate.py <документ.html|.md|.txt> [--project DIR] [--json] [--probe]
"""

from __future__ import annotations

import argparse
import html
import json
import os
import stat
import re
import sys
from pathlib import Path

PROJECT_MARKERS = (".agents", ".git", "pyproject.toml", "package.json", "README.md")
AI_SIGNATURE = "Документ создан Фондом НТИ при помощи мультиагентного генеративного ИИ"
TEXT_SUFFIXES = {".html", ".htm", ".md", ".txt", ".rst"}

# Признак «политика прямо оставляет запрещённую форму допустимой» (нормативный текст,
# цитата). Берётся только из колонки «Почему» и только в этих формулировках: иначе
# строка с пометкой «в статье допустимо …» о другой форме глушила бы реальное нарушение.
CONDITIONAL_HINT = re.compile(
    r"в нормативном тексте остаётся|только при цитировании|допустимо при цитировании"
    r"|разрешено при цитировании|допустимо в цитат",
    re.I,
)

# Токены, у которых одиночное слово ложно ловит нейтральный технический смысл.
# «генерация» в политике — про создание текста моделью («нейросеть написал» рядом),
# а не про выработку электроэнергии или раздел спецификации «Генерация изображений».
# Поэтому проверяется только связка с текстовым объектом генерации.
CONTEXT_RULES = {
    "генерация": (r"(?i)генераци\w*\s+(?:текст|контент|документ|ответ|письм|стат"
                  r"|описан|заголов|абзац)"),
}

# Знаки, которые не эмодзи, хотя попадают в маску пиктографов (U+2300–23FF, U+2600–27BF):
# разрешаются ТОЧНЫМ ПЕРЕЧИСЛЕНИЕМ после поиска, а не вырезанием диапазона — вырезание
# диапазона уже один раз убрало ловлю настоящих пиктографов (✅ ❌ ⚡ ❗ ⛔ ✨ ❤ ☀ ➕ ➡).
#
# TYPOGRAPHY_SYMBOLS — типографские знаки: политика называет ☐ псевдографикой и допускает
# её в методическом стандарте; ✓ ✔ ⚠ ★ — знаки разметки, не пиктограммы.
TYPOGRAPHY_SYMBOLS = frozenset("☐✓✔⚠★")

# ENGINEERING_SYMBOLS — инженерная нотация и парные к галочкам «минусовые» знаки.
# Формулы и чертежи пишут этими глифами (⌀ диаметр, ⌊x⌋, ⎧⎨⎩ — система), а ✗ ✘ ✖ ✕ —
# парные ✓ ✔ знаки разметки: разрешать плюс и запрещать минус — асимметрия, не норма.
# Класс «эмодзи» этим не ослабляется: любой знак вне перечисления остаётся конфликтом.
ENGINEERING_SYMBOLS = frozenset(
    "⌀〈〉⌈⌉⌊⌋⌜⌝⌞⌟⎧⎨⎩⎫⎬⎭⏱"   # U+2300–23FF: инженерная нотация
    "✗✘✖✕"                    # U+2715–2718: «минусовые» галочки, парные ✓ ✔
)

# Знаки, которые маска пиктографов находит, но которые эмодзи не являются.
ALLOWED_SYMBOLS = TYPOGRAPHY_SYMBOLS | ENGINEERING_SYMBOLS


# ---------------------------------------------------------------- поиск политики
def find_policy(start: Path, project_root: Path) -> tuple[Path | None, str, str | None]:
    """Открывать каждый компонент относительно закреплённого дескриптора."""
    if not start.is_relative_to(project_root):
        return None, "не найден", None
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fds = []
    try:
        fds.append(os.open(project_root, directory_flags))
        for part in start.relative_to(project_root).parts:
            fds.append(os.open(part, directory_flags, dir_fd=fds[-1]))
        paths = [project_root]
        for part in start.relative_to(project_root).parts:
            paths.append(paths[-1] / part)
        for parent_fd, parent in zip(reversed(fds), reversed(paths)):
            try:
                agents_fd = os.open('.agents', directory_flags, dir_fd=parent_fd)
            except OSError:
                continue
            try:
                try:
                    fd = os.open('redpolitika.md', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=agents_fd)
                except OSError:
                    continue
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        continue
                    with os.fdopen(fd, 'r', encoding='utf-8', errors='replace', closefd=False) as stream:
                        return parent / '.agents' / 'redpolitika.md', 'текущий каталог', stream.read()
                finally:
                    os.close(fd)
            finally:
                os.close(agents_fd)
    except OSError:
        pass
    finally:
        for fd in reversed(fds):
            os.close(fd)
    return None, 'не найден', None


def project_root_of(path: Path) -> Path | None:
    for cand in (path, *path.parents):
        if (cand / ".agents" / "redpolitika.md").is_file():
            return cand
        if any((cand / m).exists() for m in PROJECT_MARKERS):
            return cand
    return None


# ------------------------------------------------------------ извлечение текста
def normalize_document(raw: str, suffix: str) -> str:
    """Нормализация уже прочитанного текста документа (без открытия по имени)."""
    if suffix.lower() in {".html", ".htm"}:
        raw = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", raw)
        raw = re.sub(r"(?is)<!--.*?-->", " ", raw)
        raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    raw = html.unescape(raw)
    raw = re.sub(r"[ \t\r\f\v]+", " ", raw)
    # теги заменяются пробелом: убираем пробел, прилипший к знаку до него
    return re.sub(r"\s+([!?.,;:)\]»])", r"\1", raw)


def read_document_inside(document: Path, root: Path) -> str | None:
    """Прочитать документ ровно один раз дескрипторным обходом от корня.

    Оба обращения к документу в run() обязаны использовать этот ЕДИНСТВЕННЫЙ
    дескрипторный результат: повторного открытия по имени не происходит, поэтому
    подмена файла или каталогов между проверкой и чтением не может привести текст
    из чужого корня. Каждое звено пути открывается O_NOFOLLOW относительно
    закреплённого дескриптора; если любой компонент — символическая ссылка
    (включая сам файл), открытие падает и возвращается None — чужие корни не читаются.
    """
    try:
        rel = document.relative_to(root)
    except ValueError:
        return None
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fds = []
    try:
        fds.append(os.open(root, directory_flags))
        *dirs, name = rel.parts
        for part in dirs:
            fds.append(os.open(part, directory_flags, dir_fd=fds[-1]))
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                        dir_fd=fds[-1])
        except OSError:
            return None
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            chunks = []
            while True:
                chunk = os.read(fd, 1 << 16)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks).decode("utf-8", errors="replace")
        finally:
            os.close(fd)
    except OSError:
        return None
    finally:
        for fd in reversed(fds):
            os.close(fd)


def lines_of(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


# ------------------------------------------------- разбор правил из самой политики
def banned_rows(policy: str) -> list[dict]:
    """Строки раздела «Словарь: запрещено / принято» с проверяемыми токенами.

    Берём только то, что извлекается механически: токены в «ёлочках» из первой
    колонки таблицы. Строка без «ёлочек» правилом для скрипта не становится —
    это честно печатается как «не проверено механически».

    Кроме запрещённых токенов запоминаем принимаемые формы из колонки «Принято»
    (`accepted`): запрет сравнивается регистронезависимо, поэтому без этого списка
    правильная «Up Great» попадала бы под запрет «up great». Совпадение с
    принимаемой формой — не нарушение.
    """
    rows, in_section = [], False
    for line in policy.splitlines():
        if line.startswith("## "):
            in_section = "Словарь" in line
            continue
        if not in_section or not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3 or set(cells[0]) <= set("-: "):
            continue
        tokens = re.findall(r"«([^»]+)»", cells[0])
        if not tokens:
            continue
        accepted = re.findall(r"«([^»]+)»", cells[1]) if len(cells) > 1 else []
        rows.append({
            "tokens": tokens,
            "accepted": accepted,
            "lower_only": bool(re.search(r"строчн", cells[0], re.I)),
            "conditional": bool(CONDITIONAL_HINT.search(cells[2] if len(cells) > 2 else "")),
            "raw": cells[0],
        })
    return rows


def numbering_rules(policy: str) -> list[str]:
    """Явные правила оформления из раздела «Оформление» (для ручной сверки)."""
    rules, in_section = [], False
    for line in policy.splitlines():
        if line.startswith("## "):
            in_section = "Оформление" in line
            continue
        if in_section and line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 2 and not set(cells[0]) <= set("-: "):
                rules.append(cells[0])
    return rules


# ------------------------------------------------------------------- проверки
def check_stop_words(text: str, rows: list[dict], is_letter: bool = False) -> list[dict]:
    """Сверка стоп-слов. Возвращает находки; конфликт — только прямой запрет.

    Три правила, чтобы не выдавать ложных «не сверено»:
      * принимаемая форма из колонки «Принято» (`accepted`) — не нарушение, даже если
        регистронезависимый запрет её ловит (правильная «Up Great» при запрете «up great»);
      * строка с `conditional` (политика прямо оставляет форму допустимой в нормативном
        тексте / цитате) даёт `замечание` и ручную сверку, а не конфликт — но в письме
        связка «является» остаётся конфликтом: политика фиксирует 0 вхождений в письмах;
      * токены из `CONTEXT_RULES` проверяются только в связке со своим объектом
        («генерация текста», а не «генерация электроэнергии»).
    """
    out, checked = [], 0
    for row in rows:
        for token in row["tokens"]:
            checked += 1
            if token in CONTEXT_RULES:
                hits = re.findall(CONTEXT_RULES[token], text)
            else:
                pat = re.escape(token)
                if row["lower_only"]:
                    pat = rf"(?<![А-ЯЁA-Z]){pat}(?![А-ЯЁA-Z])"
                else:
                    pat = rf"(?i){pat}"
                hits = re.findall(pat, text)
            if row.get("accepted"):
                # Сравнение точное: запрещённая «up great» строчными не равна принятой
                # «Up Great», поэтому правильная форма исключается, а искажённая — нет.
                accepted_exact = set(row["accepted"])
                hits = [h for h in hits if h not in accepted_exact]
            if not hits:
                continue
            if row["conditional"]:
                verdict = "конфликт" if is_letter else "замечание"
                detail = (f"форма «{token}» — {len(hits)} вхожд.; правило политики: "
                          f"{row['raw']} — политика допускает её в нормативном тексте, "
                          "сверить контекст вручную")
                if is_letter:
                    detail += "; в письме связки быть не должно (0 вхождений по политике)"
            else:
                verdict, detail = "конфликт", (
                    f"запрещённая форма «{token}» — {len(hits)} вхожд.; "
                    f"правило политики: {row['raw']}")
            out.append({"check": "стоп-слова проекта", "verdict": verdict, "detail": detail})
    if not out:
        out.append({"check": "стоп-слова проекта", "verdict": "ок",
                    "detail": f"проверено токенов: {checked} из {sum(len(r['tokens']) for r in rows)}"})
    return out


def check_typography(text: str) -> list[dict]:
    res = []
    straight = re.findall(r'"[^"\n]{2,40}"', text)
    res.append({"check": "кавычки", "verdict": "конфликт" if straight else "ок",
                "detail": (f"прямых кавычек «\"»: {len(straight)}, норма — «ёлочки»"
                           if straight else "прямых кавычек нет")})
    # Содержимое блоков кода (```) к тексту документа не относится: пути, команды и
    # идентификаторы внутри них не проверяются правилами знаков ниже.
    prose = re.sub(r"(?s)```.*?```", " ", text)
    short_dash = re.findall(r"\w – \w", prose)
    res.append({"check": "тире", "verdict": "замечание" if short_dash else "ок",
                "detail": (f"среднее тире « – » с пробелами: {len(short_dash)}, "
                           f"норма — длинное « — »" if short_dash else "короткого тире нет")})
    hyphen_dash = re.findall(r"\w - \w", prose)
    res.append({"check": "тире",
                "verdict": "конфликт" if hyphen_dash else "ок",
                "detail": (f"дефис между словами вместо тире: {len(hyphen_dash)}, "
                           f"норма — длинное « — » с пробелами" if hyphen_dash
                           else "дефиса в роли тире нет")})
    # Числовой диапазон: настоящий диапазон — отдельный числовой токен вида «5-7»,
    # «2020-2026», «10-15». Ложные срабатывания дают токены с нецифровыми символами:
    # ISO-дата (2026-12-09), дата и номер в имени файла/пути (…-2026-11-27.md, …/skill-audit-2026-11-27/),
    # номера версий и обозначения стандартов (ГОСТ Р 12345-67, ISO 9001-2015). Оставляем только
    # «чистые» числовые токены, затем выкидываем ISO-даты (3+ групп) в любом месте.
    _range_prose = re.sub(
        r"\b(?:ГОСТ(?:\s+Р)?|ОСТ|ТУ|ISO|IEC|СТО|EN|МЭК|ИСО)\s+[\d.]*[\d]+-[\d.]*[\d]+\b",
        " ", prose)
    _range_prose = re.sub(r"\S+", lambda m: m.group()
                          if re.fullmatch(r"\d+(?:-\d+)*", m.group()) else " ", _range_prose)
    _range_prose = re.sub(r"\b\d{4}-\d{1,2}-\d{1,2}\b", " ", _range_prose)
    range_no_space = re.findall(r"\d-\d", _range_prose)
    res.append({"check": "числовой диапазон",
                "verdict": "конфликт" if range_no_space else "ок",
                "detail": (f"диапазон через дефис без пробелов: {len(range_no_space)}, "
                          f"норма — тире « — » с пробелами" if range_no_space
                          else "диапазонов через дефис нет")})
    # Пиктографические эмодзи: основной блок U+1F300–1FAFF плюс знаковые блоки
    # U+2600–27BF, U+2B00–2BFF, U+2300–23FF (там ✅ ❌ ⚡ ❗ ⛔ ✨ ❤ ☀ ➕ ➡).
    # Из найденного вычитаются ТОЛЬКО перечисленные ALLOWED_SYMBOLS (типографские знаки
    # и инженерная нотация) точным сравнением: диапазоны не вырезаются, чтобы не потерять
    # ловлю самих пиктографов.
    emoji = [c for c in re.findall(
        "[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF]", text)
        if c not in ALLOWED_SYMBOLS]
    res.append({"check": "эмодзи", "verdict": "конфликт" if emoji else "ок",
                "detail": (f"эмодзи: {len(emoji)}, в документах их нет"
                           if emoji else "эмодзи нет")})
    yo = len(re.findall(r"[ёЁ]", text))
    e_only = len(re.findall(r"(?:все|еще|нее|чем|также)\b", text))
    res.append({"check": "буква «ё»", "verdict": "замечание" if e_only and not yo else "ок",
                "detail": (f"«ё»: {yo}; возможных «е» вместо «ё»: {e_only} — сверить вручную"
                           if e_only and not yo else f"«ё»: {yo}, последовательно")})
    return res


# ------------------------------------------------------------------ новые правила 2026-12-10 (СЛОТ-5, СЛОТ-7, СЛОТ-8)
RUS_MONTH_NUM = {
    "январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6,
    "июл": 7, "август": 8, "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12,
}
RUS_MONTH_RE = (
    r"январ\w*|феврал\w*|март\w*|апрел\w*|ма[йя]|июн\w*|июл\w*|август\w*"
    r"|сентябр\w*|октябр\w*|ноябр\w*|декабр\w*"
)
ABBREV_LIST = ["БВС", "БАС", "ГСУ", "КОЗ", "СНО"]
NUMERIC_DATE_RE = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b")
VERBAL_DATE_RE = re.compile(r"\b(\d{1,2})\s+(" + RUS_MONTH_RE + r")\s+(\d{4})\b")
POLYOT_E_RE = re.compile(r"\bполет\w*\b")
POLYOT_YO_RE = re.compile(r"\bполёт\w*\b")


def nonliteral(text: str) -> str:
    """Текст без блоков кода, инлайн-кода и содержимого цитат (ёлочки/лапки).

    Правила 2026-12-10 (дата, «полет/полёт», аббревиатуры) применяются только к
    собственному тексту документа: код и цитаты — не проверяются (работа 4).
    Содержимое заменяется пробелами, чтобы не ловить слова внутри них.
    """
    t = re.sub(r"(?s)```.*?```", " ", text)
    t = re.sub(r"(?s)`[^`\n]+`", " ", t)
    t = re.sub(r"«[^»]*»", " ", t)
    t = re.sub(r"„[^“]*”", " ", t)
    return t


def _month_num(name: str) -> int | None:
    for stem, num in RUS_MONTH_NUM.items():
        if name.startswith(stem):
            return num
    return None


def check_date_format(text: str, path: Path) -> list[dict]:
    """СЛОТ-7: дата по жанрам — проза словесно, таблицы/реквизиты числово.

    Конфликт — одна и та же дата в одном документе в двух форматах (смешение).
    Замечание — в документе есть и числовые, и словесные даты (разные даты):
    непоследовательный стиль. Дата в единственном формате — ок (не мешаем).
    Жанр (расширение и наличие таблиц) управляет ожидаемым форматом в тексте
    замечания, а не превращает одиночный формат в нарушение.
    """
    t = nonliteral(text)
    numeric = set()
    for d, m, y in NUMERIC_DATE_RE.findall(t):
        numeric.add((int(d), int(m), int(y)))
    verbal = set()
    for d, m, y in VERBAL_DATE_RE.findall(t):
        mn = _month_num(m)
        if mn:
            verbal.add((int(d), mn, int(y)))
    has_tables = bool(re.search(r"<table\b|<p>\s*\|", text, re.I)) or bool(
        re.search(r"^\s*\|.*\|\s*$", text, re.M))
    genre_hint = ("таблицы/реквизиты — числовая `дд.мм.гггг`" if has_tables
                 else "проза — словесная (число месяц год)")
    both = numeric & verbal
    if both:
        s = "; ".join(f"{d:02d}.{m:02d}.{y}" for d, m, y in sorted(both))
        return [{"check": "формат даты",
                 "verdict": "конфликт",
                 "detail": (f"одна и та же дата в двух форматах: {s}; "
                           f"жанр: {genre_hint}")}]
    if numeric and verbal:
        return [{"check": "формат даты",
                 "verdict": "замечание",
                 "detail": (f"в документе и числовые, и словесные даты "
                           f"({len(numeric)}/{len(verbal)}); жанр: {genre_hint}")}]
    return [{"check": "формат даты", "verdict": "ок",
             "detail": f"даты в одном формате; жанр: {genre_hint}"}]


def check_polyot(text: str) -> list[dict]:
    """СЛОТ-8: «полет»/«полёт» в одном документе не смешивать."""
    t = nonliteral(text)
    e = POLYOT_E_RE.findall(t)
    yo = POLYOT_YO_RE.findall(t)
    if e and yo:
        return [{"check": "«полет/полёт»",
                 "verdict": "замечание",
                 "detail": (f"два написания в одном документе: «{e[0]}» ×{len(e)} "
                           f"и «{yo[0]}» ×{len(yo)}; выбрать одну форму по жанру "
                           "(официальное — как в ТЗ, промо — «полёт»)")}]
    return [{"check": "«полет/полёт»", "verdict": "ок",
             "detail": "написание «полет/полёт» едино " + (f"({len(e or yo)} вхожд.)" if (e or yo) else "")}]


def check_abbrev(text: str) -> list[dict]:
    """СЛОТ-5: аббревиатуры БВС, БАС, ГСУ, КОЗ, СНО — расшифровка при первом употреблении.

    Покрытие аббревиатуры: в документе есть раздел терминов (заголовок «Термин…»)
    либо рядом с аббревиатурой есть расшифровка «название (далее — АББР)».
    Аббревиатура употреблена без расшифровки и без раздела терминов — замечание.
    """
    t = nonliteral(text)
    has_term_section = bool(re.search(r"(?i)термин\w*", t))
    used = [a for a in ABBREV_LIST if re.search(rf"\b{a}\b", t)]
    if not used:
        return [{"check": "аббревиатуры", "verdict": "ок",
                 "detail": "аббревиатур из списка (БВС, БАС, ГСУ, КОЗ, СНО) нет"}]
    if has_term_section:
        return [{"check": "аббревиатуры", "verdict": "ок",
                 "detail": "есть раздел терминов — аббревиатуры расшифрованы ({})".format(
                     ", ".join(used))}]
    uncovered = [a for a in used
                 if not re.search(rf"[А-Яа-яЁё][А-Яа-яЁё]{{2,}}\s+\((?:далее\s*[—\-–]\s*)?{a}\)", t)]
    if uncovered:
        return [{"check": "аббревиатуры",
                 "verdict": "замечание",
                 "detail": ("первое употребление без расшифровки рядом и без раздела "
                           "терминов: " + ", ".join(uncovered) + "; норма — «название "
                           "(далее — АББР)» или раздел «Термины и определения»")}]
    return [{"check": "аббревиатуры", "verdict": "ок",
             "detail": "аббревиатуры с расшифровкой рядом"}]


def check_brand(text: str) -> list[dict]:
    bad = re.findall(r"UpGreat|Ап Грейт|up great|UP GREAT(?! )", text)
    return [{"check": "марка", "verdict": "конфликт" if bad else "ок",
             "detail": (f"искажённая марка: {sorted(set(bad))}, норма — «Up Great»"
                        if bad else "«Up Great» искажений нет")}]


def check_address_and_sign(text: str, lines: list[str], raw: str = "") -> list[dict]:
    greeting = [ln for ln in lines if re.match(r"Уважаем\w+", ln)]
    is_letter = bool(greeting)
    if not is_letter:
        return [{"check": "обращение и подпись", "verdict": "н/д",
                 "detail": "жанр не письмо (нет обращения «Уважаемый…») — сверять по разделу площадки"}]
    res = [{"check": "обращение", "verdict": "ок",
            "detail": f"обращение: «{greeting[0][:80]}»"}]
    has_exec = re.search(r"Исполнитель", text) is not None
    has_sign = bool(
        re.search(r"\(подпись\)|_+|\bподпись\b|[И]\.[\s\u00a0]*[О]\.[\s\u00a0]*Фамилия", text)
        or re.search(r'class="(sign|exec)"', raw)
        or re.search(r"\[(Должность|Фамилия И\. О\.|И\. О\. Фамилия)\]", text)
    )
    if has_exec and has_sign:
        verdict, detail = "ок", "блок подписи и строка «Исполнитель:» найдены"
    elif has_sign:
        verdict, detail = "замечание", "блок подписи есть, строки «Исполнитель:» нет (п. 2 политики требует её в деловом письме)"
    elif has_exec:
        verdict, detail = "замечание", "строка «Исполнитель:» есть, блок подписи (должность + Ф. И. О.) не найден"
    else:
        verdict, detail = "замечание", "ни блока подписи, ни строки «Исполнитель:» не найдено"
    res.append({"check": "подпись", "verdict": verdict, "detail": detail})
    return res


def check_site_rules(text: str, path: Path) -> list[dict]:
    res = []
    is_file_artifact = path.suffix.lower() in {".html", ".htm", ".pdf", ".docx", ".xlsx", ".pptx"}
    has_sig = AI_SIGNATURE in re.sub(r"\s+", " ", text)
    if is_file_artifact:
        res.append({"check": "подпись об ИИ (п. 0.2)",
                    "verdict": "ок" if has_sig else "замечание",
                    "detail": ("норма ФНТИ на месте" if has_sig else
                               "подписи об ИИ нет; п. 0.2 требует её в файловых артефактах")})
    if re.search(r"\b\d{2}\.\d{2}\.\d{4}\b", text):
        msk = "МСК" in text
        res.append({"check": "время МСК (п. 0.4)", "verdict": "ок" if msk else "замечание",
                    "detail": ("пометка МСК есть" if msk else "даты без пометки МСК")})
    return res


def run(document: Path, project: Path | None, as_json: bool, probe: bool = False) -> int:
    if not document.is_file():
        print(f"документ не найден: {document}", file=sys.stderr)
        return 2
    if document.suffix.lower() not in TEXT_SUFFIXES:
        message = f"текстовый разбор не поддержан: {document.suffix}"
        if as_json:
            print(json.dumps({"status": "unsupported_format", "document": str(document), "error": message}, ensure_ascii=False))
        else:
            print(message, file=sys.stderr)
        return 2

    if project is not None:
        root = project.resolve()
        # Логическое вхождение документа в указанный корень ДО разрешения пути:
        # resolve() на символической ссылке раскрыл бы чужой абсолют, поэтому
        # границу проверяем по переданному пути, а реальное чтение — дескрипторный
        # обход от закреплённого корня (read_document_inside) без повторного
        # открытия по имени.
        if not document.is_relative_to(project):
            message = "документ находится вне указанного корня проекта"
            if as_json:
                print(json.dumps({"status": "outside_project", "document": str(document), "error": message}, ensure_ascii=False))
            else:
                print(message, file=sys.stderr)
            return 2
        logical_document = document
    else:
        # Без --project корень — каталог документа; любой компонент, включая сам
        # документ, обязан быть реальной записью внутри этого каталога (O_NOFOLLOW).
        logical_document = document
        root = document.parent.resolve()

    raw = read_document_inside(logical_document, root)
    if raw is None:
        message = "документ не прочитан внутри корня (ссылка или недоступен)"
        status = "document_unreadable"
        if as_json:
            print(json.dumps({"status": status, "document": str(logical_document), "error": message}, ensure_ascii=False))
        else:
            print(message, file=sys.stderr)
        return 2
    text = normalize_document(raw, logical_document.suffix)
    flat = re.sub(r"\s+", " ", text)
    lines = lines_of(text)
    policy_path, level, policy = find_policy(logical_document.parent, root)

    findings: list[dict] = []
    if policy_path is None:
        report_line = "редполитика: файла нет — работа по ядру"
    else:
        rows = banned_rows(policy)
        numbering = numbering_rules(policy)
        is_letter = any(re.match(r"Уважаем\w+", ln) for ln in lines)
        findings += check_stop_words(flat, rows, is_letter=is_letter)
        findings += check_address_and_sign(flat, lines, raw)
        findings += check_typography(text)
        findings += check_date_format(text, document)
        findings += check_polyot(text)
        findings += check_abbrev(text)
        findings += check_brand(flat)
        findings += check_site_rules(flat, document)
        findings.append({
            "check": "приоритет проект > ядро",
            "verdict": "manual",
            "detail": (f"строк политики с явным исключением из ядра: "
                       f"{sum(1 for r in rows if r['conditional'])}; "
                       f"правил оформления к сверке: {len(numbering)} — "
                       f"конфликтные места фиксируются в отчёте отдельной строкой"),
        })
        conflicts = [f for f in findings if f["verdict"] == "конфликт"]
        if conflicts:
            names = "; ".join(f["detail"].split(";")[0] for f in conflicts[:3])
            report_line = f"редполитика: {policy_path} — НЕ сверено: {names}"
        else:
            report_line = f"редполитика: {policy_path} — сверено"

    if as_json:
        print(json.dumps({
            "status": ("policy_missing" if policy_path is None else
                       "conflict" if any(f["verdict"] == "конфликт" for f in findings) else "checked"),
            "document": str(document),
            "policy": str(policy_path) if policy_path else None,
            "policy_level": level,
            "report_line": report_line,
            "findings": findings,
        }, ensure_ascii=False, indent=2))
    else:
        print(f"документ: {document}")
        print(f"политика: {policy_path} (уровень: {level})" if policy_path
              else "политика: файла нет")
        if findings:
            print("проверки:")
            for f in findings:
                print(f"  [{f['verdict']:<9}] {f['check']}: {f['detail']}")
        print()
        if probe:
            print("режим: проба процедуры на ранее выпущенном файле — файл не правится, "
                  "вывод не является требованием перевыпуска")
        print(report_line)

    return 1 if any(f["verdict"] == "конфликт" for f in findings) else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Гейт: сверка документа с редполитикой проекта")
    ap.add_argument("document", type=Path)
    ap.add_argument("--project", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--probe", action="store_true",
                    help="прогон на уже выпущенном файле: только проверка процедуры")
    a = ap.parse_args(argv)
    return run(a.document, a.project, a.json, a.probe)


if __name__ == "__main__":
    raise SystemExit(main())
