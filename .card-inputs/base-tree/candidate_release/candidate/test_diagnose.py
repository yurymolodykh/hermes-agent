import unittest
from diagnose import Board, Episode, diagnose, CAUSE_DEPENDENCY, CAUSE_NO_SOURCE, CAUSE_NO_ROUTE, CAUSE_SHARED_FAILURE


def episode(card='a', reason='Сбой диска', version='v1', area='storage', assignee='worker', locator='fixture://source'):
    return Episode(card, 'transient', reason, area, locator, version, assignee)


def board(**kwargs):
    return Board(sources={'fixture://source'}, routes={'worker'}, **kwargs)


class DiagnosticTests(unittest.TestCase):
    def test_source_and_route(self):
        missing = diagnose(episode(locator='fixture://missing', assignee='unknown'), board())
        self.assertEqual(missing.cause, CAUSE_NO_SOURCE)
        self.assertIn('не допущен', missing.checks['источник'])
        self.assertIn('неизвестное', missing.checks['назначение'])
        self.assertEqual(diagnose(episode(assignee='unknown'), board()).cause, CAUSE_NO_ROUTE)
        self.assertEqual(diagnose(episode(assignee=None), board()).checks['назначение'], 'не указано')

    def test_graph_and_history_independent(self):
        e = episode(locator='missing')
        v = diagnose(e, board(parents={'a': [('p', 'running')]}, history=[e]))
        self.assertEqual(v.cause, CAUSE_DEPENDENCY)
        self.assertIn('p', v.checks['граф'])
        self.assertIn('не допущен', v.checks['источник'])
        self.assertFalse(v.new_work)
        self.assertEqual(v.checks['прежние_попытки'], 'повтор без изменений')
        self.assertNotEqual(diagnose(e, board(parents={'a': [('p', 'done')]})).cause, CAUSE_DEPENDENCY)

    def test_incident_identity_and_shared_failure(self):
        first = episode('a', 'Ошибка записи диска номер один')
        second = episode('b', 'ошибка записи диска номер один!')
        b = board(history=[first])
        one = diagnose(first, board())
        two = diagnose(second, b)
        self.assertEqual(two.cause, CAUSE_SHARED_FAILURE)
        self.assertEqual(one.incident_id, two.incident_id)
        different = diagnose(episode('c', 'Ошибка записи диска номер два'), b)
        self.assertNotEqual(one.incident_id, different.incident_id)
        self.assertNotEqual(one.incident_id, diagnose(episode(area='network', reason=first.reason), board()).incident_id)

    def test_repeat_and_changed_version(self):
        e = episode()
        b = board(history=[e])
        self.assertFalse(diagnose(episode(reason='сбой диска!'), b).new_work)
        self.assertTrue(diagnose(episode(version='v2'), b).new_work)
        self.assertTrue(diagnose(episode(reason='другой сбой'), b).new_work)
        self.assertEqual(diagnose(e, b).as_dict(), diagnose(e, b).as_dict())


if __name__ == '__main__':
    unittest.main(verbosity=2)
