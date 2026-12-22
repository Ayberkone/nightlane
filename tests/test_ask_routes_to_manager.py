"""Questions that belong to the manager go to the manager, not the owner.

`**Ask(manager):**` in a progress block, or an owner Ask / BLOCKED(owner) about a file the goal's HARD RULES give to
another lane (or about another lane's work), goes to the manager's hand-off file as "for the manager"; the owner
report and notifications leave it out. A product question still goes to the owner."""
import os, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _w  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import core, goalfile, handoff, plan, report  # noqa: E402

GOAL = """# demo

Verify-all: `python3 -m unittest`

## HARD RULES
- Work only in this worktree on branch `nightlane/demo`. Commit once per unit. Never push.
- Lanes run in parallel: `batch-supervisor2` (supervisor.py, doctor.py, config) and `batch-reportfix` (report.py,
  goalfile.py, dashboard_data.py: it is changing how owner questions are collected). Your files: core.py (prompt),
  run.py/headless.py (lane start), handoff.py, their tests.
- CHANGELOG.md and docs/reference/*.md get new lines only.
- Never write to `~/.claude.json` from a test.

## Units

- [x] U1 first done: abc1234
- [ ] U2 second
  - BLOCKED(owner): may I rework the question list in dashboard_data.py? — since 2026-11-30
- [ ] U3 third
  - BLOCKED(owner): should the button be blue or green? — since 2026-11-30
- [ ] U4 fourth
"""

PROGRESS = """# progress

### 2026-11-30 10:00 cycle 1 — U1
Result: did U1
**Ask:** old question, closed
**Next:** U2

### 2026-11-30 11:00 cycle 2 — U2
Result: did U2
**Ask(manager):** may I add one line to the report's render?
**Ask:** is run.py:354 in the supervisor lane's branch going to change?
**Ask:** the headless runner in supervisor.py swallows errors: may I fix it?
**Ask:** should batch-reportfix's question list keep the old order?
**Ask:** can I change another lane's work in the dashboard?
**Ask:** what colour should the start button be?
**Ask:** may I change core.py's prompt wording?
**Next:** U4
"""


class OffLimits(unittest.TestCase):
    def test_files_and_lanes_of_other_lanes_not_mine(self):
        lim = goalfile.off_limits(GOAL)
        for f in ('supervisor.py', 'doctor.py', 'report.py', 'goalfile.py', 'dashboard_data.py'):
            self.assertIn(f, lim['files'])
        for f in ('core.py', 'run.py', 'headless.py', 'handoff.py', 'CHANGELOG.md', '.claude.json'):
            self.assertNotIn(f, lim['files'])
        self.assertEqual(lim['lanes'], {'batch-supervisor2', 'batch-reportfix'})

    def test_no_hard_rules_means_nothing_is_off_limits(self):
        self.assertEqual(goalfile.off_limits('# x\n\n- [ ] U1 a\n'), {'files': set(), 'lanes': set()})
        self.assertFalse(goalfile.for_manager('may I change report.py?', goalfile.off_limits('')))

    def test_which_questions_are_for_the_manager(self):
        lim = goalfile.off_limits(GOAL)
        yes = ['is run.py:354 in the supervisor lane\'s branch going to change?',  # another lane's work
               'the headless runner in supervisor.py swallows errors: may I fix it?',
               "should batch-reportfix's question list keep the old order?",
               "can I change another lane's work in the dashboard?",
               'may I rework the question list in dashboard_data.py?']
        no = ['what colour should the start button be?', "may I change core.py's prompt wording?",
              'is the supervisor.pyc file needed?', 'should myreport.py exist?']
        for q in yes:
            self.assertTrue(goalfile.for_manager(q, lim), q)
        for q in no:
            self.assertFalse(goalfile.for_manager(q, lim), q)


class Parsing(unittest.TestCase):
    def test_ask_manager_is_read_and_is_not_an_owner_ask(self):
        p = goalfile.parse_progress_text(PROGRESS)
        self.assertEqual(p['manager_asks'], ["may I add one line to the report's render?"])
        self.assertNotIn("may I add one line to the report's render?", p['asks'])
        self.assertEqual(p['entries'][0]['manager_asks'], [])

    def test_ask_manager_inside_code_does_not_count(self):
        p = goalfile.parse_progress_text('### x cycle 1 — U1\nwrite `**Ask(manager):** x` for those\n')
        self.assertEqual(p['manager_asks'], [])

    def test_blocked_owner_about_an_off_limits_file_is_a_manager_question(self):
        g = goalfile.parse_goal_text(GOAL)
        self.assertEqual([q['id'] for q in g['owner_questions']], ['U3'])
        self.assertEqual([(q['id'], q['question']) for q in g['manager_questions']],
                         [('U2', 'may I rework the question list in dashboard_data.py?')])
        self.assertEqual(g['blocked'], 2)  # the unit still waits: only who answers changes


class Routing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-demo.md'); _w(self.goal, GOAL)
        self.progress = os.path.join(self.tmp, 'NIGHTLANE-demo-PROGRESS.md'); _w(self.progress, PROGRESS)
        self.st = {'status': 'running', 'goal': self.goal, 'progress': self.progress, 'cycle': 2,
                   'deadline': '2026-11-30T20:00:00'}

    def test_owner_report_keeps_only_owner_questions(self):
        r = report.lane_report('LANE', self.st, state_dir=self.state)
        self.assertEqual(r['questions'], ['U3: should the button be blue or green?',
                                          'what colour should the start button be?',
                                          "may I change core.py's prompt wording?"])
        mq = r['manager_questions']
        self.assertIn('U2: may I rework the question list in dashboard_data.py?', mq)
        self.assertIn("may I add one line to the report's render?", mq)
        self.assertIn('the headless runner in supervisor.py swallows errors: may I fix it?', mq)
        self.assertEqual(len(mq), 6)
        text = report.render([r], lang='en')
        self.assertNotIn('supervisor.py swallows', text)
        self.assertIn('start button', text)

    def test_handoff_block_lists_them_for_the_manager(self):
        self.st.update(status='finished', finished_at='2026-11-30T12:00:00', finished_reason='model reported DONE')
        b = handoff.block('LANE', self.st)
        self.assertIn('- Questions for the manager:', b)
        self.assertIn("  - may I add one line to the report's render?", b)
        owner = b.split('- Questions for the manager:')[0]
        self.assertNotIn('supervisor.py', owner.split('- Questions for the owner:')[1])

    def test_open_manager_asks_go_to_the_handoff_file_once(self):
        p = handoff.write_asks('LANE', self.st, state_dir=self.state)
        self.assertEqual(p, os.path.join(self.state, 'handoff.md'))
        first = _r(p)
        self.assertIn('NIGHTLANE-demo.md asks the manager', first)
        self.assertIn('for the manager', first)
        self.assertIn("may I add one line to the report's render?", first)
        self.assertIn('U2: may I rework the question list in dashboard_data.py?', first)
        self.assertNotIn('start button', first)
        self.assertIsNone(handoff.write_asks('LANE', self.st, state_dir=self.state))
        self.assertEqual(_r(p), first)
        # a new question later adds only that one
        _w(self.progress, PROGRESS + '\n### 2026-11-30 12:00 cycle 3 — U4\n**Ask(manager):** may I merge U1 now?\n')
        handoff.write_asks('LANE', self.st, state_dir=self.state)
        after = _r(p)
        self.assertEqual(after.count('may I merge U1 now?'), 1)
        self.assertEqual(after.count("may I add one line to the report's render?"), 1)

    def test_no_manager_asks_writes_nothing(self):
        _w(self.progress, '### x cycle 1 — U1\n**Ask:** what colour?\n')
        _w(self.goal, '# g\n\n## Units\n\n- [ ] U1 a\n')
        self.assertIsNone(handoff.write_asks('LANE', self.st, state_dir=self.state))
        self.assertFalse(os.path.exists(os.path.join(self.state, 'handoff.md')))

    def test_cmux_notification_leaves_manager_questions_out(self):
        from nightlane.backends import cmux_notify
        qs = cmux_notify.questions(self.goal)
        self.assertIn('blue or green', qs)
        self.assertNotIn('dashboard_data.py', qs)


class Words(unittest.TestCase):
    def test_cycle_rules_and_goal_template_name_ask_manager(self):
        st = {'max_agents': 3, 'deadline': '2026-11-30T20:00:00', 'cycle': 1, 'max_cycles': 5}
        self.assertIn('**Ask(manager):**', core.rules(st, 'LANE'))
        self.assertIn("another lane's work", core.rules(st, 'LANE'))
        src = _r(plan.__file__)
        self.assertIn('**Ask(manager):**', src)


if __name__ == '__main__':
    unittest.main()
