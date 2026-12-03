"""W133 U2: the board / inbox page data, `nightlane report` and the hand-off check a lane's proof in the lane's own
repo through one helper (report.repo_proven), never in the folder the command runs from.

Each test builds two temp git repos: the lane's repo (with the done commits) and an unrelated repo used as cwd.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import inspect
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
from _fsutil import _w  # noqa: E402
from nightlane import dashboard_data, handoff, report  # noqa: E402

AT = 1_800_000_000.0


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


class ProofRepoU2(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.lane_repo = os.path.join(self.tmp, 'lane')
        self.start = new_repo(self.lane_repo)
        shas = []
        for n in (1, 2):
            _w(os.path.join(self.lane_repo, f'f{n}'), f'{n}\n')
            git(self.lane_repo, 'add', '.')
            git(self.lane_repo, 'commit', '-qm', f'feat: U{n} part {n}')
            shas.append(git(self.lane_repo, 'rev-parse', 'HEAD'))
        self.other = os.path.join(self.tmp, 'other')  # the unrelated repo the owner's tab sits in
        new_repo(self.other)
        arch = os.path.join(self.tmp, 'state', 'landed', 'lane')  # the landed goal copy: outside any git repo
        os.makedirs(arch)
        self.goal = os.path.join(arch, 'NIGHTLANE-g.md')
        _w(self.goal, f'# g\n\n- [x] U1 a done: {shas[0][:7]}\n- [x] U2 b done: {shas[1][:7]}\n')
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.other)

    def st(self, **kw):
        """A landed lane whose worktree is gone: only the landed record names its repo."""
        return dict({'status': 'finished', 'goal': self.goal, 'cycle': 2, 'start_units': 0,
                     'finished_reason': 'model reported DONE', 'branch': 'nightlane/g',
                     'finished_at': '2027-01-15T08:00:00', 'start_sha': self.start,
                     'landed': {'into': 'main', 'repo': self.lane_repo}}, **kw)

    def test_board_proof_from_an_unrelated_cwd(self):
        self.assertEqual(dashboard_data.repo_proven(self.st(), ['U1', 'U2']), {'U1', 'U2'})

    def test_board_lane_has_nothing_claimed(self):
        lane = dashboard_data.build_lane(os.path.join(self.tmp, 'state'), 'L1', self.st(), AT, AT, {}, {})
        self.assertEqual(lane['claimed'], [])

    def test_report_says_verified_not_claimed(self):
        r = report.lane_report('L1', self.st())
        self.assertEqual(r['claimed']['unproven'], [])
        self.assertEqual(sorted(r['verified']['units']), ['U1', 'U2'])
        self.assertTrue(r['verified']['git'])
        self.assertEqual([u['status'] for u in r['claimed']['units']], ['VERIFIED', 'VERIFIED'])
        self.assertTrue(all(u['missing'] is None for u in r['claimed']['units']))
        self.assertNotEqual(r['verdict'], 'doneunproven')

    def test_report_same_from_the_lane_repo(self):
        here = report.lane_report('L1', self.st())
        os.chdir(self.lane_repo)
        there = report.lane_report('L1', self.st())
        self.assertEqual(here['verified']['units'], there['verified']['units'])
        self.assertEqual(here['claimed']['unproven'], there['claimed']['unproven'])

    def test_handoff_line_says_proven_by_git(self):
        text = handoff.block('L1', self.st())
        self.assertIn('2 of 2 units ticked this run proven by git', text)
        self.assertNotIn('not checked against git', text)

    def test_unrelated_repo_proves_nothing(self):
        """The resolver never falls back to the cwd: a lane with no repo left proves nothing here."""
        st = self.st(landed={'into': 'main'})
        self.assertEqual(dashboard_data.repo_proven(st, ['U1', 'U2']), set())
        self.assertEqual(report.lane_report('L1', st)['verified']['units'], [])

    def test_one_helper(self):
        src = inspect.getsource(dashboard_data.repo_proven)
        self.assertIn('report.repo_proven', src)
        self.assertNotIn('audit(', src)


if __name__ == '__main__':
    unittest.main()
