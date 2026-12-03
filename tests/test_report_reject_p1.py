"""wave6-polish U1: after `nightlane reject`, the report does not contradict itself. A unit that is open again
gets `nightlane run <goal>` as the next step (not the agent's stale "nothing left"), the verdict says "1 unit"
(singular), and a lane whose only problem was the rejected claim is open work, not "needs you"."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
from nightlane import goalfile, report  # noqa: E402
import test_report as base  # noqa: E402

REJECTED = ('- [x] U1 a done: {sha}\n- [ ] U2 b after:U1\n  - rejected 2026-11-29: no commit proves it\n')
STALE = '### x cycle 2 — U2\nResult: docs written\n**Next:** nothing left\n'


class AfterReject(base.ReportModel):
    def rejected_lane(self, **st):
        repo, start, sha1 = self.mkrepo()
        goal = self.lane('R', REJECTED.format(sha=sha1[:8]), STALE, repo=repo, start_sha=start, start_units=0, **st)
        return goal, self.build()['R']

    def test_goalfile_marks_a_rejected_unit(self):
        g = goalfile.parse_goal_text(REJECTED.format(sha='abc1234'))
        self.assertEqual([u['rejected'] for u in g['units']], [False, True])

    def test_rejected_lane_is_open_work_not_needs_you(self):
        goal, r = self.rejected_lane()
        self.assertEqual(r['verdict'], 'openwork')
        self.assertFalse(report.needs_you(r))
        text = report.render([r], 'en', self.now)
        head, lane = text.splitlines()[0], text.splitlines()[2]
        self.assertIn('1 lane, none needs you', head)
        self.assertIn('1 unit open', lane)
        self.assertNotIn('1 units', text)
        self.assertNotIn('nothing left', text)
        self.assertIn('  → Next: ' + report.run_cmd(r), text)
        self.assertTrue(report.run_cmd(r).startswith('nightlane run ') and report.run_cmd(r).endswith('R.md'))
        tr = report.render([r], 'tr', self.now)
        self.assertIn('1 iş', tr)
        self.assertIn('Sıradaki: ' + report.run_cmd(r), tr)

    def test_a_question_still_needs_you(self):
        repo, start, sha1 = self.mkrepo()
        self.lane('Q', REJECTED.format(sha=sha1[:8]), STALE + '**Ask:** which db?\n',
                  repo=repo, start_sha=start, start_units=0)
        r = self.build()['Q']
        self.assertTrue(report.needs_you(r))

    def test_done_with_open_units_not_rejected_still_needs_you(self):
        self.lane('D', '- [x] U1 a done: abc1234\n- [ ] U2 b\n', STALE)
        r = self.build()['D']
        self.assertEqual(r['verdict'], 'doneopen')
        self.assertTrue(report.needs_you(r))
        text = report.render([r], 'en', self.now)
        self.assertIn('reported DONE with 1 unit open', text)   # plural fixed for every verdict line
        self.assertIn('  → Next: ' + report.run_cmd(r), text)  # the agent's "nothing left" contradicts U2
        self.assertNotIn('nothing left', text)

    def test_budget_lane_keeps_the_agents_next(self):
        self.lane('B', '- [ ] U1 a\n- [ ] U2 b\n', '**Next:** U1 — start here\n', finished_reason='deadline reached')
        text = report.render([self.build()['B']], 'en', self.now)
        self.assertIn('→ Next: U1 — start here', text)


if __name__ == '__main__':
    unittest.main()
