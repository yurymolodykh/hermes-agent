#!/usr/bin/env python3
"""Source-гейт card-sanity (блок 2d): блокировка только по фактически прочитанному манифесту.

Регрессия t_91ccb0f1 (урок 27.12.2026): гейт блокировал рабочую карточку по ЛЮБОМУ
текстовому упоминанию `needs_source` / `start_allowed=false` в теле — включая строку
раздела «Ограничения», где карточка велела воркеру зафиксировать диагностический статус
при недоступности источника. Манифеста с запрещённым состоянием старта в такой карточке
не было. После исправления блокирует только прочитанный манифест с запрещённым состоянием
(starts with state=needs_source / start_allowed=false / release_allowed=false);
обычное упоминание статуса даёт предупреждение (rc=0).

Запуск: python3 -m pytest test_card_sanity_source_gate.py -q (или python3 test_card_sanity_source_gate.py)
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "card-sanity.py"
DB = os.environ.get("HERMES_KANBAN_DB", "/home/hermes/.hermes/kanban.db")

ASSIGNEE = "03-software-engineer"


def run_sanity(body, title):
    """Прогон card-sanity.py на теле из строки; возвращает (rc, stdout+stderr)."""
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
        f.write(body)
        body_path = f.name
    try:
        env = os.environ.copy()
        env["HERMES_KANBAN_DB"] = DB
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), body_path, "--title", title, "--assignee", ASSIGNEE],
            capture_output=True, text=True, timeout=60, env=env)
        return proc.returncode, proc.stdout + proc.stderr
    finally:
        os.unlink(body_path)


def unique_title(kind):
    return f"Тест source-гейта {kind} {uuid.uuid4().hex}"


def body_with_manifest(manifest_path, extra=""):
    return (
        "ПОЧЕМУ КАРТОЧКА: другой профиль; проверка source-гейта.\n\n"
        "## Замысел и границы\n"
        "Рабочая карточка по источнику из манифеста аудита.\n\n"
        "## Источники\n"
        f"- {manifest_path} — аудит-план источника.\n"
        f"{extra}\n"
        "## Что сделать\n"
        "1. Прочитать источник и выполнить работы по нему.\n\n"
        "## Критерии приёмки\n"
        f"- `test -f {manifest_path}` → rc=0.\n"
    )


def body_mentioning_status_without_manifest():
    """Реальный класс ложного срабатывания (t_91ccb0f1): диагностический статус
    упомянут в разделе «Ограничения» как инструкция воркеру, манифеста нет."""
    return (
        "ПОЧЕМУ КАРТОЧКА: другой профиль; исправление гейта постановки.\n\n"
        "## Замысел и границы\n"
        "Рабочая карточка: починить source-гейт постановки.\n\n"
        "## Ограничения\n"
        "- при недоступности источника зафиксировать диагностический статус "
        "needs_source строкой в отчёте, человека не звать.\n\n"
        "## Что сделать\n"
        "1. Исправить гейт и прогнать регрессионные тесты.\n\n"
        "## Критерии приёмки\n"
        "- `python3 -m pytest tests/test_card_sanity_source_gate.py -q` → rc=0.\n"
    )


class TestSourceGateReadsManifest(unittest.TestCase):
    """Блокировка ставится только когда манифест прочитан и реально запрещает старт."""

    def _manifest_case(self, manifest, kind):
        with tempfile.TemporaryDirectory() as td:
            mp = os.path.join(td, "manifest.json")
            with open(mp, "w", encoding="utf-8") as f:
                json.dump(manifest, f, ensure_ascii=False)
            rc, out = run_sanity(body_with_manifest(mp), unique_title(kind))
        return rc, out

    def test_manifest_state_needs_source_blocks(self):
        rc, out = self._manifest_case(
            {"projects": {"p1": {"state": "needs_source", "start_allowed": True}}},
            "needs_source")
        self.assertEqual(rc, 1, out)
        self.assertIn("не разрешает старт", out)

    def test_manifest_start_allowed_false_blocks(self):
        rc, out = self._manifest_case(
            {"projects": {"p1": {"state": "ok", "start_allowed": False}}},
            "start_false")
        self.assertEqual(rc, 1, out)
        self.assertIn("не разрешает старт", out)

    def test_manifest_release_allowed_false_blocks(self):
        rc, out = self._manifest_case({"release_allowed": False}, "release_false")
        self.assertEqual(rc, 1, out)
        self.assertIn("не разрешает старт", out)

    def test_healthy_manifest_passes(self):
        rc, out = self._manifest_case(
            {"projects": {"p1": {"state": "ok", "start_allowed": True}}}, "healthy")
        self.assertEqual(rc, 0, out)


class TestSourceGateTextMentionNotBlocked(unittest.TestCase):
    """Регрессия t_91ccb0f1: текстовое упоминание диагностического статуса — не блок."""

    def test_status_mention_in_restrictions_without_manifest_passes(self):
        """Тело из приёмки: «при недоступности источника зафиксировать диагностический
        статус» без манифеста с запрещённым стартом → rc=0."""
        rc, out = run_sanity(body_mentioning_status_without_manifest(),
                             unique_title("mention"))
        self.assertEqual(rc, 0, out)
        self.assertIn("ВНИМ", out)  # предупреждение остаётся — сигнал оркестратору

    def test_status_mention_stdout_does_not_trip_place_classifier(self):
        """kanban-place.py относит отказ к source-блоку по подстрокам stdout
        («не разрешает старт», «needs_source»); предупреждение не должно их содержать,
        иначе отказ другого гейта будет неверно переоформлен в source-отказ."""
        rc, out = run_sanity(body_mentioning_status_without_manifest(),
                             unique_title("classifier"))
        self.assertEqual(rc, 0, out)
        self.assertNotIn("needs_source", out)
        self.assertNotIn("не разрешает старт", out)

    def test_status_mention_with_healthy_manifest_passes(self):
        """Манифест прочитан и разрешает старт, а тело упоминает статус в ограничениях —
        не блок (манифест-то прочитан и чист)."""
        with tempfile.TemporaryDirectory() as td:
            mp = os.path.join(td, "manifest.json")
            with open(mp, "w", encoding="utf-8") as f:
                json.dump({"projects": {"p1": {"state": "ok", "start_allowed": True}}}, f)
            body = body_with_manifest(
                mp,
                extra="\n## Ограничения\n- при недоступности источника зафиксировать "
                      "диагностический статус needs_source строкой в отчёте.\n")
            rc, out = run_sanity(body, unique_title("healthy_mention"))
        self.assertEqual(rc, 0, out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
