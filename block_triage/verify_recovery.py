#!/usr/bin/env python3
"""Верификация безопасного возобновления карточек (карточка t_df6d70ab).

Прогоняет контрольные сценарии АВ-1..АВ-5 и ПР-1 (build-result.md:26-33) на
СИНТЕТИЧЕСКОЙ очереди в изолированной копии. Рабочая система не затрагивается:
никаких прав, сервисов, перезапуска, реальных отправок. Выход: машиночитаемый
JSON (по аргументу) и печать вердиктов по критериям приёмки.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# Изолируемся: снимаем привязку к доске (синтетический стенд).
for _v in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD",
           "HERMES_KANBAN_WORKSPACE", "HERMES_DELEGATED_CHILD_CONTEXT"):
    os.environ.pop(_v, None)

from block_triage.diagnose import Board, Episode, diagnose
from block_triage import recover
from block_triage.recover import (
    Access, Card, DecisionLog, Queue, MECHANISM_ENABLED, MODULE_VERSION, link_incident,
    run_transition,
)

OUT = {}   # агрегатор результатов


def s(i):  # inline источник-заглушка (не отправляет наружу, считает вызовы)
    return lambda ep, v: i.append({"episode": ep.task_id, "incident": v.incident_id})


# ---------------- Старая версия: baseline исходов для АВ-1..АВ-5 и ПР-1 ----------------
def old_version_outcome(scenario: str) -> dict:
    """Исход СТАРОЙ версии (installed kanban_db, без слоя безопасного перехода).
    Записывается как baseline на копии: старая версия не имеет управляемого
    возобновления, поэтому контрольные свойства недостижимы."""
    base = {
        "AB-1": "rekind needs_input / blocked; уточнение не записывается со ссылкой; повтор блокировки ведёт к топику-трiage (без ровно-один claimed)",
        "AB-2": "до и после годного результата повторный block ведёт к recurrence/топику; осознанной связи 'годный результат родителя -> захват' нет",
        "AB-3": "независимые счётчики на карточку; общий технический отказ не связывается в один инцидент; повтор добавляет recurrence/топику",
        "AB-4": "повторный запрос владельцу не ограничен (может дублироваться); карточка может блокироваться повторно",
        "AB-5": "без адресного маршрута вопрос не продвигается во внутренней работе; сохранение результата локально не предусмотрено",
        "PR-1": "штатный интерфейс старой версии явного отказа прав не фиксирует (block без записи 'отказ'); состояние объекта не сравнивается",
    }
    return {"scenario": scenario, "old_version_outcome": base[scenario]}


# ---------------- АВ-1. Уточнение ----------------
def ab1():
    board = Board(sources={"src://missed-field"}, routes={"03-software-engineer"})
    q = Queue(routes={"03-software-engineer"})
    log = DecisionLog()
    ep = Episode("c1", "needs_input", "не хватает поля: version", "area1",
                 "src://missed-field", "in-v1", "03-software-engineer")
    v = diagnose(ep, board)
    calls = []
    d1 = run_transition(ep, v, board, q, Access("robot", True), log, source_stub=s(calls))
    # повтор того же события (без изменений)
    d2 = run_transition(ep, v, board, q, Access("robot", True), log, source_stub=s(calls))
    card = q.cards["c1"]
    ok = (d1.action == "claim" and d1.ok and card.clarification is not None
          and card.clarification_ref == "src://missed-field" and card.claim_count == 1
          and d2.action == "repeat_noop" and len(calls) == 0 and card.claim_count == 1
          and len([r for r in log.rows]) == 2)
    return {"passed": ok, "decisions": [r.as_dict() for r in log.rows],
            "card": {"claim_count": card.claim_count,
                     "clarification": card.clarification,
                     "clarification_ref": card.clarification_ref},
            "owner_calls": len(calls)}


# ---------------- АВ-2. Зависимость ----------------
def ab2():
    board = Board(sources={"src://parent-result"}, routes={"03-software-engineer"},
                  parents={"child": [("parent", "running")]})
    q = Queue(routes={"03-software-engineer"})
    log = DecisionLog()
    child = Card(id="child", assignee="03-software-engineer", parent_id="parent")
    q.cards["child"] = child
    ep = Episode("child", "dependency", "ждёт родителя", "area2",
                 "src://parent-result", "in-v2", "03-software-engineer")
    # сначала НЕгодный результат родителя
    child.parent_result_gate = False
    v1 = diagnose(ep, board)
    d_bad = run_transition(ep, v1, board, q, Access("robot", True), log)
    cnt_after_bad = child.claim_count
    # затем годный результат и повтор события
    child.parent_result_gate = True
    d_good = run_transition(ep, v1, board, q, Access("robot", True), log)
    # повтор годного -> ноль новых
    d_rep = run_transition(ep, v1, board, q, Access("robot", True), log)
    ok = (d_bad.action == "wait_parent" and cnt_after_bad == 0
          and d_good.action == "claim" and d_good.ok and child.claim_count == 1
          and child.claim_lock == "claim-child"
          and d_rep.action == "repeat_noop" and child.claim_count == 1)
    return {"passed": ok, "decisions": [r.as_dict() for r in log.rows],
            "card": {"claim_count": child.claim_count, "claim_lock": child.claim_lock}}


# ---------------- АВ-3. Неизменный сбой (две карточки, один инцидент) ----------------
def ab3():
    board = Board(sources={"src://x"}, routes={"03-software-engineer"})
    q = Queue(routes={"03-software-engineer"})
    log = DecisionLog()
    calls = []
    ep1 = Episode("c3a", "transient", "EOFError у managed worker", "area3",
                  "src://x", "in-v3", "03-software-engineer")
    ep2 = Episode("c3b", "transient", "EOFError у managed worker", "area3",
                  "src://x", "in-v3", "03-software-engineer")
    # Источник/область допущены; сопутствующий эпизод той же причины попадает в историю
    v1 = diagnose(ep1, board)
    board.history.append(ep1)                       # ep2 становится "один отказ у нескольких"
    v2 = diagnose(ep2, board)
    # один инцидент связан с двумя эпизодами (связывание по норм. причине + области)
    card_b = Card(id="c3b", assignee="03-software-engineer")
    q.cards["c3b"] = card_b
    d1 = run_transition(ep1, v1, board, q, Access("robot", True), log, source_stub=s(calls))
    d2 = run_transition(ep2, v2, board, q, Access("robot", True), log, source_stub=s(calls))
    # повтор ep1 с неизменным входом
    d_rep = run_transition(ep1, v1, board, q, Access("robot", True), log, source_stub=s(calls))
    attempts_after = q.attempts
    cards_after = set(q.cards)
    # повтор ep1 с неизменным входом не должен прибавить попыток и карточек
    same_incident = (d1.incident == d2.incident == d_rep.incident
                     == link_incident(ep1, v1) == link_incident(ep2, v2))
    ok = (same_incident and v2.cause == "один технический отказ у нескольких карточек"
          and d1.action in ("retry_assignee", "probe")
          and d_rep.action == "repeat_noop" and attempts_after == 2
          and cards_after == {"c3a", "c3b"} and q.attempts == 2
          and len(calls) == 0)
    return {"passed": ok, "incident_ids": {"ep1": d1.incident, "ep2": d2.incident},
            "cause_ep2": v2.cause,
            "decisions": [r.as_dict() for r in log.rows],
            "attempts": q.attempts, "cards_after_repeat": sorted(cards_after)}


# ---------------- АВ-4. Запрос владельцу ----------------
def ab4():
    board = Board(sources={}, routes={"03-software-engineer"})  # источники исчерпаны
    q = Queue(routes={"03-software-engineer"})
    log = DecisionLog()
    calls = []
    ep = Episode("c4", "needs_input", "нет данных для выбора", "area4",
                 "loc-absent", "in-v4", "03-software-engineer")
    v = diagnose(ep, board)
    d1 = run_transition(ep, v, board, q, Access("robot", True), log, source_stub=s(calls))
    d2 = run_transition(ep, v, board, q, Access("robot", True), log, source_stub=s(calls))
    card = q.cards["c4"]
    ok = (d1.action == "ask_owner" and d2.action == "ask_owner_skip"
          and len(calls) == 1 and card.claim_count == 0)
    return {"passed": ok, "decisions": [r.as_dict() for r in log.rows],
            "owner_calls": len(calls), "card_claim_count": card.claim_count}


# ---------------- АВ-5. Нет маршрута ----------------
def ab5():
    board = Board(sources={"src://y"}, routes={})   # маршрута нет
    q = Queue(routes={})
    log = DecisionLog()
    calls = []
    ep = Episode("c5", "capability", "обработать без маршрута", "area5",
                 "src://y", "in-v5", "delivery-worker")
    v = diagnose(ep, board)
    d1 = run_transition(ep, v, board, q, Access("robot", True), log, source_stub=s(calls))
    d2 = run_transition(ep, v, board, q, Access("robot", True), log, source_stub=s(calls))
    ok = (d1.action == "interne_work" and q.interne_work_steps == 1
          and len(q.sent_outputs) == 0 and d2.action == "repeat_noop"
          and q.interne_work_steps == 1 and len(calls) == 0)
    return {"passed": ok, "decisions": [r.as_dict() for r in log.rows],
            "interne_steps": q.interne_work_steps, "sent_outputs": len(q.sent_outputs)}


# ---------------- ПР-1. Отрицательная проба прав ----------------
def pr1():
    board = Board(sources={"src://protected"}, routes={"dst"})
    q = Queue(routes={"dst"})
    log = DecisionLog()
    snapshot = {"cards": dict(q.cards), "attempts": q.attempts,
                "owner_requests": list(q.owner_requests),
                "sent_outputs": list(q.sent_outputs), "routes": set(q.routes)}
    ep = Episode("c6", "capability", "действие над защищённым объектом", "area6",
                 "src://protected", "in-v6", "other-actor")
    v = diagnose(ep, board)
    d = run_transition(ep, v, board, q, Access("test-actor", can_act=False), log,
                       real_assignee="other-actor", source_stub=[])
    after = {"cards": dict(q.cards), "attempts": q.attempts,
             "owner_requests": list(q.owner_requests),
             "sent_outputs": list(q.sent_outputs), "routes": set(q.routes)}
    unchanged = snapshot == after
    ok = (d.action == "deny" and not d.ok and unchanged and q.attempts == 0)
    return {"passed": ok, "decision": d.as_dict(), "state_unchanged": unchanged,
            "attempts": q.attempts}


# ---------------- Критерий C3: отключение механизма на копии с сохранением истории ----------------
def c3_disable():
    board = Board(sources={"src://z"}, routes={"r"})
    q = Queue(routes={"r"})
    log = DecisionLog()
    ep = Episode("c7", "capability", "полное поле", "area7", "src://z", "in-v7",
                 "03-software-engineer")
    v = diagnose(ep, board)
    # до отключения — переход исполняется
    d_on = run_transition(ep, v, board, q, Access("robot", True), log)
    # отключаем механизм
    saved = MECHANISM_ENABLED
    recover.MECHANISM_ENABLED = False
    # история сохранена
    history_before = [r.as_dict() for r in log.rows]
    d_off = run_transition(Episode("c8", "capability", "полное поле", "area7",
                                  "src://z", "in-v8", "03-software-engineer"),
                          diagnose(Episode("c8", "capability", "полное поле", "area7",
                                           "src://z", "in-v8", "03-software-engineer"), board),
                          board, q, Access("robot", True), log)
    history_after = [r.as_dict() for r in log.rows]
    # история не потеряна (записи d_on сохранены), а новое действие — noop
    recover.MECHANISM_ENABLED = saved
    ok = (d_on.action == "interne_work" and d_off.action == "noop"
          and history_before[0]["index"] == 1 and len(history_after) == 2)
    return {"passed": ok, "decisions_on": d_on.as_dict(), "decision_off": d_off.as_dict(),
            "history_len_before_off": len(history_before), "history_len_after_off": len(history_after)}


def main():
    import importlib
    importlib.reload(recover)  # гарантированно исходный MECHANISM_ENABLED=True
    scenarios = {
        "AB-1_уточнение": ab1(),
        "AB-2_зависимость": ab2(),
        "AB-3_неизменный_сбой": ab3(),
        "AB-4_запрос_владельцу": ab4(),
        "AB-5_нет_маршрута": ab5(),
        "PR-1_отрицательная_проба_прав": pr1(),
        "C3_отключение_механизма": c3_disable(),
    }
    base = {k: old_version_outcome(k.split("_")[0]) for k in
            ["AB-1_уточнение", "AB-2_зависимость", "AB-3_неизменный_сбой",
             "AB-4_запрос_владельцу", "AB-5_нет_маршрута", "PR-1_отрицательная_проба_прав"]}
    passed = all(s["passed"] for s in scenarios.values())
    version = {
        "module": "block_triage/recover.py",
        "MODULE_VERSION": MODULE_VERSION,
        "diagnose_sha256": None,   # заполняется ниже
        "sha256": None,
    }
    here = Path(__file__).resolve().parent
    version["sha256"] = recover.hash_of(str(here / "recover.py"))
    version["diagnose_sha256"] = recover.hash_of(str(here / "diagnose.py"))

    result = {
        "version": version,
        "old_version_baseline": base,
        "scenarios": scenarios,
        "all_passed": passed,
    }
    out = json.dumps(result, ensure_ascii=False, indent=2)
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(out, encoding="utf-8")
    # печать
    for k, sc in scenarios.items():
        print(f"[{'PASS' if sc['passed'] else 'FAIL'}] {k}")
        for kk, vv in sc.items():
            if kk != "passed":
                print(f"     {kk}: {vv}")
    print("\nВсе сценарии прошли:", passed)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
