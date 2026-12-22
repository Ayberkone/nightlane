"""The suite speed guard — a test over the time limit fails with its name (tests/_fsutil.py)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import io
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

from _fsutil import _r, _w

HERE = os.path.dirname(os.path.abspath(__file__))


def run_suite(body, limit):
    """Run a throwaway test module under the guard in a child, so the parent's own guard can't interfere. The child's
    load reads 0, so the real machine's load never scales its limit."""
    d = tempfile.mkdtemp()
    _w(os.path.join(d, 'test_tmp.py'), 'import sys, time, unittest\nsys.path.insert(0, %r)\nimport _fsutil\n' % HERE
       + '_fsutil.load_now = lambda: 0.0\n' + textwrap.dedent(body))
    env = dict(os.environ, NIGHTLANE_TEST_TIME_LIMIT=str(limit))
    return subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', d, '-p', 'test_*.py'],
                          capture_output=True, text=True, env=env, timeout=_fsutil.scaled(60))


SLOW = '''
class T(unittest.TestCase):
    def test_fast(self):
        pass
    def test_slow_one(self):
        time.sleep(0.6)
'''


class Guard(unittest.TestCase):
    def test_installed_on_import(self):
        self.assertTrue(getattr(unittest.TestCase.run, '_nightlane_guard', False))
        self.assertIs(unittest.TestCase.run._nightlane_orig, _fsutil._ORIG_RUN)

    def test_a_slow_test_fails_with_its_name_and_the_fast_one_passes(self):
        r = run_suite(SLOW, 0.3)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('FAILED (failures=1)', r.stderr)
        self.assertRegex(r.stderr, r'FAIL: test_slow_one .*\n(.*\n)*.*test_tmp\.T\.test_slow_one took 0\.\d+s, over the 0\.3s')
        self.assertNotIn('FAIL: test_fast', r.stderr)
        self.assertIn('NIGHTLANE_TEST_TIME_LIMIT=0', r.stderr)

    def test_the_stack_is_dumped_while_it_is_still_running(self):
        r = run_suite(SLOW, 0.3)
        self.assertIn('Thread', r.stderr)            # faulthandler: "Thread 0x… (most recent call first)"
        self.assertIn('test_slow_one', r.stderr)

    def test_zero_turns_it_off_and_a_higher_limit_passes(self):
        for limit in (0, 30):
            r = run_suite(SLOW, limit)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('OK', r.stderr)

    def test_a_bad_value_falls_back_to_60(self):
        old = os.environ.get('NIGHTLANE_TEST_TIME_LIMIT')
        try:
            os.environ['NIGHTLANE_TEST_TIME_LIMIT'] = 'soon'
            self.assertEqual(_fsutil.time_limit(), 60.0)
            os.environ.pop('NIGHTLANE_TEST_TIME_LIMIT')
            self.assertEqual(_fsutil.time_limit(), 60.0)
        finally:
            if old is not None:
                os.environ['NIGHTLANE_TEST_TIME_LIMIT'] = old

    def test_errors_and_skips_still_report_normally(self):
        r = run_suite('''
class T(unittest.TestCase):
    def test_err(self):
        raise RuntimeError('boom')
    @unittest.skip('later')
    def test_skip(self):
        pass
''', 30)
        self.assertIn('FAILED (errors=1, skipped=1)', r.stderr)

    def test_documented(self):
        self.assertIn('NIGHTLANE_TEST_TIME_LIMIT', _r(os.path.join(HERE, '..', 'CONTRIBUTING.md')))

    def test_the_docs_open_with_a_base_that_grows_with_the_load(self):
        # the paragraph's first sentence must not state a flat 60 s rule that its own later sentences contradict
        doc = ' '.join(_r(os.path.join(HERE, '..', 'CONTRIBUTING.md')).split())
        start = doc.index('when it runs past its time limit')
        self.assertIn("which is a base of 60 s that grows with the machine's load", doc[start:start + 120])
        self.assertNotIn('Any test that runs longer than 60 s fails', doc)


class NoFixedSleeps(unittest.TestCase):
    """The observation windows in the slowest tests wait for a condition, not a fixed time."""
    def test_spawn_and_budget_tests_have_no_long_fixed_sleeps(self):
        for f in ('test_nightlane.py', 'test_nightlane_supervisor.py'):
            long = [m for m in re.findall(r'time\.sleep\(([\d.]+)\)', _r(os.path.join(HERE, f))) if float(m) >= 0.5]
            self.assertEqual(long, [], f)


# --- suite-limit-follows-load: the limit scales with the load the test ran under -----------------------------
def judge(took, load, base='60', cores=14):
    """Run one empty test under the guard with a fake clock (it 'took' `took` s), a fake 1-min load (one value, or
    the values read at its start and end) and `cores` cores; the failure text, or None when it passed."""
    class T(unittest.TestCase):
        def test_it(self):
            pass
    times = [100.0, 100.0 + took]
    loads = list(load) if isinstance(load, (list, tuple)) else [load]
    nxt = lambda xs: (lambda: xs.pop(0) if len(xs) > 1 else xs[0])
    with mock.patch.dict(os.environ, {'NIGHTLANE_TEST_TIME_LIMIT': base}), \
            mock.patch.object(_fsutil, '_clock', nxt(times)), \
            mock.patch.object(_fsutil, 'load_now', nxt(loads)), \
            mock.patch.object(_fsutil, 'cpu_cores', lambda: cores):
        res = unittest.TestResult()
        T('test_it').run(res)
    return '\n'.join(f[1] for f in res.failures) or None


class LoadScaled(unittest.TestCase):
    def test_a_at_load_up_to_the_cores_the_limit_stays_the_base(self):
        for load in (0, 7, 14):
            self.assertIsNone(judge(59, load), load)
            self.assertIsNotNone(judge(61, load), load)
        self.assertIsNotNone(judge(91, 14, base='90'))
        self.assertIsNone(judge(89, 14, base='90'))

    def test_b_at_five_times_the_cores_75s_passes_and_400s_fails(self):
        self.assertIsNone(judge(75, 70))
        self.assertIsNone(judge(299, 70))
        self.assertIsNotNone(judge(400, 70))

    def test_b_the_higher_of_the_load_at_start_and_end_counts(self):
        self.assertIsNone(judge(250, [70, 10]))
        self.assertIsNone(judge(250, [10, 70]))
        self.assertIsNotNone(judge(250, [10, 10]))

    def test_c_the_factor_is_capped_at_8(self):
        self.assertIsNone(judge(60 * 8 - 1, 700))
        self.assertIsNotNone(judge(60 * 8 + 1, 700))

    def test_d_zero_is_still_off_and_90_scales_from_90(self):
        self.assertIsNone(judge(10_000, 700, base='0'))
        self.assertIsNone(judge(10_000, 1, base='0'))
        self.assertIsNone(judge(440, 70, base='90'))
        self.assertIsNotNone(judge(460, 70, base='90'))
        self.assertIsNotNone(judge(95, 1, base='90'))

    def test_e_the_message_names_the_base_the_factor_and_the_load(self):
        msg = judge(400, 70)
        self.assertRegex(msg, r'test_it took 400\.0s, over the 60s test time limit ×5 at load 70 on 14 cores')
        self.assertIn('NIGHTLANE_TEST_TIME_LIMIT=0', msg)
        self.assertRegex(judge(61, 3.5), r'over the 60s test time limit ×1 at load 3\.5 on 14 cores')

    def test_an_unreadable_load_keeps_the_base(self):
        self.assertIsNone(judge(59, None))
        self.assertIsNotNone(judge(61, None))

    def test_f_scaled_waits_follow_the_load_with_the_cap(self):
        for load, want in ((None, 300), (0, 300), (14, 300), (70, 1500), (700, 2400)):
            with mock.patch.object(_fsutil, 'load_now', lambda: load), \
                    mock.patch.object(_fsutil, 'cpu_cores', lambda: 14):
                self.assertEqual(_fsutil.scaled(300), want, load)

    def test_the_stack_dump_fires_at_the_base_limit_not_the_scaled_one(self):
        # the dump only prints, so it stays on the base: with NIGHTLANE_TEST_TIME_LIMIT=180 at load 70 on 14 cores
        # (limit ×5 = 900 s) the stacks still come at 180 s, and CONTRIBUTING.md says so (not "past 60 s")
        class T(unittest.TestCase):
            def test_it(self):
                pass
        armed = []
        with mock.patch.dict(os.environ, {'NIGHTLANE_TEST_TIME_LIMIT': '180'}), \
                mock.patch.object(_fsutil, 'load_now', lambda: 70.0), \
                mock.patch.object(_fsutil, 'cpu_cores', lambda: 14), \
                mock.patch.object(_fsutil.faulthandler, 'dump_traceback_later', lambda t, **k: armed.append(t)), \
                mock.patch.object(_fsutil.faulthandler, 'cancel_dump_traceback_later', lambda: None):
            T('test_it').run(unittest.TestResult())
        self.assertEqual(armed, [180.0])
        doc = ' '.join(_r(os.path.join(HERE, '..', 'CONTRIBUTING.md')).split())
        self.assertIn('once it runs past the base limit (60 s, or `NIGHTLANE_TEST_TIME_LIMIT`; never scaled by the load) '
                      'its thread stacks are printed', doc)
        self.assertNotIn('while it runs past 60 s its thread stacks', doc)

    def test_the_load_is_the_machines_not_the_suites_fixed_one(self):
        # the suite pins NIGHTLANE_SUP_LOAD=0 for the supervisor; the time limit must read past it
        with mock.patch.dict(os.environ, {'NIGHTLANE_SUP_LOAD': '0'}), \
                mock.patch.object(_fsutil.os, 'getloadavg', lambda: (42.0, 1.0, 1.0)):
            self.assertEqual(_fsutil.load_now(), 42.0)
        with mock.patch.object(_fsutil.os, 'getloadavg', mock.Mock(side_effect=OSError)):
            self.assertIsNone(_fsutil.load_now())


TIME_LIMIT_FAILS = """\
======================================================================
FAIL: test_slow (tests.test_a.A.test_slow)
----------------------------------------------------------------------
AssertionError: tests.test_a.A.test_slow took 75.0s, over the 60s test time limit ×1 at load 3 on 14 cores: a real-clock wait? Inject the clock, or set NIGHTLANE_TEST_TIME_LIMIT=0 on a slow machine.

======================================================================
FAIL: test_old (tests.test_b.B.test_old)
----------------------------------------------------------------------
AssertionError: tests.test_b.B.test_old took 61.2s, over the 60s test time limit: a real-clock wait? Inject the clock, or set NIGHTLANE_TEST_TIME_LIMIT=0 on a slow machine.

----------------------------------------------------------------------
Ran 2 tests in 140.000s

FAILED (failures=2)
"""

ASSERTION_FAILS = TIME_LIMIT_FAILS.replace(
    'AssertionError: tests.test_b.B.test_old took 61.2s, over the 60s test time limit:', 'AssertionError: 1 != 2 :')


class GateKnowsTheLimit(unittest.TestCase):
    def test_g_every_failure_over_the_time_limit_counts_as_a_timeout(self):
        from nightlane import rules
        self.assertTrue(rules.all_timeouts(TIME_LIMIT_FAILS))
        self.assertFalse(rules.all_timeouts(ASSERTION_FAILS))
        self.assertTrue(rules.all_timeouts(ASSERTION_FAILS, ['tests.test_a.A.test_slow']))

    def test_the_sample_is_real_unittest_output(self):
        # unittest's output starts with its ====== separator, not a stray backslash line, and the gate's id
        # reader finds exactly the two failing tests in it
        from nightlane import baseline
        self.assertTrue(TIME_LIMIT_FAILS.startswith('=' * 70 + '\n'), TIME_LIMIT_FAILS[:5])
        self.assertEqual([t for _, t in baseline.id_lines(TIME_LIMIT_FAILS)],
                         ['tests.test_a.A.test_slow', 'tests.test_b.B.test_old'])


class OneFsutilImport(unittest.TestCase):
    def test_no_module_imports_fsutil_twice(self):
        # the sys.path header line already imports _fsutil; a second top-level `import _fsutil` below it is dead
        import ast
        twice = []
        for name in sorted(os.listdir(HERE)):
            if name.endswith('.py'):
                tree = ast.parse(_r(os.path.join(HERE, name)))
                lines = [s.lineno for s in tree.body if isinstance(s, ast.Import)
                         and any(a.name == '_fsutil' and a.asname is None for a in s.names)]
                if len(lines) > 1:
                    twice.append('%s:%s' % (name, lines))
        self.assertEqual(twice, [])


if __name__ == '__main__':
    unittest.main()
