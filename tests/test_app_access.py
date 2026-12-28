"""Unit tests for app_access.py against a fake database (stdlib unittest)."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from app_access import AccessUnavailable, AppAccess, parse_enforce  # noqa: E402


class DB:
    """A fake database: rows for the view, or down."""
    def __init__(self):
        self.rows, self.down, self.connects, self.registered = {}, False, 0, []

    def connect(self):
        self.connects += 1
        if self.down:
            raise OSError('down')
        return self

    def cursor(self):
        return self

    def execute(self, sql, params):
        self.row = None
        if sql.startswith('INSERT'):
            self.registered.append(params)
        else:
            self.row = self.rows.get(params[1])

    def fetchone(self):
        return self.row

    def commit(self):
        pass

    rollback = close = commit


class AppAccessTest(unittest.TestCase):
    def setUp(self):
        self.db = DB()

    def make(self, enforce, **kw):
        said = []
        gate = AppAccess(self.db.connect, 'test-app', 'Test', enforce=enforce,
                         notify=lambda e, **f: said.append((e, f.get('reason'))), **kw)
        gate.start()
        return gate, said

    def test_observe_never_decides_and_says_who_would_be_refused_once(self):
        gate, said = self.make(False)
        self.db.rows = {1: (0, 0, 'no_access', 0), 2: (1, 0, 'ok', 0), 3: (1, 1, 'ok', 0), 4: (1, 0, 'ok', 1)}
        for uid in (1, 1, 2, 3, 4):
            self.assertIsNone(gate.decide(uid, 'u', old_admin=True))
        self.assertEqual(said[1:], [('access_would_refuse', 'no_access'),
                                    ('access_would_lose_admin', 'not_app_admin'),
                                    ('access_would_refuse', 'must_change_password')])

    def test_observe_with_the_database_down_lets_the_old_rule_decide_and_waits(self):
        self.db.down = True
        gate, said = self.make(False)
        self.assertIsNone(gate.decide(1))
        connects = self.db.connects
        self.assertIsNone(gate.decide(1))
        self.assertIsNone(gate.decide(2))
        self.assertEqual(self.db.connects, connects)            # not asked again for a while
        self.assertEqual([e for e, _ in said], ['access_mode', 'access_not_registered', 'access_unavailable'])

    def test_a_failing_log_changes_nothing(self):
        def bad(event, **fields):
            raise RuntimeError
        gate = AppAccess(self.db.connect, 'test-app', 'Test', enforce=False, notify=bad)
        self.assertTrue(gate.start())
        self.assertIsNone(gate.decide(1))

    def test_enforce(self):
        gate, _ = self.make(True)
        self.db.rows = {1: (1, 0, 'ok', 0), 2: (1, 1, 'ok', 0), 3: (0, 0, 'locked', 0), 4: (1, 1, 'ok', 1)}
        self.assertEqual(gate.decide(1)[:2], (True, False))
        self.assertEqual(gate.decide(2)[:2], (True, True))
        self.assertEqual(gate.decide(3)[:3], (False, False, 'locked'))
        self.assertEqual(gate.decide(4)[:3], (False, False, 'must_change_password'))
        self.db.rows[4] = (1, 1, 'ok', 0)
        self.assertTrue(gate.decide(4).allowed)                 # the new password counts at once
        for uid in (99, '1', None):
            self.assertFalse(gate.decide(uid).allowed)
        self.db.down = True
        with self.assertRaises(AccessUnavailable):
            gate.decide(1, fresh=True)
        with self.assertRaises(AccessUnavailable):
            gate.decide(5)
        self.assertTrue(gate.decide(1).allowed)                 # a recent answer, 30 s at most

    def test_settings(self):
        self.assertEqual(parse_enforce('1'), (True, None))
        self.assertTrue(parse_enforce(' Yes ')[0])
        self.assertEqual(parse_enforce(None), (False, None))
        self.assertEqual(parse_enforce('0'), (False, None))
        self.assertFalse(parse_enforce('maybe')[0])
        self.assertTrue(parse_enforce('maybe')[1])
        self.make(False, url='crew.example.org')
        self.assertEqual(self.db.registered[-1][3], '')         # a bad address never costs the registration
        self.make(False, url='HTTP://Crew.example.org/A')
        self.assertEqual(self.db.registered[-1][3], 'http://Crew.example.org/A')

    def test_observe_never_costs_much(self):
        gate, _ = self.make(False)
        self.db.rows = {1: (1, 0, 'ok', 1)}
        n = self.db.connects
        for _ in range(5):
            gate.decide(1)
        self.assertEqual(self.db.connects, n + 1)               # a temporary password isn't read again
        with gate._observing:                                   # somebody else is waiting for an answer
            self.assertIsNone(gate.decide(2))
        self.assertEqual(self.db.connects, n + 1)


if __name__ == '__main__':
    unittest.main()
