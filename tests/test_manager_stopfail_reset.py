"""16 Dec review finding R3: a manager's usage limit whose reset time could not be read was marked with
`until = None`. Nothing then cleared the mark but a tool use, and the idle nudge skips a manager while its mark is
open, so the tab sat idle with no nudge for good. Now an unreadable reset gets the lanes' fallback
(core.LIMIT_FALLBACK_SECS after the failure): the supervisor drops the mark then and the idle nudge takes the tab
back. Fake backend, fake clock, fake network.
Also: the shared helper that writes a failure is `stopfail`, no longer `fail`, which shadowed unittest's
TestCase.fail, so a failing assert in these files wrote a mark instead of failing the test."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import unittest
from unittest import mock

import test_manager_stopfail as ms  # noqa: E402  module import: its test classes must not run twice
from nightlane import core, supervisor as sup  # noqa: E402

T0, MIN = ms.T0, ms.MIN
SESSION = "You've hit your session limit"


class UnreadableReset(ms.Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(core, 'now', lambda: dt.datetime.fromtimestamp(T0))
        p.start(); self.addCleanup(p.stop)

    def test_an_unreadable_reset_gets_the_fallback_window(self):
        f = self.stopfail('rate_limit', SESSION)
        self.assertTrue(f['blocking'])
        self.assertEqual(f['until'], T0 + core.LIMIT_FALLBACK_SECS)

    def test_the_mark_goes_after_the_fallback_and_the_idle_nudge_takes_the_tab_back(self):
        self.assertTrue(self.stopfail('rate_limit', SESSION))
        before = (core.LIMIT_FALLBACK_SECS - 60) // MIN
        self.tick(3)
        self.tick(before)
        self.assertIsNotNone(core.manager_fail('MGR'))
        sup.nudge_idle_managers(self.q, self.mem, T0 + before * MIN, [])
        self.assertIn('usage limit until', '\n'.join(sup.nudge_lines(self.mem, T0 + before * MIN)))
        after = core.LIMIT_FALLBACK_SECS // MIN + 1
        self.tick(after)
        self.assertIsNone(core.manager_fail('MGR'))
        self.assertIn('the usage limit reset', self.log())
        self.assertEqual(self.sent(), [])
        sup.nudge_idle_managers(self.q, self.mem, T0 + after * MIN, [])
        self.assertNotIn('reply failed', '\n'.join(sup.nudge_lines(self.mem, T0 + after * MIN)))


if __name__ == '__main__':
    unittest.main()
