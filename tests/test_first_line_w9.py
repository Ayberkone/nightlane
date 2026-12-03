"""W9 (wave6-morning U3): the first line of every everyday command says whether it worked and what to do next.

init, plan, run --dry-run, doctor, verify, report, stop, pause, unpause. Machine output (--json, --stdout) is not
touched. Nothing here depends on the wall clock: report gets a fixed `at`, verify works on a fixture repo.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from nightlane import core, doctor, init, plan, report, run, verify


def git(cwd, *a):
    return subprocess.run(['git', *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def capture(fn, *a, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = fn(*a, **kw)
    return rc, buf.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = os.path.realpath(self.tmp.name)
        self.state = os.path.join(self.d, 'state')
        os.makedirs(self.state)
        self.repo = os.path.join(self.d, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q', '-b', 'nightlane/work')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'init')
        env = mock.patch.dict(os.environ, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_DASHBOARD_DIR=self.state,
                              NIGHTLANE_NO_NOTIFY='1', HOME=self.d)
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)


class Init(Base):
    def test_first_line_says_set_up_and_next(self):
        rc, out = capture(init.cli, [self.repo, '--command', 'nightlane'])
        self.assertEqual(rc, 0)
        first = out.splitlines()[0]
        self.assertIn('nightlane is set up', first)
        self.assertIn('next: fill in the units in', first)
        self.assertIn('NIGHTLANE-main.md', first)

    def test_dry_run_says_nothing_written(self):
        rc, out = capture(init.cli, [self.repo, '--command', 'nightlane', '--dry-run'])
        self.assertEqual(rc, 0)
        self.assertIn('dry run, nothing written', out.splitlines()[0])
        self.assertFalse(os.path.exists(os.path.join(self.repo, '.claude', 'settings.json')))

    def test_no_goal_points_at_plan(self):
        rc, out = capture(init.cli, [self.repo, '--command', 'nightlane', '--no-goal'])
        self.assertEqual(rc, 0)
        self.assertIn('next: nightlane plan', out.splitlines()[0])


class Plan(Base):
    def test_first_line_says_written_and_next(self):
        rc, out = capture(plan.cli, ['add a greet function', '--repo', self.repo])
        self.assertEqual(rc, 0)
        first = out.splitlines()[0]
        self.assertTrue(first.startswith('goal file written: '), first)
        self.assertIn('next: edit its units', first)

    def test_stdout_unchanged(self):
        rc, out = capture(plan.cli, ['add a greet function', '--repo', self.repo, '--stdout'])
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith('# '), out[:40])


class RunDry(Base):
    def test_dry_run_says_nothing_started(self):
        goal = os.path.join(self.repo, 'NIGHTLANE-x.md')
        with open(goal, 'w') as f:
            f.write('# x\n\n## Units\n\n- [ ] U1 one\n')
        rc, out = capture(run.cli, ['--dry-run', '--backend', 'headless', goal])
        self.assertEqual(rc, 0)
        first = out.splitlines()[0]
        self.assertIn('dry run: nothing started', first)
        self.assertIn('drop --dry-run', first)


class Doctor(Base):
    def test_summary_is_first(self):
        ok = [{'name': 'python', 'status': doctor.OK, 'detail': '3.9', 'fix': None}]
        self.assertTrue(doctor.render(ok).splitlines()[0].startswith('all good: ready for an unattended lane'))
        bad = ok + [{'name': 'git', 'status': doctor.FAIL, 'detail': 'no repo', 'fix': 'git init'}]
        first = doctor.render(bad).splitlines()[0]
        self.assertIn('1 problem(s)', first)
        self.assertIn('fix the ✗ lines below', first)


class Verify(Base):
    def goal(self, body):
        g = os.path.join(self.repo, 'NIGHTLANE-v.md')
        with open(g, 'w') as f:
            f.write('# v\n\n## Units\n\n' + body)
        return g

    def test_all_proven(self):
        with open(os.path.join(self.repo, 'a.txt'), 'w') as f:
            f.write('a\n')
        git(self.repo, 'add', 'a.txt')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', 'feat: U1 a')
        sha = git(self.repo, 'rev-parse', '--short', 'HEAD')
        g = self.goal(f'- [x] U1 one. done: {sha}\n')
        first = verify.render(verify.audit(g)).splitlines()[0]
        self.assertTrue(first.startswith('✓ 1/1 ticks proven by git'), first)

    def test_claimed_names_accept_and_reject(self):
        g = self.goal('- [x] U1 one\n- [ ] U2 two\n')
        first = verify.render(verify.audit(g)).splitlines()[0]
        self.assertTrue(first.startswith('✗ 0/1 ticks proven by git, 1 only claimed'), first)
        self.assertIn('nightlane accept', first)
        self.assertIn('nightlane reject', first)

    def test_open_units_point_at_run(self):
        g = self.goal('- [ ] U1 one\n')
        first = verify.render(verify.audit(g)).splitlines()[0]
        self.assertIn('no unit ticked yet', first)
        self.assertIn('next: nightlane run', first)


class Report(Base):
    def test_no_lanes(self):
        first = report.render([], 'en', at=1764000000).splitlines()[0]
        self.assertIn('morning report', first)
        self.assertIn('no lanes ran in this window', first)
        self.assertIn('nightlane "<task>"', first)  # fix-first-run U8: the newcomer's start, not run <goal.md>

    def lane(self, verdict, unproven=()):
        return {'verdict': verdict, 'verdict_args': {'n': 1, 'c': 1, 'm': 2, 'why': 'x'}, 'goal_name': f'NIGHTLANE-{verdict}.md',
                'verified': {'git': False, 'commits': 0, 'diffstat': None, 'units': [], 'tokens': 0},
                'claimed': {'units_ticked': None, 'done': 1, 'total': 1, 'unproven': list(unproven), 'result': None},
                'questions': [], 'next_text': None, 'next': None, 'units': []}

    def test_needs_you_names_the_lanes(self):
        first = report.render([self.lane('done'), self.lane('doneunproven', ['U3'])], 'en', at=1764000000).splitlines()[0]
        self.assertIn('2 lanes, 1 needs you: NIGHTLANE-doneunproven.md', first)

    def test_all_fine(self):
        first = report.render([self.lane('done')], 'en', at=1764000000).splitlines()[0]
        self.assertIn('1 lane, none needs you', first)

    def test_turkish_has_the_same_shape(self):
        self.assertIn('nightlane "<', report.render([], 'tr', at=1764000000).splitlines()[0])  # U8


class LaneCommands(Base):
    def cli(self, *argv):
        return capture(core.cli, list(argv))

    def test_nothing_to_stop_pause_unpause(self):
        with mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(core, 'surface', lambda: 'no-such-tab'):
            for cmd, words in (('stop', 'nothing to stop'), ('pause', 'nothing to pause'),
                               ('unpause', 'nothing to unpause')):
                rc, out = self.cli(cmd)
                first = out.splitlines()[0]
                self.assertIn(words, first, cmd)
                self.assertIn('no lane runs in this tab', first, cmd)


if __name__ == '__main__':
    unittest.main()
