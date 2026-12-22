"""scripts/test_parallel.py — the whole suite in N shards with one exit code.

Shards are balanced by recorded module times (file size when none), every module lands in exactly one shard, and
one failing shard fails the run. The shards here are tiny fake commands, never the real suite; nothing sleeps."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (first: clean NIGHTLANE_* env, sandboxed HOME)
import importlib.util
import io
import json
import shutil
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location('test_parallel_script', os.path.join(ROOT, 'scripts', 'test_parallel.py'))
tp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tp)

# a fake shard: writes the json test_times.py would write (one 1-s test per module); exits 1 if a module is "test_bad"
FAKE = ("import json,sys; j,mods=sys.argv[1],sys.argv[2:]; "
        "json.dump({'total':1.0,'tests':len(mods),'times':[[m+'.C.test_x',1.0,1.0] for m in mods]},open(j,'w')); "
        "print('FAIL: test_x (test_bad.C)') if 'test_bad' in mods else None; sys.exit(1 if 'test_bad' in mods else 0)")


def fake_cmd(mods, json_path):
    return [sys.executable, '-c', FAKE, json_path] + mods


class Split(unittest.TestCase):
    def test_every_module_lands_in_exactly_one_shard(self):
        w = {'test_m%d' % i: float(i % 7 + 1) for i in range(40)}
        shards = tp.split(w, 4)
        flat = [m for s in shards for m in s]
        self.assertEqual(sorted(flat), sorted(w))
        self.assertEqual(len(flat), len(set(flat)))
        self.assertEqual(len(shards), 4)

    def test_shards_are_balanced_by_expected_time(self):
        w = {'test_big': 100.0, 'test_a': 30.0, 'test_b': 30.0, 'test_c': 30.0, 'test_d': 10.0}
        shards = tp.split(w, 2)
        loads = sorted(sum(w[m] for m in s) for s in shards)
        self.assertEqual(loads, [100.0, 100.0])
        self.assertIn(['test_big'], shards)

    def test_more_jobs_than_modules_gives_no_empty_shard(self):
        self.assertEqual(tp.split({'test_a': 1.0, 'test_b': 2.0}, 8), [['test_b'], ['test_a']])

    def test_a_module_with_no_recorded_time_is_weighed_by_size(self):
        mods = {'test_old': 1000, 'test_new': 3000}
        w = tp.weights(mods, {'test_old': 10.0})
        self.assertEqual(w['test_old'], 10.0)
        self.assertAlmostEqual(w['test_new'], 30.0)

    def test_jobs_default_and_knob(self):
        self.assertEqual(tp.default_jobs({}, ncpu=14), 3)
        self.assertEqual(tp.default_jobs({}, ncpu=2), 2)
        self.assertEqual(tp.default_jobs({}, ncpu=64), 4)
        self.assertEqual(tp.default_jobs({'NIGHTLANE_TEST_JOBS': '6'}, ncpu=14), 6)
        self.assertEqual(tp.default_jobs({'NIGHTLANE_TEST_JOBS': 'x'}, ncpu=14), 3)


class Run(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.tests = os.path.join(self.d, 'tests')
        os.makedirs(self.tests)
        self.times = os.path.join(self.d, 'cache', 'times.json')

    def mods(self, *names):
        for n in names:
            _fsutil._w(os.path.join(self.tests, n + '.py'), '# ' + n * 10)

    def go(self, jobs=3):
        out = io.StringIO()
        rc = tp.main(['--jobs', str(jobs), '--tests', self.tests, '--times', self.times,
                      '--logs', os.path.join(self.d, 'logs')], cmd=fake_cmd, out=out)
        return rc, out.getvalue()

    def test_all_shards_pass_exit_0_and_every_test_counted(self):
        self.mods('test_a', 'test_b', 'test_c', 'test_d', 'test_e')
        rc, text = self.go()
        self.assertEqual(rc, 0, text)
        self.assertIn('5 tests in 3 shards', text)
        self.assertTrue(text.rstrip().endswith('OK'), text)

    def test_one_failing_shard_fails_the_run_and_names_the_failure(self):
        self.mods('test_a', 'test_b', 'test_bad', 'test_d')
        rc, text = self.go()
        self.assertEqual(rc, 1)
        self.assertIn('FAILED (exit 1)', text)
        self.assertIn('FAIL: test_x (test_bad.C)', text)
        self.assertTrue(text.rstrip().endswith('FAILED'), text)

    def test_a_shard_that_writes_no_results_fails_even_with_exit_0(self):
        self.mods('test_a', 'test_b')
        out = io.StringIO()
        rc = tp.main(['--jobs', '2', '--tests', self.tests, '--times', self.times, '--logs', os.path.join(self.d, 'l')],
                     cmd=lambda mods, j: [sys.executable, '-c', 'pass'], out=out)
        self.assertEqual(rc, 1, out.getvalue())

    def test_module_times_are_recorded_for_the_next_split(self):
        self.mods('test_a', 'test_b')
        os.makedirs(os.path.dirname(self.times))
        _fsutil._wj(self.times, {'test_gone': 5.0})
        self.assertEqual(self.go()[0], 0)
        got = _fsutil._rj(self.times)
        self.assertEqual(got, {'test_a': 1.0, 'test_b': 1.0, 'test_gone': 5.0})

    def test_no_modules_is_an_error_not_a_pass(self):
        rc, text = self.go()
        self.assertEqual(rc, 1)
        self.assertIn('no test modules', text)


class RealShardCommand(unittest.TestCase):
    def test_shards_run_through_test_times_with_a_json_result(self):
        cmd = tp.shard_cmd(['test_x', 'test_y'], '/tmp/s.json')
        self.assertEqual(cmd[0], sys.executable)
        self.assertTrue(cmd[1].endswith(os.path.join('scripts', 'test_times.py')))
        self.assertEqual(cmd[2:], ['--top', '0', '--json', '/tmp/s.json', 'test_x', 'test_y'])


if __name__ == '__main__':
    unittest.main()
