"""An open question is asked once.

A lane copies an open **Ask:** into every later progress block, often reworded ("(still open from cycle 1) …"). The
prompt says it is already asked (cycle N), and the report, hand-off and dashboard show it once with "asked N times".
A lane asked the same question in 4 blocks of its progress file."""
import os, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _w  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import core, dashboard_data, goalfile, handoff, report  # noqa: E402

GOAL = """# demo

Verify-all: `python3 -m unittest`

## Units

- [x] U1 first done: abc1234
- [x] U2 second done: abc1235
- [ ] U5 fifth
- [ ] U6 sixth
"""

# the polish lane's four blocks, trimmed (same question, reworded, other units)
POLISH = """# progress

### 2026-11-30 00:20 cycle 1 — U1
Result: U1 done.
**Ask:** test_trust_prompt fails on HEAD because run.py:354 calls `b.server_args()` on a mocked backend; run.py is off-limits here — does the other lane own this fix?
**Next:** U2

### 2026-11-30 00:31 cycle 2 — U2
Result: U2 done.
**Ask:** (still open from cycle 1) test_trust_prompt fails on HEAD because run.py:354 calls `b.server_args()` on a mocked backend; does the other lane own this fix?
**Next:** U5

### 2026-11-30 00:45 cycle 3 — U5
Result: U5 done.
**Ask:** (still open from cycle 1) test_trust_prompt fails on HEAD because run.py:354 calls `b.server_args()` on a mocked backend; does the other lane own this fix?
**Next:** U6

### 2026-11-30 00:55 cycle 4 — U6
Result: U6 done.
**Ask:** `nightlane verify` says "3 unit(s) still open". Should it say "1 unit / 3 units" like the report?
**Ask:** (still open) test_trust_prompt fails on HEAD (run.py:354 `b.server_args()` on a Mocked backend). Does the run.py lane own it?
**Next:** U7
"""

TRUST = 'test_trust_prompt fails on HEAD'


class SameQuestion(unittest.TestCase):
    def test_reworded_copies_are_the_same_question(self):
        a = 'test_trust_prompt fails on HEAD because run.py:354 calls `b.server_args()` on a mocked backend; does the other lane own this fix?'
        self.assertTrue(goalfile.same_ask(a, '(still open from cycle 1) ' + a))
        self.assertTrue(goalfile.same_ask(a, a.replace('`', '').upper()))
        self.assertTrue(goalfile.same_ask(a, '(still open) test_trust_prompt fails on HEAD (run.py:354 `b.server_args()` '
                                             'on a Mocked backend). Does the run.py lane own it?'))

    def test_same_first_60_characters_is_the_same_question(self):
        head = 'should the verify command cut long commit subjects at a word boundary'
        self.assertTrue(goalfile.same_ask(head + ' or add an ellipsis?', head + ', or keep them whole?'))

    def test_different_questions_stay_apart(self):
        self.assertFalse(goalfile.same_ask('what colour should the start button be?',
                                           'what should the greeting say?'))
        self.assertFalse(goalfile.same_ask(TRUST, '`nightlane verify` says "3 unit(s) still open". Should it say '
                                                  '"1 unit / 3 units" like the report?'))
        self.assertFalse(goalfile.same_ask('', ''))


class PolishCase(unittest.TestCase):
    def setUp(self):
        self.p = goalfile.parse_progress_text(POLISH)

    def test_one_entry_asked_4_times_first_in_cycle_1(self):
        trust = [i for i in self.p['ask_info'] if TRUST in i['question']]
        self.assertEqual(len(trust), 1)
        self.assertEqual((trust[0]['times'], trust[0]['first_cycle']), (4, 1))
        self.assertEqual(len(self.p['asks']), 2)
        other = [i for i in self.p['ask_info'] if TRUST not in i['question']][0]
        self.assertEqual((other['times'], other['first_cycle']), (1, 4))

    def test_the_same_question_twice_in_one_block_is_one_ask(self):
        p = goalfile.parse_progress_text(POLISH + '\n**Ask:** (still open from cycle 1) ' + TRUST
                                         + ' because run.py:354 calls `b.server_args()` on a mocked backend; does the '
                                           'other lane own this fix?\n')
        self.assertEqual(len([a for a in p['asks'] if TRUST in a]), 1)

    def test_label(self):
        q = [a for a in self.p['asks'] if TRUST in a][0]
        label = goalfile.ask_label(self.p, q, 'en')
        self.assertTrue(label.endswith('(asked 4 times)'), label)
        self.assertFalse(label.startswith('(still open'), label)
        self.assertIn('4 kez soruldu', goalfile.ask_label(self.p, q, 'tr'))
        once = [a for a in self.p['asks'] if TRUST not in a][0]
        self.assertEqual(goalfile.ask_label(self.p, once, 'en'), once)

    def test_no_progress_no_asks(self):
        p = goalfile.parse_progress_text('')
        self.assertEqual((p['asks'], p['ask_info']), ([], []))


class Surfaces(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.goal, self.prog = os.path.join(self.d, 'NIGHTLANE-demo.md'), os.path.join(self.d, 'NIGHTLANE-demo-PROGRESS.md')
        _w(self.goal, GOAL)
        _w(self.prog, POLISH)
        self.state = os.path.join(self.d, 'state')
        os.makedirs(self.state)
        self.st = {'goal': self.goal, 'progress': self.prog, 'cwd': self.d, 'status': 'running', 'cycle': 5,
                   'max_cycles': 25, 'max_agents': 3, 'deadline': '2026-11-30T22:39:00'}

    def test_prompt_says_already_asked_and_go_on(self):
        text = core.rules(self.st, 'LANE')
        self.assertIn('Already asked and still open', text)
        self.assertIn('(cycle 1, asked 4 times)', text)
        self.assertIn('(cycle 4)', text)
        self.assertIn('go on with other units', text)
        self.assertEqual(text.count(TRUST), 1)

    def test_prompt_without_open_asks_says_nothing(self):
        _w(self.prog, '# progress\n\n### 2026-11-30 00:20 cycle 1 — U1\nResult: ok\n**Next:** U2\n')
        self.assertNotIn('Already asked', core.rules(self.st, 'LANE'))
        self.assertEqual(core.asked_rules({'progress': None}), '')

    def test_report_shows_it_once_with_count(self):
        r = report.lane_report('LANE', self.st, state_dir=self.state)
        trust = [q for q in r['questions'] if TRUST in q]
        self.assertEqual(len(trust), 1)
        self.assertIn('asked 4 times', trust[0])

    def test_report_renders_the_count_in_the_report_language(self):
        r = report.lane_report('LANE', self.st, state_dir=self.state)
        tr = report.render([r], lang='tr', width=400)
        self.assertIn('(4 kez soruldu)', tr)
        self.assertNotIn('asked 4 times', tr)
        self.assertIn('(asked 4 times)', report.render([r], lang='en', width=400))

    def test_dashboard_one_attention_item(self):
        at = 1_800_000_000
        lane = dashboard_data.build_lane(self.d, 'LANE', self.st, None, at, {})
        trust = [a for a in lane['asks'] if TRUST in a]
        self.assertEqual(len(trust), 1)
        self.assertIn('asked 4 times', trust[0])
        items = [i for i in dashboard_data.attention_items(lane, at) if TRUST in i['message']]
        self.assertEqual(len(items), 1)

    def test_handoff_writes_a_reworded_manager_question_once(self):
        prog = ('# p\n\n### 2026-11-30 10:00 cycle 1 — U1\nResult: a\n**Ask(manager):** may I add one line to '
                'the report render in report.py for the tests status?\n')
        _w(self.prog, prog)
        self.assertIsNotNone(handoff.write_asks('LANE', self.st, state_dir=self.state))
        _w(self.prog, prog + '\n### 2026-11-30 11:00 cycle 2 — U2\nResult: b\n**Ask(manager):** (still open from '
                             'cycle 1) may I add one line to the `report` render in report.py for the tests status?\n')
        self.assertIsNone(handoff.write_asks('LANE', self.st, state_dir=self.state))
        with open(handoff.path(self.state)) as f:
            self.assertEqual(f.read().count('may I add one line'), 1)


if __name__ == '__main__':
    unittest.main()
