#!/usr/bin/env python3
"""Тесты жёсткого гейта источника (card_source_gate) при постановке карточки."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                if os.path.basename(__file__) != "test_card_source_gate.py" else os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".."))

from hermes_cli.card_source_gate import check_card_source


class TestCardSourceGate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.man_path = os.path.join(self._tmp.name, "manifest.json")
        json.dump({
            "revision": 3, "release_allowed": False,
            "topological_order": ["ОС-01", "ОС-02"],
            "projects": {
                "ОС-01": {"state": "needs_source", "start_allowed": False},
                "ОС-02": {"state": "ready", "start_allowed": True},
            },
        }, open(self.man_path, "w", encoding="utf-8"))

    def tearDown(self):
        self._tmp.cleanup()

    def _body(self, key=None, closing=False):
        head = "## Закрывающая сверка\n\nсверка\n\n---\n\n## Исходная постановка\n\n" if closing else ""
        src = f"Источник: {self.man_path}, пункт {key}.\n" if key else f"Источник: {self.man_path}.\n"
        return head + "## Цель\n" + src + "ВЫХОД: /tmp/x.md\n\n## Критерии приёмки\n1. rc=0.\n"

    def test_block_needs_source_pointwise(self):
        # тело затрагивает запрещённый пункт -> блок
        v = check_card_source(self._body("ОС-01"))
        self.assertTrue(v.blocked)
        self.assertTrue("ОС-01" in v.reason)

    def test_permit_allowed_pointwise(self):
        # тело затрагивает разрешённый пункт при общем разрешении выпуска -> не блок
        man2 = os.path.join(self._tmp.name, "manifest-allow.json")
        json.dump({
            "revision": 4, "release_allowed": True,
            "projects": {
                "ОС-30": {"state": "ready", "start_allowed": True},
            },
        }, open(man2, "w", encoding="utf-8"))
        body = f"## Цель\nИсточник: {man2}, пункт ОС-30.\nВЫХОД: /tmp/x.md\n\n## Критерии приёмки\n1. rc=0.\n"
        v = check_card_source(body)
        self.assertFalse(v.blocked)

    def test_block_whole_manifest_release_forbidden(self):
        # тело не называет пункт, весь манифест закрыт на выпуск -> блок
        v = check_card_source(self._body())
        self.assertTrue(v.blocked)

    def test_blocked_by_any_named(self):
        # тело называет и разрешённый, и запрещённый -> блок
        body = self._body("ОС-02") + " упоминание ОС-01\n"
        v = check_card_source(body)
        self.assertTrue(v.blocked)

    def test_closing_permissive(self):
        # закрывающая сверка всегда допустима, даже если назван запрещённый пункт
        v = check_card_source(self._body("ОС-01", closing=True))
        self.assertFalse(v.blocked)
        self.assertTrue(v.permissive)

    def test_no_manifest_not_blocked(self):
        v = check_card_source("## Цель\nПростая работа без источника.\n## Критерии приёмки\n1. rc=0.\n")
        self.assertFalse(v.blocked)
        self.assertFalse(v.checkable)

    def test_needs_source_text_without_manifest_blocked(self):
        # нет локального манифеста, но текст указывает на незакрытый вход
        v = check_card_source("## Цель\nПункт state=needs_source.\n## Критерии приёмки\n1. rc=0.\n")
        self.assertTrue(v.blocked)


if __name__ == "__main__":
    unittest.main()
