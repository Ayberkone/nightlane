"""W133 U4 review: every place that decides a lane's proof asks git in the lane's own repo, and every screen gives the
same numbers from an unrelated folder as from the lane's repo.

1. A source scan: each call of verify's audit / find_repo / repo_source outside verify.py is one of the reviewed
   sites below (each justified in the lane's PROGRESS file). A new call site fails here until it is reviewed.
2. One landed lane (worktree gone, only `landed.repo` names its repo; 2 ticks proven, 1 fake sha): `status --all`,
   `nightlane verify --json`, the report and the board say 2 proven · 1 claimed, from the lane repo and from an
   unrelated repo alike.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
sys.path.insert(0, ROOT)
from _fsutil import _w, _wj  # noqa: E402
from nightlane import dashboard_data, report  # noqa: E402

PROOF_CALLS = {'audit', 'find_repo', 'repo_source'}
# (module, top-level function) → why it is not a cwd guess. Keep in step with the W133 U4 PROGRESS entry.
REVIEWED = {
    ('core', 'units_proof'): 'core.lane_repo(st, goal): worktree → repo → launch.cwd → landed.repo → goal repo',
    ('report', 'repo_proven'): 'same lane_repo; the board, inbox page, report and hand-off all call it',
    ('settle', 'accept'): 'verify.repo_source: --repo, the lane record, the goal repo; a cwd fallback is said',
    ('mcp_server', 'tool_verify'): 'audit → repo_source, the same order as `nightlane verify`',
    ('land', 'proof_at_landing'): 'W145: core.lane_repo(st, goal) of the lane being landed, before its worktree goes',
    ('gha', 'main'): 'the CI checkout (GITHUB_WORKSPACE) is the repo under test by definition',
}


def proof_call_sites():
    pkg = os.path.join(ROOT, 'nightlane')
    found = set()
    for name in sorted(os.listdir(pkg)):
        if not name.endswith('.py') or name == 'verify.py':
            continue
        with open(os.path.join(pkg, name), encoding='utf-8') as fh:
            tree = ast.parse(fh.read())
        for top in tree.body:
            for node in ast.walk(top):
                if not isinstance(node, ast.Call):
                    continue
                f = node.func
                called = f.attr if isinstance(f, ast.Attribute) else getattr(f, 'id', None)
                via_verify = isinstance(f, ast.Attribute) and getattr(f.value, 'id', None) == 'verify'
                if called in PROOF_CALLS and (via_verify or called != 'audit'):
                    found.add((name[:-3], getattr(top, 'name', '<module>')))
    return found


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


class ReviewedSites(unittest.TestCase):
    def test_every_proof_call_site_is_reviewed(self):
        new = proof_call_sites() - set(REVIEWED)
        self.assertEqual(new, set(), 'a new place decides proof: resolve the lane repo (core.lane_repo / '
                                     'verify.repo_source), then add it to REVIEWED with the reason')

    def test_the_reviewed_sites_still_exist(self):
        self.assertEqual(set(REVIEWED) - proof_call_sites(), set())

    def test_no_proof_site_reads_the_cwd_itself(self):
        from nightlane import core, report as rep
        import inspect
        for fn in (core.units_proof, core.lane_repo, rep.repo_proven):
            self.assertNotIn('getcwd', inspect.getsource(fn), fn.__name__)


class EveryScreenAgrees(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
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
        arch = os.path.join(self.state, 'landed', 'lane')  # the landed goal copy: outside any git repo
        os.makedirs(arch)
        self.goal = os.path.join(arch, 'NIGHTLANE-g.md')
        _w(self.goal, f'# g\n\n- [x] U1 a done: {shas[0][:7]}\n- [x] U2 b done: {shas[1][:7]}\n'
                      f'- [x] U3 c done: deadbee\n')
        gone = os.path.join(self.tmp, 'gone-worktree')
        self.st = {'status': 'finished', 'goal': self.goal, 'cycle': 3, 'max_cycles': 9, 'start_units': 0,
                   'finished_reason': 'model reported DONE', 'branch': 'nightlane/g', 'start_sha': self.start,
                   'finished_at': '2027-01-15T08:00:00', 'worktree': gone, 'repo': gone, 'launch': {'cwd': gone},
                   'landed': {'into': 'main', 'sha': 'abc1234', 'repo': self.lane_repo}}
        _wj(os.path.join(self.state, 'L1.json'), self.st)
        _w(os.path.join(self.state, 'L1.log'), 'x\n')
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)

    def run_cli(self, cwd, *args):
        env = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_CONFIG='/dev/null', HOME=self.tmp,
                   NIGHTLANE_NO_NOTIFY='1', PYTHONPATH=os.path.abspath(ROOT))
        r = subprocess.run([sys.executable, '-m', 'nightlane', *args], cwd=cwd, capture_output=True, text=True,
                           env=env)
        return r.stdout

    def screens(self, cwd):
        os.chdir(cwd)
        status = [ln for ln in self.run_cli(cwd, 'status', '--all').splitlines() if 'NIGHTLANE-g.md' in ln]
        v = json.loads(self.run_cli(cwd, 'verify', self.goal, '--json'))
        r = report.lane_report('L1', dict(self.st))
        board = dashboard_data.repo_proven(dict(self.st), ['U1', 'U2', 'U3'])
        return {'status': ' '.join(status[0].split()[1:6]) if status else None,
                'verify': (v['summary']['verified'], v['summary']['claimed'], v.get('repo_from')),
                'report': sorted(r['verified']['units']), 'board': sorted(board)}

    def test_same_numbers_from_the_lane_repo_and_an_unrelated_repo(self):
        want = {'status': '2/3 proven · 1 claimed', 'verify': (2, 1, 'lane'),
                'report': ['U1', 'U2'], 'board': ['U1', 'U2']}
        self.assertEqual(self.screens(self.other), want)
        self.assertEqual(self.screens(self.lane_repo), want)


if __name__ == '__main__':
    unittest.main()
