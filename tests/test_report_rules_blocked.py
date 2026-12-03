"""Manager fix after the wave6-rules merge: a unit nightlane's checks rejected twice is not "waiting on the owner"."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import unittest  # noqa: E402

from nightlane import goalfile, i18n, report  # noqa: E402

BLOCKED = ('- [x] U1 a. done: abc1234\n- [ ] U2 b\n  - REJECTED(nightlane): x — d\n  - REJECTED(nightlane): y — d\n'
           '  - BLOCKED(nightlane): rejected twice, see above\n')


class RulesBlocked(unittest.TestCase):
    def test_only_rules_blocked_units_are_not_owner_questions(self):
        g = goalfile.parse_goal_text(BLOCKED)
        key, args = report.verdict({'status': 'finished', 'finished_reason': 'needs you: U2'}, g)
        self.assertEqual(key, 'rulesblocked')
        self.assertEqual(args, {'n': 1})
        self.assertIn('rulesblocked', report.NEEDS_YOU)
        self.assertIn('rulesblocked', report.PR_VERDICT)
        self.assertIn('rulesblocked', report.ICON)
        for lang in ('en', 'tr'):
            self.assertIn('report.rulesblocked', i18n.STRINGS[lang])

    def test_an_owner_question_still_wins(self):
        g = goalfile.parse_goal_text(BLOCKED + '- [ ] U3 c\n  - BLOCKED(owner): JSON or YAML? — since 2026-11-30\n')
        key, _ = report.verdict({'status': 'finished', 'finished_reason': 'needs you: U3'}, g)
        self.assertEqual(key, 'owner')


if __name__ == '__main__':
    unittest.main()
