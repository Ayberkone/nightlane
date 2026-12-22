"""After a green land, `land` removes the lane's worktree and deletes its branch (`git branch -d`, never
`-D`) when the worktree holds nothing but the archived goal/progress files; otherwise it keeps both and names what is
there. `--keep` skips the cleanup. The lane's state record says "landed into <base> at <sha>" in `status --all` and
the report."""
import io, os, subprocess, sys, unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
import test_land_merge as u1  # noqa: E402
from nightlane import core, report  # noqa: E402

git, write = u1.git, u1.write


class LandCleanup(u1.LandCase):
    def lane_with_progress(self, name='demo'):
        wt = self.lane(name)
        write(os.path.join(wt, f'NIGHTLANE-{name}-PROGRESS.md'), f'# progress {name}\n')  # never committed
        return wt

    def branches(self):
        return git(self.repo, 'branch', '--list', '--format=%(refname:short)').splitlines()

    def test_clean_worktree_removed_and_branch_deleted(self):
        wt = self.lane_with_progress()
        rc, out = self.land('demo')
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(wt), out)
        self.assertNotIn('nightlane/demo', self.branches())
        self.assertNotIn(wt, git(self.repo, 'worktree', 'list'))
        self.assertIn(f'removed the worktree {wt} and the branch nightlane/demo', out)
        # the progress file was archived before the worktree went
        self.assertTrue(os.path.isfile(os.path.join(self.state, 'landed', 'repo', 'NIGHTLANE-demo-PROGRESS.md')))

    def test_base_not_checked_out_branch_still_deleted(self):
        git(self.repo, 'switch', '-q', '-c', 'other')
        wt = self.lane_with_progress()
        rc, out = self.land('demo')
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(wt), out)
        self.assertNotIn('nightlane/demo', self.branches())

    def test_untracked_file_keeps_worktree_and_branch(self):
        wt = self.lane_with_progress()
        write(os.path.join(wt, '.claude', 'settings.json'), '{}\n')
        rc, out = self.land('demo')
        self.assertEqual(rc, 0, out)
        self.assertTrue(os.path.isfile(os.path.join(wt, '.claude', 'settings.json')))
        self.assertIn('nightlane/demo', self.branches())
        self.assertIn(f'kept {wt}: untracked .claude/settings.json', out)

    def test_uncommitted_change_keeps_worktree(self):
        wt = self.lane_with_progress()
        write(os.path.join(wt, 'demo.txt'), 'more work\n')
        rc, out = self.land('demo')
        self.assertEqual(rc, 0, out)
        self.assertTrue(os.path.isdir(wt))
        self.assertIn('nightlane/demo', self.branches())
        self.assertIn('changed demo.txt', out)

    def test_keep_flag_skips_cleanup(self):
        wt = self.lane_with_progress()
        rc, out = self.land('demo', '--keep')
        self.assertEqual(rc, 0, out)
        self.assertTrue(os.path.isdir(wt))
        self.assertIn('nightlane/demo', self.branches())

    def test_red_check_removes_nothing(self):
        wt = self.lane('demo', fail=True)
        rc, out = self.land('demo')
        self.assertEqual(rc, 1, out)
        self.assertTrue(os.path.isdir(wt))
        self.assertIn('nightlane/demo', self.branches())

    def test_branch_without_worktree_is_deleted(self):
        wt = self.lane('demo')
        git(self.repo, 'worktree', 'remove', '--force', wt)
        rc, out = self.land('demo')
        self.assertEqual(rc, 0, out)
        self.assertNotIn('nightlane/demo', self.branches())

    def test_dry_run_says_it_would_clean_up(self):
        wt = self.lane_with_progress()
        rc, out = self.land('demo', '--dry-run')
        self.assertEqual(rc, 0, out)
        self.assertIn(f'remove the worktree {wt}', out)
        self.assertTrue(os.path.isdir(wt))

    def test_state_record_says_landed_in_status_all_and_report(self):
        wt = self.lane_with_progress()
        goal = os.path.join(wt, 'NIGHTLANE-demo.md')
        core.save({'status': 'finished', 'goal': goal, 'progress': goal[:-3] + '-PROGRESS.md', 'repo': wt,
                   'branch': 'nightlane/demo', 'worktree': wt, 'cycle': 2, 'max_cycles': 5,
                   'finished_reason': 'model reported DONE'}, 'lane-9')
        rc, out = self.land('demo')
        self.assertEqual(rc, 0, out)
        sha = git(self.repo, 'rev-parse', '--short=7', 'base')
        st = core.load('lane-9')
        self.assertEqual(st['landed']['into'], 'base')
        self.assertTrue(st['landed']['sha'].startswith(sha))
        # the goal now points at the archived copy, so the report can still count its units
        self.assertTrue(os.path.isfile(st['goal']), st['goal'])
        env = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_NO_NOTIFY='1')
        r = subprocess.run([sys.executable, '-m', 'nightlane', 'status', '--all'], capture_output=True, text=True,
                           env=env, cwd=os.path.join(HERE, '..'))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f'landed into base at {sha}', r.stdout)
        text = report.render(report.build(self.state), 'en', width=200)
        self.assertIn(f'landed into base at {sha}', text)
        tr = report.render(report.build(self.state), 'tr', width=200)
        self.assertIn(sha, tr)


if __name__ == '__main__':
    unittest.main()
