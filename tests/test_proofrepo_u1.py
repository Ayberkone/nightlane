"""W133 U1: a lane's proof is checked in the lane's own repo, never in the folder `nightlane status` runs from.

Each test builds two temp git repos: the lane's repo (with the done commits) and an unrelated repo used as cwd.
`nightlane status --all` must give the same numbers from either folder.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
from _fsutil import _rj, _w, _wj  # noqa: E402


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


class ProofRepo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.lane_repo = os.path.join(self.tmp, 'lane')
        new_repo(self.lane_repo)
        shas = []
        for n in (1, 2):
            _w(os.path.join(self.lane_repo, f'f{n}'), f'{n}\n')
            git(self.lane_repo, 'add', '.')
            git(self.lane_repo, 'commit', '-qm', f'feat: U{n} part {n}')
            shas.append(git(self.lane_repo, 'rev-parse', 'HEAD'))
        self.other = os.path.join(self.tmp, 'other')  # the unrelated repo the owner's tab sits in
        new_repo(self.other)
        # the landed copy of the goal: outside any git repo, like ~/.nightlane/state/landed/<repo>/
        arch = os.path.join(self.state, 'landed', 'lane')
        os.makedirs(arch)
        self.goal = os.path.join(arch, 'NIGHTLANE-g.md')
        _w(self.goal, f'# g\n\n- [x] U1 a done: {shas[0][:7]}\n- [x] U2 b done: {shas[1][:7]}\n')

    def env(self):
        return dict(os.environ, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_CONFIG='/dev/null', HOME=self.tmp,
                    NIGHTLANE_NO_NOTIFY='1')

    def lane(self, **kw):
        _wj(os.path.join(self.state, 'L1.json'),
            dict({'status': 'finished', 'goal': self.goal, 'cycle': 2, 'max_cycles': 9,
                  'finished_reason': 'model reported DONE'}, **kw))
        _w(os.path.join(self.state, 'L1.log'), 'x\n')

    def status(self, cwd):
        r = subprocess.run([sys.executable, '-m', 'nightlane.core', 'status', '--all'], cwd=cwd,
                           capture_output=True, text=True, env=dict(self.env(), PYTHONPATH=os.path.abspath(ROOT)))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def same_from_anywhere(self, want):
        here, there = self.status(self.lane_repo), self.status(self.other)
        self.assertIn(want, here)
        self.assertIn(want, there)
        self.assertNotIn('claimed', there)

    def test_worktree_still_there(self):
        self.lane(worktree=self.lane_repo, repo=self.lane_repo)
        self.same_from_anywhere('2/2 proven')

    def test_started_from_repo_without_worktree_key(self):
        self.lane(repo=self.lane_repo, launch={'cwd': self.lane_repo})
        self.same_from_anywhere('2/2 proven')

    def test_landed_repo_after_worktree_is_gone(self):
        gone = os.path.join(self.tmp, 'gone-worktree')
        self.lane(worktree=gone, repo=gone, launch={'cwd': gone},
                  landed={'into': 'main', 'sha': 'abc1234', 'repo': self.lane_repo})
        self.same_from_anywhere('2/2 proven')

    def test_no_repo_left_uses_the_count_saved_at_finish(self):
        gone = os.path.join(self.tmp, 'gone-worktree')
        self.lane(worktree=gone, repo=gone, units=[2, 0, 2], landed={'into': 'main', 'sha': 'abc1234'})
        self.same_from_anywhere('2/2 proven')

    def test_units_proof_and_save_units_ignore_the_cwd(self):
        from nightlane import core
        st = {'worktree': self.lane_repo, 'goal': self.goal}
        old = os.getcwd()
        try:
            os.chdir(self.other)
            self.assertEqual(core.units_proof(self.goal, st), (2, 0, 2))
            core.save_units(st)
            self.assertEqual(st['units'], [2, 0, 2])
            self.assertEqual(core.units_label(self.goal, st), '2/2 proven')
            self.assertIsNone(core.lane_repo({'worktree': os.path.join(self.tmp, 'nope')}, self.goal))
        finally:
            os.chdir(old)

    def test_record_landed_keeps_the_repo(self):
        from nightlane import core, land
        _wj(os.path.join(self.state, 'L2.json'), {'status': 'finished', 'goal': self.goal, 'branch': 'nightlane/x'})
        old = core.STATE_DIR
        try:
            core.STATE_DIR = self.state
            land.record_landed({'branch': 'nightlane/x', 'lane': 'L2'}, 'main', 'f' * 40, self.state, [],
                               self.lane_repo)
        finally:
            core.STATE_DIR = old
        st = _rj(os.path.join(self.state, 'L2.json'))
        self.assertEqual(st['landed']['repo'], os.path.abspath(self.lane_repo))
        self.assertEqual(core.lane_repo(st), git(self.lane_repo, 'rev-parse', '--show-toplevel'))


if __name__ == '__main__':
    unittest.main()
