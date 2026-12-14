"""13 Dec (s45): the morning report opens with how often the owner had to nudge a tab in the last 7 days — selfcheck's
owner-nudge findings, each counting its nudges — so "the owner babysits nightlane" is a number that should reach 0."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first (NIGHTLANE_SELFCHECK_FILE points into it)
import json, os, unittest

from nightlane import report, selfcheck  # noqa: E402

NOW = 1_800_000_000.0
DAY = 86400


class NudgeCount(unittest.TestCase):
    def setUp(self):
        self.path = selfcheck.findings_path()
        if os.path.exists(self.path):
            os.remove(self.path)
        self.addCleanup(lambda: os.path.exists(self.path) and os.remove(self.path))

    def write(self, *findings):
        d = {'findings': {f'f{i}': dict(f, id=f'f{i}') for i, f in enumerate(findings)}}
        with open(self.path, 'w') as fh:
            json.dump(d, fh)

    def test_no_selfcheck_file_says_nothing(self):
        self.assertIsNone(report.nudge_count(NOW))
        self.assertNotIn('nudge', report.render([], 'en', NOW))

    def test_counts_nudges_of_the_last_seven_days_only(self):
        self.write({'kind': 'owner-nudge', 'at': NOW - DAY, 'count': 2},
                   {'kind': 'owner-nudge', 'at': NOW - 3 * DAY},
                   {'kind': 'owner-nudge', 'at': NOW - 8 * DAY, 'count': 5},
                   {'kind': 'false-pause', 'at': NOW - DAY})
        self.assertEqual(report.nudge_count(NOW), 3)
        self.assertIn('you had to nudge a tab 3× in the last 7 days', report.render([], 'en', NOW))

    def test_zero_is_said_as_the_goal_reached(self):
        self.write({'kind': 'owner-nudge', 'at': NOW - 9 * DAY})
        self.assertIn('no tab needed a nudge from you', report.render([], 'en', NOW))

    def test_turkish(self):
        self.write({'kind': 'owner-nudge', 'at': NOW - DAY})
        self.assertIn('1 kez dürtmen gerekti', report.render([], 'tr', NOW))


if __name__ == '__main__':
    unittest.main()
