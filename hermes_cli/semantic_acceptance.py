"""semantic_acceptance — отдельный маршрут содержательной (смысловой) приёмки.

Спецификация: `analysis/semantic-acceptance-spec.md` (§3 форма вердикта, §4 классы
СД-1…СД-8, §6 переходы, §10 контракт внедрения). Техническая приёмка отвечает
«пройдено ли» (файл есть, маркер назван, команда вернула `rc=0`), содержательная —
«следует ли поставка заказу» (разрыв требований, неполнота, слабые причинные
выводы, противоречия, недоработка). Этот модуль — только смысловая часть: он
ничего не запускает заново и не дублирует машинный контроль (§8).

Что решается здесь:

* **разбор вердикта** по стабильным заголовкам (§3), а не по свободному тексту:
  `sha256`, `Приёмщик`/`Автор результата`, таблица 1 (требование → статус →
  локатор), таблица 2 (класс СД → статус), реестр дефектов, «проверено цитат:
  N из N», `Итог:`;
* **классификация исхода** — три исхода и четвёртого нет (§3): `CONTENT_ACCEPTED`
  (все классы `чисто`/`не применимо`, открытых `conflict`/`needs_source` нет),
  `RETURNED` (хотя бы один блокирующий смысловой дефект), `WITHDRAWN`
  (`пункт снят`). Технически исправный, но неполный результат даёт `RETURNED`,
  а не `CONTENT_ACCEPTED`: разрыв требования (СД-1) и частичное покрытие (СД-2)
  — блокирующие;
* **вход** (В-2, В-3, В-4, В-7, В-11): содержательная приёмка не стартует без
  замороженной редакции с `sha256`, независимого приёмщика и PASS технической
  приёмки — иначе `INPUT_NOT_READY` (статус `[!]` с названным условием), а не
  «принято с оговоркой»;
* **повторная проверка** относится к зафиксированной редакции: `sha256` файла на
  диске сверяется с зафиксированным; файл изменился после вердикта — проверка
  отказывает (`STALE_REVISION`) и требует нового `sha256` (§6, §10 п.4).

Носитель состояния — файл вердикта `VERDICT-*.md` + события карточки
(`task_events`), без новых колонок доски (`kanban_workflow.py` не меняется).
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

# Маркер карточки: строка с начала строки объявляет, что карточка — содержательная
# приёмка (тот же приём, что `КЛАСС-КАРТОЧКИ` у пина размышления и `ОТКРЫТЫЕ ВХОДЫ`).
MARKER = "СОДЕРЖАТЕЛЬНАЯ-ПРИЁМКА"

#: Классы дефектов §4 — закрытый перечень, порядок таблицы 2 вердикта.
DEFECT_CLASSES = (
    ("СД-1", "разрыв требований"),
    ("СД-2", "неполнота"),
    ("СД-3", "слабые причинные выводы"),
    ("СД-4", "противоречия"),
    ("СД-5", "недоработка"),
    ("СД-6", "подмена объекта или жанра"),
    ("СД-7", "круговая опора на вторичный источник"),
    ("СД-8", "оценочная формулировка вместо критерия"),
)

#: Статусы прохода по классу (§4: четыре статуса, пятых нет).
CLASS_CLEAN = "чисто"
CLASS_DEFECT = "дефект"
CLASS_NA = "не применимо"
#: Открытые статусы: приёмка не может закрыться `CONTENT_ACCEPTED` (`[!]`/конфликт).
CLASS_OPEN = ("needs_source", "conflict", "blocked", "[!]")

#: Классы, чей дефект блокирует `CONTENT_ACCEPTED` (дефолт владельца, §11 п.3:
#: 0 блокирующих по СД-1…СД-7; СД-8 — возврат постановки, а не артефакта).
BLOCKING_CLASSES = ("СД-1", "СД-2", "СД-3", "СД-4", "СД-5", "СД-6", "СД-7")

#: Исходы (§3). «Не доказано» вердиктом не является — либо наблюдение сделано,
#: либо пункт переведён в `[!]`, либо снят.
OUTCOME_ACCEPTED = "CONTENT_ACCEPTED"
OUTCOME_RETURNED = "RETURNED"
OUTCOME_WITHDRAWN = "WITHDRAWN"
OUTCOME_NOT_READY = "INPUT_NOT_READY"
OUTCOME_STALE = "STALE_REVISION"

#: Итоги в `Итог:` — стабильные маркеры, не свободный текст.
#: Отрицание проверяется ПЕРВЫМ: «не принято» содержит подстроку «принято», и
#: наивный порядок читает возврат как согласие (проверено тестом-инвариантом).
_OUTCOME_MARKERS = (
    (OUTCOME_RETURNED, ("не принято", "не принят", "не засчитано", "отклонено", "не одобрено", "returned")),
    (OUTCOME_WITHDRAWN, ("пункт снят", "снят с рассмотрения")),
    (OUTCOME_ACCEPTED, ("принято", "принят", "accepted")),
)

#: Статусы строки таблицы 1: что считается «не выполнено» (СД-1) и «частично» (СД-2).
#: Отрицание тоже проверяется первым — «не выполнено» содержит «выполнено».
_REQ_MISSING = ("не выполн", "не закрыт", "не сделан", "не покрыт", "[ ]", "no", "нет")
_REQ_PARTIAL = ("частично", "partial")
_REQ_DONE = ("выполнен", "[x]", "done", "принято", "закрыт", "да")

_FIELD_LABELS = (
    "Предмет", "sha256", "редакция", "Приёмщик", "Автор результата",
    "Техническая приёмка", "Проверено цитат", "Итог",
)
#: Поля шапки. Строка §3 держит «Приёмщик: X   Автор результата: Y» на одной
#: строке, поэтому метка ищется в любом месте строки (по границе слова), а
#: значение каждого поля обрезается по началу следующей метки.
_FIELD_ANY = re.compile(
    r"(?i)(?<![\w-])(" + "|".join(re.escape(lbl) for lbl in _FIELD_LABELS) + r")\**\s*[:|]\s*\**"
)
_HEADING = re.compile(r"^\s*#{1,6}\s*(.+?)\s*$", re.MULTILINE)
_SHA256 = re.compile(r"\b[0-9a-f]{64}\b")


@dataclass
class Verdict:
    """Разобранный вердикт содержательной приёмки (поля §3)."""

    outcome: str = OUTCOME_NOT_READY
    blockers: list[str] = field(default_factory=list)
    sha256: Optional[str] = None
    subject: Optional[str] = None
    revision: Optional[str] = None
    frozen: bool = False
    acceptor: Optional[str] = None
    author: Optional[str] = None
    tech_acceptance: Optional[str] = None
    requirements: list[dict[str, str]] = field(default_factory=list)
    classes: dict[str, str] = field(default_factory=dict)
    defects: int = 0
    quotes_checked: Optional[tuple[int, int]] = None
    settled: bool = True  # False → приёмка остановлена на входе (`blocked`)


# --- разбор формы вердикта ---------------------------------------------------


def _field_values(text: str) -> dict[str, str]:
    """Поля шапки вердикта по стабильным именам; последнее вхождение побеждает."""
    hits = list(_FIELD_ANY.finditer(text))
    out: dict[str, str] = {}
    for i, m in enumerate(hits):
        start = m.end()
        end = hits[i + 1].start() if i + 1 < len(hits) else len(text)
        value = text[start:end]
        value = value.splitlines()[0] if value.strip() else ""
        out[m.group(1).strip().lower()] = value.strip().strip("|*` ").strip()
    return out


def _section(text: str, *names: str) -> str:
    """Текст раздела под заголовком, содержащим любое из *names*."""
    lines = text.splitlines()
    lows = [n.lower() for n in names]
    for i, line in enumerate(lines):
        h = _HEADING.match(line)
        if not h:
            continue
        head = h.group(1).lower()
        if not any(n in head for n in lows):
            continue
        out: list[str] = []
        for nxt in lines[i + 1:]:
            if _HEADING.match(nxt):
                break
            out.append(nxt)
        return "\n".join(out).strip()
    return ""


def _table_rows(block: str) -> list[list[str]]:
    """Строки markdown-таблицы без заголовка и разделителя."""
    rows: list[list[str]] = []
    for line in block.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [c.strip().strip("`*") for c in stripped.strip("|").split("|")]
        if all(set(c) <= set("-: ") for c in cells if c) and cells:
            continue
        rows.append(cells)
    if rows and any(r and r[0].lower().startswith(("требование", "класс", "пункт")) for r in rows[:1]):
        rows = rows[1:]
    return rows


def _normalize_status(value: str) -> str:
    """Статус строки таблицы 1 к одному из четырёх смыслов.

    Порядок проверок — от отрицания к утверждению: «не выполнено» и
    «частично выполнено» содержат «выполнено», и обратный порядок молча
    превращает разрыв требования (СД-1) в «выполнено».
    """
    low = (value or "").strip().lower().strip("`* ")
    if low in ("", "—", "–", "-", "n/a"):
        return "missing"
    if any(m in low for m in _REQ_MISSING):
        return "missing"
    if any(m in low for m in _REQ_PARTIAL):
        return "partial"
    if any(m in low for m in _REQ_DONE):
        return "done"
    return "unknown"


def _parse_quotes(value: Optional[str]) -> Optional[tuple[int, int]]:
    """«проверено цитат: N из M» → (N, M)."""
    if not value:
        return None
    m = re.search(r"(\d+)\s*(?:из|of|/)\s*(\d+)", value)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _classify_outcome(raw: Optional[str]) -> str:
    low = (raw or "").strip().lower()
    if not low:
        return OUTCOME_NOT_READY
    for outcome, markers in _OUTCOME_MARKERS:
        if any(m in low for m in markers):
            return outcome
    return OUTCOME_NOT_READY


def parse_verdict(text: str) -> Verdict:
    """Разобрать вердикт по форме §3 — без догадок по свободному тексту."""
    v = Verdict()
    if not text or not text.strip():
        v.blockers.append("вердикт пуст — файла вердикта нет или он нечитаем")
        v.settled = False
        return v
    fields = _field_values(text)
    raw_sha = fields.get("sha256")
    m = _SHA256.search(raw_sha or text)
    v.sha256 = m.group(0) if m else None
    v.subject = fields.get("предмет")
    v.revision = fields.get("редакция")
    v.frozen = bool(re.search(r"заморож", text, re.IGNORECASE))
    v.acceptor = fields.get("приёмщик")
    v.author = fields.get("автор результата")
    v.tech_acceptance = fields.get("техническая приёмка")
    v.quotes_checked = _parse_quotes(fields.get("проверено цитат"))

    req_block = _section(text, "таблица 1", "покрытие требований", "требование →")
    for row in _table_rows(req_block):
        if len(row) < 2:
            continue
        v.requirements.append({
            "requirement": row[0],
            "status": _normalize_status(row[1]),
            "locator": row[2] if len(row) > 2 else "",
        })

    cls_block = _section(text, "таблица 2", "классы", "класс сд")
    for row in _table_rows(cls_block):
        if len(row) < 2:
            continue
        key = row[0].strip().upper().replace(" ", "")
        v.classes[key] = row[1].strip().lower()

    defects_block = _section(text, "реестр дефектов", "дефекты")
    for row in _table_rows(defects_block):
        if row and re.match(r"^СД-\d+$", row[0].strip().upper().replace(" ", "")):
            v.defects += 1

    v.outcome = _classify_outcome(fields.get("итог"))
    return v


# --- проверки входа (В-2, В-3, В-4, В-7, В-11) и раздела §6 -----------------


def sha256_of(path: str | Path) -> Optional[str]:
    """`sha256sum` файла-предмета; `None` — файла нет или он нечитаем."""
    try:
        data = Path(path).read_bytes()
    except (OSError, ValueError):
        return None
    return hashlib.sha256(data).hexdigest()


def _entry_blockers(v: Verdict) -> list[str]:
    """Чего не хватает для старта: заморозка, sha256, независимость, PASS техприёмки."""
    out: list[str] = []
    if not v.frozen:
        out.append("нет отметки о заморозке редакции (В-2): приёмка идёт только по зафиксированной редакции")
    if not v.sha256:
        out.append("не записан sha256 проверенной редакции (В-3)")
    if not v.acceptor or not v.author:
        out.append("не заполнены «Приёмщик» и «Автор результата» (В-4)")
    elif v.acceptor.strip().lower() == v.author.strip().lower():
        out.append("приёмщик совпадает с автором результата — независимость не подтверждена (В-4)")
    tech = (v.tech_acceptance or "").strip().lower()
    if not tech:
        out.append("нет результата технической приёмки (В-11): содержательная не стартует на непроверенной поставке")
    elif any(m in tech for m in ("fail", "не pass", "не пройден", "не принят", "rc=1", "rc=2")):
        out.append("техническая приёмка не PASS (В-11): содержательная приёмка её не «закрывает»")
    elif not any(m in tech for m in ("pass", "пройден", "принят", "rc=0", "ok")):
        out.append("техническая приёмка не PASS (В-11): содержательная приёмка её не «закрывает»")
    return out


def _completeness_blockers(v: Verdict) -> list[str]:
    """СД-1 (разрыв требований) и СД-2 (неполнота) по таблице 1 покрытия."""
    out: list[str] = []
    if not v.requirements:
        out.append("нет таблицы 1 «требование → выполнено/не выполнено → локатор» — полнота не проверена (СД-1)")
        return out
    for row in v.requirements:
        req = row["requirement"] or "(без названия)"
        if row["status"] in ("missing", "unknown"):
            out.append(f"СД-1 разрыв требований: «{req}» не выполнено / без локатора")
        elif row["status"] == "partial":
            out.append(f"СД-2 неполнота: «{req}» покрыто частично")
    return out


def _class_blockers(v: Verdict) -> list[str]:
    """Классы СД-1…СД-8: дефект в блокирующем классе и открытые статусы."""
    out: list[str] = []
    for code, name in DEFECT_CLASSES:
        status = (v.classes.get(code) or "").strip().lower()
        if not status:
            if code in BLOCKING_CLASSES:
                out.append(f"{code} ({name}): класс не пройден — в таблице 2 нет строки")
            continue
        if any(o in status for o in CLASS_OPEN):
            out.append(f"{code} ({name}): открытый статус «{status}» — вердикт не закрывается")
        elif CLASS_DEFECT in status and code in BLOCKING_CLASSES:
            out.append(f"{code} ({name}): дефект в блокирующем классе")
    return out


def _quote_blockers(v: Verdict) -> list[str]:
    """Самопроверка цитат (§5 п.11): «проверено цитат: N из N», иначе вердикт — черновик."""
    if v.quotes_checked is None:
        return ["нет строки «Проверено цитат: N из N» — цитаты дефектов не перечитаны"]
    checked, total = v.quotes_checked
    if checked != total:
        return [f"проверено цитат {checked} из {total}: невоспроизведённая цитата в вердикт не идёт"]
    if v.defects and total < v.defects:
        return [f"цитат проверено {total}, а дефектов в реестре {v.defects}"]
    return []


def check_verdict(
    text: str,
    *,
    subject_path: Optional[str | Path] = None,
    expected_sha256: Optional[str] = None,
) -> Verdict:
    """Вынести исход содержательной приёмки по тексту вердикта.

    Технически исправный, но неполный результат → ``RETURNED`` (не ``CONTENT_ACCEPTED``).
    Полный результат с подтверждёнными выводами → ``CONTENT_ACCEPTED``.
    Неготовый вход → ``INPUT_NOT_READY`` (``settled=False``, приёмка остановлена).
    Файл-предмет изменился против зафиксированного ``sha256`` → ``STALE_REVISION``.

    *expected_sha256* — редакция, зафиксированная прошлым вердиктом (повторная
    проверка относится к ней, §10 п.4).
    """
    v = parse_verdict(text)
    if v.blockers:  # пустой/нечитаемый вердикт
        return v
    entry = _entry_blockers(v)
    if entry:
        v.blockers = entry
        v.outcome = OUTCOME_NOT_READY
        v.settled = False
        return v

    # Зафиксированная редакция: сверяем sha256 вердикта с файлом на диске.
    if subject_path is not None:
        actual = sha256_of(subject_path)
        if actual is None:
            v.blockers.append(f"файл-предмет не читается: {subject_path}")
            v.outcome = OUTCOME_NOT_READY
            v.settled = False
            return v
        if actual != v.sha256:
            v.blockers.append(
                f"редакция изменилась после вердикта: sha256 файла {actual}, в вердикте {v.sha256} — "
                "повторная проверка идёт только по зафиксированной редакции, нужен новый sha256"
            )
            v.outcome = OUTCOME_STALE
            return v
    if expected_sha256 and v.sha256 != expected_sha256:
        v.blockers.append(
            f"повторная проверка относится к другой редакции: зафиксирован {expected_sha256}, "
            f"в вердикте {v.sha256}"
        )
        v.outcome = OUTCOME_STALE
        return v

    blockers = _completeness_blockers(v) + _class_blockers(v) + _quote_blockers(v)
    if blockers:
        v.blockers = blockers
        v.outcome = OUTCOME_RETURNED
        return v

    # Исход диктует `Итог:`; при расхождении с таблицами побеждает факт (дефект).
    if v.outcome == OUTCOME_WITHDRAWN:
        return v
    if v.outcome == OUTCOME_RETURNED:
        v.blockers.append("вердикт: «не принято» без названного блокирующего дефекта — назвать дефект")
        return v
    if v.defects:
        v.blockers.append(f"реестр дефектов непуст ({v.defects}) — вердикт не может быть «принято»")
        v.outcome = OUTCOME_RETURNED
        return v
    v.outcome = OUTCOME_ACCEPTED
    return v


def _is_verdict_name(name: str) -> bool:
    """Имя файла вердикта: ``VERDICT-*`` / ``вердикт`` (латиница или кириллица)."""
    stem = Path(name).stem.lower()
    return "verdict" in stem or "вердикт" in stem


def verdict_text_paths(metadata: Any, attachments: Optional[list[tuple[str, str]]] = None) -> list[str]:
    """Пути файлов вердикта из ``metadata["artifacts"]`` и вложений карточки."""
    paths: list[str] = []
    if isinstance(metadata, dict):
        raw = metadata.get("artifacts")
        if isinstance(raw, (list, tuple)):
            for p in raw:
                if isinstance(p, str) and p.strip() and _is_verdict_name(p):
                    paths.append(p.strip())
    for name, stored in attachments or ():
        if stored and _is_verdict_name(str(name or "")):
            paths.append(stored)
    return paths


def read_verdict(path: str | Path) -> Optional[str]:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None


def is_semantic_card(body: Optional[str]) -> bool:
    """Карточка объявляет себя содержательной приёмкой строкой-маркером."""
    for line in (body or "").splitlines():
        if line.strip().upper().startswith(MARKER):
            return True
    return False


def declared_subject(body: Optional[str]) -> Optional[str]:
    """Абсолютный путь предмета из строки ``ПРЕДМЕТ: /abs/path`` (если объявлен)."""
    m = re.search(r"^\s*ПРЕДМЕТ\s*:\s*(\S+)", body or "", re.MULTILINE)
    if not m:
        return None
    for token in m.group(1).split(","):
        candidate = token.strip("`*\"'«»()[]").rstrip(".,;:!?")
        if candidate.startswith("/"):
            return candidate
    return None


__all__ = [
    "BLOCKING_CLASSES",
    "CLASS_CLEAN",
    "CLASS_DEFECT",
    "CLASS_NA",
    "CLASS_OPEN",
    "DEFECT_CLASSES",
    "MARKER",
    "OUTCOME_ACCEPTED",
    "OUTCOME_NOT_READY",
    "OUTCOME_RETURNED",
    "OUTCOME_STALE",
    "OUTCOME_WITHDRAWN",
    "Verdict",
    "check_verdict",
    "declared_subject",
    "is_semantic_card",
    "parse_verdict",
    "read_verdict",
    "sha256_of",
    "verdict_text_paths",
]
