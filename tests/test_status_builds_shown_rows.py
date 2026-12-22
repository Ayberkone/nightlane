"""`nightlane status --all` builds the expensive part of a row (`units_label` -> `units_proof` -> `verify.audit`,
several git calls per unit in the lane's repo) only for the rows it prints. It sorts and folds on the cheap fields
first (mtime, status, parked date, slot wait); the folded rows are never audited. `--old` prints, and so audits,
every row as before. The output stays the same, byte for byte, for the same records. A finished lane whose count was
saved at finish (`save_units`) and whose branch has not moved since shows that count without an audit.

Audits are counted with a wrapper around `verify.audit`, never with timing.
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
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
from nightlane import core  # noqa: E402
from nightlane import verify  # noqa: E402
from _fsutil import _w, _wj  # noqa: E402

GIT_ENV = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t',
           'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'NIGHTLANE_LANG': 'en'}
OLD = 200  # finished lanes older than 48 h: all folded into the "+N older" line


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True,
                          env=dict(os.environ, **GIT_ENV)).stdout.strip()


def commit(repo, name):
    _w(os.path.join(repo, name), name + '\n')
    git(repo, 'add', name)
    git(repo, 'commit', '-qm', name)
    return git(repo, 'rev-parse', '--short', 'HEAD')


class Lanes:
    """A temp state dir and one temp repo the lanes' goals live in (each goal: U1 ticked with a real commit,
    U2 open, so an audit says `1/2 proven`)."""

    def __init__(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q', '-b', 'main')
        self.sha = commit(self.repo, 'u1.txt')
        self.now = time.time()
        self.audited = []

    def lane(self, sid, status, age_min, **kw):
        goal = os.path.join(self.repo, f'NIGHTLANE-{sid}.md')
        _w(goal, f'# {sid}\n\n- [x] U1 a. done: {self.sha}\n- [ ] U2 b\n')
        f = os.path.join(self.state, f'{sid}.json')
        st = dict({'status': status, 'goal': goal, 'repo': self.repo, 'cycle': 2, 'max_cycles': 9}, **kw)
        _wj(f, st)
        _w(f[:-5] + '.log', 'x\n')
        self.age(sid, age_min)
        return goal

    def age(self, sid, age_min):
        f = os.path.join(self.state, f'{sid}.json')
        for p in (f, f[:-5] + '.log'):
            os.utime(p, (self.now - age_min * 60, self.now - age_min * 60))

    def status(self, *flags, counted=True):
        """`status --all <flags>` run in-process on this state dir; with `counted`, every verify.audit call
        is recorded in self.audited (and still runs). The clock stands still at one minute after the lanes were
        written, so `last N min ago` reads the same in every run however long the audits take."""
        real = verify.audit

        def counting(goal, *a, **kw):
            self.audited.append(os.path.basename(str(goal)))
            return real(goal, *a, **kw)
        old_dir, core.STATE_DIR = core.STATE_DIR, self.state
        clock, time.time = time.time, (lambda: self.now + 60)
        if counted:
            verify.audit = counting
        self.audited = []
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                rc = core.cli(['status', '--all', *flags])
        finally:
            verify.audit, core.STATE_DIR, time.time = real, old_dir, clock
        assert rc == 0, rc
        return out.getvalue()


_MANY = {}


def many():
    """200 finished lanes older than 48 h, 3 recent finished ones and 2 running ones, with today's `--old` output
    and its audits: built once for the module (205 real audits are the slow part)."""
    if not _MANY:
        x = Lanes()
        for n in range(OLD):
            x.lane(f'old{n:03}', 'finished', 49 * 60 + n, finished_reason='model reported DONE')
        for n in range(3):
            x.lane(f'new{n}', 'finished', 10 + n, finished_reason='model reported DONE')
        for n in range(2):
            x.lane(f'run{n}', 'running', 20 + n)
        x.shown = {f'NIGHTLANE-new{n}.md' for n in range(3)} | {f'NIGHTLANE-run{n}.md' for n in range(2)}
        x.full = x.status('--old')
        x.full_audited = list(x.audited)
        _MANY['x'] = x
    return _MANY['x']


def tearDownModule():
    for x in _MANY.values():
        shutil.rmtree(x.tmp, ignore_errors=True)


class AuditsOnlyPrintedRows(unittest.TestCase):
    def test_only_printed_rows_are_audited_and_output_is_unchanged(self):
        x = many()
        out = x.status()
        self.assertEqual(sorted(x.audited), sorted(x.shown),
                         f'{len(x.audited)} audits for {len(x.shown)} printed rows')
        # today's output for the same records: every row built (--old), the folded ones dropped and the
        # "+N older" line added where the fold puts it
        lines = x.full.splitlines()
        rows = [r for r in lines if not any(f'NIGHTLANE-old{n:03}.md' in r for n in range(OLD))]
        self.assertEqual(len(lines) - len(rows), OLD)
        want = '\n'.join(rows) + f'\n(+{OLD} older finished lanes: nightlane status --all --old)\n'
        self.assertEqual(out, want)
        for name in x.shown:  # each printed row keeps its count
            row = next(r for r in out.splitlines() if name in r)
            self.assertIn('1/2 proven', row)


class OldStillShowsAll(unittest.TestCase):
    def test_old_audits_and_prints_every_row(self):
        x = many()
        self.assertEqual(len(x.full_audited), OLD + 5)
        self.assertEqual(len(set(x.full_audited)), OLD + 5)  # one audit per lane, not two
        for n in range(OLD):
            row = next(r for r in x.full.splitlines() if f'NIGHTLANE-old{n:03}.md' in r)
            self.assertIn('1/2 proven', row)
        self.assertNotIn('older finished', x.full)


class BrokenRowTakesNoKeepSlot(unittest.TestCase):
    """A finished record whose row can't be built is listed as `broken`, as before, and does not use up one of the
    STATUS_FINISHED_SHOWN keep slots: 6 recent finished lanes, one broken, print 5 good rows and the broken line,
    with nothing folded. Broken lines keep their glob order, a file that won't parse and a row that won't build
    alike."""

    def setUp(self):
        self.x = Lanes()
        self.addCleanup(shutil.rmtree, self.x.tmp, ignore_errors=True)

    def status_with_unbuildable(self, *sids):
        """status --all where the rows of `sids` raise OSError while they are built (their files gone between
        the read and the row: lane_age_min is only called for a row)."""
        real = core.lane_age_min

        def age(f):
            if os.path.basename(f)[:-5] in sids:
                raise OSError('gone')
            return real(f)
        core.lane_age_min = age
        try:
            return self.x.status()
        finally:
            core.lane_age_min = real

    def test_broken_row_does_not_fold_a_good_one(self):
        x = self.x
        for n in range(5):
            x.lane(f'ok{n}', 'finished', 10 + n, finished_reason='model reported DONE')
        x.lane('bad', 'finished', 12, finished_reason='model reported DONE')
        out = self.status_with_unbuildable('bad')
        lines = out.splitlines()
        self.assertEqual(sum('NIGHTLANE-ok' in r for r in lines), 5, out)  # ok0..ok4: no good row folded
        self.assertIn(f"{'broken':9} bad.json: OSError", lines)
        self.assertNotIn('older finished', out)

    def test_broken_lines_keep_glob_order(self):
        import glob
        x = self.x
        for n in range(6):
            x.lane(f'b{n}', 'finished', 10 + n, finished_reason='model reported DONE')
            if n % 2:
                _w(os.path.join(x.state, f'b{n}.json'), '{not json')  # won't parse: broken while files are read
                x.age(f'b{n}', 10 + n)
        out = self.status_with_unbuildable('b0', 'b2', 'b4')  # these parse, but their rows won't build
        want = [os.path.basename(f) for f in glob.glob(os.path.join(x.state, '*.json'))]
        got = [r.split()[1].rstrip(':') for r in out.splitlines() if r.startswith('broken')]
        self.assertEqual(got, want)

    def supervisor_line(self, *unbuildable):
        real = core.supervisor_down
        core.supervisor_down = lambda: 'SUPERVISOR-DOWN-LINE'
        try:
            return self.status_with_unbuildable(*unbuildable)
        finally:
            core.supervisor_down = real

    def test_live_row_that_does_not_build_asks_for_no_supervisor(self):
        """As before this lane: the supervisor line follows the live rows printed, so a live lane listed only as
        `broken` does not bring it."""
        self.x.lane('run', 'running', 3)
        out = self.supervisor_line('run')
        self.assertIn(f"{'broken':9} run.json: OSError", out)
        self.assertNotIn('SUPERVISOR-DOWN-LINE', out)

    def test_live_row_that_builds_asks_for_the_supervisor(self):
        self.x.lane('run', 'running', 3)
        self.assertIn('SUPERVISOR-DOWN-LINE', self.supervisor_line())


class SavedCountUsed(unittest.TestCase):
    def setUp(self):
        self.x = Lanes()
        self.addCleanup(shutil.rmtree, self.x.tmp, ignore_errors=True)

    def saved(self, sid):
        x = self.x
        goal = x.lane(sid, 'finished', 10, finished_reason='model reported DONE')
        f = os.path.join(x.state, f'{sid}.json')
        with open(f) as fh:
            st = json.load(fh)
        core.save_units(st)  # what finish does: the count, and whatever save_units keeps to tell it is still true
        self.assertEqual(st.get('units'), [1, 0, 2])
        _wj(f, st)
        x.age(sid, 10)
        return goal

    def test_unmoved_branch_prints_the_saved_count_without_an_audit(self):
        self.saved('kept')
        out = self.x.status()
        self.assertEqual(self.x.audited, [])
        self.assertIn('1/2 proven', next(x for x in out.splitlines() if 'NIGHTLANE-kept.md' in x))

    def test_moved_branch_is_audited(self):
        goal = self.saved('moved')
        sha2 = commit(self.x.repo, 'u2.txt')  # the branch moves on after finish, and U2 is ticked with it
        _w(goal, f'# moved\n\n- [x] U1 a. done: {self.x.sha}\n- [x] U2 b. done: {sha2}\n')
        out = self.x.status()
        self.assertEqual(self.x.audited, ['NIGHTLANE-moved.md'])
        self.assertIn('2/2 proven', next(x for x in out.splitlines() if 'NIGHTLANE-moved.md' in x))

    def test_goal_edited_on_an_unmoved_branch_is_audited(self):
        goal = self.saved('edited')  # U1's tick taken back by hand, no commit: the saved 1/2 is no longer true
        _w(goal, '# edited\n\n- [ ] U1 a\n- [ ] U2 b\n')
        out = self.x.status()
        self.assertEqual(self.x.audited, ['NIGHTLANE-edited.md'])
        self.assertIn('0/2 proven', next(x for x in out.splitlines() if 'NIGHTLANE-edited.md' in x))

    def test_landed_after_finish_on_an_unmoved_branch_is_audited(self):
        self.saved('landed')  # landed after finish: HEAD and goal as saved, but landed_proven can change the answer
        f = os.path.join(self.x.state, 'landed.json')
        with open(f) as fh:
            st = json.load(fh)
        st['landed'] = {'sha': self.x.sha}
        _wj(f, st)
        self.x.age('landed', 10)
        out = self.x.status()
        self.assertEqual(self.x.audited, ['NIGHTLANE-landed.md'])
        self.assertIn('1/2 proven', next(x for x in out.splitlines() if 'NIGHTLANE-landed.md' in x))


class FailedFinishAuditNotPinned(unittest.TestCase):
    """A count saved from a bad moment at finish (the audit raised, a git call timed out or could not start, or a
    tick came out only claimed) is kept as the count, but not pinned with its mark: the next `status` audits again,
    as before."""

    def setUp(self):
        self.x = Lanes()
        self.addCleanup(shutil.rmtree, self.x.tmp, ignore_errors=True)

    def finish(self, sid, body=None):
        x = self.x
        goal = x.lane(sid, 'finished', 10, finished_reason='model reported DONE')
        if body is not None:
            _w(goal, body)
        f = os.path.join(x.state, f'{sid}.json')
        with open(f) as fh:
            st = json.load(fh)
        core.save_units(st)
        _wj(f, st)
        x.age(sid, 10)
        return st

    def row(self, out, sid):
        return next(r for r in out.splitlines() if f'NIGHTLANE-{sid}.md' in r)

    def test_audit_that_raised_at_finish_is_audited_again(self):
        real = verify.audit

        def broken(*a, **kw):
            raise RuntimeError('git trouble')
        verify.audit = broken
        try:
            st = self.finish('raised')
        finally:
            verify.audit = real
        self.assertEqual(st.get('units'), [0, 1, 2])  # the fallback count is still kept
        self.assertNotIn('units_mark', st)
        out = self.x.status()
        self.assertEqual(self.x.audited, ['NIGHTLANE-raised.md'])
        self.assertIn('1/2 proven', self.row(out, 'raised'))

    def test_git_timeout_at_finish_is_audited_again(self):
        real = subprocess.run

        def slow_show(args, *a, **kw):  # the tick's file list times out; the count itself still reads 1/2
            if 'show' in args and '--name-only' in args:
                raise subprocess.TimeoutExpired(args, verify.GIT_TIMEOUT)
            return real(args, *a, **kw)
        subprocess.run = slow_show
        try:
            st = self.finish('timeout')
        finally:
            subprocess.run = real
        self.assertEqual(st.get('units'), [1, 0, 2])
        self.assertNotIn('units_mark', st)
        self.x.status()
        self.assertEqual(self.x.audited, ['NIGHTLANE-timeout.md'])

    def git_fails_at_finish(self, sid, match):
        real = subprocess.run

        def no_fork(args, *a, **kw):  # git can't be started at all (a failed fork under load)
            if match(args):
                raise OSError(35, 'Resource temporarily unavailable')
            return real(args, *a, **kw)
        subprocess.run = no_fork
        try:
            return self.finish(sid)
        finally:
            subprocess.run = real

    def test_git_that_cannot_start_at_finish_is_audited_again(self):
        st = self.git_fails_at_finish('nofork', lambda args: 'show' in args and '--name-only' in args)
        self.assertNotIn('units_mark', st)
        out = self.x.status()
        self.assertEqual(self.x.audited, ['NIGHTLANE-nofork.md'])
        self.assertIn('1/2 proven', self.row(out, 'nofork'))

    def test_every_git_call_that_cannot_run_is_counted_and_a_no_is_not(self):
        # git_out and verify._is_ancestor are the two ways a count reads git; a "no" from either one that came
        # from a timeout or a failed start blocks the pin (save_units), git's own "no" does not
        x, real = self.x, subprocess.run
        later = commit(x.repo, 'later.txt')
        before = core.GIT_FAILURES[0]
        self.assertIsNone(core.git_out(['rev-parse', '--verify', '-q', 'nosuchref'], x.repo))
        self.assertFalse(verify._is_ancestor(x.repo, later, x.sha))
        self.assertEqual(core.GIT_FAILURES[0], before)
        for err in (OSError(35, 'Resource temporarily unavailable'), subprocess.TimeoutExpired(['git'], 1)):
            def failing(args, *a, **kw):
                raise err
            subprocess.run = failing
            try:
                self.assertIsNone(core.git_out(['rev-parse', 'HEAD'], x.repo))
                self.assertFalse(verify._is_ancestor(x.repo, x.sha, later))
            finally:
                subprocess.run = real
        self.assertEqual(core.GIT_FAILURES[0], before + 4)

    def test_claimed_count_is_audited_again(self):
        st = self.finish('claimed', '# claimed\n\n- [x] U1 a. done: {}\n- [x] U2 b\n'.format(self.x.sha))
        self.assertEqual(st.get('units'), [1, 1, 2])
        self.assertNotIn('units_mark', st)
        out = self.x.status()
        self.assertEqual(self.x.audited, ['NIGHTLANE-claimed.md'])
        self.assertIn('1/2 proven · 1 claimed', self.row(out, 'claimed'))

    def test_stale_mark_is_dropped_when_the_new_count_cannot_be_pinned(self):
        st = self.finish('again')
        self.assertIn('units_mark', st)  # a good first save is pinned
        real = verify.audit

        def broken(*a, **kw):
            raise RuntimeError('git trouble')
        verify.audit = broken
        try:
            _w(st['goal'], '# again\n\n- [x] U1 a. done: {}\n- [ ] U2 b\n\nedited\n'.format(self.x.sha))
            core.save_units(st)  # a second save (the goal moved, so no saved shortcut) that cannot audit
        finally:
            verify.audit = real
        self.assertNotIn('units_mark', st)


class ReportLaneBuildsOnlyItsLane(unittest.TestCase):
    """`nightlane report --lane X` builds (and audits) only the lanes --lane picks, not every lane of the window
    before picking one. Its output stays today's: every lane built, then picked (a shared goal name keeps its
    branch in the heading although the other lane is never built)."""

    def setUp(self):
        from nightlane import report
        self.report = report
        self.x = x = Lanes()
        self.addCleanup(shutil.rmtree, x.tmp, ignore_errors=True)
        done = time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(x.now - 600))
        for n in range(4):
            x.lane(f'lane{n}', 'finished', 10 + n, finished_reason='model reported DONE', finished_at=done,
                   branch=f'nightlane/b{n}', start_sha=x.sha, start_units=0)
            # U1 is ticked this run with a commit from before the start, so only verify.audit proves it
        twin = os.path.join(x.repo, 'NIGHTLANE-lane0.md')  # a second lane on lane0's goal file, another branch
        x.lane('twin', 'finished', 15, finished_reason='model reported DONE', finished_at=done, goal=twin,
               branch='nightlane/twin', worktree=os.path.join(x.tmp, 'wt-twin'), start_sha=x.sha, start_units=0)

    def run_report(self, *args):
        x, report, real = self.x, self.report, verify.audit
        built, real_lane_report = [], report.lane_report

        def counting(goal, *a, **kw):
            x.audited.append(os.path.basename(str(goal)))
            return real(goal, *a, **kw)

        def lane_report(s, *a, **kw):
            built.append(s)
            return real_lane_report(s, *a, **kw)
        old_dir, core.STATE_DIR = core.STATE_DIR, x.state
        clock, time.time = time.time, (lambda: x.now + 60)
        x.audited, out = [], io.StringIO()
        try:  # today's answer first: every lane of the window built, then picked
            want = report.render(report.pick(report.build(x.state, since=48 * 3600), args[-1]), 'en')
            verify.audit, report.lane_report = counting, lane_report
            with contextlib.redirect_stdout(out):
                rc = core.cli(['report', '--since', '48h', '--lang', 'en', *args])
        finally:
            verify.audit, report.lane_report, core.STATE_DIR, time.time = real, real_lane_report, old_dir, clock
        self.assertEqual(rc, 0)
        return out.getvalue(), want, built

    def test_lane_by_surface_builds_only_that_lane(self):
        out, want, built = self.run_report('--lane', 'twin')
        self.assertEqual(built, ['twin'])
        self.assertEqual(self.x.audited, ['NIGHTLANE-lane0.md'])  # twin's own goal file, once
        self.assertEqual(out, want if want.endswith('\n') else want + '\n')
        self.assertIn('NIGHTLANE-lane0.md (twin)', out)  # the shared name keeps its branch

    def test_lane_by_branch_builds_only_that_lane(self):
        out, want, built = self.run_report('--lane', 'b2')
        self.assertEqual(built, ['lane2'])
        self.assertEqual(self.x.audited, ['NIGHTLANE-lane2.md'])
        self.assertEqual(out, want if want.endswith('\n') else want + '\n')
        self.assertIn('NIGHTLANE-lane2.md', out)


class ChangelogSaysWhenTheSavedCountIsUsed(unittest.TestCase):
    """The CHANGELOG line for this change names the whole rule save_units keeps the mark by (R1, R5): a count
    with a claimed tick, or one read while a git call failed, is audited on every `status`."""

    def test_changelog_line_names_every_condition_of_the_saved_count(self):
        with open(os.path.join(HERE, '..', 'CHANGELOG.md'), encoding='utf-8') as f:
            line = next(ln for ln in f if ln.startswith('- **`nightlane status --all` builds only the rows'))
        rule = line[line.index("A finished lane's unit count"):]
        for part in ("HEAD", "goal text", "landing sha", "every tick was proven", "git call that failed",
                     "claimed tick", "audited on every `status`"):
            self.assertIn(part, rule)


if __name__ == '__main__':
    unittest.main()
