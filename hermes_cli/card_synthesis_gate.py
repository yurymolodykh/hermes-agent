"""card_synthesis_gate — отдельная проверка допуска к производству после разведки.

ЗАЧЕМ (t_053078e3). Т-4: синтез — отдельный шаг, не часть разведки. Синтез выносит
решение по каждому пробелу карты пробелов и даёт допуск к производству; при новом
существенном противоречии — возврат к разведке («Пересмотр графа после разведки»,
``analysis/orchestration-depth-spec.md`` §2 Т-4, §4 переходы SYNTHESIZED → DECOMPOSED и
SYNTHESIZED → RECON, гейт «гейт синтеза»). Пока синтеза нет, декомпозиция производства
не запускается.

Границы (чтобы не дублировать соседние гейты):
  * проверку входного брифа и карты покрытия не трогает — это ``card_brief_gate`` (Г-3/Г-6);
  * отчёт разведки (причина закрытия и 5 полей) не проверяет — это Г-5 насыщения;
  * здесь проверяется только переход «разведка → производство»: наличие синтеза,
    решение по каждому пробелу и отсутствие нового существенного противоречия.

Правила для сложной миссии (простая атомарная задача — исключение §5, проходит без
синтеза; ``INTERNAL-DOMAIN`` в теле — «владелец прямо запретил искать», тоже исключение):
  * раздел «Синтез» (или «Синтез разведки») отсутствует или пуст → отказ;
  * «Карта пробелов» есть → у каждого пробела в разделе «Синтез» стоит решение
    (не пусто, не «нет»); карты пробелов нет → в синтезе обязана быть строка
    «пробелов нет» (П-3 протокола насыщения);
  * раздел «Новые противоречия» с непустыми строками или явный маркер
    «Возврат: разведка|поиск» → возврат к разведке, допуск не выдаётся.

Класс ``SynthesisVerdict``: ``blocked`` (True — декомпозиция производства не запускается),
``complex`` (применим ли гейт вообще), ``return_to_recon`` (True — возврат к разведке),
``reason`` (причина отказа/возврата, пустая при допуске).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from hermes_cli.card_brief_gate import _EMPTY_CELLS, _HEADING, is_complex

# Заголовки разделов: сравнение по началу нормализованного текста заголовка,
# поэтому «Синтез разведки (Т-4)» и «Карта пробелов и решений» тоже находятся.
SYNTHESIS_HEADINGS = ("синтез", "синтез разведки", "синтез и допуск", "решение по пробелам")
GAP_MAP_HEADINGS = ("карта пробелов", "карта пробелов и решений", "пробелы")
CONTRADICTION_HEADINGS = (
    "новые противоречия", "новое противоречие",
    "новое существенное противоречие", "существенные противоречия",
)

# «Владелец прямо запретил искать» (§5) — разведки нет, синтез не требуется.
INTERNAL_DOMAIN = "internal-domain"
NO_GAPS_RE = re.compile(r"пробел(?:ов)?\s+нет|пробелов\s+не\s+выявлено|карта\s+пробелов\s+пуста", re.IGNORECASE)
RETURN_MARKER_RE = re.compile(r"^возврат\s*(?:[:—–-]\s*)?(?:к\s+)?(?:разведк|поиск)", re.IGNORECASE)
_RETURN_NEGATIONS = ("не требуется", "не нужен", "без возврата", "не сделан")
# Строка раздела «Новые противоречия», которая сама говорит об их отсутствии:
# «Противоречий нет», «не выявлено», «не обнаружено новых существенных противоречий».
_NO_CONTRADICTION_RE = re.compile(
    r"противоречи\w*\s+(?:не\s+(?:выявлен|обнаружен|найден|установлен)\w*|нет\b)"
    r"|^не\s+(?:выявлен|обнаружен|найден|установлен)\w*$"
    r"|^не\s+(?:выявлен|обнаружен|найден|установлен)\w*\s+(?:нов\w*\s+)?(?:существенн\w*\s+)?противоречи\w*"
    r"|^нет$",
    re.IGNORECASE,
)
_CONTRAST_RE = re.compile(r"\b(?:но|однако|кроме|зато|хотя|исключая)\b", re.IGNORECASE)
_BULLET = re.compile(r"^(?:[-*•]|\d+[.)])\s+")
_GAP_LABEL = re.compile(r"^(?:пробел|gap)\s*[:—–-]\s*", re.IGNORECASE)
_DECISION_LABEL = re.compile(r"^(?:решение|итог|вердикт|допуск)\s*[:—–-]\s*")
_SPLIT_ITEM = re.compile(r"\s*(?:→|->|:|—)\s*")


@dataclass(slots=True)
class SynthesisVerdict:
    blocked: bool
    complex: bool
    return_to_recon: bool
    reason: str


def _norm(text: Optional[str]) -> str:
    return re.sub(r"[^\w%]+", " ", (text or "").lower()).strip()


def _heading(line: str):
    return _HEADING.match(line)


def _section(body: Optional[str], names) -> str:
    """Текст раздела до заголовка того же или более высокого уровня (вложенные
    подразделы входят — в отличие от бриф-гейта, где секция обрывается любым заголовком).
    """
    want = [_norm(n) for n in names]
    lines = (body or "").splitlines()
    start, level = -1, 2
    for i, line in enumerate(lines):
        m = _heading(line)
        if not m:
            continue
        head = _norm(m.group(2))
        if any(head.startswith(w) for w in want):
            start, level = i, len(m.group(1))
            break
    if start < 0:
        return ""
    out: list[str] = []
    for line in lines[start + 1:]:
        m = _heading(line)
        if m and len(m.group(1)) <= level:
            break
        out.append(line)
    return "\n".join(out).strip()


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _table_rows(text: str) -> list[list[str]]:
    rows = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s.startswith("|"):
            continue
        cells = _cells(s)
        if all(set(c) <= set("-: ") for c in cells if c):  # разделитель шапки
            continue
        rows.append(cells)
    return rows


def _content_lines(text: Optional[str]) -> list[str]:
    """Строки содержимого раздела: без заголовков, цитат и разделителей таблиц."""
    out: list[str] = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.startswith(">") or _heading(s):
            continue
        if s.startswith("|") and all(set(c) <= set("-: ") for c in _cells(s) if c):
            continue
        out.append(s)
    return out


def _item_parts(line: str) -> tuple[str, str]:
    """Пункт списка → (ключ, остальное). Ключ обрывается на «→», «:», « — »."""
    s = _BULLET.sub("", line).strip()
    s = _GAP_LABEL.sub("", s)
    parts = _SPLIT_ITEM.split(s, maxsplit=1)
    key = parts[0].strip()
    rest = parts[1].strip() if len(parts) > 1 else ""
    if not rest:
        rest = re.split(r"\s+[-—]\s+", s, maxsplit=1)[-1].strip()
    return key, rest


def gap_items(body: Optional[str]) -> list[str]:
    """Пробелы из «Карты пробелов» (П-2): первая ячейка строки таблицы или ключ пункта."""
    text = _section(body, GAP_MAP_HEADINGS)
    if not text:
        return []
    rows = _table_rows(text)
    if rows:
        return [r[0].strip() for r in rows[1:] if r and _norm(r[0]) not in _EMPTY_CELLS]
    gaps: list[str] = []
    for line in _content_lines(text):
        if not _BULLET.match(line):
            continue
        key, _rest = _item_parts(line)
        if key and _norm(key) not in _EMPTY_CELLS and not NO_GAPS_RE.search(key):
            gaps.append(key)
    return gaps


def _decision_lines(synth_text: str) -> list[str]:
    """Строки раздела «Синтез», несущие решение: строки таблицы или пункты списка."""
    out = []
    for line in _content_lines(synth_text):
        if line.startswith("|"):
            cells = _cells(line)
            if len(cells) < 2:
                continue
            if any(_norm(c) in ("пробел", "пробелы") for c in cells):
                continue  # шапка таблицы решений
            out.append(line)
        elif _BULLET.match(line):
            out.append(line)
    return out


def _has_decision_for(gap: str, decision_lines: list[str]) -> bool:
    key = _norm(gap)
    if not key:
        return False
    for line in decision_lines:
        if line.startswith("|"):
            cells = _cells(line)
            hit = next((i for i, c in enumerate(cells) if key in _norm(c)), None)
            if hit is None:
                continue
            rest = [_norm(c) for c in cells[:hit] + cells[hit + 1:]]
        else:
            gkey, rest_txt = _item_parts(line)
            if key not in _norm(gkey) and key not in _norm(line):
                continue
            rest = [_norm(_DECISION_LABEL.sub("", rest_txt))]
        if any(r and r not in _EMPTY_CELLS for r in rest):
            return True
    return False


def synthesis_decision_problems(body: Optional[str]) -> list[str]:
    """Пробелы без решения синтеза; пусто — решение есть по каждому пробелу (Т-4)."""
    synth = _section(body, SYNTHESIS_HEADINGS)
    if not synth:
        return []
    gaps = gap_items(body)
    if gaps:
        lines = _decision_lines(synth)
        return [f"пробел «{gap}» без решения синтеза (принять / добор / эскалация)"
                for gap in gaps if not _has_decision_for(gap, lines)]
    if not NO_GAPS_RE.search(synth):
        return ["нет «Карты пробелов» и в разделе «Синтез» нет строки «пробелов нет» — "
                "карта не перенесена в синтез"]
    return []


def _is_no_contradiction(text: str) -> bool:
    """Строка сама говорит, что противоречий нет («Противоречий нет», «не выявлено»).

    Отрицание принимается только как утверждение об отсутствии: без противопоставления
    («но», «однако», «кроме») и без чисел — иначе проверка ослабла бы до пропуска
    настоящего противоречия (допуск к производству важнее удобства формулировки).
    """
    s = text.strip().strip("*_ ").rstrip(".")
    if not _NO_CONTRADICTION_RE.search(s):
        return False
    return not _CONTRAST_RE.search(s) and not re.search(r"\d", s)


def new_contradictions(body: Optional[str]) -> list[str]:
    """Новые существенные противоречия: непустые строки раздела или явный маркер возврата."""
    text = _section(body, CONTRADICTION_HEADINGS)
    out: list[str] = []
    rows = _table_rows(text)
    if rows:
        for cells in rows[1:]:  # первая строка — шапка таблицы
            filled = [c for c in cells if _norm(c) not in _EMPTY_CELLS]
            if filled and not all(_is_no_contradiction(c) for c in filled):
                out.append(" | ".join(filled)[:160])
    else:
        for line in _content_lines(text):
            item = _BULLET.sub("", line).strip()
            if _norm(item) not in _EMPTY_CELLS and not _is_no_contradiction(item):
                out.append(item[:160])
    if out:
        return out
    # Явный маркер решения синтеза («Возврат: разведка») ищется по всему телу:
    # итог синтеза автор вправе вынести в отдельный раздел.
    for line in _content_lines(body):
        s = _BULLET.sub("", line.strip()).strip()
        if RETURN_MARKER_RE.match(s) and not any(n in s.lower() for n in _RETURN_NEGATIONS):
            out.append(s[:160])
    return out


def check_recon_synthesis(body: Optional[str], *, children_count: int = 0,
                          title: Optional[str] = None) -> SynthesisVerdict:
    """Вердикт допуска к производству после разведки (Т-4).

    Простая атомарная задача (не сложная по :func:`card_brief_gate.is_complex`) проходит
    без синтеза — исключение §5 спецификации.
    """
    text = body or ""
    if not is_complex(text, children_count, title) or INTERNAL_DOMAIN in text.lower():
        return SynthesisVerdict(False, False, False, "")

    contradictions = new_contradictions(text)
    if contradictions:
        return SynthesisVerdict(
            True, True, True,
            "гейт синтеза (Т-4): новое существенное противоречие — возврат к разведке "
            "с узким вопросом, декомпозиция производства не запускается: "
            + "; ".join(contradictions[:5]),
        )

    synth = _section(text, SYNTHESIS_HEADINGS)
    if not synth or not _content_lines(synth):
        return SynthesisVerdict(
            True, True, False,
            "синтеза нет (Т-4): раздел «Синтез» отсутствует или пуст — декомпозиция "
            "производства не запускается; нужен отдельный шаг синтеза с решением "
            "по каждому пробелу «Карты пробелов»",
        )

    problems = synthesis_decision_problems(text)
    if problems:
        return SynthesisVerdict(
            True, True, False, "синтез не закрыл пробелы (Т-4): " + "; ".join(problems[:8]),
        )
    return SynthesisVerdict(False, True, False, "")


__all__ = [
    "CONTRADICTION_HEADINGS",
    "GAP_MAP_HEADINGS",
    "SYNTHESIS_HEADINGS",
    "SynthesisVerdict",
    "check_recon_synthesis",
    "gap_items",
    "new_contradictions",
    "synthesis_decision_problems",
]
