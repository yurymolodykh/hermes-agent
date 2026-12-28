"""Card-status stamp: every file that leaves to the owner says whether it is an accepted
result or a working version, computed read-only from the card's live state.

The old caption ``Итоговый артефакт карточки …`` was stamped on every closure and lied
(closure by the implementer is not independent acceptance). The stamp has four states
verbatim; the hard rule is that an absent proof of verification NEVER yields ``ПРОВЕРЕНО``
— an unrecognised verdict is ``БЕЗ НЕЗАВИСИМОЙ ПРИЁМКИ``, an unreadable card is
``СТАТУС НЕ ОПРЕДЕЛЁН``.

Tests build an in-memory board (never ``~/.hermes``) and print the ACTUAL two-line captions
for each constructed case, so the wording is visible, not just asserted.
"""

import json
import sqlite3

from gateway import kanban_stamp as ks

STAMP = ks
STAMP_CHECKED = "ИТОГ · ПРОВЕРЕНО"
STAMP_NO_VERDICT = "ИТОГ · БЕЗ НЕЗАВИСИМОЙ ПРИЁМКИ"
STAMP_WORKING = "РАБОЧАЯ ВЕРСИЯ · НЕ ПРИНЯТО"
STAMP_UNKNOWN = "СТАТУС НЕ ОПРЕДЕЛЁН"


def _schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            status TEXT NOT NULL,
            assignee TEXT,
            created_at INTEGER,
            completed_at ANY,
            result TEXT
        );
        CREATE TABLE task_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            profile TEXT,
            status TEXT,
            outcome TEXT,
            metadata TEXT,
            ended_at INTEGER
        );
        CREATE TABLE task_attachments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            filename TEXT,
            stored_path TEXT
        );
        CREATE TABLE task_links (
            parent_id TEXT NOT NULL,
            child_id TEXT NOT NULL,
            PRIMARY KEY (parent_id, child_id)
        );
        """
    )


def _new() -> sqlite3.Connection:
    """A throwaway :memory: board with the real schema and row access, ready to seed.

    The stamp under test is read-only by construction (it only ever SELECTs); the board is
    seeded here and never written during a stamp call. The DB is in-memory, so nothing leaks
    to ``~/.hermes``.
    """
    conn = sqlite3.connect(":memory:")
    _schema(conn)
    conn.row_factory = sqlite3.Row
    return conn


def _card(conn, tid, *, status, assignee="reviewer", completed_at=1700000000, profile="09-independent-reviewer"):
    conn.execute(
        "INSERT INTO tasks (id,title,status,assignee,created_at,completed_at) VALUES (?,?,?,?,?,?)",
        (tid, "some", status, assignee, 1, completed_at),
    )
    conn.execute(
        "INSERT INTO task_runs (task_id, profile, status, outcome, metadata, ended_at) "
        "VALUES (?,?,?,?,?,?)",
        (tid, profile, "done", "completed", None, completed_at),
    )
    return tid


def _verdict_run(conn, tid, **fields):
    conn.execute(
        "INSERT INTO task_runs (task_id, profile, status, outcome, metadata, ended_at) "
        "VALUES (?,?,?,?,?,?)",
        (tid, "09-independent-reviewer", "done", "completed", json.dumps(fields), 1700000100),
    )


def _link(conn, parent, child):
    conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES (?,?)", (parent, child))


def _stamp(conn, tid):
    return ks.card_status(conn, tid)


def test_positive_verdict_closed_card_is_checked(capsys):
    """A closed card with a structured positive verdict is ИТОГ · ПРОВЕРЕНО."""
    conn = _new()
    _card(conn, "p1", status="done")
    _verdict_run(conn, "p1", verdict="approved_with_limitations", review_outcome="approved")
    cs = _stamp(conn, "p1")
    cap = ks.stamp_text("p1", conn=conn, title="Артефакт")
    print("CASE positive-verdict caption:\n" + cap)
    assert cs["state"] == STAMP_CHECKED
    assert cap.splitlines()[0] == f"{STAMP_CHECKED} · карточка p1 — Артефакт"
    assert "вердикт" in cap.splitlines()[-1]


def test_closed_card_without_verdict_is_no_verdict(capsys):
    """A closed card with NO verdict is ИТОГ · БЕЗ НЕЗАВИСИМОЙ ПРИЁМКИ — NEVER ПРОВЕРЕНО."""
    conn = _new()
    _card(conn, "nv1", status="done")
    cap = ks.stamp_text("nv1", conn=conn, title="Работа")
    print("CASE no-verdict caption:\n" + cap)
    cs = _stamp(conn, "nv1")
    assert cs["state"] == STAMP_NO_VERDICT
    assert cap.splitlines()[0] == f"{STAMP_NO_VERDICT} · карточка nv1 — Работа"
    assert STAMP_CHECKED not in cap


def test_not_closed_card_is_working_version(capsys):
    """A card not closed is РАБОЧАЯ ВЕРСИЯ · НЕ ПРИНЯТО even though the file exists."""
    conn = _new()
    _card(conn, "w1", status="running")
    cap = ks.stamp_text("w1", conn=conn, title="Черновик")
    print("CASE working caption:\n" + cap)
    cs = _stamp(conn, "w1")
    assert cs["state"] == STAMP_WORKING
    assert "в работе" in cs["reason"]
    assert STAMP_CHECKED not in cap


def test_negative_verdict_closed_card_is_working_version(capsys):
    """A negative/ambiguous verdict yields РАБОЧАЯ ВЕРСИЯ · НЕ ПРИНЯТО, not «без приёмки»."""
    conn = _new()
    _card(conn, "r1", status="archived")
    _verdict_run(conn, "r1", verdict="revision_required")
    cap = ks.stamp_text("r1", conn=conn, title="Правка")
    print("CASE negative caption:\n" + cap)
    cs = _stamp(conn, "r1")
    assert cs["state"] == STAMP_WORKING
    assert STAMP_CHECKED not in cap


def test_unreadable_card_is_status_undefined():
    """A card that cannot be read is СТАТУС НЕ ОПРЕДЕЛЁН, never an invented verdict."""
    conn = _new()
    cap = ks.stamp_text("missing", conn=conn, title="Файл")
    assert cap.splitlines()[0] == f"{STAMP_UNKNOWN} · карточка missing — Файл"


def test_attachment_verdict_with_positive_text_is_check(capsys, tmp_path):
    """A VERDICT-* attachment whose TEXT is positive proves acceptance; an unreadable or
    empty VERDICT-* attachment never does (absence of proof is never ПРОВЕРЕНО)."""
    conn = _new()
    _card(conn, "a1", status="done")
    good = tmp_path / "VERDICT-a1.md"
    good.write_text("Заключение приёмки: ПРИНЯТО (approved). Замечаний нет.\n", encoding="utf-8")
    conn.execute(
        "INSERT INTO task_attachments (task_id, filename, stored_path) VALUES (?,?,?)",
        ("a1", "VERDICT-a1.md", str(good)),
    )
    cap = ks.stamp_text("a1", conn=conn)
    print("CASE attachment-positive caption:\n" + cap)
    assert cap.splitlines()[0].startswith(STAMP_CHECKED)

    # An unreadable VERDICT-* file (no text to read) must NOT be treated as proof.
    _card(conn, "a2", status="done")
    conn.execute(
        "INSERT INTO task_attachments (task_id, filename, stored_path) VALUES (?,?,?)",
        ("a2", "VERDICT-a2.md", str(tmp_path / "does-not-exist.md")),
    )
    cap2 = ks.stamp_text("a2", conn=conn)
    print("CASE attachment-unreadable caption:\n" + cap2)
    assert STAMP_CHECKED not in cap2


def test_mission_first_line_counts_verified_among_closed(capsys):
    """Mission first line carries «с приёмкой N из M» + the stamp; missing verdict is never
    counted toward N."""
    conn = _new()
    _card(conn, "m1", status="done")
    _verdict_run(conn, "m1", verdict="approved")
    _card(conn, "m2", status="done")
    _card(conn, "m3", status="done")
    _card(conn, "m4", status="running")
    cards = [
        {"id": "m1", "status": "done"},
        {"id": "m2", "status": "done"},
        {"id": "m3", "status": "done"},
        {"id": "m4", "status": "running"},
    ]
    line = ks.mission_first_line(conn, cards, task_id="mroot")
    print("CASE mission first line:\n" + line)
    # 2 closed (m1,m2,m3) but only m1 verified → «с приёмкой 1 из 3».
    assert "с приёмкой 1 из 3" in line
    assert "миссия mroot" in line
    assert any(k in line for k in (STAMP_CHECKED, STAMP_NO_VERDICT, STAMP_WORKING))


def test_mission_negative_without_successor_stays_not_accepted(capsys):
    """Отрицательный вердикт без приёмки-наследника: миссия остаётся «НЕ ПРИНЯТО»."""
    conn = _new()
    _card(conn, "r1", status="done")
    _verdict_run(conn, "r1", verdict="revision_required")
    line = ks.mission_first_line(conn, [{"id": "r1", "status": "done"}], task_id="m1only")
    print("CASE mission negative-no-successor:\n" + line)
    assert line.splitlines()[0].startswith(STAMP_WORKING)
    assert "НЕ ПРИНЯТО" in line
    assert "есть отрицательный/неоднозначный вердикт" in line


def test_mission_negative_cleared_by_closed_positive_child(capsys):
    """Отрицательный вердикт снят закрытой приёмкой-ребёнком с положительным вердиктом:
    состояние миссии без «НЕ ПРИНЯТО» (живой случай t_7d868e7a → t_18c88a04)."""
    conn = _new()
    _card(conn, "r1", status="done")
    _verdict_run(conn, "r1", verdict="revision_required")
    _card(conn, "acc1", status="done")
    _verdict_run(conn, "acc1", verdict="approved")
    _link(conn, "r1", "acc1")
    cards = [{"id": "r1", "status": "done"}, {"id": "acc1", "status": "done"}]
    line = ks.mission_first_line(conn, cards, task_id="mroot")
    print("CASE mission negative-cleared-by-child:\n" + line)
    assert "НЕ ПРИНЯТО" not in line
    assert "есть отрицательный/неоднозначный вердикт" not in line
    assert "с приёмкой 1 из 2" in line


def test_mission_negative_with_closed_nonpositive_child_stays_not_accepted(capsys):
    """Наследник закрыт, но без положительного вердикта — возврат НЕ снимается."""
    conn = _new()
    _card(conn, "r1", status="done")
    _verdict_run(conn, "r1", verdict="revision_required")
    _card(conn, "fix1", status="done")  # дефект устранён, но независимой приёмки нет
    _link(conn, "r1", "fix1")
    cards = [{"id": "r1", "status": "done"}, {"id": "fix1", "status": "done"}]
    line = ks.mission_first_line(conn, cards, task_id="mroot")
    print("CASE mission negative-child-without-verdict:\n" + line)
    assert "НЕ ПРИНЯТО" in line
    assert "есть отрицательный/неоднозначный вердикт" in line


def test_mission_negative_with_open_positive_child_stays_not_accepted(capsys):
    """Положительный вердикт у НЕ закрытой дочерней карточки возврат не снимает."""
    conn = _new()
    _card(conn, "r1", status="done")
    _verdict_run(conn, "r1", verdict="revision_required")
    _card(conn, "acc1", status="running")
    _verdict_run(conn, "acc1", verdict="approved")
    _link(conn, "r1", "acc1")
    cards = [{"id": "r1", "status": "done"}, {"id": "acc1", "status": "running"}]
    line = ks.mission_first_line(conn, cards, task_id="mroot")
    print("CASE mission negative-child-open:\n" + line)
    assert "НЕ ПРИНЯТО" in line
    assert "есть отрицательный/неоднозначный вердикт" in line


# --- verdict_status key + acceptance via child card (находка волны 2, t_adb76cc1) ---

def test_verdict_status_key_is_recognised_positive(capsys):
    """metadata ``verdict_status: approved_with_limitations`` (ключ карточки-приёмки)
    — распознаётся как положительный вердикт (живой случай: task_runs id 31610)."""
    conn = _new()
    _card(conn, "vs1", status="done")
    _verdict_run(conn, "vs1", verdict_status="approved_with_limitations",
                 verdict_file="/tmp/VERDICT-vs1.md")
    cs = _stamp(conn, "vs1")
    cap = ks.stamp_text("vs1", conn=conn, title="Приёмка")
    print("CASE verdict_status-positive caption:\n" + cap)
    assert cs["verdict_level"] == ks._POSITIVE
    assert cs["state"] == STAMP_CHECKED


def test_verdict_status_negative_stays_negative(capsys):
    """Отрицательный вердикт в ключе ``verdict_status`` остаётся отрицательным —
    ключ сам по себе не делает вердикт положительным."""
    conn = _new()
    _card(conn, "vs2", status="done")
    _verdict_run(conn, "vs2", verdict_status="revision_required")
    cs = _stamp(conn, "vs2")
    cap = ks.stamp_text("vs2", conn=conn, title="Возврат")
    print("CASE verdict_status-negative caption:\n" + cap)
    assert cs["verdict_level"] == ks._NEGATIVE
    assert cs["state"] == STAMP_WORKING
    assert STAMP_CHECKED not in cap


def test_mission_acceptance_child_card_counts_parents(capsys):
    """Фикстура «6 карточек + закрытая карточка-приёмка с положительным вердиктом»
    (живая топология миссии t_adb76cc1): с приёмкой 7 из 7 — приёмка через дочернюю
    карточку-приёмку идёт в счёт."""
    conn = _new()
    for i in range(1, 7):
        _card(conn, f"w{i}", status="done")  # свои вердикты отсутствуют
    _card(conn, "acc", status="done")
    _verdict_run(conn, "acc", verdict_status="approved_with_limitations")
    for i in range(1, 7):
        _link(conn, f"w{i}", "acc")
    cards = [{"id": f"w{i}", "status": "done"} for i in range(1, 7)]
    cards.append({"id": "acc", "status": "done"})
    line = ks.mission_first_line(conn, cards, task_id="mroot")
    print("CASE mission acceptance-child 7-of-7:\n" + line)
    assert "с приёмкой 7 из 7" in line
    assert line.splitlines()[0].startswith(STAMP_CHECKED)


def test_mission_no_verdict_without_child_is_not_counted(capsys):
    """Закрытая карточка без своего вердикта и без приёмки-ребёнка НЕ считается
    принятой — правило «нет доказательства приёмки — никогда ПРОВЕРЕНО» сохранено."""
    conn = _new()
    _card(conn, "nv1", status="done")
    line = ks.mission_first_line(conn, [{"id": "nv1", "status": "done"}], task_id="m1")
    print("CASE mission no-verdict-no-child:\n" + line)
    assert "с приёмкой 0 из 1" in line
    assert line.splitlines()[0].startswith(STAMP_NO_VERDICT)


def test_mission_child_open_or_negative_is_not_counted(capsys):
    """Дочерняя приёмка даёт зачёт только закрытая и с положительным вердиктом:
    ребёнок не закрыт или вердикт отрицательный — карточка не считается принятой."""
    # Ребёнок открыт (running) с положительным вердиктом — не зачёт.
    conn = _new()
    _card(conn, "w1", status="done")
    _card(conn, "acc_open", status="running")
    _verdict_run(conn, "acc_open", verdict_status="approved")
    _link(conn, "w1", "acc_open")
    line_open = ks.mission_first_line(conn, [{"id": "w1", "status": "done"}], task_id="mo")
    print("CASE mission child-open:\n" + line_open)
    assert "с приёмкой 0 из 1" in line_open
    # Ребёнок закрыт, но вердикт отрицательный — не зачёт.
    conn2 = _new()
    _card(conn2, "w1", status="done")
    _card(conn2, "acc_neg", status="done")
    _verdict_run(conn2, "acc_neg", verdict_status="revision_required")
    _link(conn2, "w1", "acc_neg")
    line_neg = ks.mission_first_line(conn2, [{"id": "w1", "status": "done"}], task_id="mn")
    print("CASE mission child-negative:\n" + line_neg)
    assert "с приёмкой 0 из 1" in line_neg


def test_caption_stays_within_telegram_media_limit():
    """The two-line caption never approaches Telegram's 1024-char media caption limit."""
    conn = _new()
    _card(conn, "long", status="done")
    _verdict_run(conn, "long", review_outcome="approved_with_limitations")
    cap = ks.stamp_text("long", conn=conn, title="x" * 60)
    assert len(cap) <= 900
    assert cap.count("\n") == 1
    # Hard bound even for a pathological 5k-char title: the state ref must survive
    # and the caption must stay ≤ 900 chars and exactly two lines.
    cap_long = ks.stamp_text("long", conn=conn, title="y" * 5000)
    assert len(cap_long) <= 900, len(cap_long)
    assert cap_long.count("\n") == 1
    assert cap_long.startswith(STAMP_CHECKED) or cap_long.startswith(STAMP_NO_VERDICT)


# Regression battery (autopravka 1): negations and refusal phrasings that used to
# yield a false «ИТОГ · ПРОВЕРЕНО» via naive substring matching ("не ок" contained
# "ок", "заблокировано" contained "ок", "approved" inside "unapproved", ...).
# The hard rule is that NONE of these may ever be ПРОВЕРЕНО.
_NEGATION_BATTERY = [
    # Naive-substring false positives (review round 1 list)
    "не ок",
    "НЕ ОК",
    "not approved",
    "unapproved",
    "not done",
    "not fixed",
    "not implemented",
    "not released",
    "блок",
    "заблокировано",
    "частично ок",
    # Other negations / refusals
    "не принято",
    "не проверено",
    "не пройдено",
    "не засчитано",
    "revision_required",
    "not accepted",
    "changes_requested",
    "fail",
    "FAIL",
    "rejected",
    "недостаточно ок",
    "почти принято",
    "mostly done",
    "partially ok",
    "never accepted",
]

_POSITIVE_BATTERY = [
    "ок",
    "approved",
    "approve Round 1",
    "approved_with_limitations",
    "release_allowed",
    "принято",
    "засчитано",
    "проверено",
]


def test_negation_battery_never_yields_checked():
    """Every negation/refusal verdict must NOT be ИТОГ · ПРОВЕРЕНО (hard rule)."""
    for verdict in _NEGATION_BATTERY:
        conn = _new()
        _card(conn, "neg", status="done")
        _verdict_run(conn, "neg", verdict=verdict)
        cs = _stamp(conn, "neg")
        assert cs["state"] != STAMP_CHECKED, (
            f"false ПРОВЕРЕНО for verdict {verdict!r}: {cs!r}"
        )
        # And the level must classify as non-positive too.
        assert ks._classify_structured(verdict) != ks._POSITIVE, verdict
    print(f"NEGATION_BATTERY: {len(_NEGATION_BATTERY)} negations, 0 false ПРОВЕРЕНО")


def test_positive_battery_still_checked():
    """Recognised approvals still yield ИТОГ · ПРОВЕРЕНО (no regression on the good side)."""
    for verdict in _POSITIVE_BATTERY:
        conn = _new()
        _card(conn, "pos", status="done")
        _verdict_run(conn, "pos", verdict=verdict)
        cs = _stamp(conn, "pos")
        assert cs["state"] == STAMP_CHECKED, (f"expected ПРОВЕРЕНО for {verdict!r}: {cs!r}", verdict)
        assert cs["verdict_level"] == ks._POSITIVE
    print(f"POSITIVE_BATTERY: {len(_POSITIVE_BATTERY)} approvals still ПРОВЕРЕНО")
