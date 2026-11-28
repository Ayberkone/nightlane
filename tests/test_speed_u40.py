"""v3 U40: the suite speed guard — a test over the time limit fails with its name (tests/_fsutil.py)."""
import io
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest

import _fsutil
from _fsutil import _r, _w

HERE = os.path.dirname(os.path.abspath(__file__))


def run_suite(body, limit):
    """Run a throwaway test module under the guard in a child, so the parent's own guard can't interfere."""
    d = tempfile.mkdtemp()
    _w(os.path.join(d, 'test_tmp.py'), 'import sys, time, unittest\nsys.path.insert(0, %r)\nimport _fsutil\n' % HERE
       + textwrap.dedent(body))
    env = dict(os.environ, AUTOPILOT_TEST_TIME_LIMIT=str(limit))
    return subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', d, '-p', 'test_*.py'],
                          capture_output=True, text=True, env=env, timeout=60)


SLOW = '''
class T(unittest.TestCase):
    def test_fast(self):
        pass
    def test_slow_one(self):
        time.sleep(0.6)
'''


class Guard(unittest.TestCase):
    def test_installed_on_import(self):
        self.assertTrue(getattr(unittest.TestCase.run, '_autopilot_guard', False))
        self.assertIs(unittest.TestCase.run._autopilot_orig, _fsutil._ORIG_RUN)

    def test_a_slow_test_fails_with_its_name_and_the_fast_one_passes(self):
        r = run_suite(SLOW, 0.3)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('FAILED (failures=1)', r.stderr)
        self.assertRegex(r.stderr, r'FAIL: test_slow_one .*\n(.*\n)*.*test_tmp\.T\.test_slow_one took 0\.\d+s, over the 0\.3s')
        self.assertNotIn('FAIL: test_fast', r.stderr)
        self.assertIn('AUTOPILOT_TEST_TIME_LIMIT=0', r.stderr)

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
        old = os.environ.get('AUTOPILOT_TEST_TIME_LIMIT')
        try:
            os.environ['AUTOPILOT_TEST_TIME_LIMIT'] = 'soon'
            self.assertEqual(_fsutil.time_limit(), 60.0)
            os.environ.pop('AUTOPILOT_TEST_TIME_LIMIT')
            self.assertEqual(_fsutil.time_limit(), 60.0)
        finally:
            if old is not None:
                os.environ['AUTOPILOT_TEST_TIME_LIMIT'] = old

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
        self.assertIn('AUTOPILOT_TEST_TIME_LIMIT', _r(os.path.join(HERE, '..', 'CONTRIBUTING.md')))


class NoFixedSleeps(unittest.TestCase):
    """The observation windows in the slowest tests wait for a condition, not a fixed time (U40)."""
    def test_spawn_and_budget_tests_have_no_long_fixed_sleeps(self):
        for f in ('test_autopilot.py', 'test_autopilot_supervisor.py'):
            long = [m for m in re.findall(r'time\.sleep\(([\d.]+)\)', _r(os.path.join(HERE, f))) if float(m) >= 0.5]
            self.assertEqual(long, [], f)


if __name__ == '__main__':
    unittest.main()
