"""One board build proves each lane once. A generated 20-lane state in temp repos: the git subprocesses of
one build are counted, and the unit rows on the board are the morning report's rows, field for field."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
from nightlane import dashboard_data as dd  # noqa: E402
from nightlane import report  # noqa: E402
from _fsutil import _w, _wj  # noqa: E402

REPOS, PER_REPO = 4, 5
LANES = REPOS * PER_REPO
KINDS = (0, 2, 3, 4, 1)  # the lanes of one repo share its checkout: the subject-matched lane comes last
# git subprocesses one build may start per lane. Before the board proved each lane once, this state took 448 cold (no verify cache) and 312
# warm for 20 lanes: the proof ran twice per lane and the unit rows ran `nightlane verify` again with no cache.
# Now 240 cold and 104 warm.
COLD_PER_LANE, WARM_PER_LANE = 14, 7


def iso(t):
    return dt.datetime.fromtimestamp(t).isoformat(timespec='seconds')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


def commit(repo, name, subject):
    _w(os.path.join(repo, name), name + '\n')
    git(repo, 'add', name)
    git(repo, 'commit', '-qm', subject)
    return git(repo, 'rev-parse', 'HEAD')


class GitCount:
    """Counts the git subprocesses started while it is active (every subprocess helper goes through Popen)."""

    def __enter__(self):
        self.n, self.real = 0, subprocess.Popen
        counter = self

        class Counting(self.real):
            def __init__(self, args, *a, **kw):
                argv = args if isinstance(args, (list, tuple)) else str(args).split()
                if argv and os.path.basename(str(argv[0])) == 'git':
                    counter.n += 1
                super().__init__(args, *a, **kw)
        subprocess.Popen = Counting
        return self

    def __exit__(self, *exc):
        subprocess.Popen = self.real


def report_rows(s, st):
    """The board's unit rows the way they were built before the board proved each lane once: straight from the morning report's lane."""
    units = report.lane_report(s, st)['claimed']['units']
    return [{'id': u['id'], 'title': u['title'], 'status': u['status'],
             'sha': (u['commit'] or {}).get('sha', '')[:7] or u.get('sha') or '',
             'subject': (u['commit'] or {}).get('subject', ''), 'size': u.get('size'), 'missing': u.get('missing')}
            for u in units]


class BoardSpeed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.state = os.path.join(cls.tmp, 'state')
        os.makedirs(cls.state)
        cls.now = time.time()
        n = 0
        for r in range(REPOS):
            repo = os.path.join(cls.tmp, f'repo{r}')
            os.makedirs(repo)
            git(repo, 'init', '-q', '-b', 'main')
            git(repo, 'config', 'user.email', 't@t')
            git(repo, 'config', 'user.name', 't')
            commit(repo, 'README', 'first')
            for k in range(PER_REPO):
                cls.lane(repo, f'L{n:02d}', KINDS[k], n)
                n += 1

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def lane(cls, repo, name, kind, n):
        """One lane with three units. kind 0: all ticked with `done: <sha>`; 1: ticked with no sha, proven by the
        commit subject; 2: one proven, one ticked with no commit, still running; 3: a sha this run did not make
        (another branch) plus a sha git does not have; 4: nothing ticked, running."""
        goal = os.path.join(repo, f'NIGHTLANE-{name}.md')
        other = None
        if kind == 3:
            git(repo, 'checkout', '-qb', f'side-{name}')
            other = commit(repo, f'{name}-side', f'{name} side work')
            git(repo, 'checkout', '-q', 'main')
        start = git(repo, 'rev-parse', 'HEAD')
        ticks = ['- [ ] U1 first thing', '- [ ] U2 second thing', '- [ ] U3 third thing']
        if kind == 0:
            for i in range(3):
                sha = commit(repo, f'{name}-u{i + 1}', f'feat: U{i + 1} {name} part {i + 1}')
                ticks[i] = f'- [x] U{i + 1} thing {i + 1} done: {sha[:8]}'
        elif kind == 1:
            for i in range(2):
                commit(repo, f'{name}-u{i + 1}', f'U{i + 1} {name} part {i + 1}')
                ticks[i] = f'- [x] U{i + 1} thing {i + 1}'
        elif kind == 2:
            sha = commit(repo, f'{name}-u1', f'feat: U1 {name}')
            ticks[0] = f'- [x] U1 first thing done: {sha[:8]}'
            ticks[2] = '- [x] U3 third thing (checked by hand)'  # U3: no later lane commits a `U3 …` subject
        elif kind == 3:
            ticks[0] = f'- [x] U1 first thing done: {other[:8]}'
            ticks[1] = '- [x] U2 second thing done: 0123abcd'
        _w(goal, f'# {name}\n\n' + '\n'.join(ticks) + '\n')
        prog = os.path.join(repo, f'NIGHTLANE-{name}-PROGRESS.md')
        _w(prog, f'### {iso(cls.now - 100)} cycle 1 — U1\nResult: did {name}.\n')
        live = kind in (2, 4)
        st = {'status': 'running' if live else 'finished', 'goal': goal, 'progress': prog, 'repo': repo,
              'start_sha': start, 'start_units': 0, 'cycle': 1, 'max_cycles': 4,
              'started': iso(cls.now - 3600 + n), 'heartbeat': iso(cls.now - 5)}
        if not live:
            st.update(finished_at=iso(cls.now - 60 + n), finished_reason='model reported DONE',
                      head_sha=git(repo, 'rev-parse', 'HEAD'))
        _wj(os.path.join(cls.state, name + '.json'), st)

    def fresh_state(self):
        """A copy of the lane files with no verify cache: a cold build."""
        d = tempfile.mkdtemp(dir=self.tmp)
        for f in os.listdir(self.state):
            if f.endswith('.json'):
                shutil.copy(os.path.join(self.state, f), d)
        return d

    def built(self):
        """(state dir, board model) of one cold build, shared by the tests that only read the board: each built
        the same fresh state again (240 git calls a build)."""
        cls = type(self)
        if getattr(cls, '_built', None) is None:
            d = self.fresh_state()
            cls._built = (d, dd.build(d, at=self.now))
        return cls._built

    def test_one_build_proves_each_lane_once(self):
        d = self.fresh_state()
        with GitCount() as cold:
            first = dd.build(d, at=self.now)
        with GitCount() as warm:
            second = dd.build(d, at=self.now)
        self.assertEqual(len(first['lanes']), LANES)
        self.assertLessEqual(cold.n, COLD_PER_LANE * LANES, f'{cold.n} git calls for a cold build of {LANES} lanes')
        self.assertLessEqual(warm.n, WARM_PER_LANE * LANES, f'{warm.n} git calls for a warm build of {LANES} lanes')
        self.assertEqual(json.dumps(first, sort_keys=True, default=str),
                         json.dumps(second, sort_keys=True, default=str))  # the cache changes nothing on the page

    def test_the_unit_rows_are_the_morning_reports_rows(self):
        d, model = self.built()
        by = {l['surface']: l for l in model['lanes']}
        seen = set()
        for s, st, _last in dd.lane_files(d):
            want = report_rows(s, st)
            self.assertEqual(by[s]['run_units'], want, s)
            seen |= {(u['status'], bool(u['missing']), bool(u['size'])) for u in want}
        # the generated state covers a proven unit with its size and a claimed one with its reason. A tick
        # whose commit is on another branch is claimed like any other the lane did not commit
        self.assertEqual(seen, {('VERIFIED', False, True), ('CLAIMED', True, False)})

    def test_the_board_and_the_report_agree_on_claimed_units(self):
        d, model = self.built()
        by = {l['surface']: l for l in model['lanes']}
        self.assertEqual(by['L00']['claimed'], [])
        self.assertEqual(by['L01']['claimed'], ['U3'])  # ticked with no commit
        self.assertEqual(by['L02']['claimed'], ['U1', 'U2'])  # U1 is on another branch, U2 git does not have
        self.assertEqual([u['status'] for u in by['L02']['run_units']], ['CLAIMED', 'CLAIMED'])
        self.assertEqual(by['L03']['run_units'], [])
        self.assertEqual(by['L04']['claimed'], [])  # proven by the commit subjects
        self.assertEqual([u['status'] for u in by['L04']['run_units']], ['VERIFIED', 'VERIFIED'])

if __name__ == '__main__':
    unittest.main()
