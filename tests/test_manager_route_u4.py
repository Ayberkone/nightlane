"""W148 (fix-manager-route U4): a finished lane tab closes without the phrase "Safe to /clear".

The evidence, 3 Dec: five finished lanes of another repo kept their tabs and idle agents (~600 MB each) for hours;
the supervisor log said "stays open: its summary is not 'Safe to /clear'". nightlane's own NIGHTLANE SUMMARY prompt
never asks for that phrase, so the close rule could not fire. Now a finished tab closes once its summary sat
unchanged CLOSE_GRACE at an idle prompt, its hand-off is written, no question is open, nobody typed in it and no draft
sits in the prompt. A lane that needs you (a "NOT safe to /clear" verdict, or a "needs you: …" end) stays open, and
the log and `supervisor status` say which tabs stay open and why. Fake clock; fake backend."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, io, json, unittest  # noqa: E402

import test_tidy_u2 as tu  # noqa: E402  module import: its test classes must not run twice
from nightlane import supervisor  # noqa: E402

PLAIN = 'Summary: U1 and U2 done, all tests pass. Next: nothing.\n\n> \n'  # what the summary prompt gets: no verdict


class Closes(tu.Base):
    def setUp(self):
        super().setUp()
        self.b.screens['A'] = PLAIN

    def test_a_summary_without_the_phrase_closes_after_the_grace(self):
        st = self.tab_lane()
        m = self.mem(st)
        self.assertTrue(self.run_close(st, m))
        self.assertEqual(self.closes(), [('close_tab', 'A', 'WS1')])
        self.assertNotIn('stays open', self.log())

    def test_safe_to_clear_still_closes(self):
        self.b.screens['A'] = tu.SAFE
        st = self.tab_lane()
        self.assertTrue(self.run_close(st, self.mem(st)))

    def test_not_before_the_grace(self):
        st = self.tab_lane()
        m = self.mem(st)
        q = {'manager_surface': 'MGR'}
        supervisor.close_finished('A', st, m, q, tu.T0 + 600)
        self.assertFalse(supervisor.close_finished('A', st, m, q, tu.T0 + 600 + tu.GRACE - 1))
        self.assertEqual(self.closes(), [])


class StaysOpen(tu.Base):
    def setUp(self):
        super().setUp()
        self.b.screens['A'] = PLAIN

    def kept(self, st, m, why):
        self.assertFalse(self.run_close(st, m))
        self.assertEqual(self.closes(), [])
        self.assertIn('stays open: ' + why, self.log())

    def test_a_not_safe_verdict_needs_you(self):
        self.b.screens['A'] = 'Summary\nNOT safe to /clear: U3 waits on your key\n> \n'
        st = self.tab_lane()
        self.kept(st, self.mem(st), 'needs you: its summary says "NOT safe to /clear"')

    def test_a_lane_that_ended_needing_you(self):
        st = self.tab_lane(finished_reason='needs you: U2: which port?')
        self.kept(st, self.mem(st), 'needs you: U2: which port?')

    def test_a_draft_in_the_prompt(self):
        self.b.has_draft = lambda s: True
        st = self.tab_lane()
        self.kept(st, self.mem(st), 'draft in the prompt')

    def test_someone_typed_in_it(self):
        st = self.tab_lane(human_at=tu.T0 + 100)
        self.kept(st, self.mem(st), 'someone typed in it after it finished')

    def test_hand_off_not_written(self):
        st = self.tab_lane()
        self.kept(st, {}, 'hand-off not written yet')

    def test_the_ownership_rule_is_unchanged(self):
        st = self.tab_lane(launcher=None)
        self.kept(st, self.mem(st), 'not a tab nightlane opened')

    def test_supervisor_status_lists_the_tabs_that_stay_open_and_why(self):
        st = self.tab_lane(finished_reason='needs you: U2: which port?')
        m = self.mem(st)
        self.run_close(st, m)
        with open(supervisor.MEM, 'w') as f:
            json.dump({'A': m}, f)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            supervisor.cli(['status'])
        self.assertIn('tab A (NIGHTLANE-A.md) stays open: needs you: U2: which port?', out.getvalue())

    def test_status_forgets_a_tab_once_it_closed(self):
        st = self.tab_lane()
        m = self.mem(st, close_kept='draft in the prompt', closed=st['finished_at'])
        with open(supervisor.MEM, 'w') as f:
            json.dump({'A': m}, f)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            supervisor.cli(['status'])
        self.assertNotIn('stays open', out.getvalue())


if __name__ == '__main__':
    unittest.main()
