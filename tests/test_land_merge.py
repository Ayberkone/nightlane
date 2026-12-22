"""`nightlane land <lane> [--into <base>] [--dry-run]` merges a finished lane branch into its base in a
temporary worktree, runs the goal's Verify-all there, and moves the base only when that passes."""
import io, os, shutil, subprocess, sys, tempfile, unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
from nightlane import core, land  # noqa: E402


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


GOAL = """# goal
Verify-all: `python3 check.py`
Base: {base}

- [ ] U1 a
"""


class LandCase(unittest.TestCase):
    """Temp repo + helpers, no tests (later land tests subclass it)."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        p = mock.patch.object(core, 'STATE_DIR', self.state)
        p.start()
        self.addCleanup(p.stop)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q', '-b', 'base')
        for k, v in (('user.email', 't@example.invalid'), ('user.name', 'T'), ('commit.gpgsign', 'false')):
            git(self.repo, 'config', k, v)
        write(os.path.join(self.repo, 'check.py'), 'import sys\nsys.exit(0)\n')
        write(os.path.join(self.repo, 'README'), 'x\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'first')

    def lane(self, name='demo', fail=False, base='base', goal=True):
        """A lane worktree on nightlane/<name> made from `base`, with one unit commit."""
        wt = os.path.join(self.tmp, 'wt-' + name)
        git(self.repo, 'worktree', 'add', '-q', '-b', 'nightlane/' + name, wt, base)
        if goal:
            write(os.path.join(wt, f'NIGHTLANE-{name}.md'), GOAL.format(base=base))
        write(os.path.join(wt, f'{name}.txt'), 'work\n')
        if fail:
            write(os.path.join(wt, 'check.py'), 'import sys\nprint("FAIL: test_thing broke")\nsys.exit(1)\n')
        git(wt, 'add', '-A')
        git(wt, 'commit', '-qm', f'feat: U1 {name} thing')
        return wt

    def land(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = land.cli(list(argv) + ['--repo', self.repo])
        return rc, out.getvalue() + err.getvalue()

    def sha(self, ref, cwd=None):
        return git(cwd or self.repo, 'rev-parse', ref)

    def temp_worktrees(self):
        rows = git(self.repo, 'worktree', 'list', '--porcelain').splitlines()
        return [r[len('worktree '):] for r in rows if r.startswith('worktree ') and 'nightlane-land-' in r]


class Land(LandCase):
    # --- green ----------------------------------------------------------------------------------------------------
    def test_green_moves_checked_out_base_with_one_merge_commit(self):
        self.lane()
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 0, out)
        new = self.sha('base')
        self.assertNotEqual(new, old)
        parents = git(self.repo, 'rev-list', '--parents', '-n', '1', 'base').split()
        self.assertEqual(parents[1], old)
        self.assertEqual(git(self.repo, 'log', '-1', '--format=%s', parents[2]), 'feat: U1 demo thing')
        self.assertEqual(git(self.repo, 'log', '-1', '--format=%s', 'base'), 'Merge nightlane/demo: U1 demo thing')
        self.assertTrue(os.path.exists(os.path.join(self.repo, 'demo.txt')))  # the checkout moved too
        self.assertIn('landed nightlane/demo into base', out)
        self.assertEqual(self.temp_worktrees(), [])
        self.assertNotIn('nightlane-land', git(self.repo, 'branch', '--list'))

    def test_base_not_checked_out_uses_update_ref(self):
        git(self.repo, 'switch', '-q', '-c', 'other')
        self.lane()
        old = self.sha('base')
        rc, out = self.land('demo')  # a short branch name works too
        self.assertEqual(rc, 0, out)
        self.assertEqual(git(self.repo, 'rev-parse', 'base^1'), old)
        self.assertEqual(git(self.repo, 'symbolic-ref', '--short', 'HEAD'), 'other')
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'demo.txt')))

    def test_goal_file_and_lane_id_name_the_lane(self):
        wt = self.lane()
        goal = os.path.join(wt, 'NIGHTLANE-demo.md')
        core.save({'status': 'finished', 'goal': goal, 'repo': wt, 'branch': 'nightlane/demo'}, 'lane-7')
        rc, out = self.land('lane-7', '--dry-run')
        self.assertEqual(rc, 0, out)
        self.assertIn('nightlane/demo', out)
        rc, out = self.land(goal, '--dry-run')
        self.assertEqual(rc, 0, out)
        self.assertIn('nightlane/demo', out)

    def test_base_from_worktree_origin_when_no_base_line(self):
        git(self.repo, 'branch', 'dev')
        self.lane(base='dev', goal=False)
        rc, out = self.land('nightlane/demo', '--dry-run')
        self.assertEqual(rc, 0, out)
        self.assertIn('into dev', out)

    def test_no_base_anywhere_says_how_to_pass_it(self):
        wt = os.path.join(self.tmp, 'wt-x')
        git(self.repo, 'worktree', 'add', '-q', '-b', 'nightlane/x', wt, 'HEAD')
        write(os.path.join(wt, 'x.txt'), 'x\n')
        git(wt, 'add', '-A')
        git(wt, 'commit', '-qm', 'feat: U1 x')
        rc, out = self.land('nightlane/x')
        self.assertEqual(rc, 2, out)
        self.assertIn('--into', out)

    def test_dry_run_changes_nothing(self):
        self.lane()
        old = self.sha('base')
        rc, out = self.land('nightlane/demo', '--dry-run')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.sha('base'), old)
        self.assertIn('python3 check.py', out)
        self.assertEqual(self.temp_worktrees(), [])

    # --- red / refusals -------------------------------------------------------------------------------------------
    def test_red_keeps_base_and_temp_worktree(self):
        self.lane(fail=True)
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.sha('base'), old)
        self.assertIn('FAIL: test_thing broke', out)
        kept = self.temp_worktrees()
        self.assertEqual(len(kept), 1)
        self.assertIn(kept[0], out)

    def test_running_lane_refused(self):
        wt = self.lane()
        core.save({'status': 'running', 'goal': os.path.join(wt, 'NIGHTLANE-demo.md'), 'repo': wt,
                   'branch': 'nightlane/demo', 'cycle': 2}, 'tab-3')
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 2, out)
        self.assertIn('NIGHTLANE_LANE=tab-3 nightlane stop', out)
        self.assertEqual(self.sha('base'), old)

    def test_dirty_base_checkout_stops_nothing_moved(self):
        wt = self.lane()  # only a change to a file the merge touches stops the land
        write(os.path.join(wt, 'README'), 'lane\n')
        git(wt, 'commit', '-qam', 'feat: U2 readme')
        write(os.path.join(self.repo, 'README'), 'changed\n')
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.sha('base'), old)
        self.assertIn('uncommitted changes', out)
        self.assertIn(self.repo, out)

    def test_no_verify_all_only_merges(self):
        wt = self.lane()
        write(os.path.join(wt, 'NIGHTLANE-demo.md'), '# goal\nBase: base\n- [ ] U1 a\n')
        git(wt, 'commit', '-qam', 'goal without verify')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 0, out)
        self.assertIn('no Verify-all', out)

    def test_nothing_to_land(self):
        git(self.repo, 'branch', 'nightlane/empty')
        rc, out = self.land('nightlane/empty', '--into', 'base')
        self.assertEqual(rc, 0, out)
        self.assertIn('nothing to land', out)

    def test_run_worktree_records_its_base(self):
        from nightlane import worktree
        goal = os.path.join(self.repo, 'NIGHTLANE-wt.md')
        write(goal, '# g\n- [ ] U1 a\n')
        with mock.patch.object(worktree, 'state_dir', lambda: self.state):
            res = worktree.ensure(goal, self.repo)
        self.assertNotIn('error', res)
        self.assertEqual(land.created_from(self.repo, 'nightlane/wt'), 'base')

    def test_a_base_that_is_another_lane_branch_is_refused(self):
        # the main checkout sat on a lane branch when this lane started: git says it was made from that lane
        git(self.repo, 'branch', 'nightlane/other', 'base')
        git(self.repo, 'branch', 'nightlane/mine', 'nightlane/other')  # reflog: Created from nightlane/other
        git(self.repo, 'checkout', '-q', 'nightlane/mine')
        write(os.path.join(self.repo, 'm.txt'), 'm\n')
        git(self.repo, 'add', 'm.txt')
        git(self.repo, 'commit', '-qm', 'mine')
        git(self.repo, 'checkout', '-q', 'base')
        other = git(self.repo, 'rev-parse', 'nightlane/other')
        rc, out = self.land('nightlane/mine')
        self.assertEqual(rc, 2, out)
        self.assertIn("another lane's branch", out)
        self.assertIn('--into', out)
        self.assertEqual(git(self.repo, 'rev-parse', 'nightlane/other'), other)  # nothing moved
        rc, out = self.land('nightlane/mine', '--into', 'base')
        self.assertEqual(rc, 0, out)

    def test_cli_dispatches_land(self):
        from nightlane import cli
        self.assertIn('land', cli.PUBLIC)
        self.assertIn('land', cli.DISPATCHED)


if __name__ == '__main__':
    unittest.main()
