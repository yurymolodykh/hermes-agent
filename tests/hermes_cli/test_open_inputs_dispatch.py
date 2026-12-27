"""A card with open owner inputs waits for the answer — it does not burn a run.

23.12.2026 разбор «Гибридный полёт»: cards were filed 22.12 at 14:24 with seven open
owner questions; the answers arrived at 16:48. The two runs in between (14:49–15:01
derailed onto web search instead of local sources, 15:12–16:21 out of a 240-iteration
budget) burned time guessing; after the answers the document took 22 minutes. This
file pins both halves of the machine fix:

* the dispatcher does not claim a ready card whose body still carries a non-empty
  «ОТКРЫТЫЕ ВХОДЫ» / «ОТКРЫТЫЕ ВОПРОСЫ ВЛАДЕЛЬЦУ» section, and journals exactly one
  ``open_inputs_wait`` event naming the input (deduplicated across ticks);
* a card without the marker (or with «ОТКРЫТЫЕ ВХОДЫ: нет») claims and spawns exactly
  as before — the gate is marker-driven and never touches unmarked cards;
* every worker context carries the 15-minute rule: an unresolved owner question
  becomes a ``needs_input`` block, not a budget burn.
"""
from __future__ import annotations

import json

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd
from hermes_cli import kanban_db_open_inputs as kboi

OPEN_BODY = (
    "## Цель\nСобрать документ по локальным источникам.\n\n"
    "## ОТКРЫТЫЕ ВХОДЫ\n- нужен доступ к базе заказчика\n- подтвердить формат выгрузки\n\n"
    "## Что сделать\nСобрать.\n"
)
INLINE_BODY = "## Цель\nY\n\nОТКРЫТЫЕ ВОПРОСЫ ВЛАДЕЛЬЦУ: где лежат исходники ТЗ?\n"
CLEAN_BODY = "## Цель\nСобрать документ.\n\n## Факты\nВсё на месте.\n"
EMPTY_MARKER_BODY = "## Цель\nX\n\n## ОТКРЫТЫЕ ВХОДЫ\nнет\n\n## Что сделать\nСобрать.\n"
PROSE_BODY = "## Цель\nКарточка упоминает «ОТКРЫТЫЕ ВХОДЫ» в прозе — это не раздел.\n"
# Real bodies held by the gate on 27.12.2026 (t_fc51afcb / t_aa5e5502, events
# 364283/364284): «не блокируют …» says nothing blocks the card, but the gate only
# knew the exact «нет» and held both cards ready for 14 minutes.
NEGBLOCK_FC51AFCB_BODY = (
    "ОТКРЫТЫЕ ВХОДЫ: не блокируют (все данные читаются от пользователя hermes). "
    "Если понадобится root-атрибуция — зафиксировать в отчёте строкой «нужен "
    "root-доступ», не жать на sudo.\n\n"
    "## Замысел и границы\n- Жанр: аналитический отчёт (диагностика), read-only.\n"
)
NEGBLOCK_AA5E5502_BODY = (
    "ОТКРЫТЫЕ ВХОДЫ: не блокируют. Если журнал упавшего юнита 25.12 не сохранился — "
    "записать «причина не установлена» с перечнем недостающих данных (допустимый "
    "исход).\n\n"
    "## Замысел и границы\n- Жанр: аналитический отчёт (диагностика), read-only.\n"
)
# Real bodies held by the gate on 27.12.2026 (t_2e3641a6 / t_6d1aeb43): «нет» with an
# explanation after it is still the owner closing the section, but the gate only knew
# the exact «нет» and held both cards in ready until the bodies were rewritten by hand.
NET_DOT_BODY = (
    "ОТКРЫТЫЕ ВХОДЫ: нет. Перенос коммита в живое дерево выполняет оркестратор.\n\n"
    "## Замысел и границы\n- Жанр: правка кода платформы.\n"
)
NET_PAREN_BODY = (
    "ОТКРЫТЫЕ ВХОДЫ: нет (санкция владельца получена)\n\n"
    "## Замысел и границы\n- Жанр: правка кода платформы.\n"
)


@pytest.fixture
def board(tmp_path, monkeypatch):
    """Isolated board + home (scratch workspaces resolve under the kanban home; tests
    never write to ~/.hermes) and a load gate that never defers on host memory."""
    monkeypatch.setenv("HERMES_KANBAN_CRASH_GRACE_SECONDS", "0")
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    monkeypatch.setattr(kbd, "_system_memory_sample", dict)
    monkeypatch.setattr(kbd._kbslots, "load_slot_config", lambda: None)
    path = tmp_path / "kanban.db"
    kbc.init_db(path)
    conn = kbc.connect(path)
    yield conn, path
    conn.close()


def _ready(conn, **kw):
    tid = kb.create_task(conn, assignee="worker", **kw)
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
    return tid


def _state(conn, tid):
    return dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone())


def _events(conn, tid, kind):
    return conn.execute(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind = ?", (tid, kind)
    ).fetchall()


def _tick(conn):
    spawned: list = []
    res = kbd.dispatch_once(conn, spawn_fn=lambda *a, **k: spawned.append(a) or 4242)
    return res, spawned


# --- the dispatcher side: an open input is a wait, not a run ------------------------------------

def test_a_card_with_open_inputs_is_not_claimed(board, all_assignees_spawnable):
    """(а) ready + non-empty «ОТКРЫТЫЕ ВХОДЫ» → no claim, no spawn, card stays ready."""
    conn, _ = board
    tid = _ready(conn, title="ждёт вход от владельца", body=OPEN_BODY)
    res, spawned = _tick(conn)
    assert spawned == [], "a card missing an owner input must not start a worker"
    assert tid in res.open_inputs_wait
    st = _state(conn, tid)
    assert st["status"] == "ready", "the card waits in ready — the gate never blocks it"
    assert st["claim_lock"] is None, "the card must not be claimed"
    evs = _events(conn, tid, "open_inputs_wait")
    assert len(evs) == 1, "the wait must be named in the card's journal exactly once"
    assert "нужен доступ к базе заказчика" in json.loads(evs[0]["payload"])["open_input"]


def test_the_same_open_input_is_not_re_journaled(board, all_assignees_spawnable):
    """A tick every 30 s must not bury the journal: the same snippet is written once."""
    conn, _ = board
    tid = _ready(conn, title="повтор события", body=OPEN_BODY)
    _tick(conn)
    _tick(conn)
    _tick(conn)
    assert len(_events(conn, tid, "open_inputs_wait")) == 1


def test_an_edited_open_input_journals_a_fresh_event(board, all_assignees_spawnable):
    """The owner answered one question and left another: the changed snippet is a new
    wait, not a repeat of the old one."""
    conn, _ = board
    tid = _ready(conn, title="вход изменился", body=OPEN_BODY)
    _tick(conn)
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET body = ? WHERE id = ?",
                     ("## ОТКРЫТЫЕ ВХОДЫ\n- подтвердите формат выгрузки\n", tid))
    _tick(conn)
    assert len(_events(conn, tid, "open_inputs_wait")) == 2


def test_an_inline_owner_questions_line_gates(board, all_assignees_spawnable):
    """«ОТКРЫТЫЕ ВОПРОСЫ ВЛАДЕЛЬЦУ: …» on one line is an open input too."""
    conn, _ = board
    tid = _ready(conn, title="вопрос на строке", body=INLINE_BODY)
    res, spawned = _tick(conn)
    assert spawned == []
    assert tid in res.open_inputs_wait


def test_a_card_without_the_marker_spawns_as_before(board, all_assignees_spawnable):
    """(б) the gate is marker-driven: an unmarked card claims and spawns exactly as before."""
    conn, _ = board
    tid = _ready(conn, title="обычная карточка", body=CLEAN_BODY)
    _res, spawned = _tick(conn)
    assert [a[0].id for a in spawned] == [tid]
    assert _state(conn, tid)["status"] == "running"
    assert _events(conn, tid, "open_inputs_wait") == []


def test_an_empty_marker_is_not_an_open_input(board, all_assignees_spawnable):
    """(г) «ОТКРЫТЫЕ ВХОДЫ» with only «нет» under it is the owner saying nothing is
    missing — the card spawns."""
    conn, _ = board
    tid = _ready(conn, title="входы закрыты", body=EMPTY_MARKER_BODY)
    _res, spawned = _tick(conn)
    assert [a[0].id for a in spawned] == [tid]
    assert _events(conn, tid, "open_inputs_wait") == []


def test_a_negated_section_does_not_hold_the_card(board, all_assignees_spawnable):
    """The 27.12.2026 class: «ОТКРЫТЫЕ ВХОДЫ: не блокируют …» is the owner saying
    nothing blocks the card — the card claims and spawns, no wait event."""
    conn, _ = board
    tid = _ready(conn, title="не блокируют", body=NEGBLOCK_FC51AFCB_BODY)
    _res, spawned = _tick(conn)
    assert [a[0].id for a in spawned] == [tid]
    assert _events(conn, tid, "open_inputs_wait") == []


def test_a_prose_mention_of_the_marker_does_not_gate(board, all_assignees_spawnable):
    """A card ABOUT the open-inputs rule quotes the marker mid-sentence; a mention is
    not a section — gating it would lock the fixer out of its own card."""
    conn, _ = board
    tid = _ready(conn, title="карточка про правило", body=PROSE_BODY)
    _res, spawned = _tick(conn)
    assert [a[0].id for a in spawned] == [tid]


# --- the parser: what counts as an open section -----------------------------------------------------

def test_section_runs_to_the_next_heading_and_stops_there():
    body = "## ОТКРЫТЫЕ ВХОДЫ\nнужен доступ\n## Что сделать\n- пункт\n"
    assert kboi.extract_open_inputs(body) == "нужен доступ"


def test_closed_sections_are_not_open_inputs():
    for body in ("## ОТКРЫТЫЕ ВХОДЫ\nнет\n", "ОТКРЫТЫЕ ВХОДЫ: нет\n",
                 "## ОТКРЫТЫЕ ВХОДЫ\n—\n", "## ОТКРЫТЫЕ ВХОДЫ\n",
                 "## ОТКРЫТЫЕ ВОПРОСЫ ВЛАДЕЛЬЦУ: none\n"):
        assert kboi.extract_open_inputs(body) is None, body


def test_a_closed_marker_closes_the_section_even_with_text_after_it():
    """«ОТКРЫТЫЕ ВХОДЫ: нет» followed by other card text (priority class, a «Затравка»
    block) is still a CLOSED section: the value is the first non-empty line, not the
    whole rest of the section until the next heading."""
    inline = "## Цель\nX\n\nОТКРЫТЫЕ ВХОДЫ: нет\nПРИОРИТЕТ-КЛАСС: платформа\n"
    below = "## Цель\nX\n\nОТКРЫТЫЕ ВХОДЫ:\nнет\n\nЗатравка из БЗ: текст\n"
    assert kboi.extract_open_inputs(inline) is None, inline
    assert kboi.extract_open_inputs(below) is None, below
    open_one = "ОТКРЫТЫЕ ВХОДЫ: нужен ответ владельца по X\n"
    assert kboi.extract_open_inputs(open_one) == "нужен ответ владельца по X"
    assert kboi.extract_open_inputs(CLEAN_BODY) is None


def test_negated_sections_from_the_27_12_measurement_are_closed():
    """The two real bodies the gate held on 27.12.2026 (t_fc51afcb / t_aa5e5502,
    events 364283/364284): «не блокируют …» closes the section — extract returns None."""
    assert kboi.extract_open_inputs(NEGBLOCK_FC51AFCB_BODY) is None
    assert kboi.extract_open_inputs(NEGBLOCK_AA5E5502_BODY) is None


def test_explicit_negation_phrases_close_the_section():
    """Each fixed negation closes the section, in any case; the text after the
    negation is the card's own continuation, not an owner input."""
    for phrase in ("не блокируют", "не требует", "не ожидается", "входов нет",
                   "нет открытых входов"):
        body = f"ОТКРЫТЫЕ ВХОДЫ: {phrase} — все данные в теле карточки.\n"
        assert kboi.extract_open_inputs(body) is None, body
        upper = f"ОТКРЫТЫЕ ВХОДЫ: {phrase.capitalize()} — все данные в теле карточки.\n"
        assert kboi.extract_open_inputs(upper) is None, upper


def test_net_word_with_an_explanation_closes_the_section():
    """The 27.12.2026 class (t_2e3641a6 / t_6d1aeb43): «нет» as a standalone word —
    followed by a delimiter (`.`, `(`, `,`, `:`, `—`, `-`, `;`) or end of value —
    closes the section even when an explanation follows."""
    for body in ("ОТКРЫТЫЕ ВХОДЫ: нет. текст\n",
                 "ОТКРЫТЫЕ ВХОДЫ: нет (скобка)\n",
                 "## ОТКРЫТЫЕ ВХОДЫ\nнет\n",
                 "ОТКРЫТЫЕ ВХОДЫ: нет, всё прочитано\n",
                 "ОТКРЫТЫЕ ВХОДЫ: нет — данные в теле\n",
                 "ОТКРЫТЫЕ ВХОДЫ: нет; всё на месте\n",
                 "ОТКРЫТЫЕ ВХОДЫ: none (owner approved)\n",
                 "ОТКРЫТЫЕ ВХОДЫ: No.\n",
                 NET_DOT_BODY, NET_PAREN_BODY):
        assert kboi.extract_open_inputs(body) is None, body


def test_net_followed_by_a_noun_stays_an_open_input():
    """«нет санкции владельца» names what is missing — a space after «нет» does
    NOT close the section; only a delimiter does."""
    for body in ("ОТКРЫТЫЕ ВХОДЫ: нет санкции владельца\n",
                 "ОТКРЫТЫЕ ВХОДЫ: нет запрос данных от заказчика\n",
                 "ОТКРЫТЫЕ ВХОДЫ: явная санкция владельца\n"):
        assert kboi.extract_open_inputs(body) is not None, body


def test_a_real_owner_question_still_opens_the_section():
    """Regression: the negation prefixes must not swallow a real question — only the
    fixed phrases close, a «не» in arbitrary text never does."""
    body = "ОТКРЫТЫЕ ВХОДЫ: нужна дата запуска\n"
    assert kboi.extract_open_inputs(body) == "нужна дата запуска"
    near_miss = "ОТКРЫТЫЕ ВХОДЫ: не блокирует запуск, но нужен доступ к базе\n"
    assert kboi.extract_open_inputs(near_miss) == \
        "не блокирует запуск, но нужен доступ к базе"


def test_open_sections_are_returned_verbatim():
    got = kboi.extract_open_inputs(OPEN_BODY)
    assert got is not None and "нужен доступ к базе заказчика" in got
    assert kboi.extract_open_inputs(INLINE_BODY) == "где лежат исходники ТЗ?"
    assert kboi.extract_open_inputs("") is None
    assert kboi.extract_open_inputs(None) is None


# --- the worker side: the 15-minute rule rides in every context ------------------------------------

def test_the_worker_context_carries_the_fifteen_minute_rule(board):
    """(в) the first message every worker reads names the early-stop rule."""
    conn, _ = board
    tid = kb.create_task(conn, title="контекст с правилом", assignee="worker", body=CLEAN_BODY)
    ctx = kb.build_worker_context(conn, tid)
    assert "в первые 15 минут" in ctx
    assert "kind=needs_input" in ctx
