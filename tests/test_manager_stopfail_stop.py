"""16 Dec review finding R2: when a manager tab was no longer resumed after MAX_RESUMES failed replies in a row, the
owner's alert reused `sup.stopfail`, which says "resuming it within minutes" — the owner was told the tab would carry
on when it would not. The stop now has its own text (en and tr): not resumed again, naming the error, and what to do.
Fake backend, fake clock, fake network."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import string
import unittest

import test_manager_stopfail as ms  # noqa: E402  module import: its test classes must not run twice
from nightlane import i18n, supervisor as sup  # noqa: E402


class StopAlert(ms.Base):
    def test_the_stop_alert_says_not_resumed_again_and_names_the_error(self):
        for _ in range(sup.MAX_RESUMES):
            self.assertTrue(self.stopfail())
        self.tick(3)
        self.tick(30)
        stop = [x for x in self.notified if 'not resumed again' in x]
        self.assertEqual(len(stop), 1, self.notified)
        self.assertIn('ECONNREFUSED', stop[0])
        self.assertIn('continue', stop[0])
        self.assertNotIn('within minutes', stop[0])
        self.assertEqual(self.pasted(), [])

    def test_the_stop_text_exists_in_every_language_with_the_same_fields(self):
        for lang in ('en', 'tr'):
            text = i18n.STRINGS[lang]['sup.mgr_stopfail_stop']
            got = {f for _, f, _, _ in string.Formatter().parse(text) if f}
            self.assertEqual(got, {'tab', 'n', 'why'}, lang)
        self.assertNotIn('dakika içinde', i18n.STRINGS['tr']['sup.mgr_stopfail_stop'])


if __name__ == '__main__':
    unittest.main()
