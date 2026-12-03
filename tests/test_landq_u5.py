"""U5: the supervisor's `conclude` does not restart a lane that finished as `blocked: needs --allow-push` — a
restart would hit the same push guard; it takes the blocked alert path (chain on hold, owner asked)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import supervisor  # noqa: E402

ST = {'goal': '/tmp/x/NIGHTLANE-pub.md', 'deadline': '23:59', 'finished_at': '2026-12-03T09:00:00'}
FACTS = {'actionable': 2, 'blocked': 0}


class Conclude(unittest.TestCase):
    def run_conclude(self, reason, facts=FACTS):
        m, calls = {}, {'begin': [], 'alert': []}
        with mock.patch.object(supervisor, 'goal_facts', return_value=dict(facts)), \
             mock.patch.object(supervisor.handoff, 'pointer', return_value=''), \
             mock.patch.object(supervisor, 'quarantine_gate', return_value=False), \
             mock.patch.object(supervisor, 'begin', side_effect=lambda *a, **k: calls['begin'].append(a)), \
             mock.patch.object(supervisor, 'alert', side_effect=lambda m_, key, *a, **k: calls['alert'].append(key)), \
             mock.patch.object(supervisor, 'pop_next', return_value=None):
            supervisor.conclude('S1', dict(ST), m, 0, reason)
        return m, calls

    def test_blocked_on_allow_push_is_not_restarted(self):
        m, calls = self.run_conclude('blocked: needs --allow-push (the guard refused it)')
        self.assertEqual(calls['begin'], [])
        self.assertNotIn('restarts', m)
        self.assertEqual(len(calls['alert']), 1)
        self.assertTrue(calls['alert'][0].startswith('blocked:NIGHTLANE-pub.md:'), calls['alert'])

    def test_budget_end_with_open_units_still_restarts(self):
        m, calls = self.run_conclude('budget: max cycles reached')
        self.assertEqual(len(calls['begin']), 1)
        self.assertEqual(m['restarts'], {ST['goal']: 1})
        self.assertEqual(calls['alert'], [])

    def test_model_reported_done_still_takes_the_blocked_path(self):
        m, calls = self.run_conclude('model reported DONE')
        self.assertEqual(calls['begin'], [])
        self.assertTrue(calls['alert'][0].startswith('blocked:'), calls['alert'])


if __name__ == '__main__':
    unittest.main()
