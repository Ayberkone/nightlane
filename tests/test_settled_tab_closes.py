"""A finished lane's tab closes once its question was settled another way.

stale-cards (e2c6ef2) drops a finished lane's "needs you" card once its question no longer waits on the owner: the
unit was ticked, its BLOCKED(owner) line turned into BLOCKED(wait) or was removed, or the lane's worktree is gone
(decide.settled_question / settled_ask / questions_history / current_reason). The tab-closing side still kept the tab:
supervisor.open_questions listed every asked record and **Ask:** line as it was, close_blocker read the "needs you:"
reason saved when the lane ended, and both close_blocker and tabs.stays skipped only landed lanes. The owner drowned in
idle panes for questions the page no longer showed.

Every place that keeps a finished tab open for a question now gives the cards' answer:
(1) settled another way: close_blocker gives no reason, tabs.stays lets `nightlane tabs close` (and the dashboard's
    close suggestion) close it, close_finished goes on to the screen check instead of logging "stays open", and the
    daemon stays up to close it (supervisor.live);
(2) still open: the tab stays, and the reason names the question that is still open, not a settled one; a "needs you"
    end that still waits (here: rejected twice by nightlane's checks) keeps it in tabs.stays as in close_blocker.

Temp state, fake backend, fake records: no real tab, backend or agent is touched, nothing sleeps."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, os, shutil, sys, tempfile, time, unittest  # noqa: E401,E402
from unittest import mock  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from _fsutil import _w, _wj  # noqa: E402

from nightlane import core, decide, goalfile, supervisor, tabs  # noqa: E402

DAY = 86400
Q = 'Which colour for the second series?'
Q2 = 'Which port does the bot listen on?'
UNTIED = 'Keep the legend under the chart?'
HEAD = '# g\n\n## Units\n\n- [x] U1 Draw the chart. done: a1b2c3d\n'
ASKED = HEAD + f'- [ ] U2 Colour the second series\n  - BLOCKED(owner): {Q} — since {{since}}\n'
# what the manager did once the owner settled it on the live system
TICKED = HEAD + f'- [x] U2 Colour the second series. done: b2c3d4e\n  - BLOCKED(owner): {Q} — since {{since}}\n'
TICKED_CLEAN = HEAD + '- [x] U2 Colour the second series. done: b2c3d4e\n'
WAITS = HEAD + '- [ ] U2 Colour the second series\n  - BLOCKED(wait): until 2026-12-23 (the owner sets it live)\n'
REMOVED = HEAD + '- [ ] U2 Colour the second series\n'
TWO = ASKED + f'- [ ] U3 Bot port\n  - BLOCKED(owner): {Q2} — since {{since}}\n'
TWO_ONE_SETTLED = TICKED_CLEAN + f'- [ ] U3 Bot port\n  - BLOCKED(owner): {Q2} — since {{since}}\n'
RULES = HEAD + ('- [ ] U2 Colour the second series\n'
                '  - REJECTED(nightlane): tests: 2 new failures — 2026-12-15\n'
                '  - REJECTED(nightlane): tests: 2 new failures (t.A.b) — 2026-12-15\n'
                '  - BLOCKED(nightlane): rejected twice, see above\n')
PROG = ('# progress\n\n### 2026-12-16 cycle 3 — U2\nResult: U2 needs the owner\'s pick.\n'
        f'**Ask:** q1 — {Q} (recommended: blue, it reads on white)\n**Next:** U2 once q1 is answered.\n')
PROG_PLAIN = ('# progress\n\n### 2026-12-16 cycle 3 — U2\nResult: U2 needs the owner\'s pick.\n'
              f'**Ask:** {Q} (recommended: blue, it reads on white)\n**Next:** U2 once it is answered.\n')
PROG_TWO = PROG + f'**Ask:** q2 — {Q2} (recommended: 8080)\n'


def iso(t):
    return dt.datetime.fromtimestamp(t).isoformat(timespec='seconds')


def day(t):
    return dt.datetime.fromtimestamp(t).date().isoformat()


class FakeBackend:
    """Just enough of a terminal backend for close_finished to get past the close rule: the screen cannot be read and
    the tab is there, so it stops before any close (and records what it was asked)."""

    def __init__(self):
        self.calls = []

    def read_screen(self, s):
        self.calls.append(('read_screen', s))
        return None

    def tab_exists(self, s):
        self.calls.append(('tab_exists', s))
        return True

    def close_tab(self, s, ws=None):  # never reached here: a test that gets this far fails loudly
        raise AssertionError(f'close_tab({s!r}) called from a test')


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        sup = os.path.join(self.state, 'supervisor')
        os.makedirs(sup)
        self.backend = FakeBackend()
        for p in (mock.patch.object(core, 'STATE_DIR', self.state),
                  mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'MEM', os.path.join(sup, 'mem.json')),
                  mock.patch.object(supervisor, 'bk', lambda s=None: self.backend),
                  mock.patch.dict(os.environ, {'NIGHTLANE_CLOSE_FINISHED_TABS': 'on', 'NIGHTLANE_LANG': 'en'})):
            p.start()
            self.addCleanup(p.stop)
        self.now = time.time()
        self.asked_at = self.now - 2 * DAY
        self.wt = os.path.join(self.tmp, 'wt')
        plans = os.path.join(self.wt, '.claude', 'plans', 'active')
        os.makedirs(plans)
        self.goal = os.path.join(plans, 'NIGHTLANE-x.md')
        self.prog = os.path.join(plans, 'NIGHTLANE-x-PROGRESS.md')

    def text(self, t):
        return t.replace('{since}', day(self.asked_at))

    def question(self, qid, text):
        return {'id': qid, 'question': text, 'options': ['yes', 'no'], 'recommended': 1, 'since': iso(self.asked_at)}

    def make_lane(self, asked, now=None, prog=PROG, questions=None, reason=None, **kw):
        """A finished lane nightlane's `run` opened a tab for, not landed, its summary ran and its hand-off went out.
        It ended on goal `asked` (its saved reason is the one that goal gave); then the manager edited the goal to
        `now` (None: nobody touched it)."""
        _w(self.goal, self.text(asked))
        if prog:
            _w(self.prog, prog)
        st = {'status': 'finished', 'goal': self.goal, 'progress': self.prog if prog else None,
              'finished_reason': reason or decide.waiting_end(self.goal), 'cycle': 3, 'max_cycles': 9,
              'started': iso(self.now - 3 * 3600), 'deadline': iso(self.now + 3 * 3600),  # supervisor.lanes needs it
              'finished_at': iso(self.now - 3600), 'summary_at': self.now - 3500,
              'branch': 'nightlane/x', 'worktree': self.wt, 'repo': self.wt, 'backend': 'cmux', 'launcher': 'run',
              'workspace': 'UUID-L', 'questions': [self.question('q1', Q)] if questions is None else questions}
        st.update(kw)
        if now is not None:
            _w(self.goal, self.text(now))
        _wj(os.path.join(self.state, 'L1.json'), st)
        self.m = {'handoff': st['finished_at'], 'handled': st['finished_at']}
        return st

    def blocker(self, st):
        return supervisor.close_blocker('L1', st, self.m)

    def stays(self, st):
        return tabs.stays('L1', st, mem={'L1': self.m})

    def close_finished(self, st):
        """One close_finished pass; returns what it logged as the reason the tab stays ('' for none)."""
        self.backend.calls.clear()
        self.assertFalse(supervisor.close_finished('L1', st, self.m, {}, self.now))
        return self.m.get('close_kept') or ''


# ---------------------------------------------------------------- (1) settled another way: the tab is free
class SettledTabCloses(Base):
    """(1) A finished lane whose question the goal no longer waits on keeps no tab open for it."""

    def assertFree(self, st):
        self.assertIsNone(self.blocker(st))
        self.assertEqual(self.stays(st), '')
        self.assertEqual(self.close_finished(st), '')
        self.assertIn(('read_screen', 'L1'), self.backend.calls)  # past the close rule, on to the screen check

    def test_guard_the_goal_still_waits_so_the_tab_stays(self):
        st = self.make_lane(ASKED)
        self.assertTrue(st['finished_reason'].startswith(decide.NEEDS_YOU), st['finished_reason'])
        self.assertIn(Q, self.blocker(st))
        self.assertIn(Q, self.stays(st))
        self.assertIn(Q, self.close_finished(st))
        self.assertNotIn(('read_screen', 'L1'), self.backend.calls)

    def test_the_unit_was_ticked_and_its_blocked_line_left(self):
        self.assertFree(self.make_lane(ASKED, TICKED))

    def test_the_unit_was_ticked_and_its_blocked_line_removed(self):
        self.assertFree(self.make_lane(ASKED, TICKED_CLEAN))

    def test_the_question_became_a_wait(self):
        # a dated wait stops blocking on its day: pin the day before it, so the test means the same after 23 Dec
        with mock.patch.object(goalfile, 'today', lambda: dt.date(2026, 12, 16)):
            self.assertFree(self.make_lane(ASKED, WAITS))

    def test_the_question_line_was_removed(self):
        self.assertFree(self.make_lane(ASKED, REMOVED))

    def test_a_plain_ask_line_settles_with_its_unit(self):
        self.assertFree(self.make_lane(ASKED, TICKED_CLEAN, prog=PROG_PLAIN, questions=[]))

    def test_a_needs_you_end_alone_settles_with_its_unit(self):
        # no asked record, no progress file: only the "needs you: U2: …" reason saved at the end held the tab
        st = self.make_lane(ASKED, TICKED_CLEAN, prog=None, questions=[])
        self.assertTrue(st['finished_reason'].startswith(decide.NEEDS_YOU + 'U2: '), st['finished_reason'])
        self.assertEqual(decide.current_reason(st), decide.SETTLED)
        self.assertFree(st)

    def test_an_answered_question_with_its_unit_ticked(self):
        # the plain path: answered with `nightlane answer`, the unit ticked; the saved "needs you" end held the tab
        q = dict(self.question('q1', Q), answered={'choice': 'yes', 'at': iso(self.now - 60)})
        self.assertFree(self.make_lane(ASKED, TICKED_CLEAN, prog=None, questions=[q]))

    def test_a_lane_whose_worktree_is_gone(self):
        # answering it only records (d2e6992): its questions are history, as the cards already say
        st = self.make_lane(ASKED)
        shutil.rmtree(self.wt)
        self.assertTrue(decide.questions_history(st))
        self.assertFree(st)

    def test_the_daemon_stays_up_to_close_it(self):
        # supervisor.live keeps the daemon up while a closable finished tab has no close blocker
        st = self.make_lane(ASKED, TICKED_CLEAN)
        _wj(supervisor.MEM, {'L1': self.m})
        self.assertTrue(supervisor.live(at=self.now))

    def test_guard_the_daemon_does_not_stay_up_for_a_tab_that_waits(self):
        self.make_lane(ASKED)
        _wj(supervisor.MEM, {'L1': self.m})
        self.assertFalse(supervisor.live(at=self.now))


# ---------------------------------------------------------------- (2) still open: the tab stays
class OpenQuestionKeepsTab(Base):
    """(2) A question the goal still waits on keeps the tab, named as it is now."""

    def test_one_of_two_settled_the_other_keeps_the_tab(self):
        st = self.make_lane(TWO, TWO_ONE_SETTLED, prog=PROG_TWO,
                            questions=[self.question('q1', Q), self.question('q2', Q2)])
        for why in (self.blocker(st), self.stays(st), self.close_finished(st)):
            with self.subTest(why=why):
                self.assertIn(Q2, why or '')
                self.assertNotIn(Q, why or '')

    def test_guard_a_question_tied_to_no_unit_keeps_the_tab(self):
        # the lane said DONE and asked something no unit waits on: nothing settled it
        st = self.make_lane(TICKED_CLEAN, prog=None, questions=[self.question('q7', UNTIED)],
                            reason='model reported DONE')
        self.assertIn(UNTIED, self.blocker(st))
        self.assertIn(UNTIED, self.stays(st))

    def test_guard_a_goal_that_cant_be_read_keeps_the_question(self):
        # the goal moved away (worktree still there): nothing says q1 was settled
        st = self.make_lane(ASKED, prog=None)
        os.rename(self.goal, self.goal + '.moved')
        self.assertIsNone(core.nothing_to_run(st))
        self.assertIn(Q, self.blocker(st))
        self.assertIn(Q, self.stays(st))

    def test_a_needs_you_end_that_still_waits_keeps_the_tab_everywhere(self):
        # rejected twice by nightlane's checks: no owner question in the goal, but the lane can't move on by itself.
        # close_blocker kept it; tabs.stays (`nightlane tabs close`, the dashboard's close suggestion) offered it.
        st = self.make_lane(RULES, prog=None, questions=[])
        self.assertTrue(st['finished_reason'].startswith(decide.NEEDS_YOU + 'U2: blocked by nightlane'),
                        st['finished_reason'])
        self.assertTrue(self.blocker(st).startswith(decide.NEEDS_YOU + 'U2'), self.blocker(st))
        self.assertIn('needs you: U2', self.stays(st))

    def test_guard_someone_typing_after_it_finished_still_keeps_it(self):
        st = self.make_lane(ASKED, TICKED_CLEAN, human_at=iso(self.now - 30))
        self.assertIn('someone typed here', self.stays(st))
        self.assertFalse(supervisor.closable('L1', st, self.m, {}))


if __name__ == '__main__':
    unittest.main()
