"""11 Dec 21:12: `nightlane status --all` said `needs you: None: blocked by nightlane's checks …` for a lane whose blocked
unit was `U4b3`. Unit ids matched only `U<n>` plus one letter, so a split of a split (`U2c1`, `U4b3`, `U9c4`, common
in real goal files) had no id: no `after:` / `BLOCKED(dep:)` link, and reasons printed `None`. And a "not started"
launch row kept pointing at a tab for 48 h after its goal's worktree was removed."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, tempfile, time, unittest
from unittest import mock

from _fsutil import _w  # noqa: E402
from nightlane import decide, goalfile, land, run, settle, supervisor  # noqa: E402


class DeepSplitIds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md')

    def test_a_split_of_a_split_is_an_id(self):
        for title, want in (('U4b3 Hard', 'U4b3'), ('U2c1 x', 'U2c1'), ('U5a y', 'U5a'), ('U12 z', 'U12'),
                            ('UI polish', None), ('UZ — finish books', None)):
            self.assertEqual(goalfile.unit_id(title), want, title)
        self.assertTrue(settle.is_uid('U9c4'))
        self.assertFalse(settle.is_uid('UZ'))
        self.assertTrue(land.UNIT_SUBJECT_RE.match('feat: U4b3 hard bots'))

    def test_after_and_dep_link_deep_splits(self):
        _w(self.goal, '# g\n\n- [ ] U4b2 a\n- [ ] U4b3 b after:U4b2\n- [ ] U5 c\n  - BLOCKED(dep:U4b3)\n')
        g = goalfile.parse_goal(self.goal)
        by = {u['id']: u for u in g['units']}
        self.assertEqual(by['U4b3']['after'], ['U4b2'])
        self.assertEqual(by['U5']['blocked'], {'kind': 'dep', 'on': 'U4b3'})
        self.assertEqual(g['ready'], ['U4b2'])

    def test_a_blocked_unit_is_named_never_none(self):
        _w(self.goal, '# g\n\n- [x] U1 a done: abc1234\n- [ ] U4b3 Hard with pickups\n'
                      '  - BLOCKED(nightlane): rejected twice, see above\n')
        self.assertTrue(decide.waiting_end(self.goal).startswith('needs you: U4b3: blocked by'))
        _w(self.goal, '# g\n\n- [x] U1 a done: abc1234\n- [ ] Hard with pickups\n'
                      '  - BLOCKED(nightlane): rejected twice, see above\n')
        why = decide.waiting_end(self.goal)
        self.assertNotIn('None', why)
        self.assertTrue(why.startswith('needs you: Hard with pickups: blocked by'), why)


class NotStartedRow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.queue = os.path.join(self.tmp, 'queue.json')
        p = mock.patch.object(supervisor, 'QUEUE', self.queue)
        p.start()
        self.addCleanup(p.stop)

    def rows(self, goal):
        now = time.time()
        with open(self.queue, 'w') as f:
            json.dump({'tabs': {'surface:1': {'goal': goal, 'ts': now - 600, 'failed': now - 540,
                                              'backend': 'cmux', 'launch': '/x/launch.sh'}}}, f)
        with mock.patch.object(run, 'lane_started', return_value=False):
            return run.failed_start_rows(now)

    def test_a_launch_whose_goal_exists_is_listed(self):
        goal = os.path.join(self.tmp, 'NIGHTLANE-a.md')
        _w(goal, '# g\n')
        self.assertEqual(len(self.rows(goal)), 1)

    def test_a_launch_whose_goal_is_gone_is_not(self):
        self.assertEqual(self.rows(os.path.join(self.tmp, 'gone', 'NIGHTLANE-a.md')), [])


if __name__ == '__main__':
    unittest.main()
