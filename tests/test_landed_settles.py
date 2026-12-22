"""s63: a landed lane stops asking. Its open questions are history once `nightlane land` took it into its base.

`nightlane status --all` kept "needs you: U3: blocked by nightlane's checks …" on rows that already end "· landed
into main at <sha>" (15–16 Dec, three rows for a day): decide.current_reason re-read the goal and found the open
unit. Since d2e6992 `nightlane answer` on a landed lane only records the answer, so "needs you" there is a lie.

A landed lane with open units reads "landed with U3 open" (every open id, or "(+N more)" past three) in
`status --all`, the report, the dashboard and the launcher note, never "needs you", and the morning report does not
count it. With no open unit it reads as before (SETTLED, landed). A lane that has not landed keeps "needs you"
exactly as today. The supervisor's close rule and `tabs.stays` no longer keep a landed lane's tab open for an open
question or a "needs you" end; someone typing in it after it finished still keeps it. Temp state, fake data only:
no real tab, backend or agent is touched."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, os, shutil, subprocess, sys, tempfile, time, unittest  # noqa: E401,E402
from unittest import mock  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from _fsutil import _w, _wj  # noqa: E402

from nightlane import core, decide, launcher, report, supervisor, tabs  # noqa: E402
from nightlane import dashboard_data as dd  # noqa: E402

HEAD = '# g\n\n## Units\n\n- [x] U1 first. done: a1b2c3d\n- [x] U2 second. done: b2c3d4e\n'
RULES = HEAD + ('- [ ] U3 third\n  - REJECTED(nightlane): tests: 2 new failures — 2026-12-15\n'
                '  - REJECTED(nightlane): tests: 2 new failures (t.A.b) — 2026-12-15\n'
                '  - BLOCKED(nightlane): rejected twice, see above\n')
OWNER = HEAD + '- [ ] U3 third\n  - BLOCKED(owner): keep the old flag name? — since 2026-12-15\n'
MANY = ('# g\n\n## Units\n\n- [x] U1 first. done: a1b2c3d\n'
        '- [ ] U2 two\n  - BLOCKED(owner): which port? — since 2026-12-15\n'
        + ''.join(f'- [ ] U{n} more after:U2\n' for n in range(3, 7)))
SETTLED_GOAL = HEAD + '- [x] U3 third. done: c3d4e5f\n'
OPEN_DONE = HEAD + '- [ ] U3 third\n'  # the agent said DONE with U3 still open
PROG = '# progress\n\n### 2026-12-15 cycle 5 — U3\nResult: U3 waits.\n**Ask:** keep the old flag name? (recommended: yes)\n'
SHA = 'c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2'


def iso(t):
    return dt.datetime.fromtimestamp(t).isoformat(timespec='seconds')


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        for p in (mock.patch.object(core, 'STATE_DIR', self.state),
                  mock.patch.dict(os.environ, {'NIGHTLANE_DASH_TABS': 'off', 'NIGHTLANE_LANG': 'en'})):
            p.start()
            self.addCleanup(p.stop)
        self.now = time.time()
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md')
        self.prog = os.path.join(self.tmp, 'NIGHTLANE-x-PROGRESS.md')

    def lane(self, text, landed=True, prog=None, reason=None, **kw):
        """A finished lane: its saved reason is the one the goal gave when it ended (as the real lane's was)."""
        _w(self.goal, text)
        if prog:
            _w(self.prog, prog)
        st = {'status': 'finished', 'goal': self.goal, 'progress': self.prog if prog else None,
              'finished_reason': reason or decide.waiting_end(self.goal), 'cycle': 5, 'max_cycles': 9,
              'start_units': 0, 'started': iso(self.now - 900), 'finished_at': iso(self.now - 120),
              'branch': 'nightlane/x', 'launcher': 'run', 'workspace': 'UUID-L', 'backend': 'cmux'}
        if landed:
            st['landed'] = {'into': 'main', 'sha': SHA, 'at': iso(self.now - 60),
                            'proven': [u for u in ('U1', 'U2', 'U3') if f'[x] {u} ' in text]}
        st.update(kw)
        _wj(os.path.join(self.state, 'L1.json'), st)
        return st

    def status_all(self):
        env = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_CONFIG='/dev/null', HOME=self.tmp,
                   NIGHTLANE_NO_NOTIFY='1', PYTHONPATH=ROOT + os.pathsep + os.environ.get('PYTHONPATH', ''))
        env.pop('CMUX_SURFACE_ID', None)
        r = subprocess.run([sys.executable, '-m', 'nightlane', 'status', '--all'], capture_output=True, text=True,
                           env=env, cwd=self.tmp, timeout=_fsutil.scaled(30))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = [x for x in r.stdout.splitlines() if 'NIGHTLANE-x.md' in x]
        self.assertEqual(len(rows), 1, r.stdout)
        return rows[0]

    def rendered(self, st):
        r = report.lane_report('L1', st, self.state)
        return r, report.render([r], lang='en', at=self.now, width=160)

    def dash_lane(self):
        data = dd.build(self.state, at=self.now)
        lane = next(x for x in data['lanes'] if x['surface'] == 'L1')
        return lane, [i for i in data['attention'] if i['lane'] == 'L1']


class LandedWithOpenUnits(Base):
    """(a) landed, a unit still open or blocked: "landed with U3 open", never "needs you"."""

    def test_the_reason_says_what_was_left_open(self):
        st = self.lane(RULES)
        self.assertTrue(st['finished_reason'].startswith(decide.NEEDS_YOU))  # what the lane said when it ended
        self.assertEqual(decide.current_reason(st), 'landed with U3 open')

    def test_an_owner_question_left_open_reads_the_same(self):
        self.assertEqual(decide.current_reason(self.lane(OWNER, prog=PROG)), 'landed with U3 open')

    def test_past_three_open_units_it_says_how_many_more(self):
        self.assertEqual(decide.current_reason(self.lane(MANY)), 'landed with U2, U3, U4 open (+2 more)')

    def test_a_lane_that_said_done_with_a_unit_open(self):
        st = self.lane(OPEN_DONE, reason='model reported DONE')
        self.assertEqual(decide.current_reason(st), 'landed with U3 open')
        r, out = self.rendered(st)
        self.assertFalse(report.needs_you(r), out)

    def test_the_landed_copy_is_read_once_the_worktree_is_gone(self):
        st = self.lane(RULES)
        copy = os.path.join(self.state, 'landed', 'app', 'NIGHTLANE-x.md')
        os.makedirs(os.path.dirname(copy))
        _w(copy, RULES)
        os.remove(self.goal)
        st['landed']['repo'] = os.path.join(self.tmp, 'gone', 'app')
        self.assertEqual(decide.current_reason(st), 'landed with U3 open')

    def test_a_landed_lane_whose_goal_is_gone_does_not_say_needs_you(self):
        st = self.lane(RULES)
        os.remove(self.goal)
        self.assertFalse(decide.current_reason(st).startswith(decide.NEEDS_YOU), decide.current_reason(st))

    def test_status_all_row(self):
        self.lane(RULES)
        row = self.status_all()
        self.assertNotIn('needs you', row)
        self.assertIn('with U3 open', row)
        self.assertIn('landed into main at c3d4e5f', row)

    def test_report_neither_says_nor_counts_needs_you(self):
        for text, prog in ((RULES, None), (OWNER, PROG)):
            with self.subTest(goal=text.splitlines()[-1]):
                r, out = self.rendered(self.lane(text, prog=prog))
                self.assertFalse(report.needs_you(r), out)
                self.assertNotIn(r['verdict'], report.NEEDS_YOU)
                head, body = out.split('\n', 1)
                self.assertNotIn('1 needs you', head)  # the header's "none needs you" is right
                self.assertNotIn('needs you', body.lower())
                self.assertNotIn('waiting on the owner', out)
                self.assertIn('landed with U3 open', out)
                self.assertIn('1 lane', out.splitlines()[0])

    def test_dashboard_reason_and_no_needs_you_item(self):
        for text, prog in ((RULES, None), (OWNER, PROG)):
            with self.subTest(goal=text.splitlines()[-1]):
                self.lane(text, prog=prog)
                lane, items = self.dash_lane()
                self.assertEqual(lane['reason'], 'landed with U3 open')
                self.assertNotEqual(lane['state'], 'needs-you')
                self.assertEqual(items, [])

    def test_the_launcher_note_does_not_ask(self):
        st = self.lane(OWNER, prog=PROG)
        text = launcher._end_text(st, 'NIGHTLANE-x.md')
        self.assertNotIn('needs you', text)
        self.assertNotIn('asks the owner', text)
        self.assertIn('landed with U3 open', text)


REVIEW_GOAL = ('# g\n\n## Units\n\n- [x] U1 first. done: a1b2c3d\n'
               '- [ ] R1 Review finding: x (a.py:1)\n  - AC: fixed, with a test that shows it\n')
MUST = {'kind': 'must-fix', 'where': 'a.py:1', 'what': 'x breaks y', 'why': 'z'}


class LandedWithAReviewFindingOpen(Base):
    """Review round 2: a lane that ran out of cycles with an R unit open and was then landed. The report said
    "landed with R1 open" on the head line, then "➜ needs you: 1 review must-fix left open" and counted it in
    the header. Landed, the finding is history: it stays listed under "⚠ Open review findings", not as needs you."""

    def review_lane(self, landed=True):
        # start_units=1: U1 was ticked before this run, so the not-landed outcome reaches the review check
        return self.lane(REVIEW_GOAL, landed=landed, reason='model reported DONE', start_units=1,
                         review={'rounds': [{'round': 1, 'must_fix': [MUST], 'units': ['R1']}]})

    def test_the_report_neither_says_nor_counts_needs_you(self):
        r, out = self.rendered(self.review_lane())
        self.assertEqual(r['open_findings'], ['a.py:1 — x breaks y'])  # the finding is still known
        self.assertFalse(report.needs_you(r), out)
        self.assertNotEqual(r['outcome'], 'r_needs_review')
        head, body = out.split('\n', 1)
        self.assertNotIn('1 needs you', head)
        self.assertNotIn('needs you', body.lower())
        self.assertIn('landed with R1 open', out)
        self.assertIn('a.py:1 — x breaks y', body)  # listed under the open findings block

    def test_not_landed_it_still_needs_you(self):
        r, out = self.rendered(self.review_lane(landed=False))
        self.assertTrue(report.needs_you(r))
        self.assertEqual(r['outcome'], 'r_needs_review')
        self.assertIn('1 needs you', out.splitlines()[0])


class LandedNothingOpen(Base):
    """(b) landed, nothing open any more: today's SETTLED / landed."""

    def test_settled_and_landed(self):
        st = self.lane(SETTLED_GOAL, reason=decide.NEEDS_YOU + 'U3: keep the old flag name?')
        self.assertEqual(decide.current_reason(st), decide.SETTLED)
        row = self.status_all()
        self.assertIn(decide.SETTLED, row)
        self.assertIn('landed into main at c3d4e5f', row)
        self.assertNotIn('landed with', row)
        self.assertNotIn('needs you', row)

    def test_done_and_landed_keeps_its_reason(self):
        st = self.lane(SETTLED_GOAL, reason='model reported DONE')
        self.assertEqual(decide.current_reason(st), 'model reported DONE')
        r, out = self.rendered(st)
        self.assertEqual(r['verdict'], 'done')
        self.assertNotIn('landed with', out)


class NotLanded(Base):
    """(c) a lane that has not landed keeps "needs you" exactly as today."""

    def test_reason_status_report_and_dashboard(self):
        st = self.lane(RULES, landed=False)
        self.assertEqual(decide.current_reason(st), st['finished_reason'])
        self.assertTrue(st['finished_reason'].startswith('needs you: U3: blocked by nightlane'))
        self.assertIn('needs you: U3: blocked by nightlane', self.status_all())
        r, out = self.rendered(st)
        self.assertTrue(report.needs_you(r))
        self.assertEqual(r['verdict'], 'rulesblocked')
        self.assertIn('1 needs you', out.splitlines()[0])
        self.assertNotIn('landed with', out)

    def test_owner_question_still_asks_everywhere(self):
        st = self.lane(OWNER, landed=False, prog=PROG)
        self.assertEqual(decide.current_reason(st), 'needs you: U3: keep the old flag name?')
        r, out = self.rendered(st)
        self.assertEqual(r['verdict'], 'owner')
        lane, items = self.dash_lane()
        self.assertEqual(lane['reason'], 'needs you: U3: keep the old flag name?')
        self.assertTrue(any(i['kind'] == 'owner_question' for i in items), items)
        self.assertIn('asks the owner', launcher._end_text(st, 'NIGHTLANE-x.md'))

    def test_close_rule_keeps_the_tab(self):
        st = self.lane(RULES, landed=False)
        m = {'handoff': st['finished_at']}
        self.assertTrue(supervisor.close_blocker('L1', st, m).startswith('needs you: U3'))
        st = self.lane(OWNER, landed=False, prog=PROG)
        self.assertIn('open question', supervisor.close_blocker('L1', st, m))
        self.assertIn('open question', tabs.stays('L1', st, mem={'L1': m}))


class LandedTabCloses(Base):
    """(d) the close rule gives no reason for a landed lane's open question or "needs you" end."""

    def test_close_blocker_lets_it_go(self):
        for text, prog in ((RULES, None), (OWNER, PROG)):
            with self.subTest(goal=text.splitlines()[-1]):
                st = self.lane(text, prog=prog)
                m = {'handoff': st['finished_at']}
                self.assertIsNone(supervisor.close_blocker('L1', st, m))
                self.assertEqual(tabs.stays('L1', st, mem={'L1': m}), '')

    def test_an_asked_question_left_open_does_not_keep_it(self):
        st = self.lane(OWNER, questions=[{'id': 'q1', 'question': 'Keep the old flag name?', 'options': ['yes', 'no']}])
        m = {'handoff': st['finished_at']}
        self.assertIsNone(supervisor.close_blocker('L1', st, m))
        self.assertEqual(tabs.stays('L1', st, mem={'L1': m}), '')

    def test_someone_typing_after_it_finished_still_keeps_it(self):
        st = self.lane(OWNER, prog=PROG, human_at=iso(self.now - 30), summary_at=1.0)
        m = {'handoff': st['finished_at']}
        self.assertIn('someone typed here', tabs.stays('L1', st, mem={'L1': m}))
        self.assertFalse(supervisor.closable('L1', st, m, {}))


if __name__ == '__main__':
    unittest.main()
