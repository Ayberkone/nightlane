"""The report (and dashboard / --pr-body / --json) never invents an owner question.

A question is only (a) a unit's own `BLOCKED(owner): <q>` marker line under it and (b) a `**Ask:**` line in the
last progress block. Unit text that quotes the marker, `BLOCKED(owner) answered: …` and wrapped prose that happens to
start with `BLOCKED(owner)` are not questions.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, subprocess, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
from nightlane import dashboard_data, goalfile as gf, report  # noqa: E402
import test_report as base  # noqa: E402
from _fsutil import _r  # noqa: E402

NOTIFY = os.path.join(HERE, 'fixtures', 'goal-quoted-owner-markers.md')  # a real goal file that quotes the markers
ROOT = os.path.join(HERE, '..')

QUOTED = ('- [ ] U3 Answer from the notification. When a reply is read, nightlane clears that\n'
          '  BLOCKED(owner) on the unit to `BLOCKED(owner) answered: <text>`, and the lane picks it up next cycle.\n'
          '  - verify: `true`\n')
REAL = ('- [ ] U2 Pick the store.\n'
        '  - BLOCKED(owner): which database should the cache use, sqlite (my pick, no server) or redis (faster,\n'
        '    one more service)? — since 2026-11-30\n'
        '  - verify: `true`\n')
ANSWERED = '- [ ] U2 Pick the store.\n  - BLOCKED(owner) answered: sqlite\n  - verify: `true`\n'
WHOLE = ('which database should the cache use, sqlite (my pick, no server) or redis (faster, one more service)?')


class GoalParse(unittest.TestCase):
    def test_unit_text_quoting_the_marker_is_no_question(self):
        g = gf.parse_goal_text(QUOTED)
        self.assertEqual(g['owner_questions'], [])
        self.assertEqual((g['blocked'], g['ready']), (0, ['U3']))

    def test_real_marker_is_one_whole_question(self):
        g = gf.parse_goal_text(REAL)
        self.assertEqual(g['owner_questions'], [{'id': 'U2', 'question': WHOLE, 'since': '2026-11-30'}])
        self.assertEqual(g['blocked'], 1)

    def test_answered_marker_is_no_question(self):
        for text in (ANSWERED, ANSWERED.replace('answered:', 'answered -'),
                     '- [ ] U2 x\n  - BLOCKED(owner): answered: sqlite\n'):
            g = gf.parse_goal_text(text)
            self.assertEqual(g['owner_questions'], [], text)
            self.assertEqual(g['ready'], ['U2'], text)

    def test_marker_without_colon_in_prose_is_no_question(self):
        g = gf.parse_goal_text('- [ ] U1 a\n  BLOCKED(owner) lines are read by the supervisor.\n')
        self.assertEqual(g['owner_questions'], [])

    def test_real_notify_goal_file_has_no_question(self):
        g = gf.parse_goal(NOTIFY)
        self.assertEqual(g['open'], 4)  # the copy is from before any unit was ticked
        self.assertEqual(g['owner_questions'], [])
        self.assertEqual(g['blocked'], 0)

    def test_only_asks_of_the_last_block_count(self):
        p = gf.parse_progress_text(
            '### a cycle 1 — U1\nResult: x\n**Ask:** old question?\n\n'
            '### b cycle 2 — U2\nResult: y\n**Ask:** prod or staging (my pick: staging)?\n**Next:** U3 — z\n')
        self.assertEqual(p['asks'], ['prod or staging (my pick: staging)?'])

    def test_ask_named_in_backticks_is_no_question(self):
        p = gf.parse_progress_text('### b cycle 2 — U2\nResult: wrote `**Ask:** <q>` into the template\n')
        self.assertEqual(p['asks'], [])


class ReportSurfaces(unittest.TestCase):
    """Every surface reads the same facts: report rows, the `needs you` count, --pr-body, --json, the dashboard."""
    setUp, lane, build = base.ReportModel.setUp, base.ReportModel.lane, base.ReportModel.build

    def notify_lane(self):
        self.lane('N', _r(NOTIFY), '### x cycle 1 — U1\nResult: U1 done.\n**Next:** U2 — post\n',
                  finished_reason='stopped by command')

    def test_notify_goal_needs_nothing(self):
        self.notify_lane()
        rows = report.build(self.state, at=self.now)
        r = rows[0]
        self.assertEqual(r['questions'], [])
        self.assertNotEqual(r['verdict'], 'owner')
        text = report.render(rows, 'en', self.now)
        self.assertNotIn('answered: <text>', text)
        self.assertIn('none needs you', text)
        self.assertNotIn('Question:', report.render_pr_body(rows, at=self.now))
        self.assertEqual(json.loads(json.dumps(rows))[0]['questions'], [])
        d = dashboard_data.build(self.state, at=self.now)
        self.assertEqual([i for i in d['attention'] if i['kind'] == 'owner_question'], [])

    def test_quoted_marker_needs_nothing_and_real_marker_is_whole(self):
        self.lane('Q', QUOTED, finished_reason='stopped by command')
        self.lane('R', REAL)
        r = self.build()
        self.assertEqual(r['Q']['questions'], [])
        self.assertEqual(r['R']['questions'], [f'U2: {WHOLE}'])
        text = report.render(report.build(self.state, at=self.now), 'en', self.now, width=200)
        self.assertIn('1 needs you', text)
        self.assertIn(WHOLE, text)
        self.assertNotIn('answered: <text>', text)
        md = report.render_pr_body(report.build(self.state, at=self.now), at=self.now)
        self.assertIn(f'- Question: U2: {WHOLE}', md)
        self.assertEqual(md.count('Question:'), 1)

    def test_cli_json_has_no_made_up_question(self):
        self.notify_lane()
        env = dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.state,
                   NIGHTLANE_DASHBOARD_DIR=os.path.join(self.tmp, 'dash'))
        out = subprocess.run([sys.executable, '-m', 'nightlane', 'report', '--json'], cwd=ROOT, env=env,
                             capture_output=True, text=True, timeout=_fsutil.scaled(60))
        self.assertEqual(out.returncode, 0, out.stderr)
        rows = json.loads(out.stdout)
        rows = rows['lanes'] if isinstance(rows, dict) else rows
        self.assertEqual([r['questions'] for r in rows], [[]])


if __name__ == '__main__':
    unittest.main()
