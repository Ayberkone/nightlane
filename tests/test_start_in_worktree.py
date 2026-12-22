"""A lane `run` launched counts as started when its goal is the worktree copy of the launched goal (a real night 1 Dec:
a lane ran 12 cycles in a worktree while status said "not started" and the supervisor alerted)."""
import json, os, sys, tempfile, time, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (the test sandbox before nightlane)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from nightlane import core, run  # noqa: E402


class StartInWorktree(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.old = core.STATE_DIR
        core.STATE_DIR = os.path.join(self.tmp, 'state'); os.makedirs(core.STATE_DIR)
        self.goal = os.path.join(self.tmp, 'repo', '.claude', 'plans', 'active', 'AUTOPILOT-x.md')
        self.wt = os.path.join(self.tmp, 'state', 'worktrees', 'repo-x')
        for d in (self.goal, os.path.join(self.wt, '.claude/plans/active/AUTOPILOT-x.md')):
            os.makedirs(os.path.dirname(d), exist_ok=True); open(d, 'w').close()

    def tearDown(self):
        core.STATE_DIR = self.old

    def lane(self, goal, worktree=None):
        with open(os.path.join(core.STATE_DIR, 'L.json'), 'w') as f:
            json.dump({'goal': goal, 'worktree': worktree}, f)

    def test_the_worktree_copy_counts(self):
        self.lane(os.path.join(self.wt, '.claude/plans/active/AUTOPILOT-x.md'), self.wt)
        self.assertTrue(run.lane_started(self.goal, time.time() - 60))

    def test_the_same_path_counts(self):
        self.lane(self.goal)
        self.assertTrue(run.lane_started(self.goal, time.time() - 60))

    def test_another_goal_in_a_worktree_does_not(self):
        other = os.path.join(self.wt, '.claude/plans/active/AUTOPILOT-y.md'); open(other, 'w').close()
        self.lane(other, self.wt)
        self.assertFalse(run.lane_started(self.goal, time.time() - 60))

    def test_a_goal_outside_its_worktree_does_not(self):
        self.lane(os.path.join(self.tmp, 'elsewhere', 'AUTOPILOT-x.md'), self.wt)
        self.assertFalse(run.lane_started(self.goal, time.time() - 60))


if __name__ == '__main__':
    unittest.main()
