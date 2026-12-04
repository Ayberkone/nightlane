"""One manager wake for many hand-offs, and honest blocks.

Several lanes finishing in one tick wake the manager ONCE, with one text naming all of them (a busy manager gets
them all together later, still once). A hand-off block whose goal file or branch can't be read says what is known
("worktree removed", "branch merged into batch", "goal file is gone") instead of "? of 0 units" / "git could not be
read". Fake clock passed in; no wall clock."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, shutil, unittest
from unittest import mock

from test_handoff_only_new_ends import Base, T0, git, iso  # noqa: E402  same temp state, fake clock and fake manager
from nightlane import handoff, supervisor  # noqa: E402


class OneWake(Base):
    def test_3_lanes_ending_in_one_tick_wake_the_manager_once_naming_all(self):
        for s in ('A', 'B', 'C'):
            self.lane(s, T0 - 300)
        supervisor.tick(at=T0)
        supervisor.tick(at=T0 + 60)
        self.assertEqual(self.blocks(), 3)
        self.assertEqual(len(self.wakes), 1, self.wakes)
        for s in ('A', 'B', 'C'):
            self.assertIn(f'NIGHTLANE-{s}.md finished', self.wakes[0])
        self.assertIn('3 lanes', self.wakes[0])

    def test_a_busy_manager_gets_all_pending_ends_in_one_later_wake(self):
        busy = [True]

        def wake(mgr, text, q):
            if busy[0]:
                return False
            self.wakes.append(text)
            return True
        with mock.patch.object(supervisor, 'wake_manager', side_effect=wake):
            self.lane('A', T0 - 300)
            supervisor.tick(at=T0)
            self.lane('B', T0 + 10)  # ends after that tick: news, its wake waits SETTLE
            supervisor.tick(at=T0 + 60)
            supervisor.tick(at=T0 + 300)  # both wakes pending, the manager still busy
            busy[0] = False
            supervisor.tick(at=T0 + 360)
            supervisor.tick(at=T0 + 420)
        self.assertEqual(len(self.wakes), 1, self.wakes)
        self.assertIn('NIGHTLANE-A.md finished', self.wakes[0])
        self.assertIn('NIGHTLANE-B.md finished', self.wakes[0])

    def test_one_end_keeps_its_plain_wake_text(self):
        self.lane('A', T0 - 300)
        supervisor.tick(at=T0)
        self.assertEqual(len(self.wakes), 1)
        self.assertTrue(self.wakes[0].startswith('NIGHTLANE-A.md finished'), self.wakes[0])


class ThrowawayLanes(Base):
    """Manager, 30 Nov 19:15: two `nightlane-test-*` lanes from live checks woke the manager."""
    def test_a_nightlane_test_goal_gets_no_hand_off_and_no_wake(self):
        self.lane('nightlane-test-U2', T0 - 300)
        supervisor.tick(at=T0); supervisor.tick(at=T0 + 60)
        self.assertEqual(self.blocks(), 0)
        self.assertEqual(self.wakes, [])
        self.assertEqual(self.log().count('throwaway test lane'), 1, self.log())

    def test_a_nightlane_test_branch_gets_no_hand_off_and_no_wake(self):
        self.lane('real', T0 - 300, branch='nightlane-test-walk')
        supervisor.tick(at=T0); supervisor.tick(at=T0 + 60)
        self.assertEqual(self.blocks(), 0)
        self.assertEqual(self.wakes, [])

    def test_the_finish_hook_writes_no_block_for_one_either(self):
        st = self.lane('nightlane-test-x', T0)
        self.assertIsNone(handoff.write('S', st))
        self.assertEqual(self.blocks(), 0)

    def test_a_real_lane_beside_it_still_wakes(self):
        self.lane('nightlane-test-U2', T0 - 300)
        self.lane('real', T0 - 300)
        supervisor.tick(at=T0)
        self.assertEqual(self.blocks(), 1)
        self.assertEqual(len(self.wakes), 1)
        self.assertNotIn('nightlane-test', self.wakes[0])


class HonestBlocks(Base):
    def st(self, **kv):
        st = {'status': 'finished', 'goal': os.path.join(self.tmp, 'gone', 'NIGHTLANE-x.md'),
              'finished_at': iso(T0), 'finished_reason': 'model reported DONE', 'cycle': 4, **kv}
        return st

    def test_a_block_for_a_removed_worktree_says_so(self):
        wt = os.path.join(self.tmp, 'gone')
        b = handoff.block('S', self.st(repo=wt, worktree=wt, branch='nightlane/x', start_sha='abc1234'))
        self.assertIn('worktree removed', b)
        self.assertIn('goal file is gone', b)
        self.assertNotIn('? of 0', b)
        self.assertNotIn('git could not be read', b)
        self.assertNotIn('0/0 done', b)

    def test_a_block_for_a_merged_branch_with_its_worktree_removed_says_both(self):
        kv = self.repo('m', merged=True)
        main = kv['repo']
        kv['worktree'] = os.path.join(self.tmp, 'm-worktree-gone')
        b = handoff.block('S', self.st(**kv))
        self.assertIn('worktree removed', b)
        self.assertIn('branch merged into batch', b)
        self.assertNotIn('? of 0', b)
        self.assertTrue(os.path.isdir(main))

    def test_a_block_for_a_deleted_branch_says_so(self):
        kv = self.repo('d', merged=True)
        git(kv['repo'], 'checkout', '-q', 'batch'); git(kv['repo'], 'branch', '-q', '-D', kv['branch'])
        kv['worktree'] = os.path.join(self.tmp, 'd-gone')
        b = handoff.block('S', self.st(**kv))
        self.assertIn('branch nightlane/d no longer exists', b)

    def test_a_readable_lane_block_is_unchanged(self):
        kv = self.repo('live', merged=False)
        goal = os.path.join(self.tmp, 'NIGHTLANE-live.md')
        with open(goal, 'w') as f:
            f.write('# g\n\n## Units\n\n- [x] U1 a\n')
        b = handoff.block('S', self.st(goal=goal, **kv))
        self.assertIn('1/1 done in the goal file (4 cycles)', b)
        self.assertIn('- Commits (1):', b)
        self.assertNotIn('worktree removed', b)
        self.assertNotIn('merged', b)


if __name__ == '__main__':
    unittest.main()
