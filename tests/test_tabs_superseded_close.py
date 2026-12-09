"""A finished tab whose goal a newer run took over closes, even with a stale question or the owner's reply in it.

The evidence, 9 Dec: a lane ended "blocked: needs --allow-push" and its summary asked the owner to push. The manager
re-ran the same goal with --allow-push in a new tab (from the project checkout, the first run was in a lane
worktree); that run shipped and finished. The old tab stayed open on its moot question for hours, titled "1/3"; the
owner answered "yes" there and it found the work "already done by another session". Fake clock; fake backend."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os, unittest  # noqa: E402
from unittest import mock  # noqa: E402

import test_tabs_finished_close_themselves as c  # noqa: E402
from nightlane import supervisor  # noqa: E402

T0, GRACE = c.T0, c.GRACE
STALE = 'Ask: push tag fix-x? (blocked: needs --allow-push)\n\n> \n'


class Superseded(c.Base):
    def setUp(self):
        super().setUp()
        self.b.screens['A'] = STALE
        self.wt = os.path.join(self.tmp, 'wt')  # the first run's lane worktree
        self.root = os.path.join(self.tmp, 'proj')  # the project checkout the second run used
        for r in (self.wt, self.root):
            os.makedirs(os.path.join(r, 'plans'), exist_ok=True)
            with open(os.path.join(r, 'plans', 'G.md'), 'w') as f:
                f.write('# g\n\n## Units\n\n- [x] U1 a\n')
        supervisor._ROOTS.clear()
        p = mock.patch('nightlane.dashboard_data._main_checkout', return_value=self.root)
        p.start(); self.addCleanup(p.stop)

    def runs(self, **old):
        a = self.tab_lane('A', goal=os.path.join(self.wt, 'plans', 'G.md'), repo=self.wt, started='2026-12-08T21:09:51',
                          finished_reason='blocked: needs --allow-push', human_at=T0 + 100,
                          owner_questions=['push tag fix-x?'], **old)
        b = self.tab_lane('B', goal=os.path.join(self.root, 'plans', 'G.md'), repo=self.root,
                          started='2026-12-08T22:11:57')
        return a, b

    def test_newer_runs_maps_the_old_run_to_the_new_one_across_worktree_and_checkout(self):
        a, b = self.runs()
        self.assertEqual(supervisor.newer_runs([('A', a), ('B', b)]), {'A': 'B'})

    def test_a_run_with_no_start_time_does_not_break_the_tick(self):
        a, b = self.runs()
        a.pop('started'); b.pop('started')
        self.assertEqual(len(supervisor.newer_runs([('A', a), ('B', b)])), 1)

    def test_other_goals_are_not_superseded(self):
        a, _ = self.runs()
        other = self.tab_lane('C', started='2026-12-09T01:00:00')  # its goal sits outside any repo
        self.assertEqual(supervisor.newer_runs([('A', a), ('C', other)]), {})

    def test_the_old_tab_closes_despite_the_owner_typing_and_its_open_question(self):
        a, _ = self.runs()
        m = self.mem(a)
        q = {'manager_surface': 'MGR'}
        self.assertFalse(supervisor.close_finished('A', a, m, q, T0 + 600, newer='B'))
        self.assertTrue(supervisor.close_finished('A', a, m, q, T0 + 600 + GRACE, newer='B'))
        self.assertEqual(self.closes(), [('close_tab', 'A', 'WS1')])
        self.assertIn('(a newer run of its goal is in tab B)', self.log())

    def test_without_a_newer_run_the_same_tab_stays(self):
        a, _ = self.runs()
        self.assertFalse(self.run_close(a, self.mem(a)))
        self.assertEqual(self.closes(), [])

    def test_a_busy_or_drafting_old_tab_is_not_closed(self):
        a, _ = self.runs()
        q = {'manager_surface': 'MGR'}
        self.b.ready['A'] = 'busy'
        m = self.mem(a)
        supervisor.close_finished('A', a, m, q, T0 + 600, newer='B')
        self.assertFalse(supervisor.close_finished('A', a, m, q, T0 + 600 + GRACE, newer='B'))
        self.b.ready['A'] = 'idle'
        self.b.has_draft = lambda s: True
        self.assertFalse(supervisor.close_finished('A', a, m, q, T0 + 600 + 2 * GRACE, newer='B'))
        self.assertEqual(self.closes(), [])

    def test_a_tab_nightlane_did_not_open_stays(self):
        a, _ = self.runs(launcher=None)
        m = self.mem(a)
        q = {'manager_surface': 'MGR'}
        supervisor.close_finished('A', a, m, q, T0 + 600, newer='B')
        self.assertFalse(supervisor.close_finished('A', a, m, q, T0 + 600 + GRACE, newer='B'))


if __name__ == '__main__':
    unittest.main()
