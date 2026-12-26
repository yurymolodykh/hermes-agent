"""Проверка протокола поиска до насыщения (t_f99aa914).

Спецификация: `analysis/saturation-protocol-spec.md` §3–§10, §12.
Машинная проверка одна — `hermes_cli.saturation_check.check_research_dir`:
  * повтор пары (формулировка × канал) без новой категории → «новизна отсутствует»;
  * категория «не проверена» или конфликт «открыт» → поиск не закрыт (rc≠0);
  * отрицательный поиск и карта пробелов обязательны в отчёте (rc≠0 без них).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from hermes_cli import saturation_check as sc


def _write(root: Path, *, log: list[dict], report: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "query-log.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in log) + "\n", encoding="utf-8")
    (root / "report.md").write_text(report, encoding="utf-8")
    return root


def _rec(i: int, query: str, channel: str, category: str, new_records: int = 1,
         status: str = "проверена с находкой", novelty: str | None = None,
         level: int = 1) -> dict:
    rec = {"i": i, "ts": "2026-12-26T20:00:00+03:00", "channel": channel,
           "level": level, "query": query, "alias": query.split()[0],
           "category": category, "new_records": new_records,
           "status": status, "note": ""}
    if novelty is not None:
        rec["novelty"] = novelty
    return rec


GOOD_REPORT = """## Статус
FOUND. Причина остановки: SATURATED. Циклов: 4. E(4) = 2. W=4, t_sat=0.

## Матрица источников
| Ур. | Канал | Дата среза | Статус |
|---|---|---|---|
| 1 | локальная БЗ | 2026-12-26 | FOUND |
| 3 | web_search | 2026-12-26 | FOUND |

## Категории
| категория | статус |
|---|---|
| rfc-8738 | проверена с находкой |
| судебная практика | проверена пуста |

## Алиасы
| термин | формулировка | канал |
|---|---|---|
| rfc-8738 | rfc 8738 | web_search |
| rfc-8738 | rfc8738 спецификация | web_search |
| rfc-8738 | rfc 8738 повтор | web_search |
| судебная практика | судебная практика по rfc 8738 | web_search |

## Конфликты
| поле | источник A | источник B | статус |
|---|---|---|---|
| дата выхода | 2020 | 2021 | разрешён |

## Отрицательный поиск
| запрос | канал | дата среза | результат | категория |
|---|---|---|---|---|
| судебная практика по rfc 8738 | web_search | 2026-12-26 | 0 записей | судебная практика |

## Карта пробелов
| пробел | причина | следствие | вариант | ответственный |
|---|---|---|---|---|
| судебная практика по rfc 8738 | канал пуст | нет оценки риска | принять как есть | 04-web-researcher |
"""

GOOD_LOG = [
    _rec(1, "rfc 8738", "web_search", "rfc-8738", new_records=2),
    _rec(2, "rfc8738 спецификация", "web_search", "rfc-8738", new_records=0),
    _rec(3, "rfc 8738 повтор", "web_search", "rfc-8738", new_records=0),
    _rec(4, "судебная практика по rfc 8738", "web_search", "судебная практика",
         new_records=0, status="проверена пуста"),
]


def test_good_research_dir_passes(tmp_path):
    root = _write(tmp_path / "research" / "slug", log=GOOD_LOG, report=GOOD_REPORT)
    rep = sc.check_research_dir(root)
    assert rep.violations == []
    assert rep.ok is True
    assert sc.format_verdict(rep) == "СООТВЕТСТВУЕТ (0 нарушений)"
    assert rep.cycles == 4


# --- Критерий 1: повтор без новой категории → «новизна отсутствует» ----------------

def test_repeat_pair_without_new_category_gets_no_novelty_mark(tmp_path):
    log = [
        _rec(1, "rfc 8738", "web_search", "rfc-8738", new_records=2),
        _rec(2, "rfc 8738", "web_search", "rfc-8738", new_records=0),  # та же пара
    ]
    report = GOOD_REPORT.replace("Циклов: 4", "Циклов: 2")
    root = _write(tmp_path / "r", log=log, report=report)
    rep = sc.check_research_dir(root)
    marks = rep.novelty_marks
    assert marks[0]["computed"] == "new" and marks[0]["repeated_pair"] is False
    assert marks[1]["computed"] == "no_novelty" and marks[1]["repeated_pair"] is True
    assert any("новизна отсутствует" in n for n in rep.notes)
    # Пометка — не нарушение: поиск не закрывается запретом, rc остаётся 0.
    assert rep.violations == []


def test_repeat_pair_marked_new_records_still_no_novelty(tmp_path):
    """Повтор пары без новой категории не становится новым циклом и при E(i) ≥ 1."""
    marks = sc.compute_novelty([
        _rec(1, "rfc 8738", "web_search", "rfc-8738", new_records=2),
        _rec(2, "rfc 8738", "web_search", "rfc-8738", new_records=3),
    ])
    assert [m["computed"] for m in marks] == ["new", "no_novelty"]


def test_repeat_with_new_category_closed_stays_new(tmp_path):
    """Повтор той же формулировки, но с закрытием новой категории — новизна есть (Н-1)."""
    marks = sc.compute_novelty([
        _rec(1, "rfc 8738", "web_search", "rfc-8738", new_records=2),
        _rec(2, "rfc 8738", "web_search", "судебная практика", new_records=0,
             status="проверена пуста"),
    ])
    assert marks[1]["computed"] == "new"
    assert marks[1]["closes_category"] is True


def test_wrong_declared_novelty_is_a_violation(tmp_path):
    log = [
        _rec(1, "rfc 8738", "web_search", "rfc-8738", new_records=2),
        _rec(2, "rfc 8738", "web_search", "rfc-8738", new_records=0, novelty="new"),
    ]
    root = _write(tmp_path / "r", log=log, report=GOOD_REPORT)
    rep = sc.check_research_dir(root)
    assert rep.ok is False
    assert any("журнал недостоверен" in v and "Г-А2" in v for v in rep.violations)


# --- Критерий 2: непроверенная категория или конфликт → поиск не закрывается --------

def test_unchecked_category_blocks_close(tmp_path):
    report = GOOD_REPORT.replace("| судебная практика | проверена пуста |",
                                 "| судебная практика | не проверена |")
    root = _write(tmp_path / "r", log=GOOD_LOG, report=report)
    rep = sc.check_research_dir(root)
    assert rep.ok is False
    assert any("поиск не закрыт" in v and "не проверена" in v for v in rep.violations)


def test_open_conflict_blocks_close(tmp_path):
    report = GOOD_REPORT.replace("| дата выхода | 2020 | 2021 | разрешён |",
                                 "| дата выхода | 2020 | 2021 | открыт |")
    root = _write(tmp_path / "r", log=GOOD_LOG, report=report)
    rep = sc.check_research_dir(root)
    assert rep.ok is False
    assert any("конфликт открыт" in v and "КН-3" in v for v in rep.violations)


def test_resolved_conflict_does_not_block(tmp_path):
    root = _write(tmp_path / "r", log=GOOD_LOG, report=GOOD_REPORT)
    assert sc.check_research_dir(root).ok is True


# --- Критерий 3: отрицательный поиск и карта пробелов попадают в отчёт ------------

def test_report_without_negative_search_section_rejected(tmp_path):
    report = GOOD_REPORT.split("## Отрицательный поиск")[0] + "## Карта пробелов" + \
        GOOD_REPORT.split("## Карта пробелов")[1]
    root = _write(tmp_path / "r", log=GOOD_LOG, report=report)
    rep = sc.check_research_dir(root)
    assert rep.ok is False
    assert any("Отрицательный поиск" in v for v in rep.violations)


def test_negative_search_section_present_with_rows_is_accepted(tmp_path):
    root = _write(tmp_path / "r", log=GOOD_LOG, report=GOOD_REPORT)
    rep = sc.check_research_dir(root)
    assert not any("Отрицательный поиск" in v for v in rep.violations)


def test_empty_negative_search_with_empty_category_rejected(tmp_path):
    report = GOOD_REPORT.replace(
        "| запрос | канал | дата среза | результат | категория |\n|---|---|---|---|---|\n"
        "| судебная практика по rfc 8738 | web_search | 2026-12-26 | 0 записей | судебная практика |\n",
        "")
    root = _write(tmp_path / "r", log=GOOD_LOG, report=report)
    rep = sc.check_research_dir(root)
    assert rep.ok is False
    assert any("Отрицательный поиск" in v for v in rep.violations)


def test_report_without_gap_map_section_rejected(tmp_path):
    report = GOOD_REPORT.split("## Карта пробелов")[0]
    root = _write(tmp_path / "r", log=GOOD_LOG, report=report)
    rep = sc.check_research_dir(root)
    assert rep.ok is False
    assert any("Карта пробелов" in v for v in rep.violations)


def test_gap_row_without_owner_rejected(tmp_path):
    report = GOOD_REPORT.replace("| принять как есть | 04-web-researcher |", "| | |")
    root = _write(tmp_path / "r", log=GOOD_LOG, report=report)
    rep = sc.check_research_dir(root)
    assert rep.ok is False
    assert any("карта пробелов" in v for v in rep.violations)


# --- Остальные гейты отчётности и CLI -----------------------------------------------

def test_stop_reason_must_be_known(tmp_path):
    report = GOOD_REPORT.replace("SATURATED", "почти всё")
    root = _write(tmp_path / "r", log=GOOD_LOG, report=report)
    rep = sc.check_research_dir(root)
    assert rep.ok is False
    assert any("SATURATED" in v and "Г-С2" in v for v in rep.violations)


def test_cycles_count_mismatch_detected(tmp_path):
    report = GOOD_REPORT.replace("Циклов: 4", "Циклов: 9")
    root = _write(tmp_path / "r", log=GOOD_LOG, report=report)
    rep = sc.check_research_dir(root)
    assert rep.ok is False
    assert any("расхождение" in v and "Г-С1" in v for v in rep.violations)


def test_three_no_novelty_in_a_row_is_violation(tmp_path):
    log = [
        _rec(1, "rfc 8738", "web_search", "rfc-8738", new_records=2),
        _rec(2, "rfc 8738", "web_search", "rfc-8738", new_records=0),
        _rec(3, "rfc 8738", "web_search", "rfc-8738", new_records=0),
        _rec(4, "rfc 8738", "web_search", "rfc-8738", new_records=0),
    ]
    root = _write(tmp_path / "r", log=log, report=GOOD_REPORT)
    rep = sc.check_research_dir(root)
    assert rep.ok is False
    assert any("Н-3" in v for v in rep.violations)


def test_missing_report_or_log_reports_violation(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    rep = sc.check_research_dir(root)
    assert rep.ok is False
    assert any("журнал" in v for v in rep.violations)
    assert any("отчёт" in v for v in rep.violations)


def test_cli_exit_codes(tmp_path, capsys):
    good = _write(tmp_path / "good", log=GOOD_LOG, report=GOOD_REPORT)
    assert sc.main([str(good)]) == 0
    out = capsys.readouterr().out
    assert "СООТВЕТСТВУЕТ (0 нарушений)" in out

    bad_report = GOOD_REPORT.replace("| судебная практика | проверена пуста |",
                                     "| судебная практика | не проверена |")
    bad = _write(tmp_path / "bad", log=GOOD_LOG, report=bad_report)
    assert sc.main([str(bad)]) == 2
    out = capsys.readouterr().out
    assert "НЕ СООТВЕТСТВУЕТ" in out and "поиск не закрыт" in out

    assert sc.main([str(good), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True and data["cycles"] == 4
    assert len(data["novelty_marks"]) == 4


def test_cli_write_marks_repeat_as_no_novelty(tmp_path, capsys):
    log = [
        _rec(1, "rfc 8738", "web_search", "rfc-8738", new_records=2),
        _rec(2, "rfc 8738", "web_search", "rfc-8738", new_records=0),
    ]
    report = GOOD_REPORT.replace("Циклов: 4", "Циклов: 2")
    root = _write(tmp_path / "r", log=log, report=report)
    assert sc.main([str(root), "--write"]) == 0
    rows = [json.loads(x) for x in (root / "query-log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["novelty"] for r in rows] == ["new", "no_novelty"]
    # повторный прогон идемпотентен
    assert sc.main([str(root), "--write"]) == 0
    assert "помечено строк — 0" in capsys.readouterr().out


@pytest.mark.parametrize("drop", ["Матрица источников", "Категории", "Алиасы", "Конфликты"])
def test_missing_required_section_rejected(tmp_path, drop):
    parts = GOOD_REPORT.split("\n## ")
    kept = [parts[0]] + [p for p in parts[1:] if not p.startswith(drop)]
    root = _write(tmp_path / "r", log=GOOD_LOG, report="\n## ".join(kept))
    rep = sc.check_research_dir(root)
    assert rep.ok is False
    assert any(drop in v for v in rep.violations)
