"""A kept lane whose goal file the base already tracks lands again. 22 Dec, a real repo: an earlier hand land put the
lane's goal file into main (and changed it there), the kept branch went on ticking units in it, and the next
`nightlane land --keep` refused: "does not merge cleanly … Conflicts in: .claude/plans/active/NIGHTLANE-<lane>.md".
The goal file is the lane's own: the branch's copy is the newer one, so the land takes it and goes on. That land
also printed "goal and progress files … left out of main" while main kept the goal file: the line names only what
it really left out."""
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
import test_land_keep_twice as kt  # noqa: E402

git, write = kt.git, kt.write


class TrackedGoal(kt.KeepLanes):
    def hand_landed(self, name='demo'):
        """The lane as a manager lands it by hand: its work and its goal file (ticked there) squashed into the base,
        the progress file left out; the branch is kept and goes on ticking units in its goal file."""
        wt = self.run_lane(name)
        git(self.repo, 'merge', '--squash', '-q', 'nightlane/' + name)
        git(self.repo, 'rm', '-q', '--cached', self.rel(name, True))
        os.remove(os.path.join(self.repo, self.rel(name, True)))
        goal = os.path.join(self.repo, self.rel(name))
        with open(goal) as f:
            text = f.read()
        write(goal, text.replace('- [ ] U1 a', '- [x] U1 a (landed by hand)'))
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', f'hand land {name}')
        with open(os.path.join(wt, self.rel(name))) as f:
            text = f.read()
        write(os.path.join(wt, self.rel(name)), text.replace('- [ ] U1 a', '- [x] U1 a done: 1234567')
              + '- [x] U2 b done: 89abcde\n')
        self.go_on(wt, name)
        return wt

    def test_a_goal_file_both_sides_changed_takes_the_lanes_copy_and_lands(self):
        wt = self.hand_landed()
        rc, out = self.land('demo', '--keep')
        self.assertEqual(rc, 0, out)
        self.assertNotIn('does not merge cleanly', out)
        self.assertIn('more.txt', git(self.repo, 'ls-files').splitlines())
        with open(os.path.join(self.repo, self.rel('demo'))) as f, open(os.path.join(wt, self.rel('demo'))) as g:
            self.assertEqual(f.read(), g.read())  # the base holds the lane's newer goal copy, no conflict marks
        self.assertNotIn(self.rel('demo', True), git(self.repo, 'ls-files').splitlines())  # progress still left out
        self.assertIn(f"took the lane's copy of {self.rel('demo')}", out)
        self.assertEqual(git(self.repo, 'status', '--porcelain'), '')
        self.assertEqual(self.temp_worktrees(), [])

    def test_the_copied_line_says_the_base_keeps_a_goal_file_it_tracks(self):
        self.hand_landed()
        rc, out = self.land('demo', '--keep')
        self.assertEqual(rc, 0, out)
        line = next(x for x in out.splitlines() if 'copied to' in x)
        self.assertIn('NIGHTLANE-demo-PROGRESS.md left out of base', line)
        self.assertIn('NIGHTLANE-demo.md kept in base', line)
        self.assertNotIn('; left out of base', line)  # not every copied file was left out

    def test_a_lane_the_base_never_tracked_still_says_left_out(self):
        self.run_lane()
        rc, out = self.land('demo', '--keep')
        self.assertEqual(rc, 0, out)
        line = next(x for x in out.splitlines() if 'copied to' in x)
        self.assertTrue(line.rstrip().endswith('; left out of base'), line)
        self.assertNotIn('kept in base', line)

    def test_a_real_conflict_beside_the_goal_file_still_refuses(self):
        wt = self.hand_landed()
        write(os.path.join(self.repo, 'README'), 'base side\n')
        git(self.repo, 'commit', '-qam', 'base edits README')
        write(os.path.join(wt, 'README'), 'lane side\n')
        git(wt, 'commit', '-qam', 'lane edits README')
        old = self.sha('base')
        rc, out = self.land('demo', '--keep')
        self.assertEqual(rc, 1, out)
        line = next(x for x in out.splitlines() if 'Conflicts in:' in x)
        self.assertEqual(line.split('Conflicts in: ', 1)[1], 'README')
        self.assertEqual(self.sha('base'), old)
        self.assertEqual(self.temp_worktrees(), [])


if __name__ == '__main__':
    unittest.main()
