"""The lane's goal and progress files don't land in the base: the merge result leaves them out (they stay in
the lane branch's history) and `land` copies both to an archive folder (config `land_archive`, default
`<state dir>/landed/<repo name>/`). When the base already tracks them they are merged as they are, and archived too."""
import os, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
import test_land_merge as u1  # noqa: E402

git, write = u1.git, u1.write


class LandArchive(u1.LandCase):
    def lane_with_progress(self, name='demo', commit_progress=True):
        wt = self.lane(name)
        write(os.path.join(wt, f'NIGHTLANE-{name}-PROGRESS.md'), f'# progress {name}\n')
        if commit_progress:
            git(wt, 'add', '-A')
            git(wt, 'commit', '-qm', 'progress: tick U1')
        return wt

    def archive(self):
        return os.path.join(self.state, 'landed', 'repo')

    def test_committed_goal_and_progress_left_out_and_archived(self):
        self.lane_with_progress()
        rc, out = self.land('demo')
        self.assertEqual(rc, 0, out)
        files = git(self.repo, 'ls-files').splitlines()
        self.assertIn('demo.txt', files)
        self.assertNotIn('NIGHTLANE-demo.md', files)
        self.assertNotIn('NIGHTLANE-demo-PROGRESS.md', files)
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'NIGHTLANE-demo.md')))
        # still one merge commit, and the files stay in the lane branch's history
        self.assertEqual(len(git(self.repo, 'rev-list', '--parents', '-n', '1', 'base').split()), 3)
        self.assertIn('NIGHTLANE-demo.md', git(self.repo, 'ls-tree', '--name-only', 'base^2'))
        with open(os.path.join(self.archive(), 'NIGHTLANE-demo.md')) as f:
            self.assertIn('Verify-all', f.read())
        with open(os.path.join(self.archive(), 'NIGHTLANE-demo-PROGRESS.md')) as f:
            self.assertEqual(f.read(), '# progress demo\n')
        self.assertIn(self.archive(), out)

    def test_uncommitted_progress_is_archived_too(self):
        self.lane_with_progress(commit_progress=False)
        rc, out = self.land('demo')
        self.assertEqual(rc, 0, out)
        self.assertTrue(os.path.isfile(os.path.join(self.archive(), 'NIGHTLANE-demo-PROGRESS.md')))
        self.assertNotIn('NIGHTLANE-demo.md', git(self.repo, 'ls-files'))

    def test_already_tracked_in_base_is_kept(self):
        write(os.path.join(self.repo, 'NIGHTLANE-demo.md'), u1.GOAL.format(base='base'))
        write(os.path.join(self.repo, 'NIGHTLANE-demo-PROGRESS.md'), '# progress\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'goal in git')
        wt = os.path.join(self.tmp, 'wt-demo')
        git(self.repo, 'worktree', 'add', '-q', '-b', 'nightlane/demo', wt, 'base')
        write(os.path.join(wt, 'demo.txt'), 'work\n')
        write(os.path.join(wt, 'NIGHTLANE-demo-PROGRESS.md'), '# progress\n\nU1 done\n')
        git(wt, 'add', '-A')
        git(wt, 'commit', '-qm', 'feat: U1 demo thing')
        rc, out = self.land('demo')
        self.assertEqual(rc, 0, out)
        files = git(self.repo, 'ls-files').splitlines()
        self.assertIn('NIGHTLANE-demo.md', files)
        self.assertIn('NIGHTLANE-demo-PROGRESS.md', files)
        self.assertEqual(git(self.repo, 'show', 'base:NIGHTLANE-demo-PROGRESS.md'), '# progress\n\nU1 done')
        # 13 Dec: still archived, or the report reads the landed lane as "goal file moved or deleted" once the
        # worktree is gone (`nightlane run` asks for the goal to be committed before the lane starts)
        with open(os.path.join(self.archive(), 'NIGHTLANE-demo-PROGRESS.md')) as f:
            self.assertEqual(f.read(), '# progress\n\nU1 done\n')
        self.assertTrue(os.path.isfile(os.path.join(self.archive(), 'NIGHTLANE-demo.md')))
        self.assertNotIn('left out of', out)

    def test_land_archive_config_relative_to_repo_root(self):
        self.lane_with_progress()
        with mock.patch.dict(os.environ, {'NIGHTLANE_LAND_ARCHIVE': 'docs/private/lanes'}):
            rc, out = self.land('demo')
        self.assertEqual(rc, 0, out)
        dest = os.path.join(self.repo, 'docs', 'private', 'lanes')
        self.assertTrue(os.path.isfile(os.path.join(dest, 'NIGHTLANE-demo.md')))
        self.assertTrue(os.path.isfile(os.path.join(dest, 'NIGHTLANE-demo-PROGRESS.md')))
        self.assertIn(dest, out)
        self.assertNotIn('docs/private/lanes/NIGHTLANE-demo.md', git(self.repo, 'ls-files'))

    def test_red_check_archives_nothing(self):
        self.lane('demo', fail=True)
        rc, out = self.land('demo')
        self.assertEqual(rc, 1, out)
        self.assertFalse(os.path.exists(self.archive()))

    def test_dry_run_says_where_they_would_go(self):
        self.lane_with_progress()
        rc, out = self.land('demo', '--dry-run')
        self.assertEqual(rc, 0, out)
        self.assertIn('NIGHTLANE-demo.md', out)
        self.assertIn(self.archive(), out)
        self.assertFalse(os.path.exists(self.archive()))


if __name__ == '__main__':
    unittest.main()
