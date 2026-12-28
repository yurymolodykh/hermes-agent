#!/usr/bin/env python3
"""Проба короткого маршрута простых задач на Qwen 4 (карточка t_95ce53e4).

Критерий 2: readback созданной карточки показывает модель и провайдер Qwen 4;
сложный запрос не имеет этих override.

Критерий 4 (интеграционная сверка): создание через все реальные точки входа —
ручная (инструмент ``kanban_create``), ручная CLI (``hermes kanban create``) и
декомпозиция (``decompose_triage_task``, она же авто-декомпозиция диспетчера) —
направляет простые задачи в специальную форму с пином Qwen 4, а сложные оставляет
на обычном пути без override.

Правило проб (tests/AGENTS.md): доска пинится во временный каталог
(``HERMES_KANBAN_HOME``) ДО импорта kanban_db; живая доска не трогается.
Выход 0 — все проверки прошли, иначе 1.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# Корень репозитория в sys.path, чтобы `python3 scripts/probe_simple_route.py`
# работал из любого каталога.
_SELF = Path(__file__).resolve()
_ROOT = _SELF.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from hermes_cli.simple_card_form import (
    FORM_MARKER,
    check_simple_card_form,
    parse_simple_card_form,
)
from hermes_cli.simple_route import SIMPLE_ROUTE_MODEL, SIMPLE_ROUTE_PROVIDER

SIMPLE_TITLE = "Перевести абзац"
SIMPLE_BODY = "Переведи этот абзац с английского на русский"
COMPLEX_TITLE = "Архитектура микросервиса"
COMPLEX_BODY = "Разработай архитектуру микросервиса и напиши код деплоя"

FORM_FIELDS = ("Цель", "Вход", "Результат", "Локатор", "Критерий")

_failures: list[str] = []


def _check(condition: bool, message: str) -> None:
    mark = "OK " if condition else "FAIL"
    print(f"  [{mark}] {message}")
    if not condition:
        _failures.append(message)


def _row(task_id: str) -> dict:
    from hermes_cli import kanban_db_connect as kbc

    conn = kbc.connect()
    try:
        row = conn.execute(
            "SELECT title, body, model_override, provider_override "
            "FROM tasks WHERE id = ?",
            (task_id,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row is not None else {}


def _report_card(label: str, row: dict, *, expect_routed: bool) -> None:
    body = row.get("body") or ""
    model = row.get("model_override")
    provider = row.get("provider_override")
    has_form = FORM_MARKER in body
    print(f"  карточка {label}: model_override={model!r} provider_override={provider!r} "
          f"форма={'да' if has_form else 'нет'}")
    if expect_routed:
        _check(model == SIMPLE_ROUTE_MODEL, f"{label}: модель Qwen 4 ({SIMPLE_ROUTE_MODEL})")
        _check(provider == SIMPLE_ROUTE_PROVIDER,
               f"{label}: провайдер Qwen 4 ({SIMPLE_ROUTE_PROVIDER})")
        _check(has_form, f"{label}: тело по специальной форме ({FORM_MARKER})")
        if has_form:
            gate = check_simple_card_form(row.get("title") or "", body)
            _check(not gate["blocked"], f"{label}: гейт формы PASS")
            fields = parse_simple_card_form(body)
            _check(all(fields.get(name) for name in FORM_FIELDS),
                   f"{label}: все пять полей формы заполнены")
    else:
        _check(model is None, f"{label}: без model_override")
        _check(provider is None, f"{label}: без provider_override")
        _check(not has_form, f"{label}: без специальной формы")


def check_tool_entry() -> None:
    """Точка входа 1 — ручная/агентская: инструмент kanban_create."""
    print("\n== Точка входа 1: инструмент kanban_create (ручная/агентская) ==")
    from tools import kanban_tools as kt

    out = json.loads(kt._handle_create({
        "title": SIMPLE_TITLE, "body": SIMPLE_BODY,
        "assignee": "03-software-engineer",
    }))
    _check(out.get("ok") is True, f"простой запрос создан: {out.get('task_id') or out}")
    if out.get("ok"):
        _report_card(out["task_id"], _row(out["task_id"]), expect_routed=True)
        _check(out.get("simple_route", {}).get("class") == "translation",
               "простой запрос классифицирован как translation")

    out = json.loads(kt._handle_create({
        "title": COMPLEX_TITLE, "body": COMPLEX_BODY,
        "assignee": "03-software-engineer",
    }))
    _check(out.get("ok") is True, f"сложный запрос создан: {out.get('task_id') or out}")
    if out.get("ok"):
        _report_card(out["task_id"], _row(out["task_id"]), expect_routed=False)
        _check("simple_route" not in out, "сложный запрос не помечен simple_route")


def check_cli_entry() -> None:
    """Точка входа 2 — ручная CLI: реальный subprocess `hermes kanban create`."""
    print("\n== Точка входа 2: CLI hermes kanban create (ручная, subprocess) ==")
    env = {**os.environ, "PYTHONPATH": str(_ROOT)}
    cmd = [sys.executable or "python3", "-m", "hermes_cli.main", "kanban", "create",
           SIMPLE_TITLE, "--body", SIMPLE_BODY,
           "--assignee", "03-software-engineer", "--no-notify", "--json"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env,
                          cwd=str(_ROOT))
    if proc.returncode != 0:
        _check(False, f"CLI create вернул rc={proc.returncode}: {proc.stderr[:300]}")
        return
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        _check(False, f"CLI create вывел не-JSON: {proc.stdout[:200]}")
        return
    task_id = payload.get("id") or payload.get("task_id")
    _check(bool(task_id), f"CLI создал карточку: {task_id}")
    if task_id:
        _report_card(task_id, _row(task_id), expect_routed=True)
        simple_route = payload.get("simple_route") or {}
        _check(simple_route.get("class") == "translation",
               "CLI-карточка помечена simple_route class=translation")

    cmd = [sys.executable or "python3", "-m", "hermes_cli.main", "kanban", "create",
           COMPLEX_TITLE, "--body", COMPLEX_BODY,
           "--assignee", "03-software-engineer", "--no-notify", "--json"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env,
                          cwd=str(_ROOT))
    if proc.returncode != 0:
        _check(False, f"CLI create (сложный) вернул rc={proc.returncode}: {proc.stderr[:300]}")
        return
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        _check(False, f"CLI create (сложный) вывел не-JSON: {proc.stdout[:200]}")
        return
    task_id = payload.get("id") or payload.get("task_id")
    if task_id:
        _report_card(task_id, _row(task_id), expect_routed=False)
        _check("simple_route" not in payload,
               "сложный CLI-запрос не помечен simple_route")


def check_decompose_entry() -> None:
    """Точка входа 3 — декомпозиция: decompose_triage_task (и авто-декомпозиция)."""
    print("\n== Точка входа 3: декомпозиция decompose_triage_task ==")
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli.kanban_db_graph import decompose_triage_task

    with kbc.connect() as conn:
        root = kb.create_task(conn, title="rough idea", triage=True,
                              created_by="probe-simple-route")
        child_ids = decompose_triage_task(
            conn, root, root_assignee="orchestrator",
            children=[
                {"title": "Перевести договор", "body": SIMPLE_BODY,
                 "assignee": "03-software-engineer"},
                {"title": "Архитектура", "body": COMPLEX_BODY,
                 "assignee": "03-software-engineer"},
            ],
            author="probe-decomposer",
        )
    _check(child_ids is not None and len(child_ids) == 2,
           f"декомпозиция создала 2 детей: {child_ids}")
    if not child_ids or len(child_ids) != 2:
        return
    _report_card(child_ids[0], _row(child_ids[0]), expect_routed=True)
    _report_card(child_ids[1], _row(child_ids[1]), expect_routed=False)


def check_swarm_entry() -> None:
    """Точка входа 4 — свим: пользовательские worker-spec, служебные узлы вне маршрута.

    Карточка t_dd016a65: маршрут применяется к каждому worker-spec только при
    ``accepted`` и ровно одной карточке решения; root/verifier/synthesizer —
    зашитые служебные тела, они остаются без пинов и без специальной формы.
    """
    print("\n== Точка входа 4: kanban swarm (пользовательские worker-spec) ==")
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli.kanban_swarm import SwarmWorkerSpec, create_swarm

    compound_body = (
        "Переведи договор с английского на русский\n"
        "Извлеки поля ФИО и номер паспорта из документа"
    )
    # Свои title/body, отличные от карточек точек входа 1–3: create_task дедуплицирует
    # живой заголовок и вернул бы чужую карточку (тогда worker[0] был бы не ребёнком root).
    swarm_simple_title = "Перевести письмо клиенту"
    swarm_simple_body = "Переведи это письмо клиенту с английского на русский"
    with kbc.connect() as conn:
        created = create_swarm(
            conn,
            goal="Map the target market and produce a decision memo.",
            workers=[
                SwarmWorkerSpec(profile="translator", title=swarm_simple_title,
                                body=swarm_simple_body),
                SwarmWorkerSpec(profile="extractor", title="Подготовить документы",
                                body=compound_body),
            ],
            verifier_assignee="reviewer",
            synthesizer_assignee="writer",
            created_by="probe-simple-route",
        )
    _check(len(created.worker_ids) == 2,
           f"свим: 2 воркера без нарезки ({created.worker_ids})")
    if len(created.worker_ids) != 2:
        return
    _report_card("worker-simple", _row(created.worker_ids[0]), expect_routed=True)
    _report_card("worker-compound", _row(created.worker_ids[1]), expect_routed=False)
    for label, task_id in (("root", created.root_id),
                           ("verifier", created.verifier_id),
                           ("synthesizer", created.synthesizer_id)):
        _report_card(label, _row(task_id), expect_routed=False)

    conn = kbc.connect()
    try:
        edges = {
            "root→worker[0]": kb.parent_ids(conn, created.worker_ids[0]) == [created.root_id],
            "root→worker[1]": kb.parent_ids(conn, created.worker_ids[1]) == [created.root_id],
            "workers→verifier": set(kb.parent_ids(conn, created.verifier_id))
                                == set(created.worker_ids),
            "verifier→synthesizer": kb.parent_ids(conn, created.synthesizer_id)
                                    == [created.verifier_id],
        }
    finally:
        conn.close()
    for edge, ok in edges.items():
        _check(ok, f"свим: топология {edge} сохранена")


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="simple-route-probe-")
    # Доску пиним во временный каталог ДО импорта kanban_db (правило проб).
    os.environ["HERMES_KANBAN_HOME"] = tmp
    os.environ.pop("HERMES_KANBAN_DB", None)
    os.environ.pop("HERMES_KANBAN_BOARD", None)
    os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
    try:
        from hermes_cli import kanban_db as kb

        kb.init_db()
        print(f"board={tmp}")
        print(f"пин маршрута: model={SIMPLE_ROUTE_MODEL} provider={SIMPLE_ROUTE_PROVIDER}")
        check_tool_entry()
        check_cli_entry()
        check_decompose_entry()
        check_swarm_entry()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if _failures:
        print(f"\nprobe: ПРОВАЛ ({len(_failures)}):")
        for message in _failures:
            print(f"  - {message}")
        return 1
    print("\nprobe: все точки входа направляют простые задачи в специальную "
          "форму с пином Qwen 4; сложные — без override. rc=0")
    return 0


if __name__ == "__main__":
    sys.exit(main())