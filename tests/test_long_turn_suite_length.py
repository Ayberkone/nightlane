"""13 Dec: a 15–20 min Verify-all tripped the 30-min long-turn alert five times in one night, each a healthy reply that
ran the suite (and a rerun). A lane whose start baseline measured its suite gets a limit of at least
NIGHTLANE_LONG_TURN_SUITES (2) × that length; the hard cap stays 3 × the lane's limit."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os, unittest
from unittest import mock

from nightlane import supervisor as sup  # noqa: E402


class SuiteLength(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {'NIGHTLANE_LONG_TURN_MIN': '', 'NIGHTLANE_LONG_TURN_SUITES': '',
                                         'NIGHTLANE_LONG_TURN_CAP_MIN': ''})
        p.start(); self.addCleanup(p.stop)

    def test_no_baseline_keeps_thirty_minutes(self):
        self.assertEqual(sup.long_turn_secs({}), 30 * 60)
        self.assertEqual(sup.long_turn_secs(), 30 * 60)

    def test_a_twenty_minute_suite_gives_forty_minutes(self):
        st = {'baseline': {'status': 'done', 'duration': 20 * 60}}
        self.assertEqual(sup.long_turn_secs(st), 40 * 60)
        self.assertEqual(sup.long_turn_cap_secs(st), 120 * 60)

    def test_a_short_suite_never_lowers_the_limit(self):
        self.assertEqual(sup.long_turn_secs({'baseline': {'status': 'done', 'duration': 60}}), 30 * 60)

    def test_a_baseline_that_timed_out_or_failed_to_run_is_not_a_length(self):
        for b in ({'status': 'timeout', 'duration': 3600}, {'status': 'error'}, {'status': 'done', 'duration': True}):
            self.assertEqual(sup.long_turn_secs({'baseline': b}), 30 * 60, b)

    def test_the_factor_is_a_setting(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_LONG_TURN_SUITES': '3'}):
            self.assertEqual(sup.long_turn_secs({'baseline': {'status': 'done', 'duration': 20 * 60}}), 60 * 60)


if __name__ == '__main__':
    unittest.main()
