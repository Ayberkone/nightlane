"""At a lane's first start nightlane runs the goal's Verify-all once on the starting commit, in the background,
and keeps the exit code, the duration and the failing test ids in the lane state."""
import io, json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
from nightlane import baseline, core, headless, run  # noqa: E402

UNITTEST_OUT = """\
..F.E
======================================================================
FAIL: test_old (tests.test_a.A)
----------------------------------------------------------------------
Traceback (most recent call last):
AssertionError: 1 != 2
======================================================================
ERROR: test_new (tests.test_b.B.test_new)
----------------------------------------------------------------------
FAIL: test_old (tests.test_a.A) [case 2]
----------------------------------------------------------------------
Ran 5 tests in 0.010s

FAILED (failures=1, errors=1)
"""

PYTEST_OUT = """\
tests/test_x.py ..F                                          [100%]
=========================== short test summary info ============================
FAILED tests/test_x.py::test_three - assert 1 == 2
FAILED tests/test_x.py::TestK::test_p[a-1]
ERROR tests/test_y.py - ImportError: no module named foo
========================= 2 failed, 1 error in 0.12s ==========================
"""


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


class Parse(unittest.TestCase):
    def test_unittest_fail_and_error_lines(self):
        self.assertEqual(baseline.parse_failures(UNITTEST_OUT), ['tests.test_a.A.test_old', 'tests.test_b.B.test_new'])

    def test_pytest_failed_and_error_lines(self):
        self.assertEqual(baseline.parse_failures(PYTEST_OUT),
                         ['tests/test_x.py::test_three', 'tests/test_x.py::TestK::test_p[a-1]', 'tests/test_y.py'])

    def test_unreadable_output_keeps_the_last_20_lines(self):
        out = '\n'.join(f'line {i}' for i in range(30)) + '\n'
        s = baseline.summarize(out, 2)
        self.assertEqual(s['failed'], [])
        self.assertEqual(s['tail'], [f'line {i}' for i in range(10, 30)])

    def test_green_run_has_no_ids_and_no_tail(self):
        self.assertEqual(baseline.summarize(UNITTEST_OUT, 0), {'failed': [], 'tail': []})


class Settings(unittest.TestCase):
    def test_off_by_config_or_flag(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_BASELINE': 'on'}):
            self.assertTrue(baseline.enabled())
            self.assertFalse(baseline.enabled(no_flag=True))
        for v in ('off', 'false', '0'):
            with mock.patch.dict(os.environ, {'NIGHTLANE_BASELINE': v}):
                self.assertFalse(baseline.enabled())

    def test_timeout_default_minutes_and_durations(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_BASELINE_TIMEOUT': ''}):
            self.assertEqual(baseline.timeout_secs(), 20 * 60)
        for v, secs in (('30', 1800), ('45m', 2700), ('1h', 3600), ('nonsense', 1200)):
            with mock.patch.dict(os.environ, {'NIGHTLANE_BASELINE_TIMEOUT': v}):
                self.assertEqual(baseline.timeout_secs(), secs, v)


class Repo(unittest.TestCase):
    """A temp repo whose Verify-all has one failing test at the start."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q')
        for k, v in (('user.email', 't@example.invalid'), ('user.name', 'T'), ('commit.gpgsign', 'false')):
            git(self.repo, 'config', k, v)
        write(os.path.join(self.repo, 'tests', 'test_a.py'),
              'import unittest\nclass A(unittest.TestCase):\n'
              '    def test_ok(self):\n        pass\n'
              '    def test_old(self):\n        self.assertEqual(1, 2)\n')
        self.cmd = f"{sys.executable} -m unittest discover -s tests -p 'test_*.py'"
        self.goal = os.path.join(self.repo, 'NIGHTLANE-demo.md')
        write(self.goal, f'# goal\nVerify-all: `{self.cmd}` (exit 0)\n\n- [ ] U1 a\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'first')
        self.sha = git(self.repo, 'rev-parse', 'HEAD')
        p = mock.patch.dict(os.environ, {'NIGHTLANE_BASELINE': 'on'})
        p.start()
        self.addCleanup(p.stop)

    def test_run_on_the_starting_commit_saves_exit_duration_and_ids(self):
        # the lane already changed the test in its checkout: the baseline still sees the starting commit
        write(os.path.join(self.repo, 'tests', 'test_a.py'), 'raise SystemExit(0)\n')
        out = os.path.join(self.state, 'L.baseline.json')
        res = baseline.run(out, self.cmd, self.repo, self.sha, self.repo, 600)
        self.assertEqual(res['status'], 'done')
        self.assertEqual(res['exit'], 1)
        self.assertEqual(res['failed'], ['test_a.A.test_old'])
        self.assertIsInstance(res['duration'], float)
        self.assertGreaterEqual(res['duration'], 0)
        with open(out) as f:
            self.assertEqual(json.load(f)['failed'], ['test_a.A.test_old'])
        self.assertNotIn('nightlane-baseline-', git(self.repo, 'worktree', 'list'))  # temp checkout removed

    def test_begin_spawns_once_and_read_copies_the_result_into_the_state(self):
        jobs = []
        st = {'goal': self.goal, 'repo': self.repo, 'start_sha': self.sha, 'cwd': self.repo}
        line = baseline.begin(st, 'L', self.state, spawner=lambda job, sd, lane: jobs.append(job) or 4242)
        self.assertIn('baseline', line)
        self.assertEqual(st['baseline']['status'], 'running')
        self.assertEqual(jobs[0]['cmd'], self.cmd)
        self.assertEqual(jobs[0]['timeout'], 1200)
        self.assertEqual(baseline.read(st, 'L', self.state), (st['baseline'], False))  # not ready yet
        baseline.main([json.dumps(jobs[0])])  # what the background process does
        b, changed = baseline.read(st, 'L', self.state)
        self.assertTrue(changed)
        self.assertEqual((b['exit'], b['failed']), (1, ['test_a.A.test_old']))
        self.assertIs(st['baseline'], b)
        self.assertEqual(baseline.begin(st, 'L', self.state, spawner=lambda *x: jobs.append(x)), '')
        self.assertEqual(len(jobs), 1)  # known already: never a second run

    def test_off_or_no_verify_all_means_nothing(self):
        spawned = []
        sp = lambda *x: spawned.append(x) or 1  # noqa: E731
        st = {'goal': self.goal, 'repo': self.repo, 'start_sha': self.sha}
        self.assertEqual(baseline.begin(st, 'L', self.state, no_flag=True, spawner=sp), '')
        with mock.patch.dict(os.environ, {'NIGHTLANE_BASELINE': 'off'}):
            self.assertEqual(baseline.begin(st, 'L', self.state, spawner=sp), '')
        write(self.goal, '# goal\n- [ ] U1 a\n')
        self.assertEqual(baseline.begin(st, 'L', self.state, spawner=sp), '')
        self.assertEqual(spawned, [])
        self.assertNotIn('baseline', st)


class LaneStart(Repo):
    """`nightlane headless` starts it on a new lane only; `run` passes --no-baseline on."""

    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(core, 'STATE_DIR', self.state),
                  mock.patch.dict(os.environ, {'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_DRY_SPAWN': '1'}),
                  mock.patch.object(headless, 'Runner', **{'return_value.run.return_value': 0})):
            p.start()
            self.addCleanup(p.stop)
        self.jobs = []
        p = mock.patch.object(baseline, 'spawn', lambda job, sd, lane: self.jobs.append(job) or 4242)
        p.start()
        self.addCleanup(p.stop)

    def start(self, *extra):
        out = io.StringIO()
        with mock.patch.object(core, 'keep_awake'):
            rc = headless.start(headless_args(self.goal, self.repo, *extra), out)
        return rc, out.getvalue(), core.load(headless.lane_id(self.goal))

    def test_new_lane_starts_it_and_says_so(self):
        rc, out, st = self.start()
        self.assertEqual(rc, 0)
        self.assertIn('baseline: running', out)
        self.assertEqual(st['baseline']['status'], 'running')
        self.assertEqual(st['baseline']['sha'], self.sha)
        self.assertEqual(len(self.jobs), 1)

    def test_continued_lane_does_not_rerun(self):
        self.start()
        st = core.load(headless.lane_id(self.goal))
        st['runner_pid'] = 999999999  # the old runner is gone: the next start continues this lane
        core.save(st, headless.lane_id(self.goal))
        with mock.patch.object(headless, 'runner_state', return_value='dead'):
            rc, out, st = self.start()
        self.assertEqual(rc, 0)
        self.assertIn('continuing', out)
        self.assertNotIn('baseline: running', out)
        self.assertEqual(len(self.jobs), 1)

    def test_no_baseline_flag(self):
        rc, out, st = self.start('--no-baseline')
        self.assertEqual(rc, 0)
        self.assertNotIn('baseline', st)
        self.assertEqual(self.jobs, [])

    def test_run_passes_the_flag_on(self):
        out = io.StringIO()
        rc = run.cli([self.goal, '--backend', 'headless', '--dry-run', '--verbose', '--no-baseline', '--allow-protected',
                      '--cwd', self.repo], out)
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn('--no-baseline', out.getvalue())

    def test_tab_start_parser_knows_the_flag(self):
        self.assertTrue(core.start_parser().parse_args([self.goal, '--no-baseline']).no_baseline)


def headless_args(goal, cwd, *extra):
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument('goal')
    p.add_argument('--no-baseline', action='store_true')
    a = p.parse_args([goal, *extra])
    for k, v in (('for_', '2h'), ('until', None), ('max_cycles', 25), ('max_agents', 3), ('cwd', cwd), ('model', None),
                 ('permission_mode', None), ('agent_cmd', None), ('agent', None), ('allow_push', False),
                 ('fallback_agent', None), ('fallback_agent_cmd', None), ('fallback_model', None),
                 ('max_tokens', None), ('max_cost', None)):
        setattr(a, k, v)
    return a


if __name__ == '__main__':
    unittest.main()
