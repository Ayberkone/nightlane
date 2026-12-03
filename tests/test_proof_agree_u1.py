"""W145: every screen gives the same proof answer for the same tick. One lane with six ticks (a sha on the branch,
a sha on another branch, no sha but a matching commit subject, an empty commit, one sha used for two units) is
shown five ways: `status --all`, the morning report, the board's unit rows, `verify` and the hand-off. Each must
say VERIFIED or CLAIMED for the same units. The strict answer wins: a sha the lane's own branch does not hold is
CLAIMED everywhere."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
sys.path.insert(0, ROOT)
from nightlane import dashboard_data as dd  # noqa: E402
from nightlane import handoff  # noqa: E402
from nightlane import report  # noqa: E402
from nightlane import verify  # noqa: E402
from _fsutil import _w, _wj  # noqa: E402

NOW = 1796290000  # a fixed "now": no test here reads the clock
WANT = {'U1': 'VERIFIED',  # done: <sha>, a commit of this lane
        'U2': 'CLAIMED',   # done: <sha>, but the commit is on another branch
        'U3': 'VERIFIED',  # no sha; exactly one commit of this lane starts with `feat: U3`
        'U4': 'VERIFIED',  # done: <sha> of an empty commit (flagged by verify, still a commit of this lane)
        'U5': 'VERIFIED',  # U5 and U6 name the same commit (flagged by verify)
        'U6': 'VERIFIED'}
N_OK = sum(v == 'VERIFIED' for v in WANT.values())
GIT_ENV = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t',
           'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'NIGHTLANE_LANG': 'en'}


def iso(t):
    return dt.datetime.fromtimestamp(t).isoformat(timespec='seconds')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True,
                          env=dict(os.environ, **GIT_ENV)).stdout.strip()


def commit(repo, name, subject):
    if name:
        _w(os.path.join(repo, name), name + '\n')
        git(repo, 'add', name)
    git(repo, 'commit', '-qm', subject, *(() if name else ('--allow-empty',)))
    return git(repo, 'rev-parse', 'HEAD')


class Table:
    """The lane and its five screens. tracked: the goal file is in git (committed before the lane started)."""
    tracked = False

    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.mkdtemp()
        cls.tmp = os.path.realpath(cls.base)
        cls.state = os.path.join(cls.tmp, 'state')
        cls.repo = os.path.join(cls.tmp, 'repo')
        os.makedirs(cls.state)
        os.makedirs(cls.repo)
        git(cls.repo, 'init', '-q', '-b', 'main')
        commit(cls.repo, 'README', 'first')
        cls.goal = os.path.join(cls.repo, 'NIGHTLANE-agree.md')
        open_units = [f'- [ ] U{i} thing {i}' for i in range(1, 8)]
        _w(cls.goal, '# agree\n\n' + '\n'.join(open_units) + '\n')
        if cls.tracked:
            git(cls.repo, 'add', 'NIGHTLANE-agree.md')
            git(cls.repo, 'commit', '-qm', 'goal: agree')
        git(cls.repo, 'checkout', '-qb', 'side')
        other = commit(cls.repo, 'side', 'side work')
        git(cls.repo, 'checkout', '-q', 'main')
        start = git(cls.repo, 'rev-parse', 'HEAD')
        u1 = commit(cls.repo, 'u1', 'feat: U1 the first thing')
        commit(cls.repo, 'u3', 'feat: U3 the third thing')
        u4 = commit(cls.repo, None, 'feat: U4 nothing at all')
        u5 = commit(cls.repo, 'u5', 'feat: U5 and U6 in one commit')
        ticks = [f'- [x] U1 thing 1 done: {u1[:8]}', f'- [x] U2 thing 2 done: {other[:8]}', '- [x] U3 thing 3',
                 f'- [x] U4 thing 4 done: {u4[:8]}', f'- [x] U5 thing 5 done: {u5[:8]}',
                 f'- [x] U6 thing 6 done: {u5[:8]}', '- [ ] U7 thing 7']
        _w(cls.goal, '# agree\n\n' + '\n'.join(ticks) + '\n')
        prog = os.path.join(cls.repo, 'NIGHTLANE-agree-PROGRESS.md')
        _w(prog, f'### {iso(NOW - 100)} cycle 1 — U1\nResult: did things.\n')
        cls.st = {'status': 'finished', 'goal': cls.goal, 'progress': prog, 'repo': cls.repo, 'start_sha': start,
                  'start_units': 0, 'cycle': 1, 'max_cycles': 4, 'started': iso(NOW - 3600), 'heartbeat': NOW - 5,
                  'finished_at': iso(NOW - 60), 'finished_reason': 'model reported DONE',
                  'head_sha': git(cls.repo, 'rev-parse', 'HEAD')}
        _wj(os.path.join(cls.state, 'AGREE.json'), cls.st)
        cls.old_env = {k: os.environ.get(k) for k in list(GIT_ENV) + ['NIGHTLANE_STATE_DIR']}
        os.environ.update(GIT_ENV, NIGHTLANE_STATE_DIR=cls.state)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)
        for k, v in cls.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def cli(self, *args):
        env = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, PYTHONPATH=ROOT, COLUMNS='200')
        return subprocess.run([sys.executable, '-m', 'nightlane', *args], cwd=self.tmp, env=env,
                              capture_output=True, text=True)

    # ---- the five screens, each as {unit: VERIFIED/CLAIMED} or as counts

    def test_verify_says_the_agreed_answer_per_unit(self):
        res = json.loads(self.cli('verify', self.goal, '--json').stdout)
        self.assertEqual({r['id']: r['status'] for r in res['units']}, WANT)
        self.assertEqual(self.cli('verify', self.goal).returncode, 1)  # one tick is only claimed

    def test_verify_keeps_its_flags_on_the_proven_ticks(self):
        rows = {r['id']: r for r in verify.audit(self.goal, self.repo, st=self.st)['units']}
        self.assertIn('empty commit (touches no files)', rows['U4']['flags'])
        self.assertIn('same sha as U6', rows['U5']['flags'])
        self.assertEqual(rows['U3']['matched'], 'subject')
        self.assertIn('another branch', rows['U2']['reason'])

    def test_status_all_counts_the_same(self):
        out = self.cli('status', '--all', '--old').stdout
        row = next(x for x in out.splitlines() if 'NIGHTLANE-agree.md' in x)
        self.assertIn(f'{N_OK}/7 proven · {len(WANT) - N_OK} claimed', row)

    def test_the_morning_report_says_the_same_per_unit(self):
        r = report.lane_report('AGREE', dict(self.st))
        self.assertEqual({u['id']: u['status'] for u in r['claimed']['units']}, WANT)
        self.assertEqual(r['claimed']['unproven'], ['U2'])
        self.assertEqual(sorted(r['verified']['units']), sorted(u for u, v in WANT.items() if v == 'VERIFIED'))
        text = report.render(report.build(self.state, since=10 ** 9, at=NOW), lang='en', at=NOW, width=200)
        marks = dict(re.findall(r'^  [✓✗] (U\d) (VERIFIED|CLAIMED)', text, flags=re.M))
        self.assertEqual(marks, WANT)

    def test_the_board_rows_say_the_same_per_unit(self):
        lane = dd.build(self.state, at=NOW)['lanes'][0]
        self.assertEqual({u['id']: u['status'] for u in lane['run_units']}, WANT)
        self.assertEqual(lane['claimed'], ['U2'])
        self.assertEqual(sorted(lane['proven']), sorted(u for u, v in WANT.items() if v == 'VERIFIED'))

    def test_the_hand_off_counts_the_same(self):
        text = handoff.block('AGREE', dict(self.st))
        self.assertIn(f'- Units: {N_OK} of {len(WANT)} units ticked this run proven by git; 6/7 done', text)


class Untracked(Table, unittest.TestCase):
    """The goal file is not in git (a lane on another repo keeps it out): the lane's record dates the ticks."""


class Tracked(Table, unittest.TestCase):
    tracked = True


class NoLane(unittest.TestCase):
    """`nightlane verify` on a goal no lane ran keeps its old answer: a sha on another branch is a real commit,
    VERIFIED and flagged (there is no lane whose branch it could be checked against)."""

    def test_a_goal_without_a_lane_record_is_flagged_not_claimed(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        repo = os.path.realpath(base)
        git(repo, 'init', '-q', '-b', 'main')
        commit(repo, 'README', 'first')
        _w(os.path.join(repo, 'GOAL.md'), '# g\n\n- [ ] U1 a\n')
        git(repo, 'add', 'GOAL.md')
        git(repo, 'commit', '-qm', 'goal')
        git(repo, 'checkout', '-qb', 'side')
        s = commit(repo, 'side', 'side work')
        git(repo, 'checkout', '-q', 'main')
        _w(os.path.join(repo, 'GOAL.md'), f'# g\n\n- [x] U1 a done: {s[:8]}\n')
        row = verify.audit(os.path.join(repo, 'GOAL.md'), repo)['units'][0]
        self.assertEqual(row['status'], 'VERIFIED')
        self.assertIn("not in HEAD's history", row['flags'])


if __name__ == '__main__':
    unittest.main()
