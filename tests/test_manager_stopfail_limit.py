"""16 Dec review finding R1: a manager whose reply ended on an ordinary usage limit ("You've hit your session
limit", error `rate_limit`) was marked not blocking — only a spend-limit / credit-balance text was — so the supervisor
typed up to MAX_RESUMES "the API answers again, continue" prompts that were sure to fail. The goal says usage-limit
errors are not resumed: one alert naming it, nothing typed. Now every `rate_limit` is blocking for a manager; one
with a readable reset keeps `until`, and at the reset the mark goes so the idle nudge takes the tab back.
Fake backend, fake clock, fake network."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import unittest
from unittest import mock

import test_manager_stopfail as ms  # noqa: E402  module import: its test classes must not run twice
from nightlane import core, supervisor as sup  # noqa: E402

T0, MIN = ms.T0, ms.MIN
RESET = T0 + 60 * MIN
LIMIT = f'Claude AI usage limit reached|{RESET}'


class UsageLimit(ms.Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(core, 'now', lambda: dt.datetime.fromtimestamp(T0))
        p.start(); self.addCleanup(p.stop)

    def lines(self, mins):
        sup.nudge_idle_managers(self.q, self.mem, T0 + mins * MIN, [])
        return '\n'.join(sup.nudge_lines(self.mem, T0 + mins * MIN))

    def test_a_usage_limit_is_alerted_once_and_nothing_typed(self):
        f = self.stopfail('rate_limit', LIMIT)
        self.assertTrue(f['blocking'])
        self.assertEqual(f['until'], RESET)
        for mins in (3, 10, 20, 40, 59):
            self.tick(mins)
        self.assertEqual(self.sent(), [])
        self.assertEqual(len([x for x in self.notified if 'rate_limit' in x]), 1)

    def test_a_session_limit_without_a_readable_reset_still_types_nothing(self):
        f = self.stopfail('rate_limit', "You've hit your session limit")
        self.assertTrue(f['blocking'])
        for mins in (3, 30, 90):
            self.tick(mins)
        self.assertEqual(self.sent(), [])

    def test_status_says_until_the_reset_and_the_mark_goes_at_the_reset(self):
        self.assertTrue(self.stopfail('rate_limit', LIMIT))
        self.tick(3)
        self.assertIn('usage limit until', self.lines(3))
        self.tick(61)
        self.assertIsNone(core.manager_fail('MGR'))
        self.assertIn('the usage limit reset', self.log())
        self.assertEqual(self.sent(), [])
        self.assertNotIn('reply failed', self.lines(62))


if __name__ == '__main__':
    unittest.main()
