"""The rules gate's per-cycle Verify-all check runs only the tests the cycle's change touches (against the
same baseline, same new-failure rule), and the whole Verify-all when the picker is unsure, when the goal has no
open unit left, on every Nth check (`[lane] full_checks_every`), or always with `[lane] checks = full`. The detail
line says which ran."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
from nightlane import config, rules  # noqa: E402

PY = sys.executable
VERIFY_ALL = f"{PY} -m unittest discover -s t -p 'test_*.py'"
CLEAN = {'status': 'done', 'exit': 0, 'failed': [], 'cmd': VERIFY_ALL}


def _test(mod, fn, want):
    return (f'import unittest\nfrom pkg import {mod}\n\nclass T(unittest.TestCase):\n'
            f'    def test_it(self):\n        self.assertEqual({mod}.{fn}(), {want})\n')


FILES = {
    'pkg/__init__.py': '',
    'pkg/a.py': 'def one():\n    return 1\n',
    'pkg/b.py': 'def two():\n    return 2\n',
    'pkg/lonely.py': 'X = 1\n',
    't/test_a.py': _test('a', 'one', 1),
    't/test_b.py': _test('b', 'two', 2),
}


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def read(path):
    with open(path) as f:
        return f.read()


def goal_text(done_sha=None, more=True):
    tick = f'- [x] U1 Work. done: {done_sha}' if done_sha else '- [ ] U1 Work.'
    later = '- [ ] U2 Later.\n' if more else ''
    return f'# g\n\nVerify-all: `{VERIFY_ALL}`\n\n## Units\n\n{tick}\n  - verify: `{PY} -c pass`\n{later}'


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='nl-checks-u2-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ, {'HOME': self.tmp, 'NIGHTLANE_CONFIG': os.path.join(self.tmp, 'c.toml')})
        env.start()
        self.addCleanup(env.stop)
        for k in ('NIGHTLANE_LANE_CHECKS', 'NIGHTLANE_LANE_FULL_CHECKS_EVERY'):
            os.environ.pop(k, None)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.email', 't@example.com')
        git(self.repo, 'config', 'user.name', 't')
        self.goal = os.path.join(self.repo, 'GOAL.md')
        write(self.goal, goal_text())
        for rel, text in FILES.items():
            write(os.path.join(self.repo, rel), text)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'start')
        self.start = git(self.repo, 'rev-parse', 'HEAD')
        self.before = rules.ticked(self.goal)
        self.log = os.path.join(self.tmp, 'state', 'lane.gate.log')
        self.record = os.path.join(self.tmp, 'state', 'lane.checks.json')

    def tick(self, files, more=True):
        for rel, text in files.items():
            write(os.path.join(self.repo, rel), text)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'feat: U1 work')
        sha = git(self.repo, 'rev-parse', 'HEAD')
        write(self.goal, goal_text(sha, more))
        return sha

    def verify_all(self, log=True):
        res = rules.check_cycle(self.goal, self.repo, self.before, since=self.start, baseline=CLEAN,
                                log_path=self.log if log else None)
        self.assertEqual(len(res), 1, res)
        return [c for c in res[0]['checks'] if c[1] == 'verify-all'][0]

    def ran(self):
        return [ln for ln in read(self.log).splitlines() if ln.startswith('command: ')][0]


class Picked(Base):
    def test_a_change_runs_only_the_tests_that_import_it(self):
        sha = self.tick({'pkg/b.py': 'def two():\n    return 1 + 1\n'})
        ok, _, detail = self.verify_all()
        self.assertTrue(ok, detail)
        self.assertEqual(detail, f'Verify-all (picked 1 module) passes at {sha[:7]}')
        self.assertIn("-k 'test_b.*'", self.ran())
        self.assertNotIn('test_a', self.ran())
        rec = json.loads(read(self.record))
        self.assertEqual((rec['last_ok'], rec['since_full'], rec['last_kind']), (sha, 1, 'picked'))
        self.assertNotIn('last_full', rec)

    def test_a_new_failure_in_a_picked_module_still_rejects(self):
        self.tick({'pkg/b.py': 'def two():\n    return 3\n'})
        ok, _, detail = self.verify_all()
        self.assertFalse(ok)
        self.assertTrue(detail.startswith('Verify-all (picked 1 module) has a new failure: test_b.T.test_it'), detail)
        self.assertFalse(os.path.exists(self.record))  # a rejected check does not move the record on

    def test_a_change_no_test_reaches_runs_nothing(self):
        sha = self.tick({'pkg/lonely.py': 'X = 2\n'})
        ok, _, detail = self.verify_all()
        self.assertTrue(ok, detail)
        self.assertEqual(detail, f'Verify-all (picked 0 modules): the change at {sha[:7]} reaches no test')
        self.assertFalse(os.path.exists(self.log))

    def test_the_next_pick_starts_from_the_last_passed_check(self):
        first = self.tick({'pkg/a.py': 'def one():\n    return 1\n\n'})
        self.assertIn('picked 1 module', self.verify_all()[2])
        self.assertEqual(json.loads(read(self.record))['last_ok'], first)
        self.tick({'pkg/b.py': 'def two():\n    return 2\n\n'})  # U1 ticked again on a later commit
        self.assertIn('picked 1 module', self.verify_all()[2])
        self.assertIn("-k 'test_b.*'", self.ran())
        self.assertNotIn('test_a', self.ran())


class Full(Base):
    def assertFull(self, sha, ok=True):
        good, _, detail = self.verify_all()
        self.assertEqual(good, ok, detail)
        self.assertTrue(detail.startswith('Verify-all (full) '), detail)
        self.assertNotIn(' -k ', self.ran())
        if ok:
            rec = json.loads(read(self.record))
            self.assertEqual((rec['last_full'], rec['since_full'], rec['last_kind']), (sha, 0, 'full'))
        return detail

    def test_the_picker_unsure_runs_everything(self):
        sha = self.tick({'pkg/data.txt': 'x\n'})
        self.assertEqual(self.assertFull(sha), f'Verify-all (full) passes at {sha[:7]}')
        self.assertIn('not Python', json.loads(read(self.record))['last_reason'])

    def test_no_open_unit_left_runs_everything(self):
        sha = self.tick({'pkg/b.py': 'def two():\n    return 1 + 1\n'}, more=False)
        self.assertFull(sha)
        self.assertEqual(json.loads(read(self.record))['last_reason'], 'the goal has no open unit left')

    def test_a_new_failure_on_a_full_run_rejects(self):
        sha = self.tick({'pkg/b.py': 'def two():\n    return 3\n'}, more=False)
        self.assertIn('has a new failure: test_b.T.test_it', self.assertFull(sha, ok=False))

    def test_every_nth_check_runs_everything(self):
        os.makedirs(os.path.dirname(self.record))
        write(self.record, json.dumps({'since_full': 4}))
        sha = self.tick({'pkg/b.py': 'def two():\n    return 1 + 1\n'})
        self.assertFull(sha)  # default 5: the 5th check after a full run

    def test_full_checks_every_comes_from_the_config(self):
        write(os.environ['NIGHTLANE_CONFIG'], '[lane]\nfull_checks_every = 2\n')
        os.makedirs(os.path.dirname(self.record))
        write(self.record, json.dumps({'since_full': 1}))
        self.assertEqual(config.full_checks_every(), 2)
        self.assertFull(self.tick({'pkg/b.py': 'def two():\n    return 1 + 1\n'}))

    def test_checks_full_turns_picking_off(self):
        write(os.environ['NIGHTLANE_CONFIG'], '[lane]\nchecks = "full"\n')
        self.assertEqual(config.checks_mode(), 'full')
        sha = self.tick({'pkg/b.py': 'def two():\n    return 1 + 1\n'})
        self.assertFull(sha)
        self.assertEqual(json.loads(read(self.record))['last_reason'], 'checks = full')

    def test_a_picker_crash_runs_everything(self):
        sha = self.tick({'pkg/b.py': 'def two():\n    return 1 + 1\n'})
        with mock.patch.object(rules.testpick, 'pick', side_effect=RuntimeError('boom')):
            self.assertFull(sha)

    def test_without_a_gate_log_the_check_is_the_plain_full_run(self):
        sha = self.tick({'pkg/b.py': 'def two():\n    return 1 + 1\n'})
        self.assertEqual(self.verify_all(log=False)[2], f'Verify-all passes at {sha[:7]}')


class Config(Base):
    def test_defaults(self):
        self.assertEqual((config.checks_mode(), config.full_checks_every()), ('picked', 5))

    def test_env_and_bad_values(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE_FULL_CHECKS_EVERY': 'often', 'NIGHTLANE_LANE_CHECKS': 'x'}):
            self.assertEqual((config.checks_mode(), config.full_checks_every()), ('picked', 5))
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE_FULL_CHECKS_EVERY': '0', 'NIGHTLANE_LANE_CHECKS': 'FULL'}):
            self.assertEqual((config.checks_mode(), config.full_checks_every()), ('full', 1))

    def test_the_record_sits_beside_the_gate_log(self):
        self.assertEqual(rules.checks_path('/s/lane.gate.log'), '/s/lane.checks.json')
        self.assertIsNone(rules.checks_path(None))


if __name__ == '__main__':
    unittest.main()
