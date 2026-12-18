"""Фазовая разбивка долгих ходов (ремонт Д5-5): граница хода и разделение фаз.

Проверяются чистые функции scripts/turn_phases.py на in-memory sqlite (без сети,
без записи в ~/.hermes): граница хода = первый финальный assistant без tool_calls
(Д5 §9.1), и разбивка корректно отделяет инструменты от ожидания модели и таймера.
"""
import importlib.util
import sqlite3

import pytest

spec = importlib.util.spec_from_file_location(
    "turn_phases",
    "scripts/turn_phases.py",
)
tp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tp)


def _db(rows):
    con = sqlite3.connect(":memory:")
    con.execute(
        "create table messages (session_id text, role text, tool_calls text, timestamp real)"
    )
    con.executemany(
        "insert into messages values (?,?,?,?)", rows
    )
    return con


def _seq(con):
    turns = tp.build_turns(con, since=0)
    return turns


def test_boundary_is_first_final_assistant():
    # user(-t) -> assistant(tool_calls) -> tool -> assistant(final) -> user -> ...
    con = _db([
        ("s", "user", "", 100.0),
        ("s", "assistant", "tc", 200.0),
        ("s", "tool", "", 300.0),
        ("s", "assistant", "", 400.0),  # ПЕРВЫЙ финальный -> конец хода (граница §9.1)
        ("s", "user", "", 1000.0),       # следующий ход
        ("s", "assistant", "", 1100.0),  # новый ход держится до конечного assistant
    ])
    turns = _seq(con)
    assert len(turns) == 2
    # первый ход: user..первый финальный assistant (100..400), длительность 300 с
    first = turns[0]
    assert first[1][-1][3] == 400.0
    assert first[1][-1][3] - first[0] == 300.0
    # второй ход: user(1000)..assistant(1100)
    assert turns[1][1][-1][3] - turns[1][0] == 100.0


def test_phase_breakdown_separates_tools_model_timer():
    # Один ход user -> первый финальный assistant; модель (tool->assistant) и таймер
    # (одиночная пауза сверх порога) отделены от исполнения инструментов (assistant->tool).
    con = _db([
        ("s", "user", "", 100.0),
        ("s", "assistant", "tc", 110.0),   # модель: 10 с
        ("s", "tool", "", 210.0),          # инструменты: 100 с
        ("s", "assistant", "tc", 5210.0),  # модель: 5000 с (> stall 300 -> таймер)
        ("s", "tool", "", 5310.0),         # инструменты: 100 с
        ("s", "assistant", "", 5510.0),    # первый финальный -> конец хода
    ])
    (_, seq) = _seq(con)[0]
    model, tools, timer = tp.phase_breakdown(seq, stall_s=300)
    assert tools == 100.0 + 100.0
    assert model == 10.0 + 5000.0 + 200.0
    assert timer == 5000.0
    assert model - timer == 210.0

def test_phase_breakdown_sums_to_gaps(monkeypatch, tmp_path):
    # окружение не должно обращаться к ~/.hermes
    monkeypatch.setenv("HOME", str(tmp_path))
    con = _db([
        ("s", "user", "", 100.0),
        ("s", "assistant", "tc", 105.0),   # модель: 5 с
        ("s", "tool", "", 160.0),          # инструменты: 55 с
        ("s", "assistant", "", 190.0),     # модель: 30 с, первый финальный
    ])
    (_, seq) = _seq(con)[0]
    model, tools, timer = tp.phase_breakdown(seq, stall_s=50)
    assert tools == 55.0
    assert model == 5.0 + 30.0
    # ни один зазор не превышает stall -> таймера нет
    assert timer == 0.0
