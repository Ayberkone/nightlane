"""The demo's waits for its lanes follow the machine's load (suite-limit-follows-load U7).

On 21 Dec, at load ~100 on 14 cores, `nightlane demo` gave up on a lane after a fixed 300 s, so release_check's demo
step failed and two suite tests with it. Now both waits are `rules.scaled_wait(300)`: the 1-min load over the cores,
at least ×1, at most ×8, and the give-up line names the wait it used. The load reader and the child processes are
faked here: no real sleep, no real machine load."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, re, subprocess, tempfile, unittest
from unittest import mock

from nightlane import demo, rules

HERE = os.path.dirname(os.path.abspath(__file__))
DEMO_PY = os.path.join(os.path.dirname(HERE), 'nightlane', 'demo.py')


def at_load(load, cores=14):
    return mock.patch.multiple(rules, _real_load=lambda: load, _cores=lambda: cores)


class ScaledWait(unittest.TestCase):
    def test_300_at_a_load_up_to_the_cores(self):
        for load in (0.5, 7, 14):
            with at_load(load):
                self.assertEqual(rules.scaled_wait(300), 300)

    def test_1500_at_five_times_the_cores(self):
        with at_load(70):
            self.assertEqual(rules.scaled_wait(300), 1500)

    def test_capped_at_2400_at_fifty_times_the_cores(self):
        with at_load(700):
            self.assertEqual(rules.scaled_wait(300), 2400)

    def test_an_unreadable_load_keeps_the_base(self):
        with at_load(None):
            self.assertEqual(rules.scaled_wait(300), 300)
            self.assertEqual(rules.load_words(), 'an unknown load on 14 cores')

    def test_the_suite_pinned_load_does_not_hide_the_real_one(self):
        # the suite sets NIGHTLANE_SUP_LOAD=0; the demo's wait must still see the machine's load
        with mock.patch.dict(os.environ, {'NIGHTLANE_SUP_LOAD': '0'}), \
                mock.patch.object(os, 'getloadavg', lambda: (70.0, 70.0, 70.0)), \
                mock.patch.object(rules, '_cores', lambda: 14):
            self.assertEqual(rules.scaled_wait(300), 1500)


class DemoSource(unittest.TestCase):
    def test_no_fixed_300_s_wait_is_left(self):
        src = _fsutil._r(DEMO_PY)
        self.assertNotRegex(src, r'timeout\s*=\s*300\b')
        self.assertNotRegex(src, r'\.wait\(\s*300\b')
        self.assertEqual(src.count('rules.scaled_wait(LANE_WAIT)'), 2)


class GiveUpLine(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(dir=_fsutil.SANDBOX)
        self.out = io.StringIO()

    def test_the_single_lane_demo_waits_the_scaled_time_and_says_so(self):
        seen = {}

        def run(cmd, **kw):
            if cmd[:3] == ['git', '-C', 'repo']:
                return subprocess.CompletedProcess(cmd, 0, '', '')
            seen['timeout'] = kw.get('timeout')
            raise subprocess.TimeoutExpired(cmd, kw.get('timeout'), output='cycle 1 ...')
        with at_load(70), mock.patch.object(demo, 'setup', lambda root: ('repo', 'goal.md')), \
                mock.patch.object(demo, 'morning', lambda *a, **k: 0), \
                mock.patch.object(demo.subprocess, 'run', run):
            rc = demo.run_one(self.root, self.out, {}, False, False, False)
        self.assertEqual(seen['timeout'], 1500)
        self.assertEqual(rc, 1)
        self.assertIn('cycle 1 ...', self.out.getvalue())
        self.assertIn('gave up after 1500 s at load 70 on 14 cores', self.out.getvalue())

    def test_the_night_waits_the_scaled_time_per_lane_and_names_the_lane_it_gave_up_on(self):
        waits = []

        class Proc:
            def __init__(self, *a, **k):
                self.stdout = io.StringIO('')

            def wait(self, timeout=None):
                waits.append(timeout)
                raise subprocess.TimeoutExpired('headless', timeout)

            def kill(self):
                pass
        lanes = [('fix-rounding', self.root, 'goal.md')]
        with at_load(700), mock.patch.object(demo, 'setup_night', lambda root: ('repo', lanes)), \
                mock.patch.object(demo, 'morning', lambda *a, **k: 0), \
                mock.patch.object(demo.subprocess, 'Popen', Proc), \
                mock.patch.object(demo.subprocess, 'run',
                                  lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, '', '')):
            rc = demo.run_night(self.root, self.out, {}, False, False, False)
        self.assertEqual(waits, [2400])
        self.assertEqual(rc, 1)
        self.assertRegex(self.out.getvalue(), re.compile(r'^fix-rounding +gave up after 2400 s at load 700 on 14 cores$',
                                                         re.M))


if __name__ == '__main__':
    unittest.main()
