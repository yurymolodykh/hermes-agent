"""saturation_check — машинная проверка протокола поиска до насыщения.

Зачем. Спецификация `analysis/saturation-protocol-spec.md` (разделы 3–10, §12)
требует, чтобы закрытие поиска доказывалось артефактами разведки, а не дисциплиной
воркера: категории имеют статусы, повторы запросов помечаются «новизна отсутствует»,
отрицательный поиск и карта пробелов обязательны в отчёте, открытый конфликт или
непроверенная категория не дают закрыть поиск. Раньше это держалось на памяти
исполнителя — отчёт без раздела или с немаркированным повтором проходил молча.

Контракт артефактов (§12): каталог разведки `research/<slug>/` с двумя файлами:
  * ``query-log.jsonl`` — по строке на цикл: ``{i, ts, channel, level, query, alias,
    category, new_records, novelty, status, note}``;
  * ``report.md`` — отчёт с разделами (``## ``) «Статус», «Матрица источников»,
    «Категории», «Алиасы», «Конфликты», «Отрицательный поиск», «Карта пробелов».

Проверка одна на все вызовы — :func:`check_research_dir` (и CLI
``python -m hermes_cli.saturation_check research/<slug>/``):
  * повтор пары (формулировка × канал) без новой категории → строка журнала
    помечается ``novelty="no_novelty"`` («новизна отсутствует»), нарушением не
    считается (гейт Г-А2 — пометка обязательна, а не запрет повтора);
  * категория «не проверена» или конфликт «открыт» → поиск не закрыт, rc≠0;
  * отчёт без «Отрицательного поиска» при пустых категориях или без «Карты
    пробелов» → отчёт не принят, rc≠0;
  * числа E(i) в отчёте ≠ пересчёту из журнала → расхождение, rc≠0.

Класс ``Report`` несёт ``violations`` (список фраз-нарушений), ``notes`` (пометки,
не влияющие на rc) и ``novelty_marks`` (рассчитанные пометки новизны по циклам).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Optional

# Статусы категории (К-2). «не проверена» — единственный, который блокирует закрытие.
CAT_CHECKED_FOUND = "проверена с находкой"
CAT_CHECKED_EMPTY = "проверена пуста"
CAT_UNAVAILABLE = "недоступна"
CAT_UNCHECKED = "не проверена"
_CLOSING_STATUSES = {CAT_CHECKED_FOUND, CAT_CHECKED_EMPTY, CAT_UNAVAILABLE}

# Статусы конфликта (КН-1): открытый конфликт блокирует закрытие (КН-3).
CONFLICT_OPEN = "открыт"

# Причины остановки (С-3) + сокращённый режим простой ветки (11.1).
STOP_REASONS = {"SATURATED", "BUDGET", "TIMEBOX", "LIST-DONE"}

# Разделы отчёта (§12); допустимые синонимы заголовков.
SECTION_REQUIRED = ("Статус", "Матрица источников", "Категории", "Алиасы",
                    "Конфликты", "Отрицательный поиск", "Карта пробелов")
_SECTION_ALIASES = {
    "Отрицательный поиск": ("Отрицательный поиск",),
    "Карта пробелов": ("Карта пробелов", "Карта пробелов и рисков"),
    "Матрица источников": ("Матрица источников",),
    "Категории": ("Категории",),
    "Алиасы": ("Алиасы",),
    "Конфликты": ("Конфликты", "Реестр конфликтов"),
    "Статус": ("Статус", "Статус разведки"),
}

_HEADING = re.compile(r"^(#{1,6})\s*(.+?)\s*$", re.MULTILINE)
_EMPTY_CELLS = {"", "нет", "—", "–", "-", "n/a", "н/д", "не проверена"}

REQUIRED_LOG_FIELDS = ("i", "channel", "query", "category", "new_records")


class Report:
    """Итог проверки: нарушения (rc≠0), пометки и рассчитанные метки новизны."""

    __slots__ = ("cycles", "notes", "novelty_marks", "per_channel", "violations")

    def __init__(self) -> None:
        self.violations: list[str] = []
        self.notes: list[str] = []
        self.novelty_marks: list[dict[str, Any]] = []
        self.cycles: int = 0
        self.per_channel: dict[str, dict[str, Any]] = {}

    @property
    def ok(self) -> bool:
        return not self.violations

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "violations": self.violations,
            "notes": self.notes,
            "novelty_marks": self.novelty_marks,
            "cycles": self.cycles,
            "per_channel": self.per_channel,
        }


def _sections(text: str) -> dict[str, str]:
    """Разделы по заголовкам ``## ``: каноническое имя → текст раздела."""
    lines = text.splitlines()
    out: dict[str, str] = {}
    for i, line in enumerate(lines):
        m = _HEADING.match(line)
        if not m:
            continue
        name = m.group(2).strip().strip(":«»\"' ").lower()
        body: list[str] = []
        for nxt in lines[i + 1:]:
            if _HEADING.match(nxt):
                break
            body.append(nxt)
        out.setdefault(name, "\n".join(body).strip())
    return out


def _section(text: str, canonical: str) -> Optional[str]:
    sections = _sections(text)
    for alias in _SECTION_ALIASES.get(canonical, (canonical,)):
        got = sections.get(alias.lower())
        if got is not None:
            return got
    return None


def _table_rows(block: str) -> list[list[str]]:
    """Строки markdown-таблицы (без шапки и разделителя), ячейки без пробелов по краям."""
    rows = [ln.strip() for ln in block.splitlines() if ln.strip().startswith("|")]
    parsed: list[list[str]] = []
    for row in rows:
        cells = [c.strip() for c in row.strip("|").split("|")]
        if all(set(c) <= set("-: ") for c in cells if c):
            continue  # разделитель шапки
        parsed.append(cells)
    return parsed


def _norm(text: str) -> str:
    return " ".join(str(text).lower().replace("ё", "е").split())


def load_log(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Прочитать ``query-log.jsonl``: (строки, ошибки формата)."""
    errors: list[str] = []
    lines: list[dict[str, Any]] = []
    if not path.is_file():
        return lines, [f"нет файла журнала: {path}"]
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            rec = json.loads(raw)
        except ValueError as exc:
            errors.append(f"query-log.jsonl:{lineno}: не JSON ({exc})")
            continue
        if not isinstance(rec, dict):
            errors.append(f"query-log.jsonl:{lineno}: строка не объект")
            continue
        missing = [f for f in REQUIRED_LOG_FIELDS if f not in rec]
        if missing:
            errors.append(f"query-log.jsonl:{lineno}: нет полей {', '.join(missing)}")
            continue
        rec["_lineno"] = lineno
        lines.append(rec)
    return lines, errors


def compute_novelty(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Рассчитать метку новизны каждого цикла (Н-1/Н-2).

    Цикл ``new``, если ``new_records ≥ 1`` либо он закрывает ранее незакрытую
    категорию (статус из :data:`_CLOSING_STATUSES`). Иначе — ``no_novelty``:
    это и повтор пары (формулировка × канал) без новой категории, и нулевой
    выход без закрытия категории. Повторы не сдвигают окно W (Н-3).
    """
    seen_pairs: set[tuple[str, str]] = set()
    closed_categories: set[str] = set()
    marks: list[dict[str, Any]] = []
    for rec in lines:
        pair = (_norm(rec.get("query", "")), _norm(rec.get("channel", "")))
        category = _norm(rec.get("category", ""))
        status = _norm(rec.get("status", ""))
        try:
            new_records = int(rec.get("new_records") or 0)
        except (TypeError, ValueError):
            new_records = 0
        repeated_pair = pair in seen_pairs
        closes_category = status in _CLOSING_STATUSES and category not in closed_categories
        # Н-2: повтор пары (формулировка × канал) без новой категории — «новизна
        # отсутствует», даже если запись принесла новые записи; иначе new при
        # E(i) ≥ 1 или закрытии категории.
        if repeated_pair and not closes_category:
            novelty = "no_novelty"
        else:
            novelty = "new" if (new_records >= 1 or closes_category) else "no_novelty"
        declared = rec.get("novelty")
        marks.append({
            "i": rec.get("i"),
            "channel": rec.get("channel"),
            "category": rec.get("category"),
            "query": rec.get("query"),
            "repeated_pair": repeated_pair,
            "closes_category": closes_category,
            "computed": novelty,
            "declared": declared,
        })
        seen_pairs.add(pair)
        if closes_category:
            closed_categories.add(category)
    return marks


def _check_categories(report_text: str, rep: Report) -> dict[str, str]:
    """Гейт Г-К1: все категории в статусе ≠ «не проверена»."""
    block = _section(report_text, "Категории")
    statuses: dict[str, str] = {}
    if block is None:
        rep.violations.append("в отчёте нет раздела «Категории» (Г-К1)")
        return statuses
    rows = _table_rows(block)
    if len(rows) < 2:
        rep.violations.append("раздел «Категории» без таблицы «категория | статус» (Г-К1)")
        return statuses
    for cells in rows[1:]:
        if len(cells) < 2 or not cells[0].strip():
            continue
        name, status = cells[0].strip(), cells[1].strip()
        statuses[_norm(name)] = status
        if _norm(status) == CAT_UNCHECKED or not status.strip(" *_`"):
            rep.violations.append(
                f"поиск не закрыт: категория «{name}» в статусе «{CAT_UNCHECKED}» (К-3)")
    if not statuses:
        rep.violations.append("раздел «Категории» пуст (Г-К1)")
    return statuses


def _check_conflicts(report_text: str, rep: Report) -> None:
    """Гейт Г-КН1: открытых конфликтов нет (КН-3)."""
    block = _section(report_text, "Конфликты")
    if block is None:
        rep.violations.append("в отчёте нет раздела «Конфликты» (КН-1)")
        return
    for cells in _table_rows(block):
        joined = " | ".join(cells).lower()
        if CONFLICT_OPEN in joined:
            rep.violations.append(
                f"поиск не закрыт: конфликт открыт — «{cells[0][:80] if cells else ''}» (КН-3)")


def _check_aliases(report_text: str, rep: Report, lines: list[dict[str, Any]]) -> None:
    """Гейт Г-А1: раздел «Алиасы» есть, формулировки покрывают категории журнала."""
    block = _section(report_text, "Алиасы")
    if block is None:
        rep.violations.append("в отчёте нет раздела «Алиасы» (А-1, Г-А1)")
        return
    rows = _table_rows(block)
    body = "\n".join(ln for ln in block.splitlines() if ln.strip())
    if not rows and not body.strip(" *_`-"):
        rep.violations.append("отчёт не принят: раздел «Алиасы» пуст (А-1)")
        return
    listed = _norm(block)
    missing = []
    for rec in lines:
        q = _norm(rec.get("query", ""))
        if q and q not in listed:
            missing.append(str(rec.get("query")))
    if missing:
        rep.notes.append(
            "алиасы не перечислены в разделе «Алиасы»: " + "; ".join(missing[:3]))


def _check_sources_matrix(report_text: str, rep: Report) -> None:
    """Гейт Г-К2: раздел «Матрица источников» пройденных каналов наличествует."""
    block = _section(report_text, "Матрица источников")
    if block is None:
        rep.violations.append("в отчёте нет раздела «Матрица источников» (Г-К2)")
        return
    rows = _table_rows(block)
    text_lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
    if not rows and not text_lines:
        rep.violations.append("отчёт не принят: раздел «Матрица источников» пуст (Г-К2)")


def _check_negative_search(report_text: str, rep: Report, statuses: dict[str, str]) -> None:
    """Гейт Г-О1: раздел «Отрицательный поиск» есть и не пуст при пустых категориях."""
    block = _section(report_text, "Отрицательный поиск")
    has_empty_category = any(
        _norm(s) == CAT_CHECKED_EMPTY for s in statuses.values()
    ) or any(_norm(s) == CAT_UNAVAILABLE for s in statuses.values())
    if block is None:
        rep.violations.append(
            "отчёт не принят: нет раздела «Отрицательный поиск» (О-2)")
        return
    rows = _table_rows(block)
    bullet_lines = [ln.strip() for ln in block.splitlines()
                    if ln.strip() and not ln.strip().startswith("|")]
    if not rows and not bullet_lines:
        rep.violations.append("отчёт не принят: раздел «Отрицательный поиск» пуст (О-2)")
    elif has_empty_category and not rows and not any(
            "искал" in ln.lower() or "не найден" in ln.lower() or "0 " in ln for ln in bullet_lines):
        rep.violations.append(
            "отчёт не принят: при пустых/недоступных категориях нет строк отрицательного поиска (О-1)")


def _check_gap_map(report_text: str, rep: Report) -> None:
    """Гейт Г-П1: раздел «Карта пробелов» есть; у строки есть вариант и ответственный."""
    block = _section(report_text, "Карта пробелов")
    if block is None:
        rep.violations.append("отчёт не принят: нет раздела «Карта пробелов» (П-2)")
        return
    rows = _table_rows(block)
    text_lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
    if not rows and not text_lines:
        rep.violations.append("отчёт не принят: раздел «Карта пробелов» пуст (П-2)")
        return
    for cells in rows[1:]:
        if len(cells) < 2:
            continue
        if all(c.lower() in _EMPTY_CELLS for c in cells):
            continue  # строка-заглушка «пробелов нет» — проверки не требует
        if not any(cell.strip(" *_`") for cell in cells[-2:]):
            rep.violations.append(
                f"карта пробелов: у строки «{cells[0][:60]}» нет варианта/ответственного (П-3)")
    if not rows:
        has_row = bool(re.search(r"[-*•]\s+\S", block)) or "пробел" in block.lower()
        if not has_row:
            rep.violations.append("отчёт не принят: раздел «Карта пробелов» без строк (П-2)")


def _check_stop_reason(report_text: str, rep: Report) -> None:
    """Гейт Г-С2: причина остановки ∈ {SATURATED, BUDGET, TIMEBOX, LIST-DONE}."""
    block = _section(report_text, "Статус")
    if block is None:
        rep.violations.append("в отчёте нет раздела «Статус» (Г-С2)")
        return
    found = [r for r in STOP_REASONS if re.search(rf"\b{r}\b", block)]
    if not found:
        rep.violations.append(
            "поиск не закрыт: в разделе «Статус» нет причины остановки из "
            "{SATURATED, BUDGET, TIMEBOX, LIST-DONE} (Г-С2)")


def _check_report_consistency(report_text: str, rep: Report, lines: list[dict[str, Any]]) -> None:
    """Гейт Г-С1: числа E(i)/число циклов в отчёте совпадают с пересчётом из журнала."""
    status_block = _section(report_text, "Статус") or ""
    m_cycles = re.search(r"(?:циклов|cycles|N\s*циклов)\s*[:=]?\s*(\d+)", status_block, re.IGNORECASE)
    if m_cycles and int(m_cycles.group(1)) != len(lines):
        rep.violations.append(
            f"расхождение: отчёт пишет циклов={m_cycles.group(1)}, журнал содержит {len(lines)} (Г-С1)")
    m_e = re.search(r"E\([^)]*\)\s*[:=]\s*(\d+)", status_block)
    total_new = sum(int(r.get("new_records") or 0) for r in lines)
    if m_e and int(m_e.group(1)) != total_new:
        rep.violations.append(
            f"расхождение: отчёт пишет E={m_e.group(1)}, сумма new_records журнала = {total_new} (Г-С1)")


def _check_journal(lines: list[dict[str, Any]], rep: Report) -> None:
    """Пометки новизны и сверка журнала (Г-А2, Г-Н1..Н2)."""
    marks = compute_novelty(lines)
    rep.novelty_marks = marks
    streak = 0
    for mark, rec in zip(marks, lines):
        computed = mark["computed"]
        declared = mark["declared"]
        if declared is not None and str(declared) != computed:
            rep.violations.append(
                f"журнал недостоверен: цикл i={rec.get('i')} помечен novelty={declared!r}, "
                f"а должен быть {computed!r} (Г-А2)")
        if computed == "no_novelty":
            streak += 1
            rep.notes.append(
                f"новизна отсутствует: i={rec.get('i')} {rec.get('query')!r} на {rec.get('channel')!r} "
                f"(категория «{rec.get('category')}»)")
        else:
            streak = 0
        if streak >= 3:
            rep.violations.append(
                f"3+ цикла «новизна отсутствует» подряд начиная с i={rec.get('i')} — нарушение Н-3 (Г-Н2)")
            streak = 0

    per_channel: dict[str, dict[str, Any]] = {}
    for rec, mark in zip(lines, marks):
        ch = str(rec.get("channel") or "")
        bucket = per_channel.setdefault(ch, {"cycles": 0, "new_records": 0, "no_novelty": 0, "levels": set()})
        bucket["cycles"] += 1
        bucket["new_records"] += int(rec.get("new_records") or 0)
        if mark["computed"] == "no_novelty":
            bucket["no_novelty"] += 1
        if rec.get("level") is not None:
            bucket["levels"].add(rec.get("level"))
    for bucket in per_channel.values():
        bucket["levels"] = sorted(str(x) for x in bucket["levels"])
    rep.per_channel = per_channel
    rep.cycles = len(lines)

    # Г-И1: локальный (level 1) прогон датирован раньше внешнего — если уровни указаны.
    first_external = next((idx for idx, r in enumerate(lines)
                           if r.get("level") in (2, 3)), None)
    if first_external is not None:
        if not any(r.get("level") == 1 for r in lines[:first_external]):
            rep.notes.append("порядок источников: внешний запрос раньше локального прогона (Т-2)")


def check_research_dir(path: str | Path) -> Report:
    """Проверить каталог разведки ``research/<slug>/`` (журнал + отчёт)."""
    root = Path(path)
    rep = Report()
    log_path = root / "query-log.jsonl"
    report_path = root / "report.md"

    lines, log_errors = load_log(log_path)
    rep.violations.extend(log_errors)
    if not report_path.is_file():
        rep.violations.append(f"нет файла отчёта: {report_path}")
        return rep
    report_text = report_path.read_text(encoding="utf-8")

    statuses = _check_categories(report_text, rep)
    _check_sources_matrix(report_text, rep)
    _check_conflicts(report_text, rep)
    _check_aliases(report_text, rep, lines)
    _check_negative_search(report_text, rep, statuses)
    _check_gap_map(report_text, rep)
    _check_stop_reason(report_text, rep)
    if lines:
        _check_journal(lines, rep)
        _check_report_consistency(report_text, rep, lines)
    elif not log_errors:
        rep.violations.append("журнал пуст: нет ни одного цикла (Г-Н1)")
    return rep


def apply_marks(log_path: Path, lines: list[dict[str, Any]],
                marks: list[dict[str, Any]]) -> int:
    """Проставить рассчитанную метку новизны в строки журнала (Н-2).

    Возвращает число строк, которым метка добавлена или исправлена. Файл
    переписывается только при наличии изменений: по строке на цикл, порядок и
    прочие поля сохраняются.
    """
    changed = 0
    for rec, mark in zip(lines, marks):
        if rec.get("novelty") != mark["computed"]:
            rec["novelty"] = mark["computed"]
            changed += 1
    if changed:
        payload = "\n".join(
            json.dumps({k: v for k, v in rec.items() if k != "_lineno"}, ensure_ascii=False)
            for rec in lines
        )
        log_path.write_text(payload + "\n", encoding="utf-8")
    return changed


def format_verdict(rep: Report) -> str:
    """Строка вердикта для CLI/отчёта."""
    if rep.ok:
        return "СООТВЕТСТВУЕТ (0 нарушений)"
    return f"НЕ СООТВЕТСТВУЕТ ({len(rep.violations)} нарушений)"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m hermes_cli.saturation_check",
        description="Проверка протокола поиска до насыщения: категории, алиасы, новизна, "
                    "отрицательный поиск, карта пробелов (analysis/saturation-protocol-spec.md).")
    parser.add_argument("path", help="каталог разведки research/<slug>/")
    parser.add_argument("--json", action="store_true", help="вывести отчёт как JSON")
    parser.add_argument("--write", action="store_true",
                        help="проставить рассчитанную метку novelty в query-log.jsonl (Н-2)")
    args = parser.parse_args(argv)

    root = Path(args.path)
    if args.write:
        lines, _errors = load_log(root / "query-log.jsonl")
        marks = compute_novelty(lines)
        changed = apply_marks(root / "query-log.jsonl", lines, marks)
        print(f"novelty: помечено строк — {changed}")
    rep = check_research_dir(args.path)
    if args.json:
        print(json.dumps(rep.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(format_verdict(rep))
        for note in rep.notes:
            print(f"  · {note}")
        for v in rep.violations:
            print(f"  ✗ {v}")
    return 0 if rep.ok else 2


if __name__ == "__main__":
    sys.exit(main())


__all__ = [
    "CAT_UNCHECKED",
    "STOP_REASONS",
    "Report",
    "apply_marks",
    "check_research_dir",
    "compute_novelty",
    "format_verdict",
    "load_log",
]
