"""scripts/test_times.py — the suite runner that says where the time goes.

Each test is charged the wall time since the previous test ended, so a slow setUpClass counts towards the first test
of its class instead of vanishing. Runs a tiny in-process suite with a fake clock; never sleeps."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (first: clean NIGHTLANE_* env, sandboxed HOME)
import importlib.util
import io
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location('test_times_script', os.path.join(ROOT, 'scripts', 'test_times.py'))
tt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tt)

CLOCK = [0.0]


class Charges(unittest.TestCase):
    # _Slow lives inside the test so discovery does not run it on its own
    def test_class_fixture_time_goes_to_the_first_test_of_the_class(self):
        CLOCK[0] = 0.0

        class _Slow(unittest.TestCase):
            @classmethod
            def setUpClass(cls):
                CLOCK[0] += 5.0  # a fixture built once per class

            def test_a(self):
                CLOCK[0] += 1.0

            def test_b(self):
                CLOCK[0] += 2.0

        suite = unittest.TestLoader().loadTestsFromTestCase(_Slow)
        with mock.patch.object(tt.time, 'monotonic', lambda: CLOCK[0]):
            runner = unittest.TextTestRunner(resultclass=tt.TimingResult, stream=io.StringIO())
            result = runner.run(suite)
        got = {tid.rsplit('.', 1)[1]: (charged, inside) for tid, charged, inside in result.times}
        self.assertEqual(got['test_a'], (6.0, 1.0))
        self.assertEqual(got['test_b'], (2.0, 2.0))


if __name__ == '__main__':
    unittest.main()
