"""W133 U3: `nightlane verify <goal>` and `nightlane accept` check a lane's goal in that lane's repo, never the folder
the command runs from; a goal outside any repo with no lane record still falls back to the cwd, but says so.

Each test builds two temp git repos: the lane's repo (with the done commits) and an unrelated repo used as cwd.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
from _fsutil import _w  # noqa: E402
from nightlane import core, settle, verify  # noqa: E402


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


def new_repo(path):
    os.makedirs(path)
    git(path, 'init', '-q')
    git(path, 'config', 'user.email', 't@t')
    git(path, 'config', 'user.name', 't')
    _w(os.path.join(path, 'a'), 'a\n')
    git(path, 'add', '.')
    git(path, 'commit', '-qm', 'base')
    return git(path, 'rev-parse', 'HEAD')


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = verify.cli(argv)
    return rc, out.getvalue(), err.getvalue()


class ProofRepoU3(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.lane_repo = os.path.join(self.tmp, 'lane')
        new_repo(self.lane_repo)
        self.shas = []
        for n in (1, 2):
            _w(os.path.join(self.lane_repo, f'f{n}'), f'{n}\n')
            git(self.lane_repo, 'add', '.')
            git(self.lane_repo, 'commit', '-qm', f'feat: U{n} part {n}')
            self.shas.append(git(self.lane_repo, 'rev-parse', 'HEAD'))
        self.other = os.path.join(self.tmp, 'other')  # the unrelated repo the owner's tab sits in
        new_repo(self.other)
        arch = os.path.join(self.tmp, 'archive', 'lane')  # the landed goal copy: outside any git repo
        os.makedirs(arch)
        self.goal = os.path.join(arch, 'NIGHTLANE-g.md')
        _w(self.goal, f'# g\n\n- [x] U1 a done: {self.shas[0][:7]}\n- [x] U2 b done: {self.shas[1][:7]}\n'
                      '- [ ] U3 c\n')
        state = os.path.join(self.tmp, 'state')
        os.makedirs(state)
        old = core.STATE_DIR
        core.STATE_DIR = state
        self.addCleanup(setattr, core, 'STATE_DIR', old)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.other)

    def landed_lane(self, sid='L1'):
        """A landed lane whose worktree is gone: only the landed record names its repo."""
        core.save({'status': 'finished', 'goal': self.goal, 'branch': 'nightlane/g',
                   'worktree': os.path.join(self.tmp, 'gone-worktree'),
                   'landed': {'into': 'main', 'sha': self.shas[1], 'repo': self.lane_repo}}, sid)

    def test_verify_checks_a_lane_goal_in_the_lane_repo(self):
        self.landed_lane()
        res = verify.audit(self.goal)
        self.assertEqual(os.path.realpath(res['repo']), os.path.realpath(self.lane_repo))
        self.assertEqual(res['summary']['verified'], 2)
        self.assertEqual(res['summary']['claimed'], 0)

    def test_verify_same_from_the_lane_repo(self):
        self.landed_lane()
        here = verify.audit(self.goal)['summary']
        os.chdir(self.lane_repo)
        self.assertEqual(verify.audit(self.goal)['summary'], here)

    def test_verify_cli_exit_0_from_an_unrelated_cwd(self):
        self.landed_lane()
        rc, out, err = run_cli([self.goal])
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn('the folder this ran from', out + err)

    def test_explicit_repo_still_wins(self):
        self.landed_lane()
        res = verify.audit(self.goal, self.other)
        self.assertEqual(os.path.realpath(res['repo']), os.path.realpath(self.other))

    def test_no_lane_outside_git_says_it_used_the_cwd(self):
        rc, out, err = run_cli([self.goal])
        said = [ln for ln in (out + err).splitlines() if 'the folder this ran from' in ln]
        self.assertEqual(len(said), 1, out + err)
        self.assertIn(os.path.basename(self.other), said[0])
        res = verify.audit(self.goal)
        self.assertEqual(res['repo_from'], 'cwd')

    def test_nowhere_to_check_names_both_folders(self):
        bare = os.path.join(self.tmp, 'bare')
        os.makedirs(bare)
        os.chdir(bare)
        rc, out, err = run_cli([self.goal])
        self.assertEqual(rc, 2)
        self.assertIn(os.path.dirname(self.goal), err)
        self.assertIn('the folder this ran from', err)
        self.assertIn('--repo', err)

    def test_json_names_where_it_checked(self):
        self.landed_lane()
        rc, out, _ = run_cli([self.goal, '--json'])
        self.assertEqual(json.loads(out)['repo_from'], 'lane')

    def worktree_lane(self, sid='W1'):
        """A lane run in a worktree of the lane repo (gone now) on the goal docs/GOAL.md."""
        wt = os.path.join(self.tmp, 'lane-wt')
        core.save({'status': 'finished', 'goal': os.path.join(wt, 'docs', 'GOAL.md'), 'branch': 'nightlane/g',
                   'worktree': wt, 'repo': self.lane_repo}, sid)

    def test_a_same_named_goal_in_another_repo_is_not_the_lanes(self):
        self.worktree_lane()
        goal = os.path.join(self.other, 'docs', 'GOAL.md')
        os.makedirs(os.path.dirname(goal))
        _w(goal, '# g\n\n- [ ] U1 a\n')
        self.assertIsNone(core.lane_for_goal(goal))
        self.assertEqual(verify.audit(goal)['repo_from'], 'goal')

    def test_the_goal_copy_in_the_lane_repo_is_the_lanes(self):
        self.worktree_lane()
        goal = os.path.join(self.lane_repo, 'docs', 'GOAL.md')
        os.makedirs(os.path.dirname(goal))
        _w(goal, '# g\n\n- [ ] U1 a\n')
        st = core.lane_for_goal(goal)
        self.assertIsNotNone(st)
        self.assertEqual(st['branch'], 'nightlane/g')

    def test_goal_in_its_own_repo_needs_no_note(self):
        goal = os.path.join(self.lane_repo, 'NIGHTLANE-own.md')
        _w(goal, '# g\n\n- [ ] U1 a\n')
        rc, out, err = run_cli([goal])
        self.assertNotIn('the folder this ran from', out + err)
        self.assertEqual(verify.audit(goal)['repo_from'], 'goal')

    def test_accept_finds_the_sha_in_the_lane_repo(self):
        self.landed_lane()
        _w(os.path.join(self.lane_repo, 'f3'), '3\n')
        git(self.lane_repo, 'add', '.')
        git(self.lane_repo, 'commit', '-qm', 'feat: U3 part 3')
        sha = git(self.lane_repo, 'rev-parse', 'HEAD')
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = settle.accept(self.goal, 'U3', sha[:7])
        self.assertEqual(rc, 0, out.getvalue() + err.getvalue())
        self.assertIn('VERIFIED', out.getvalue())

    def test_accept_outside_git_without_lane_says_where(self):
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            settle.accept(self.goal, 'U3', self.shas[0][:7])
        said = [ln for ln in err.getvalue().splitlines() if 'the folder this ran from' in ln]
        self.assertEqual(len(said), 1, err.getvalue())


if __name__ == '__main__':
    unittest.main()
