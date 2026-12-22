"""`nightlane land` lands when a tracked file the merge does not touch (the manager's plan file getting a
lane's hand-off) changes in the base checkout during the land check; that change stays uncommitted in the working
tree. A change to a file the merge does touch still stops the land with a clear line, and nothing moves."""
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
import test_land_merge as u1  # noqa: E402
from nightlane import land  # noqa: E402

git, write = u1.git, u1.write


def edit_during_check(repo, rel, text):
    """A check.py that passes and, while it runs, writes `text` to `rel` in the base checkout (the mid-land edit)."""
    target = os.path.join(repo, rel)
    return (f'import sys\nwith open({target!r}, "w") as f:\n    f.write({text!r})\nsys.exit(0)\n')


class MidLandEdit(u1.LandCase):
    def setUp(self):
        super().setUp()
        write(os.path.join(self.repo, 'docs', 'PLAN.md'), '# plan\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'plan')

    def lane_with_check(self, rel, text, touch=()):
        wt = self.lane()
        write(os.path.join(wt, 'check.py'), edit_during_check(self.repo, rel, text))
        for f in touch:
            write(os.path.join(wt, f), 'lane change\n')
        git(wt, 'add', '-A')
        git(wt, 'commit', '-qm', 'feat: U2 check edits the base checkout')
        return wt

    def test_untouched_file_changed_mid_land_still_lands(self):
        self.lane_with_check('docs/PLAN.md', '# plan\n- hand-off from a lane\n')
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 0, out)
        self.assertIn('✓ landed nightlane/demo into base', out)
        self.assertNotEqual(self.sha('base'), old)
        # the merge holds only the lane's changes; the plan edit is still uncommitted in the working tree
        changed = git(self.repo, 'diff', '--name-only', old, 'base').splitlines()
        self.assertNotIn('docs/PLAN.md', changed)
        self.assertIn('demo.txt', changed)
        self.assertEqual(git(self.repo, 'status', '--porcelain', '--untracked-files=no'), 'M docs/PLAN.md')
        with open(os.path.join(self.repo, 'docs', 'PLAN.md')) as f:
            self.assertIn('hand-off from a lane', f.read())
        self.assertEqual(self.temp_worktrees(), [])

    def test_staged_untouched_change_stays_staged(self):
        self.lane_with_check('docs/PLAN.md', '# plan\n- staged\n')
        write(os.path.join(self.repo, 'README'), 'staged before land\n')
        git(self.repo, 'add', 'README')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 0, out)
        st = git(self.repo, 'status', '--porcelain', '--untracked-files=no').splitlines()
        self.assertIn('M  README', st)

    def test_touched_file_changed_mid_land_stops_clearly(self):
        self.lane_with_check('README', 'owner edit\n', touch=('README',))
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.sha('base'), old)
        self.assertIn('uncommitted changes in files this merge changes (README)', out)
        self.assertIn('merge --ff-only', out)
        with open(os.path.join(self.repo, 'README')) as f:
            self.assertEqual(f.read(), 'owner edit\n')

    def test_base_committed_mid_land_stops_clearly(self):
        wt = self.lane()
        script = ('import subprocess, sys\n'
                  f'open({os.path.join(self.repo, "docs", "PLAN.md")!r}, "a").write("- committed\\n")\n'
                  f'subprocess.run(["git", "-C", {self.repo!r}, "commit", "-qam", "plan"], check=True)\n'
                  'sys.exit(0)\n')
        write(os.path.join(wt, 'check.py'), script)
        # the lane changes the plan file too: a move sharing a file with the merge still refuses (a move touching
        # only other files is merged in, tests/test_land_keeps_going.py)
        write(os.path.join(wt, 'docs', 'PLAN.md'), '# plan\n- lane edit\n')
        git(wt, 'commit', '-qam', 'feat: U2 commit in base mid-land')
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 1, out)
        self.assertIn('base moved during the check', out)
        self.assertIn('it touches docs/PLAN.md, which this merge changes', out)
        self.assertIn('nightlane land nightlane/demo', out)
        self.assertNotEqual(self.sha('base'), old)  # only the manager's own commit
        self.assertEqual(git(self.repo, 'log', '-1', '--format=%s', 'base'), 'plan')

    def test_overlap_helper(self):
        old = self.sha('base')
        write(os.path.join(self.repo, 'README'), 'dirty\n')
        write(os.path.join(self.repo, 'docs', 'PLAN.md'), 'dirty\n')
        wt = self.lane()
        write(os.path.join(wt, 'README'), 'lane\n')
        git(wt, 'commit', '-qam', 'readme')
        new = self.sha('nightlane/demo')
        self.assertEqual(land.overlap(self.repo, old, new), ['README'])
        git(self.repo, 'checkout', '--', 'README')
        self.assertEqual(land.overlap(self.repo, old, new), [])


if __name__ == '__main__':
    unittest.main()
