"""W145 R1: `nightlane land` keeps the proof at landing per state record. A branch can have more than one record
(a second goal run on the same branch): each record keeps the ticks proven for ITS goal, never another record's
list. Before, the first record's list was written to every record of the branch: the other goal's CLAIMED `U1`
became VERIFIED "proven when the lane landed" and its real proofs dropped to CLAIMED once the branch was deleted."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
sys.path.insert(0, ROOT)
from nightlane import core  # noqa: E402
from nightlane import dashboard_data as dd  # noqa: E402
from nightlane import land  # noqa: E402
from nightlane import report  # noqa: E402
from nightlane import verify  # noqa: E402
from _fsutil import _rj, _w, _wj  # noqa: E402

NOW = 1796290000  # a fixed "now": no test here reads the clock
GIT_ENV = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t',
           'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'NIGHTLANE_LANG': 'en'}


def iso(t):
    return dt.datetime.fromtimestamp(t).isoformat(timespec='seconds')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True,
                          env=dict(os.environ, **GIT_ENV)).stdout.strip()


def commit(repo, name, subject):
    _w(os.path.join(repo, name), name + '\n')
    git(repo, 'add', name)
    git(repo, 'commit', '-qm', subject)
    return git(repo, 'rev-parse', 'HEAD')


class TwoGoalsOnOneBranch(unittest.TestCase):
    """Branch nightlane/x ran two goals, so it has two records. Goal a: U1 and U2, both proven. Goal b: U1 ticked
    with a sha of another branch (CLAIMED) and U4 proven. Then the branch lands squashed and is deleted."""

    def setUp(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        self.tmp = os.path.realpath(base)
        self.state = os.path.join(self.tmp, 'state')
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        old_env = {k: os.environ.get(k) for k in GIT_ENV}
        os.environ.update(GIT_ENV)
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in old_env.items()])
        old_state = core.STATE_DIR
        core.STATE_DIR = self.state
        self.addCleanup(setattr, core, 'STATE_DIR', old_state)
        git(self.repo, 'init', '-q', '-b', 'main')
        start = commit(self.repo, 'README', 'first')
        git(self.repo, 'checkout', '-qb', 'other')
        stray = commit(self.repo, 'stray', 'something on another branch')
        git(self.repo, 'checkout', '-qb', 'nightlane/x', 'main')
        u1 = commit(self.repo, 'u1', 'feat: U1 the first thing')
        u2 = commit(self.repo, 'u2', 'feat: U2 the second thing')
        u4 = commit(self.repo, 'u4', 'feat: U4 the fourth thing')
        head = git(self.repo, 'rev-parse', 'HEAD')
        arch = os.path.join(self.state, 'landed', 'repo')
        os.makedirs(arch)
        self.goals = {'A': os.path.join(arch, 'NIGHTLANE-a.md'), 'B': os.path.join(arch, 'NIGHTLANE-b.md')}
        _w(self.goals['A'], f'# a\n\n- [x] U1 thing 1 done: {u1[:8]}\n- [x] U2 thing 2 done: {u2[:8]}\n')
        _w(self.goals['B'], f'# b\n\n- [x] U1 other thing done: {stray[:8]}\n- [x] U4 thing 4 done: {u4[:8]}\n')
        for sid, goal in self.goals.items():
            prog = goal[:-3] + '-PROGRESS.md'
            _w(prog, f'### {iso(NOW - 100)} cycle 1 — U1\nResult: did things.\n')
            _wj(os.path.join(self.state, sid + '.json'),
                {'status': 'finished', 'goal': goal, 'progress': prog, 'repo': self.repo, 'branch': 'nightlane/x',
                 'start_sha': start, 'head_sha': head, 'start_units': 0, 'cycle': 1, 'max_cycles': 4,
                 'started': iso(NOW - 3600), 'heartbeat': NOW - 5, 'finished_at': iso(NOW - 60),
                 'finished_reason': 'model reported DONE'})
        self.lane = {'branch': 'nightlane/x', 'lane': 'A', 'goal': self.goals['A']}

    def land(self):
        proven = land.proof_at_landing(self.lane)
        git(self.repo, 'checkout', '-q', 'main')
        git(self.repo, 'merge', '-q', '--squash', 'nightlane/x')
        git(self.repo, 'commit', '-qm', 'the lane, squashed')
        git(self.repo, 'branch', '-qD', 'nightlane/x')
        git(self.repo, 'reflog', 'expire', '--expire=now', '--all')
        git(self.repo, 'gc', '-q', '--prune=now')
        land.record_landed(self.lane, 'main', git(self.repo, 'rev-parse', 'HEAD'), self.state, [], self.repo, proven)
        return proven

    def answers(self, sid):
        """{screen: {unit: VERIFIED/CLAIMED}} for one record: verify, the report and the board."""
        st = _rj(os.path.join(self.state, sid + '.json'))
        goal = self.goals[sid]
        out = {'verify': {r['id']: r['status'] for r in verify.audit(goal, core.lane_repo(st, goal), st=st)['units']}}
        r = report.lane_report(sid, dict(st), self.state)
        out['report'] = {u['id']: u['status'] for u in r['claimed']['units']}
        lane = [x for x in dd.build(self.state, at=NOW)['lanes'] if x['goal'] == goal or x.get('id') == sid]
        if lane:
            out['board'] = {u['id']: u['status'] for u in lane[0]['run_units']}
        proven, claimed, total = core.units_proof(goal, st)
        want = out['verify']
        self.assertEqual((proven, claimed, total), (sum(v == 'VERIFIED' for v in want.values()),
                                                    sum(v == 'CLAIMED' for v in want.values()), len(want)), sid)
        return out

    def test_each_record_is_asked_for_its_own_goal(self):
        self.assertEqual(self.land(), {'A': ['U1', 'U2'], 'B': ['U4']})
        self.assertEqual(_rj(os.path.join(self.state, 'A.json'))['landed']['proven'], ['U1', 'U2'])
        self.assertEqual(_rj(os.path.join(self.state, 'B.json'))['landed']['proven'], ['U4'])

    def test_the_other_goals_claimed_tick_stays_claimed_and_its_proof_stays_proven(self):
        self.land()
        for screen, got in self.answers('B').items():
            self.assertEqual(got, {'U1': 'CLAIMED', 'U4': 'VERIFIED'}, screen)
        for screen, got in self.answers('A').items():
            self.assertEqual(got, {'U1': 'VERIFIED', 'U2': 'VERIFIED'}, screen)

    def test_a_record_that_could_not_be_asked_gets_no_list_of_another(self):
        os.remove(self.goals['B'])
        self.assertEqual(self.land(), {'A': ['U1', 'U2']})
        self.assertNotIn('proven', _rj(os.path.join(self.state, 'B.json'))['landed'])
        self.assertEqual(_rj(os.path.join(self.state, 'A.json'))['landed']['proven'], ['U1', 'U2'])


if __name__ == '__main__':
    unittest.main()
