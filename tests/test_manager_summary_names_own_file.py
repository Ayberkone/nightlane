"""The final summary prompt names the hand-off file of the manager of the lane's OWN repo.

Two repos each have a manager; the last registered one is repo B's. A lane of repo A is told A's file, a lane of B
B's file, and a lane of a repo with no manager is told no block was written (and names neither file)."""
import os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401

import test_manager_route_by_repo as u2  # noqa: E402
from nightlane import core  # noqa: E402


class SummaryNamesTheLanesOwnFile(unittest.TestCase):
    setUp = u2.RouteByRepo.setUp
    tearDown = u2.RouteByRepo.tearDown

    def prompt(self, k):
        return core.summary_prompt(self.lanes[k])

    def test_a_lane_of_repo_a_is_told_a_file_not_the_last_registered_one(self):
        p = self.prompt('a')
        self.assertIn(f"for the manager to {self.plans['a']}:", p)
        self.assertNotIn(self.plans['b'], p)

    def test_a_lane_of_repo_b_is_told_b_file(self):
        p = self.prompt('b')
        self.assertIn(f"for the manager to {self.plans['b']}:", p)
        self.assertNotIn(self.plans['a'], p)

    def test_a_lane_with_no_manager_is_told_no_block_was_written(self):
        p = self.prompt('c')
        self.assertIn('No manager is registered for this lane\'s repo', p)
        self.assertIn('wrote no hand-off block', p)
        for k in ('a', 'b'):
            self.assertNotIn(self.plans[k], p)
        self.assertNotIn(os.path.join(self.state, 'handoff.md'), p)
        self.assertIn('give the owner no merge or cleanup to-dos', p)


if __name__ == '__main__':
    unittest.main()
