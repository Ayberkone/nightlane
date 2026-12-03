"""wave6-polish U2: a claimed unit's `nightlane verify <goal>` appears once in the text report (the unit row names
it, so no separate "Check first" line), and the goal path is short: relative to the current directory, else `~/…`,
else absolute (the helper verify uses)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
from nightlane import report, verify  # noqa: E402
import test_report as base  # noqa: E402

CLAIMED = '- [x] U1 a done: {sha}\n- [x] U2 b\n'
DONE = '### x cycle 2 — U2\nResult: docs written\n**Next:** nothing left\n'


class OneVerifyLine(base.ReportModel):
    def claimed_lane(self, lang='en'):
        repo, start, sha1 = self.mkrepo()
        self.lane('C', CLAIMED.format(sha=sha1[:8]), DONE, repo=repo, start_sha=start, start_units=0)
        r = self.build()['C']
        return r, report.render([r], lang, self.now)

    def test_verify_named_once_by_the_unit_row(self):
        r, text = self.claimed_lane()
        self.assertEqual(r['claimed']['unproven'], ['U2'])
        self.assertEqual(text.count('nightlane verify '), 1, text)
        row = [ln for ln in text.splitlines() if '✗ U2 CLAIMED' in ln]
        self.assertEqual(len(row), 1)
        self.assertIn(report.verify_cmd(r), row[0])  # the owner is still told to check the claimed unit
        self.assertNotIn('Check first', text)
        self.assertNotIn('nothing left', text)
        tr = report.render([r], 'tr', self.now)
        self.assertEqual(tr.count('nightlane verify '), 1, tr)

    def test_check_line_stays_when_no_row_names_the_unit(self):
        r, _ = self.claimed_lane()
        r['claimed']['units'] = []  # e.g. the unit was ticked before this run: no row for it
        text = report.render([r], 'en', self.now)
        self.assertIn('Check first: U2 ticked', text)
        self.assertEqual(text.count('nightlane verify '), 1, text)

    def test_goal_path_is_relative_under_the_current_directory(self):
        r, _ = self.claimed_lane()
        goal, old = r['goal'], os.getcwd()
        try:
            os.chdir(os.path.dirname(goal))
            self.assertEqual(report.verify_cmd(r), 'nightlane verify ' + os.path.basename(goal))
            self.assertEqual(report.run_cmd(r), 'nightlane run ' + os.path.basename(goal))
        finally:
            os.chdir(old)

    def test_short_path_home_and_absolute(self):
        home, old = os.path.expanduser('~'), os.getcwd()
        with tempfile.TemporaryDirectory() as t:
            os.chdir(t)
            try:
                self.assertEqual(verify.short_path(os.path.join(home, 'x', 'G.md')), os.path.join('~', 'x', 'G.md'))
                self.assertEqual(verify.short_path(os.path.join(t, 'G.md')), 'G.md')
                self.assertEqual(verify.short_path('/nowhere/G.md'), '/nowhere/G.md')
            finally:
                os.chdir(old)


if __name__ == '__main__':
    unittest.main()
