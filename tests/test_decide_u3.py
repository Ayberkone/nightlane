"""wave6-decide U3: "Decided for you". The morning report and the dashboard collect the `Decided:` lines this run of
a lane wrote in its progress file (not older runs'), each with its undo hint. Temp files and a temp state dir only."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime, json, os, shutil, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import dashboard_data, dashboard_page, decide, report  # noqa: E402

GOAL = """# Goal: greet

Verify-all: `python3 -c pass`

## Units

- [x] U1 Add greet(). done: abc1234
- [ ] U2 Add the docs.
"""

PROGRESS = """# Nightlane progress — NIGHTLANE-greet.md

### 2026-11-29 22:00 cycle 1 — U1
Result: an older run.
Decided: old choice from yesterday (why: whatever; to undo: nothing)

### 2026-11-30 01:10 cycle 1 — U1
Result: greet() added.
Decided: the helper lives in greet.py (why: the repo keeps one module per feature; to undo: move it into app.py).
Decided: core.py change is one hook (5 lines, calls decide.end_of_cycle) (why: allowed; to undo: delete the block)
- **Decided:** use the repo's own test runner, no pytest
**Next:** U2
"""

STARTED = '2026-11-30T01:00:00'


def write(path, text):
    with open(path, 'w') as f:
        f.write(text)


class Parse(unittest.TestCase):
    def test_line_parts(self):
        d = decide.parse_decided('the helper lives in greet.py (why: one module per feature; to undo: move it '
                                 'into app.py).')
        self.assertEqual(d['choice'], 'the helper lives in greet.py')
        self.assertEqual(d['why'], 'one module per feature')
        self.assertEqual(d['undo'], 'move it into app.py')

    def test_paren_inside_choice(self):
        d = decide.parse_decided('one hook (5 lines, calls x) (why: allowed; to undo: delete the block)')
        self.assertEqual(d['choice'], 'one hook (5 lines, calls x)')
        self.assertEqual(d['undo'], 'delete the block')

    def test_no_undo(self):
        d = decide.parse_decided('use the repo test runner')
        self.assertEqual(d, {'choice': 'use the repo test runner', 'why': '', 'undo': ''})


class ThisRun(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.progress = os.path.join(self.d, 'NIGHTLANE-greet-PROGRESS.md')
        write(self.progress, PROGRESS)

    def test_only_this_run(self):
        got = decide.decided(self.progress, STARTED)
        self.assertEqual([x['choice'] for x in got],
                         ['the helper lives in greet.py', 'core.py change is one hook (5 lines, calls decide.end_of_cycle)',
                          "use the repo's own test runner, no pytest"])
        self.assertEqual(got[0]['undo'], 'move it into app.py')
        self.assertEqual(got[0]['unit'], 'U1')

    def test_no_start_takes_all(self):
        self.assertEqual(len(decide.decided(self.progress, None)), 4)

    def test_missing_file(self):
        self.assertEqual(decide.decided(os.path.join(self.d, 'nope.md'), STARTED), [])

    def test_date_only_head_counts_from_the_start_day(self):
        write(self.progress, '### 2026-11-30 cycle 2 — U2\nDecided: x (why: y; to undo: z)\n'
                             '### 2026-11-29 cycle 1 — U1\nDecided: old (why: y; to undo: z)\n')
        self.assertEqual([x['choice'] for x in decide.decided(self.progress, STARTED)], ['x'])

    def test_repeat_shown_once(self):
        write(self.progress, PROGRESS + '\n### 2026-11-30 02:00 cycle 2 — U2\n'
                             'Decided: the helper lives in greet.py (why: again; to undo: again)\n')
        self.assertEqual(len(decide.decided(self.progress, STARTED)), 3)


class ReportAndDashboard(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.state = os.path.join(self.d, 'state')
        os.makedirs(self.state)
        self.goal = os.path.join(self.d, 'NIGHTLANE-greet.md')
        self.progress = os.path.join(self.d, 'NIGHTLANE-greet-PROGRESS.md')
        write(self.goal, GOAL)
        write(self.progress, PROGRESS)
        self.st = {'status': 'done', 'goal': self.goal, 'progress': self.progress, 'cycle': 2, 'started': STARTED,
                   'finished_at': '2026-11-30T02:00:00', 'surface': 'lane-1'}
        write(os.path.join(self.state, 'lane-1.json'), json.dumps(self.st))

    def test_report_section(self):
        r = report.lane_report('lane-1', self.st, self.state)
        self.assertEqual(len(r['decided']), 3)
        text = report.render([r], lang='en', width=200)
        self.assertIn('Decided for you:', text)
        self.assertIn('the helper lives in greet.py — to undo: move it into app.py', text)
        self.assertNotIn('old choice from yesterday', text)
        self.assertIn("use the repo's own test runner, no pytest", text)
        tr = report.render([r], lang='tr', width=200)
        self.assertIn('Senin yerine karar verilenler:', tr)
        self.assertIn('geri almak için: move it into app.py', tr)

    def test_report_without_decisions_has_no_section(self):
        write(self.progress, '### 2026-11-30 01:10 cycle 1 — U1\nResult: x\n')
        text = report.render([report.lane_report('lane-1', self.st, self.state)], lang='en', width=200)
        self.assertNotIn('Decided for you', text)

    def test_dashboard_model_and_page(self):
        at = datetime.datetime(2026, 11, 30, 2, 5).timestamp()  # five minutes after the lane finished
        model = dashboard_data.build(self.state, at=at)
        lane = next(l for l in model['lanes'] if l['surface'] == 'lane-1')
        self.assertEqual([x['undo'] for x in lane['decided']][:1], ['move it into app.py'])
        html = dashboard_page.decided_html(lane)
        self.assertIn('Decided for you', html)
        self.assertIn('move it into app.py', html)
        self.assertIn('the helper lives in greet.py', html)
        self.assertIn('Decided for you', dashboard_page.review_card(lane, at))
        self.assertIn('Decided for you', dashboard_page.done_row(lane, at))
        self.assertEqual(dashboard_page.decided_html(dict(lane, decided=[])), '')



class FakeAgent(unittest.TestCase):
    def test_decide_hint_becomes_a_decided_line(self):
        from nightlane import demo_agent
        text = ('- [ ] U4 Add the cart page.\n  - decide: keep the cart in memory (why: no database yet; to undo: '
                'add a table)\n- [ ] U5 Add the order list.\n  - decide: other\n')
        self.assertEqual(demo_agent.decisions(text, 'U4'),
                         ['keep the cart in memory (why: no database yet; to undo: add a table)'])
        self.assertEqual(demo_agent.decisions(text, 'U6'), [])


if __name__ == '__main__':
    unittest.main()
