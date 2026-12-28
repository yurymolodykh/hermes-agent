#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_kanban_auto_unblock_whitelist.py — белый список механических решений,
вето и предохранитель (т_0ba1da12, 26.12.2026).

Проверяемые правила:
  * белый список снимает блок ТОЛЬКО при прошедшей живой проверке
    (закрытый родитель, коммит-починка в предках HEAD, принятая [ПРИЁМКА],
    рестарт-жертва, устаревший MODEL_LOCK);
  * коммит не в предках HEAD → не снимает;
  * needs_input без признака белого списка и без нового входа не снимается;
  * предохранитель: после пяти однотипных решений категории за 24 ч категория
    остановлена до ручного сброса;
  * учёт решений {время, карточка, категория, действие} + недельные счётчики.

Запуск: python3 -m pytest test_kanban_auto_unblock_whitelist.py -q
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kanban_auto_unblock as m  # noqa: E402

T0 = 1_000_000
NOW = T0 + 1000


def make_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT, block_kind TEXT,
            block_recurrences INTEGER DEFAULT 0, title TEXT DEFAULT 't',
            body TEXT DEFAULT '', created_at REAL DEFAULT 0, assignee TEXT,
            worker_pid INTEGER, claim_lock TEXT, claim_expires REAL,
            result TEXT DEFAULT '');
        CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT,
            payload TEXT, created_at INTEGER);
        CREATE TABLE task_comments (id INTEGER PRIMARY KEY, task_id TEXT,
            author TEXT, body TEXT, created_at INTEGER);
        CREATE TABLE task_attachments (id INTEGER PRIMARY KEY, task_id TEXT,
            filename TEXT, uploaded_by TEXT, created_at INTEGER);
        CREATE TABLE task_links (parent_id TEXT, child_id TEXT);
        """
    )
    return conn


def add_task(conn, tid, status="blocked", block_kind=None, title="t", body="",
             result=""):
    conn.execute(
        "INSERT INTO tasks (id, status, block_kind, title, body, result) "
        "VALUES (?,?,?,?,?,?)", (tid, status, block_kind, title, body, result))


def block(conn, tid, reason, ts=T0):
    conn.execute(
        "INSERT INTO task_events (task_id, kind, payload, created_at) "
        "VALUES (?, 'blocked', ?, ?)", (tid, json.dumps({"reason": reason}), ts))


def row(conn, tid):
    return conn.execute(
        "SELECT id, title, assignee, block_kind FROM tasks WHERE id = ?",
        (tid,)).fetchone()


def decide(conn, tid="t1", ledger=None):
    return m.decide(conn, row(conn, tid), ledger if ledger is not None else {},
                    NOW)


# --- 1. закрытый родитель -----------------------------------------------------

def test_closed_parent_dependency_unblocks():
    conn = make_db()
    add_task(conn, "t1", block_kind="dependency")
    add_task(conn, "p1", status="done")
    conn.execute("INSERT INTO task_links VALUES ('p1','t1')")
    block(conn, "t1", "ожидание родителя")
    v = decide(conn)
    assert v["action"] == "unblock" and v["category"] == "closed_parents", v
    assert v["evidence"]


def test_open_parent_not_unblocked():
    conn = make_db()
    add_task(conn, "t1", block_kind="dependency")
    add_task(conn, "p1", status="ready")
    conn.execute("INSERT INTO task_links VALUES ('p1','t1')")
    block(conn, "t1", "ожидание родителя")
    v = decide(conn)
    assert v["action"] == "skip", v
    # whitelist не сработал: категория не из белого списка механических решений
    assert v["category"] not in ("closed_parents", "commit_fix_merged",
                                 "acceptance_accepted", "restart_casualty",
                                 "model_lock_healed"), v


def test_closed_parent_but_hold_marker_not_unblocked():
    conn = make_db()
    add_task(conn, "t1", block_kind="dependency",
             body="Карточку не разблокировать до приёмки W2.")
    add_task(conn, "p1", status="done")
    conn.execute("INSERT INTO task_links VALUES ('p1','t1')")
    block(conn, "t1", "ожидание родителя")
    v = decide(conn)
    assert v["action"] == "skip", v


# --- 2. коммит-починка (живой git) --------------------------------------------

def _git(tmp, *args):
    subprocess.run(["git", *args], cwd=tmp, check=True, capture_output=True)


def _make_repo():
    tmp = tempfile.mkdtemp(prefix="wl-repo-")
    _git(tmp, "init", "-q", "-b", "main")
    _git(tmp, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
         "--allow-empty", "-m", "base")
    return tmp


def test_commit_fix_ancestor_unblocks():
    tmp = _make_repo()
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp,
                         capture_output=True, text=True).stdout.strip()
    old_repo = m.REPO
    m.REPO = tmp
    try:
        conn = make_db()
        add_task(conn, "t1", block_kind="capability")
        block(conn, "t1", "STOP-SPIN: карточка крутится promote→crash_loop_dlq, "
                          f"починка коммитом {sha}")
        v = decide(conn)
        assert v["action"] == "unblock" and v["category"] == "commit_fix_merged", v
        assert any("merge-base" in e for e in v["evidence"])
    finally:
        m.REPO = old_repo
        shutil.rmtree(tmp, ignore_errors=True)


def test_commit_fix_comment_after_block_counts():
    tmp = _make_repo()
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp,
                         capture_output=True, text=True).stdout.strip()
    old_repo = m.REPO
    m.REPO = tmp
    try:
        conn = make_db()
        add_task(conn, "t1", block_kind="capability")
        block(conn, "t1", "STOP-SPIN: promote→crash_loop_dlq без починки")
        conn.execute("INSERT INTO task_comments (task_id, author, body, created_at) "
                     "VALUES ('t1','02-hermes-platform',?,?)",
                     (f"починка в main: {sha}", T0 + 50))
        v = decide(conn)
        assert v["action"] == "unblock" and v["category"] == "commit_fix_merged", v
    finally:
        m.REPO = old_repo
        shutil.rmtree(tmp, ignore_errors=True)


def test_commit_not_ancestor_does_not_unblock():
    tmp = _make_repo()
    _git(tmp, "checkout", "-q", "-b", "side")
    _git(tmp, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
         "--allow-empty", "-m", "side fix")
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp,
                         capture_output=True, text=True).stdout.strip()
    _git(tmp, "checkout", "-q", "main")
    old_repo = m.REPO
    m.REPO = tmp
    try:
        conn = make_db()
        add_task(conn, "t1", block_kind="capability")
        block(conn, "t1", f"STOP-SPIN: promote→crash_loop_dlq, починка {sha}")
        v = decide(conn)
        assert v["action"] == "skip", v
        assert v["category"] == "owner_wait_new_input", v
    finally:
        m.REPO = old_repo
        shutil.rmtree(tmp, ignore_errors=True)


def test_commit_token_without_crash_loop_family_not_unblocked():
    tmp = _make_repo()
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp,
                         capture_output=True, text=True).stdout.strip()
    old_repo = m.REPO
    m.REPO = tmp
    try:
        conn = make_db()
        add_task(conn, "t1", block_kind="needs_input")
        block(conn, "t1", f"нужно решение владельца по {sha}")
        v = decide(conn)
        assert v["action"] == "skip", v
    finally:
        m.REPO = old_repo
        shutil.rmtree(tmp, ignore_errors=True)


# --- 3. вето: needs_input без признака ----------------------------------------

def test_needs_input_without_signal_not_unblocked():
    conn = make_db()
    add_task(conn, "t1", block_kind="needs_input")
    block(conn, "t1", "нужен доступ к серверу staging")
    v = decide(conn)
    assert v["action"] == "skip" and v["human_note"], v
    assert v["category"] == "owner_wait_new_input", v


def test_needs_input_with_new_input_still_unblocks():
    conn = make_db()
    add_task(conn, "t1", block_kind="needs_input")
    block(conn, "t1", "нужен доступ к серверу staging")
    conn.execute("INSERT INTO task_comments (task_id, author, body, created_at) "
                 "VALUES ('t1','owner','доступ выдан',?)", (T0 + 10,))
    v = decide(conn)
    assert v["action"] == "unblock" and v["category"] == "owner_auto_unblock", v


# --- 4. рестарт-жертва и MODEL_LOCK (сохранены в белом списке) -----------------

def test_restart_casualty_unblocks():
    conn = make_db()
    add_task(conn, "t1")
    block(conn, "t1", "worker exited after dispatcher restart; no automatic respawn")
    old_gw = m.gateway_start_epochs
    m.gateway_start_epochs = lambda: [T0 + 100]
    try:
        v = decide(conn)
        assert v["action"] == "unblock" and v["category"] == "restart_casualty", v
    finally:
        m.gateway_start_epochs = old_gw


def test_restart_without_gateway_restart_not_unblocked():
    conn = make_db()
    add_task(conn, "t1")
    block(conn, "t1", "worker exited after dispatcher restart; no automatic respawn")
    old_gw = m.gateway_start_epochs
    m.gateway_start_epochs = lambda: [T0 - 500]
    try:
        v = decide(conn)
        assert v["action"] == "skip", v
    finally:
        m.gateway_start_epochs = old_gw


def test_model_lock_healed_unblocks():
    conn = make_db()
    add_task(conn, "t1", block_kind="capability")
    block(conn, "t1", "MODEL_LOCK dispatch blocked: no route for assignee")
    old = m.route_resolvable_now
    m.route_resolvable_now = lambda conn, tid: True
    try:
        v = decide(conn)
        assert v["action"] == "unblock" and v["category"] == "model_lock_healed", v
    finally:
        m.route_resolvable_now = old


def test_model_lock_not_resolvable_not_unblocked():
    conn = make_db()
    add_task(conn, "t1", block_kind="capability")
    block(conn, "t1", "MODEL_LOCK dispatch blocked: no route for assignee")
    old = m.route_resolvable_now
    m.route_resolvable_now = lambda conn, tid: False
    try:
        v = decide(conn)
        assert v["action"] == "skip", v
    finally:
        m.route_resolvable_now = old


# --- 5. принятая карточка приёмки ----------------------------------------------

def test_acceptance_accepted_unblocks():
    conn = make_db()
    add_task(conn, "t1", block_kind="needs_input")
    add_task(conn, "a1", status="done", title="[ПРИЁМКА] t1: проверка",
             result="Независимая приёмка завершена: вердикт APPROVED")
    conn.execute("INSERT INTO task_links VALUES ('t1','a1')")
    block(conn, "t1", "ждёт приёмки")
    v = decide(conn)
    assert v["action"] == "unblock" and v["category"] == "acceptance_accepted", v


def test_acceptance_rejected_not_unblocked():
    conn = make_db()
    add_task(conn, "t1", block_kind="needs_input")
    add_task(conn, "a1", status="done", title="[ПРИЁМКА] t1: проверка",
             result="CHANGES (revision_required): фикс не закрывает класс")
    conn.execute("INSERT INTO task_links VALUES ('t1','a1')")
    block(conn, "t1", "ждёт приёмки")
    v = decide(conn)
    assert v["action"] == "skip", v


def test_acceptance_open_not_unblocked():
    conn = make_db()
    add_task(conn, "t1", block_kind="needs_input")
    add_task(conn, "a1", status="ready", title="[ПРИЁМКА] t1: проверка", result="")
    conn.execute("INSERT INTO task_links VALUES ('t1','a1')")
    block(conn, "t1", "ждёт приёмки")
    v = decide(conn)
    assert v["action"] == "skip", v


# --- 6. предохранитель и учёт ---------------------------------------------------

def _ledger_with(cat, n, now=NOW):
    return {"decisions": [{"ts": now - 60, "task": f"t{i}", "category": cat,
                           "action": "unblock"} for i in range(n)]}


def test_breaker_after_fifth():
    assert m.breaker_check(_ledger_with("closed_parents", 4), "closed_parents",
                            NOW) is False
    led = _ledger_with("closed_parents", 5)
    assert m.breaker_check(led, "closed_parents", NOW) is True
    # стоп записан — категория остановлена до ручного сброса
    assert "closed_parents" in led["category_stops"]


def test_breaker_other_category_unaffected():
    led = _ledger_with("closed_parents", 5)
    m.breaker_check(led, "closed_parents", NOW)
    assert m.breaker_check(led, "commit_fix_merged", NOW) is False


def test_breaker_manual_reset_clears_stop():
    led = _ledger_with("closed_parents", 5)
    assert m.breaker_check(led, "closed_parents", NOW) is True
    led["category_stops"].pop("closed_parents")
    # после ручного сброса счётчик за 24 ч всё ещё 5 → стоп возобновится;
    # ручной сброс = удалить стоп И старые решения категории
    led["decisions"] = [d for d in led["decisions"]
                        if d["category"] != "closed_parents"]
    assert m.breaker_check(led, "closed_parents", NOW) is False


def test_breaker_window_excludes_old_decisions():
    led = {"decisions": [{"ts": NOW - 2 * 86400, "task": f"t{i}",
                          "category": "c", "action": "unblock"} for i in range(5)]}
    assert m.breaker_check(led, "c", NOW) is False


def test_breaker_exempt_owner_auto_unblock():
    # t_42b98458: канал «новый вход владельца → возврат в работу» предохранителем
    # не останавливается: 6 решений за час → False, стоп не записан.
    assert "owner_auto_unblock" in m.BREAKER_EXEMPT
    led = _ledger_with("owner_auto_unblock", 6, now=NOW)
    assert m.breaker_check(led, "owner_auto_unblock", NOW) is False
    assert "owner_auto_unblock" not in led.get("category_stops", {})
    # даже ранее записанный стоп этой категории (state.json до правки) не держит
    stuck = {"decisions": led["decisions"],
             "category_stops": {"owner_auto_unblock": NOW - 10}}
    assert m.breaker_check(stuck, "owner_auto_unblock", NOW) is False


def test_breaker_still_stops_non_exempt():
    # не-owner категория по-прежнему стопится на пятом решении
    led = _ledger_with("closed_parents", 5, now=NOW)
    assert m.breaker_check(led, "closed_parents", NOW) is True
    assert "closed_parents" in led["category_stops"]


def test_record_decision_owner_auto_unblock_accounting():
    led = {}
    m.record_decision(led, "t1", "owner_auto_unblock", "unblock", NOW)
    assert led["decisions"][-1]["category"] == "owner_auto_unblock"
    week = next(iter(led["weekly"].values()))
    assert week["owner_auto_unblock"] == 1


def test_record_decision_accounting():
    led = {}
    m.record_decision(led, "t1", "closed_parents", "unblock", NOW)
    d = led["decisions"][-1]
    assert set(d) == {"ts", "task", "category", "action"}
    week = next(iter(led["weekly"].values()))
    assert week["closed_parents"] == 1


def test_record_decision_prunes_old():
    led = {"decisions": [{"ts": NOW - 8 * 86400, "task": "old",
                          "category": "c", "action": "unblock"}]}
    m.record_decision(led, "t1", "c", "unblock", NOW)
    assert [d["task"] for d in led["decisions"]] == ["t1"]


# --- 7. комментарий-отказ оркестратора не новый вход (t_d6335763) --------------

def test_orchestrator_refusal_comment_not_input():
    # t_96de3e61, 27.12 07:00: комментарий оркестратора «карточка остаётся blocked»
    # засчитывался как новый вход → ложный unblock без санкции владельца.
    conn = make_db()
    add_task(conn, "t1", block_kind="needs_input")
    block(conn, "t1", "нужна явная санкция владельца на рестарт службы")
    conn.execute("INSERT INTO task_comments (task_id, author, body, created_at) "
                 "VALUES ('t1','01-orchestrator',?,?)",
                 ("Обход 27.12 07:00 МСК: карточка остаётся `blocked` — вопрос вне "
                  "полномочий оркестратора. Санкции нет.", T0 + 50))
    fresh, ev = m.has_new_input_since(conn, "t1", T0)
    assert fresh is False, (fresh, ev)
    v = decide(conn)
    assert v["action"] == "skip" and v["category"] == "owner_wait_new_input", v


def test_orchestrator_substantive_comment_still_input():
    # для kind=capability комментарий оркестратора по-прежнему вклад (t_0b656a7a)
    conn = make_db()
    add_task(conn, "t1", block_kind="capability")
    block(conn, "t1", "нужно решение владельца")
    conn.execute("INSERT INTO task_comments (task_id, author, body, created_at) "
                 "VALUES ('t1','01-orchestrator','решение владельца: A',?)",
                 (T0 + 50,))
    fresh, ev = m.has_new_input_since(conn, "t1", T0, block_kind="capability")
    assert fresh is True and len(ev) == 1, (fresh, ev)


def test_owner_no_sanction_comment_still_input():
    # владелец — источник санкции: его комментарий не отсекаем даже по фразе
    conn = make_db()
    add_task(conn, "t1", block_kind="needs_input")
    block(conn, "t1", "нужно решение владельца")
    conn.execute("INSERT INTO task_comments (task_id, author, body, created_at) "
                 "VALUES ('t1','owner','санкции нет — отложить до понедельника',?)",
                 (T0 + 50,))
    fresh, _ = m.has_new_input_since(conn, "t1", T0)
    assert fresh is True


# --- 8. needs_input: комментарий оркестратора не вход, владельца — вход (t_0b656a7a) ---

def test_orchestrator_needs_input_service_comment_not_input():
    # t_7884d671, 28.12 02:41: сразу после needs_input-блока оркестратор пишет
    # «Карточка переведена в blocked(needs_input)…» — это НЕ новый вход.
    conn = make_db()
    add_task(conn, "t1", block_kind="needs_input")
    block(conn, "t1", "Рестарт шлюза Hermes — только по прямой санкции владельца.")
    conn.execute("INSERT INTO task_comments (task_id, author, body, created_at) "
                 "VALUES ('t1','01-orchestrator',?,?)",
                 ("Карточка переведена в blocked(needs_input) оркестратором "
                  "28.12 02:41: перезапуск шлюза Hermes выполняется ТОЛЬКО "
                  "владельцем по прямой санкции.", T0 + 6))
    fresh, ev = m.has_new_input_since(conn, "t1", T0, block_kind="needs_input")
    assert fresh is False, (fresh, ev)
    v = decide(conn)
    assert v["action"] == "skip" and v["category"] == "owner_wait_new_input", v


def test_owner_comment_after_needs_input_is_input():
    conn = make_db()
    add_task(conn, "t1", block_kind="needs_input")
    block(conn, "t1", "Рестарт шлюза Hermes — только по прямой санкции владельца.")
    conn.execute("INSERT INTO task_comments (task_id, author, body, created_at) "
                 "VALUES ('t1','owner','санкция на рестарт шлюза дана',?)",
                 (T0 + 60,))
    fresh, ev = m.has_new_input_since(conn, "t1", T0, block_kind="needs_input")
    assert fresh is True and len(ev) == 1, (fresh, ev)
    v = decide(conn)
    assert v["action"] == "unblock" and v["category"] == "owner_auto_unblock", v


def test_body_edit_after_needs_input_still_input():
    # правка тела остаётся вкладом независимо от автора-комментария
    conn = make_db()
    add_task(conn, "t1", block_kind="needs_input")
    block(conn, "t1", "нужно решение владельца")
    conn.execute("INSERT INTO task_events (task_id, kind, payload, created_at) "
                 "VALUES ('t1','edited','{}',?)", (T0 + 60,))
    fresh, ev = m.has_new_input_since(conn, "t1", T0, block_kind="needs_input")
    assert fresh is True and ev == ["событие edited @" + str(T0 + 60)], (fresh, ev)


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
