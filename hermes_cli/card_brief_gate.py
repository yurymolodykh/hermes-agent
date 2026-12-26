"""card_brief_gate — гейт предварительного аналитического брифа и карты покрытия.

Зачем. Спецификация глубокого аналитического контура
(`analysis/orchestration-depth-spec.md`, Т-1, Г-3, Г-6) требует: сложная миссия до
декомпозиции несёт в корневой карточке «Замысел и границы», «Источники» и «Критерии
приёмки» (Г-3), а её дети ставятся по карте покрытия «пункт заказа → карточка →
критерий» без строк «нет» (Г-6). Раньше это держалось только на памяти оркестратора:
декомпозитор раскладывал карточку без брифа, направления заказа терялись на детях.

Правило одно и применяется в одном месте — на переходе к декомпозиции
(`hermes_cli.kanban_decompose`): `check_mission_brief(body, children_count=...)`
возвращает отказ с причиной. Простая атомарная задача (один проверяемый результат,
детей ≤2 и направлений ≤1) сложной не считается и проходит без брифа и карты —
лишней фазы ей не добавляется.

Класс `Verdict`: ``blocked`` (True — раскладывать нельзя), ``complex`` (задача
признана сложной), ``reason`` (готовая фраза отказа с тем, что дописать).
"""

from __future__ import annotations

import re
from typing import Optional

# Секции брифа из Г-3: без любой из трёх карточка не допускается к декомпозиции.
BRIEF_HEADINGS = ("Замысел и границы", "Источники", "Критерии приёмки")

# Секция карты покрытия (Г-6). «Матрица покрытия» — синоним того же раздела.
COVERAGE_HEADINGS = ("Карта покрытия", "Матрица покрытия")

# Сколько детей превращает карточку в сложную миссию (порог веера из Г-7 — 3).
COMPLEX_CHILD_THRESHOLD = 3

# Значения ячейки, которые означают «пункт заказа никуда не положен».
_EMPTY_CELLS = {"", "нет", "—", "–", "-", "?", "n/a", "н/д"}

_HEADING = re.compile(r"^(#{1,6})\s*(.+?)\s*$", re.MULTILINE)
_ITEM = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+\S", re.MULTILINE)


class Verdict:
    __slots__ = ("blocked", "complex", "reason")

    def __init__(self, blocked: bool = False, complex: bool = False, reason: str = ""):
        self.blocked = blocked
        self.complex = complex
        self.reason = reason

    def to_dict(self) -> dict:
        return {"blocked": self.blocked, "complex": self.complex, "reason": self.reason}


def _section(body: str, names: tuple[str, ...]) -> Optional[str]:
    """Текст первой найденной секции из ``names`` (до следующего заголовка) или None."""
    lines = body.splitlines()
    wanted = {n.lower() for n in names}
    for i, line in enumerate(lines):
        m = _HEADING.match(line)
        if not m or m.group(2).strip().strip(":«»\"'").lower() not in wanted:
            continue
        out: list[str] = []
        for nxt in lines[i + 1:]:
            if _HEADING.match(nxt):
                break
            out.append(nxt)
        return "\n".join(out).strip()
    return None


def declared_directions(body: Optional[str]) -> int:
    """Число направлений заказа, объявленных в теле карточки.

    Секция «Направления заказа» перечисляет их списком; маркер
    ``НАПРАВЛЕНИЯ-ЗАКАЗА:`` несёт их в одной строке через «;». Ноль — карточка
    направлений не объявляла.
    """
    text = body or ""
    sec = _section(text, ("Направления заказа",))
    if sec:
        n = len(_ITEM.findall(sec))
        if n:
            return n
    m = re.search(r"(?m)^\s*НАПРАВЛЕНИЯ-ЗАКАЗА:\s*(.+)$", text)
    if m:
        return len([p for p in m.group(1).split(";") if p.strip()])
    return 0


# Заголовок, которым оркестратор объявляет миссию: сложность видна до декомпозиции.
_MISSION_TITLE = re.compile(r"^\s*(?:Миссия|МИССИЯ)\b")


def is_mission_title(title: Optional[str]) -> bool:
    return bool(_MISSION_TITLE.match(title or ""))


def is_complex(body: Optional[str], children_count: int = 0, title: Optional[str] = None) -> bool:
    """Сложная миссия: ≥3 детей, либо ≥2 направлений заказа, либо заголовок «Миссия …» (Т-1)."""
    return (
        children_count >= COMPLEX_CHILD_THRESHOLD
        or declared_directions(body) >= 2
        or is_mission_title(title)
    )


def missing_brief_sections(body: Optional[str]) -> list[str]:
    """Разделы брифа из Г-3, которых нет или которые пусты."""
    text = body or ""
    missing: list[str] = []
    for head in BRIEF_HEADINGS:
        sec = _section(text, (head,))
        if sec is None or not sec.strip():
            missing.append(head)
    return missing


def coverage_problems(body: Optional[str]) -> list[str]:
    """Замечания к карте покрытия (Г-6); пустой список — карта в порядке."""
    text = body or ""
    sec = _section(text, COVERAGE_HEADINGS)
    if sec is None or not sec.strip():
        return ["нет раздела «Карта покрытия» — таблица «пункт заказа → карточка → критерий»"]

    rows = [ln.strip() for ln in sec.splitlines() if ln.strip().startswith("|")]
    if len(rows) < 2:
        return ["в «Карта покрытия» нет таблицы «пункт заказа → карточка → критерий»"]

    header = [c.strip().lower() for c in rows[0].strip("|").split("|")]
    if not any("пункт" in c for c in header) or not any("карточк" in c for c in header):
        return ["шапка «Карта покрытия» не та: нужны колонки «пункт заказа» и «карточка»"]

    lost: list[str] = []
    for row in rows[1:]:
        cells = [c.strip() for c in row.strip("|").split("|")]
        if all(set(c) <= set("-: ") for c in cells if c):  # разделитель шапки
            continue
        if len(cells) < 2:
            continue
        if cells[-1].strip("*_ ").lower() in _EMPTY_CELLS or not cells[-1].strip("*_ "):
            lost.append(cells[0][:60] or row[:60])
    if lost:
        return [f"в «Карта покрытия» {len(lost)} строк без карточки/критерия: "
                + "; ".join(lost[:3])]
    return []


def check_mission_brief(body: Optional[str], *, children_count: int = 0,
                        title: Optional[str] = None) -> Verdict:
    """Допустить карточку к декомпозиции или отказать с причиной.

    Простая атомарная задача (не сложная по :func:`is_complex`) проходит без
    брифа и карты: ``Verdict(blocked=False, complex=False)``.
    """
    if not is_complex(body, children_count, title):
        return Verdict(blocked=False, complex=False)

    problems = [f"нет раздела «{h}» (Г-3)" for h in missing_brief_sections(body)]
    problems += coverage_problems(body)
    if not problems:
        return Verdict(blocked=False, complex=True)

    reason = (
        "аналитический бриф не пройден (Т-1): сложная миссия без брифа и карты покрытия "
        "к декомпозиции не допускается — " + "; ".join(problems)
        + ". Допиши в корневую карточку разделы «Замысел и границы», «Источники», "
        "«Критерии приёмки» и «Карта покрытия» (таблица «пункт заказа → карточка → критерий»), "
        "либо сузь карточку до простой атомарной задачи (один проверяемый результат)."
    )
    return Verdict(blocked=True, complex=True, reason=reason)


__all__ = [
    "BRIEF_HEADINGS",
    "COMPLEX_CHILD_THRESHOLD",
    "COVERAGE_HEADINGS",
    "Verdict",
    "check_mission_brief",
    "coverage_problems",
    "declared_directions",
    "is_complex",
    "is_mission_title",
    "missing_brief_sections",
]
