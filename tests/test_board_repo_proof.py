"""The board agrees with `nightlane verify`: a tick git proves anywhere in the repo is not red, one goal file run
twice (checkout + worktree) is one lane, and a lane's unproven ticks are one line, not one per tick."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
from nightlane import dashboard_data as dd  # noqa: E402
from _fsutil import _w, _wj  # noqa: E402


def iso(t):
    return dt.datetime.fromtimestamp(t).isoformat(timespec='seconds')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


class BoardRepoProof(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.now = time.time()
        repo = self.repo = os.path.join(self.tmp, 'repo'); os.makedirs(repo)
        git(repo, 'init', '-q', '-b', 'main'); git(repo, 'config', 'user.email', 't@t'); git(repo, 'config', 'user.name', 't')
        self.goal = os.path.join(repo, 'NIGHTLANE-g.md')
        _w(self.goal, '- [ ] U1 a\n- [ ] U2 b\n- [ ] U3 mail check\n- [ ] U4 live check\n')
        git(repo, 'add', '.'); git(repo, 'commit', '-qm', 'goal')
        # the work happened on another branch (a lane branch landed by cherry-pick keeps its own shas there)
        git(repo, 'checkout', '-qb', 'lane')
        _w(os.path.join(repo, 'x'), 'x\n'); git(repo, 'add', 'x'); git(repo, 'commit', '-qm', 'U1 x')
        self.s1 = git(repo, 'rev-parse', 'HEAD')
        _w(os.path.join(repo, 'y'), 'y\n'); git(repo, 'add', 'y'); git(repo, 'commit', '-qm', 'U2 y')
        self.s2 = git(repo, 'rev-parse', 'HEAD')
        git(repo, 'checkout', '-q', 'main')
        self.start = git(repo, 'rev-parse', 'HEAD')
        _w(self.goal, f'- [x] U1 a done: {self.s1[:8]}\n- [x] U2 b done: {self.s2[:8]}\n'
                      '- [x] U3 mail check (30 Nov, 10/10)\n- [x] U4 live check (ok)\n')
        self.prog = os.path.join(repo, 'NIGHTLANE-g-PROGRESS.md')
        _w(self.prog, '### x cycle 1 — U1\nResult: done.\n')

    def lane(self, name, started, repo=None):
        _wj(os.path.join(self.state, name + '.json'),
            {'status': 'finished', 'goal': self.goal, 'progress': self.prog, 'repo': repo or self.repo,
             'start_sha': self.start, 'start_units': 0, 'cycle': 1, 'max_cycles': 4, 'started': iso(started),
             'branch': 'lane',  # W145: the lane's own branch, as a real record names it; another branch proves nothing
             'finished_at': iso(self.now - 30), 'finished_reason': 'model reported DONE'})

    def test_ticks_proven_in_the_repo_are_not_red_and_the_rest_is_one_line(self):
        self.lane('L1', self.now - 600)
        m = dd.build(self.state, at=self.now)
        lane = m['lanes'][0]
        self.assertEqual(lane['claimed'], ['U3', 'U4'])  # U1, U2 are commits of the lane's own branch, just not this run's
        att = [a for a in m['attention'] if a['kind'] == 'unverified']
        self.assertEqual(len(att), 1)
        self.assertIn('U3, U4 are ticked without a commit', att[0]['message'])
        self.assertTrue(os.path.isfile(os.path.join(self.state, dd.VERIFY_CACHE)))
        self.assertEqual(dd.build(self.state, at=self.now)['lanes'][0]['claimed'], ['U3', 'U4'])  # from the cache

    def test_one_goal_run_in_checkout_and_worktree_is_one_lane(self):
        wt = os.path.join(self.tmp, 'wt')
        git(self.repo, 'worktree', 'add', '-q', wt, 'lane')
        os.makedirs(wt, exist_ok=True)
        self.lane('OLD', self.now - 900)
        goal, self.goal = self.goal, os.path.join(wt, 'NIGHTLANE-g.md')
        with open(goal) as f:
            _w(self.goal, f.read())
        self.lane('NEW', self.now - 300, repo=wt)
        m = dd.build(self.state, at=self.now)
        sup = {l['surface']: l['superseded'] for l in m['lanes']}
        self.assertEqual(sup, {'OLD': True, 'NEW': False})
        self.assertEqual({a['lane'] for a in m['attention'] if a['kind'] == 'unverified'}, {'NEW'})


if __name__ == '__main__':
    unittest.main()
