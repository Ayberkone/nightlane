"""Stale "needs you" cards: a question settled another way, a landed lane's lost sha, a landed lane with no goal
file, and an old question that looks new.

On a real repo's dashboard (16 Dec) four Needs-you cards were stale: two `nightlane ask` questions 8–9 days old that
had been settled another way (the owner did it on the live system and said so to the manager; the manager edited the
goal / ticked the unit), a question of a lane that had finished, and an "unverified" card for a ticked unit whose
commit git no longer had although the lane had landed (a squash landing leaves the lane's own shas behind).
landed-settles made a landed lane's questions history; this covers the rest of the class:

(1) a finished, not-landed lane whose question was settled another way (its unit ticked, its BLOCKED(owner) line
    turned into BLOCKED(wait), or the line removed) drops the card on the next build, and the report stops counting
    it; so does a lane whose worktree is gone (answering it only records, since d2e6992). A question still on an
    open BLOCKED(owner) unit, or tied to no unit at all, stays.
(2) a landed lane's tick whose `done: <sha>` git does not have is checked against the landed record and the commit
    it landed at instead: no "unverified" card, no "check" step, no "needs you". The tick itself stays CLAIMED, as
    it stood at landing (tests/test_proof_landed_lane_kept.py: landing never launders a claim into VERIFIED). A lane
    that has not landed keeps the card.
(3) a landed lane whose goal file and archived copy are both gone is neither `goalmissing` nor "needs you" in the
    report (its status already says landed).
(4) a question card older than question_stale_days (default 3) says how old it is and asks "still open?".

Temp state, temp git repos, fake records: no real tab, backend or agent is touched, nothing sleeps."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, os, re, shutil, subprocess, sys, tempfile, time, unittest  # noqa: E401,E402
from unittest import mock  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from _fsutil import _w, _wj  # noqa: E402

from nightlane import core, decide, goalfile, report  # noqa: E402
from nightlane import dashboard_data as dd  # noqa: E402
from nightlane import dashboard_page as dp  # noqa: E402

DAY = 86400
Q = 'Which colour for the second series?'
Q2 = 'Which port does the bot listen on?'
HEAD = '# g\n\n## Units\n\n- [x] U1 Draw the chart. done: a1b2c3d\n'
ASKED = HEAD + f'- [ ] U2 Colour the second series\n  - BLOCKED(owner): {Q} — since {{since}}\n'
# what the manager did once the owner settled it on the live system
TICKED = HEAD + f'- [x] U2 Colour the second series. done: b2c3d4e\n  - BLOCKED(owner): {Q} — since {{since}}\n'
TICKED_CLEAN = HEAD + '- [x] U2 Colour the second series. done: b2c3d4e\n'
WAITS = HEAD + '- [ ] U2 Colour the second series\n  - BLOCKED(wait): until 2026-12-23 (the owner sets it live)\n'
REMOVED = HEAD + '- [ ] U2 Colour the second series\n'
TWO = ASKED + f'- [ ] U3 Bot port\n  - BLOCKED(owner): {Q2} — since {{since}}\n'
TWO_ONE_SETTLED = TICKED_CLEAN + f'- [ ] U3 Bot port\n  - BLOCKED(owner): {Q2} — since {{since}}\n'
ALL_DONE = TICKED_CLEAN
PROG = ('# progress\n\n### 2026-12-07 cycle 3 — U2\nResult: U2 needs the owner\'s pick.\n'
        f'**Ask:** q1 — {Q} (recommended: blue, it reads on white)\n**Next:** U2 once q1 is answered.\n')
PROG_PLAIN = ('# progress\n\n### 2026-12-07 cycle 3 — U2\nResult: U2 needs the owner\'s pick.\n'
              f'**Ask:** {Q} (recommended: blue, it reads on white)\n**Next:** U2 once it is answered.\n')
PROG_TWO = PROG + f'**Ask:** q2 — {Q2} (recommended: 8080)\n'
UNTIED = 'Keep the legend under the chart?'
# two different questions goalfile.same_ask calls the same: 6 of 9 words shared; the first 60 characters shared
ALIKE_HEAD = 'For the weekly sales chart in the printed report, which colour'
ALIKE = [('Which port does the bot listen on?', 'Which port does the web app listen on?'),
         (ALIKE_HEAD + ' should the second series be?', ALIKE_HEAD + ' should the axis labels be?')]


def alike_prog(mine, other, id1='', id2=''):
    return ('# progress\n\n### 2026-12-07 cycle 3 — U2\nResult: two picks for the owner.\n'
            f'**Ask:** {id1}{mine} (recommended: the first)\n**Ask:** {id2}{other} (recommended: the first)\n')


R1_ASKED = (f'- [ ] R1 Review finding: the legend hides the second series\n'  # a review finding's unit
            f'  - BLOCKED(owner): {Q} — since {{since}}\n')


def iso(t):
    return dt.datetime.fromtimestamp(t).isoformat(timespec='seconds')


def day(t):
    return dt.datetime.fromtimestamp(t).date().isoformat()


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
        self.asked_at = self.now - 9 * DAY  # the real cards were 8–9 days old
        self.wt = os.path.join(self.tmp, 'wt')
        plans = os.path.join(self.wt, '.claude', 'plans', 'active')
        os.makedirs(plans)
        self.goal = os.path.join(plans, 'NIGHTLANE-x.md')
        self.prog = os.path.join(plans, 'NIGHTLANE-x-PROGRESS.md')

    def text(self, t):
        return t.replace('{since}', day(self.asked_at))

    def question(self, qid, text, at=None):
        return {'id': qid, 'question': text, 'options': ['yes', 'no'], 'recommended': 1,
                'since': iso(self.asked_at if at is None else at)}

    def make_lane(self, asked, now=None, prog=PROG, questions=None, reason=None, **kw):
        """A finished lane, not landed: it ended on `asked` (its saved reason is the one that goal gave, as the real
        lane's was); then someone edited the goal to `now` (None: nobody touched it)."""
        _w(self.goal, self.text(asked))
        if prog:
            _w(self.prog, prog)
        st = {'status': 'finished', 'goal': self.goal, 'progress': self.prog if prog else None,
              'finished_reason': reason or decide.waiting_end(self.goal), 'cycle': 3, 'max_cycles': 9,
              'started': iso(self.asked_at - 3600), 'finished_at': iso(self.asked_at + 300),
              'branch': 'nightlane/x', 'worktree': self.wt, 'repo': self.wt, 'backend': 'cmux', 'launcher': 'run',
              'questions': [self.question('q1', Q)] if questions is None else questions}
        st.update(kw)
        if now is not None:
            _w(self.goal, self.text(now))
        _wj(os.path.join(self.state, 'L1.json'), st)
        return st

    def build(self):
        return dd.build(self.state, at=self.now)

    def cards(self, kinds=('question', 'owner_question')):
        return [i for i in self.build()['attention'] if i['lane'] == 'L1' and i['kind'] in kinds]

    def lane_report(self, st):
        r = report.lane_report('L1', st, self.state)
        return r, report.render([r], lang='en', at=self.now, width=160)


# ---------------------------------------------------------------- (1) settled another way
class SettledElsewhere(Base):
    """(1) A finished lane's question that the goal no longer waits on drops its card; the report stops counting it."""

    def assertSettled(self, st):
        self.assertEqual([i['message'] for i in self.cards()], [])
        r, out = self.lane_report(st)
        self.assertEqual(r['questions'], [], out)
        self.assertFalse(report.needs_you(r), out)

    def test_guard_the_goal_still_waits_so_the_cards_stay(self):
        st = self.make_lane(ASKED)
        self.assertTrue(st['finished_reason'].startswith(decide.NEEDS_YOU), st['finished_reason'])
        kinds = sorted(i['kind'] for i in self.cards())
        self.assertEqual(kinds, ['owner_question', 'question'])  # the asked q1 and U2's BLOCKED(owner) line
        r, out = self.lane_report(st)
        self.assertTrue(report.needs_you(r), out)

    def test_the_unit_was_ticked_and_its_blocked_line_left(self):
        self.assertSettled(self.make_lane(ASKED, TICKED))

    def test_the_unit_was_ticked_and_its_blocked_line_removed(self):
        self.assertSettled(self.make_lane(ASKED, TICKED_CLEAN))

    def test_the_question_became_a_wait(self):
        # a dated wait stops blocking on its day: pin the day before it, so the test means the same after 23 Dec
        with mock.patch.object(goalfile, 'today', lambda: dt.date(2026, 12, 16)):
            self.assertSettled(self.make_lane(ASKED, WAITS))

    def test_the_question_line_was_removed(self):
        self.assertSettled(self.make_lane(ASKED, REMOVED))

    def test_a_plain_ask_line_drops_with_it(self):
        # no `nightlane ask` record keeps it on the page, so it finished an hour ago (the page shows 48 h)
        st = self.make_lane(ASKED, TICKED_CLEAN, prog=PROG_PLAIN, questions=[], finished_at=iso(self.now - 3600))
        self.assertIn('L1', [x['surface'] for x in self.build()['lanes']])
        self.assertSettled(st)

    def test_guard_a_plain_ask_line_stays_while_the_goal_waits(self):
        self.make_lane(ASKED, prog=PROG_PLAIN, questions=[], finished_at=iso(self.now - 3600))
        self.assertIn(Q + ' (recommended', ' | '.join(i['message'] for i in self.cards()))

    def test_one_of_two_settled_the_other_card_stays(self):
        st = self.make_lane(TWO, TWO_ONE_SETTLED, prog=PROG_TWO,
                            questions=[self.question('q1', Q), self.question('q2', Q2)])
        text = ' | '.join(i['message'] for i in self.cards())
        self.assertNotIn(Q, text)
        self.assertIn(Q2, text)
        r, out = self.lane_report(st)
        self.assertTrue(any(Q2 in q for q in r['questions']), out)
        self.assertFalse(any(Q in q for q in r['questions']), out)

    def test_guard_a_question_tied_to_no_unit_stays(self):
        # the lane said DONE and asked something no unit waits on: nothing settled it, so it stays
        self.make_lane(ALL_DONE, prog=None, questions=[self.question('q7', UNTIED)], reason='model reported DONE')
        self.assertEqual([i['message'] for i in self.cards()], [UNTIED])

    def test_guard_a_goal_that_cant_be_read_keeps_the_question(self):
        # review round 1: the goal moved away (worktree still there): nothing says q1 was settled, so it stays. The
        # callers' stand-in for an unreadable goal (an empty parse, a truthy dict with no units) must not read as
        # "U2 went from the goal".
        st = self.make_lane(ASKED)
        os.rename(self.goal, self.goal + '.moved')
        self.assertIsNone(core.nothing_to_run(st))  # the worktree is there: answering it would still resume it
        self.assertFalse(decide.settled_question(st, Q, goalfile.parse_goal_text('')))
        self.assertFalse(decide.settled_question(st, Q, None))
        cards = self.cards()
        self.assertIn('question', [i['kind'] for i in cards])
        self.assertIn(Q, ' | '.join(i['message'] for i in cards))
        r, out = self.lane_report(st)
        self.assertTrue(any(Q in q for q in r['questions']), out)
        self.assertTrue(report.needs_you(r), out)

    def test_a_cut_end_reason_still_ties_the_question(self):
        # review round 1: a question longer than the end reason's room ends "needs you: U2: <head>…"; with its
        # BLOCKED(owner) line removed, only that cut head ties q1 to U2
        long_q = Q + ' ' + 'It has to read on the white print and on the dark slide deck alike. ' * 4
        asked = HEAD + f'- [ ] U2 Colour the second series\n  - BLOCKED(owner): {long_q} — since {{since}}\n'
        st = self.make_lane(asked, REMOVED, prog=None, questions=[self.question('q1', long_q)])
        self.assertTrue(st['finished_reason'].endswith('…'), st['finished_reason'])
        self.assertNotIn(long_q, st['finished_reason'])
        self.assertTrue(decide.settled_question(st, long_q))
        self.assertSettled(st)

    def test_guard_a_cut_end_reason_ties_only_its_own_question(self):
        # q2 opens with the same 100 characters (goalfile.same_ask alone would call them the same question) but
        # parts from the cut head after that: the whole head has to match, so q2 stays
        long_q = Q + ' ' + 'It has to read on the white print and on the dark slide deck alike. ' * 4
        other = Q + ' It has to read on the white print and on the dark slide deck alike. Or keep the grey it had?'
        self.assertTrue(goalfile.same_ask(long_q, other))
        asked = HEAD + f'- [ ] U2 Colour the second series\n  - BLOCKED(owner): {long_q} — since {{since}}\n'
        st = self.make_lane(asked, REMOVED, prog=None,
                            questions=[self.question('q1', long_q), self.question('q2', other)])
        self.assertFalse(decide.settled_question(st, other))
        self.assertEqual([i['message'] for i in self.cards()], [other])

    def test_a_review_unit_question_ties_like_a_u_unit(self):
        # review round 1: a lane can end "needs you: R1: <q>" on a review finding's unit; settled another way (R1
        # ticked, its BLOCKED(owner) line removed) the card drops as it does for a U unit
        asked = HEAD + R1_ASKED
        ticked = HEAD + '- [x] R1 Review finding: the legend hides the second series. done: c3d4e5f\n'
        st = self.make_lane(asked, ticked)
        self.assertEqual(st['finished_reason'], f'{decide.NEEDS_YOU}R1: {Q}')
        self.assertSettled(st)

    def test_guard_a_review_unit_question_stays_while_it_waits(self):
        asked = HEAD + R1_ASKED
        st = self.make_lane(asked)
        self.assertFalse(decide.settled_question(st, Q))
        self.assertIn('question', [i['kind'] for i in self.cards()])
        r, out = self.lane_report(st)
        self.assertTrue(report.needs_you(r), out)

    def test_guard_a_question_asked_in_other_words_stays(self):
        # a question is tied to its unit by its text: one the lane asked in other words than U2's BLOCKED(owner)
        # line (and its end reason) is tied to no unit, so it stays until answered even once U2 is ticked
        other = 'Blue or green for series two?'
        st = self.make_lane(ASKED, TICKED_CLEAN, prog=None, questions=[self.question('q1', other)])
        self.assertFalse(decide.settled_question(st, other))
        self.assertEqual([i['message'] for i in self.cards()], [other])

    def test_guard_a_different_question_that_shares_words_stays(self):
        # review round 2: goalfile.same_ask also calls two questions the same when they share 60 % of their words or
        # their first 60 characters; a different open question must not ride along when U2's question is settled,
        # neither through U2's BLOCKED(owner) line (ticked, line left) nor through the end reason (line removed)
        for mine, other in ALIKE:
            with self.subTest(other=other):
                self.assertTrue(goalfile.same_ask(mine, other))  # the loose match alone would tie them
                asked = HEAD + f'- [ ] U2 Pick the value\n  - BLOCKED(owner): {mine} — since {{since}}\n'
                ticked = HEAD + '- [x] U2 Pick the value. done: b2c3d4e\n'
                for now in (ticked + f'  - BLOCKED(owner): {mine} — since {{since}}\n', ticked):
                    st = self.make_lane(asked, now, prog=alike_prog(mine, other, 'q1 — ', 'q2 — '),
                                        questions=[self.question('q1', mine), self.question('q2', other)])
                    self.assertEqual(st['finished_reason'], f'{decide.NEEDS_YOU}U2: {mine}')
                    self.assertTrue(decide.settled_question(st, mine))
                    self.assertFalse(decide.settled_question(st, other))
                    self.assertEqual([i['message'] for i in self.cards()], [other])
                    # the progress parse folds the block's two alike **Ask:** lines into the first (ask_history keeps
                    # a reworded repeat once, on purpose); the folded entry stays while either line waits
                    r, out = self.lane_report(st)
                    self.assertEqual(len(r['questions']), 1, out)
                    self.assertTrue(report.needs_you(r), out)

    def test_guard_a_plain_ask_line_folded_into_a_settled_one_stays(self):
        # the same with no `nightlane ask` record: only the **Ask:** lines carry the questions, and the page keeps the
        # folded card while the second line waits
        mine, other = ALIKE[0]
        asked = HEAD + f'- [ ] U2 Pick the value\n  - BLOCKED(owner): {mine} — since {{since}}\n'
        ticked = HEAD + '- [x] U2 Pick the value. done: b2c3d4e\n'
        st = self.make_lane(asked, ticked, prog=alike_prog(mine, other), questions=[], finished_at=iso(self.now - 3600))
        self.assertEqual([i['kind'] for i in self.cards()], ['owner_question'])
        r, out = self.lane_report(st)
        self.assertTrue(report.needs_you(r), out)

    def test_a_folded_ask_goes_once_both_questions_are_settled(self):
        mine, other = ALIKE[0]
        asked = HEAD + (f'- [ ] U2 Pick the value\n  - BLOCKED(owner): {mine} — since {{since}}\n'
                        f'- [ ] U3 Pick the other value\n  - BLOCKED(owner): {other} — since {{since}}\n')
        both = HEAD + (f'- [x] U2 Pick the value. done: b2c3d4e\n  - BLOCKED(owner): {mine} — since {{since}}\n'
                       f'- [x] U3 Pick the other value. done: c3d4e5f\n  - BLOCKED(owner): {other} — since {{since}}\n')
        self.assertSettled(self.make_lane(asked, both, prog=alike_prog(mine, other), questions=[],
                                          finished_at=iso(self.now - 3600)))

    def test_a_lane_whose_worktree_is_gone_drops_its_questions(self):
        # the real case: finished 9 days ago, never landed, its worktree removed; q1 stayed on the page for days
        self.make_lane(ASKED, prog=PROG, questions=[self.question('q1', Q), self.question('q2', UNTIED)])
        shutil.rmtree(self.wt)
        st = dd._json(os.path.join(self.state, 'L1.json'), {})
        self.assertEqual(core.nothing_to_run(st), ('no_worktree', self.wt))  # `nightlane answer` would only record
        data = self.build()
        self.assertEqual([i['message'] for i in data['attention'] if i['lane'] == 'L1'], [])
        self.assertNotIn('L1', [x['surface'] for x in data['lanes']])  # no open question keeps it on the page


# ---------------------------------------------------------------- (2) a landed lane's tick git no longer has
GONE1, GONE2 = '0ddba11', '5ca1ab1'  # the lane's own shas: gone with its branch after the squash


class LandedShaGone(Base):
    """(2) A landed lane's tick whose sha git lacks is checked against the landed record, not flagged."""

    def git(self, repo, *args):
        env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid', GIT_COMMITTER_NAME='t',
                   GIT_COMMITTER_EMAIL='t@example.invalid', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
        r = subprocess.run(['git', '-C', repo, '-c', 'commit.gpgsign=false', *args], capture_output=True, text=True,
                           env=env, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def setUp(self):
        super().setUp()
        self.app = os.path.join(self.tmp, 'app')
        os.makedirs(self.app)
        self.git(self.app, 'init', '-q', '-b', 'main')
        _w(os.path.join(self.app, 'chart.txt'), 'chart\n')
        self.git(self.app, 'add', '-A')
        self.git(self.app, 'commit', '-q', '-m', 'base')
        self.start = self.git(self.app, 'rev-parse', 'HEAD')
        _w(os.path.join(self.app, 'chart.txt'), 'chart\nsecond colour\n')
        self.git(self.app, 'add', '-A')
        # land.squash_message: the goal title as the subject, the lane's changes as the body (no unit labels)
        self.git(self.app, 'commit', '-q', '-m', 'Chart colours\n\nDraw the chart\nColour the second series')
        self.squash = self.git(self.app, 'rev-parse', 'HEAD')
        shutil.rmtree(self.wt)  # the worktree went with the landing; the goal lives on as its archived copy
        self.copy = os.path.join(self.state, 'landed', 'app', 'NIGHTLANE-x.md')
        os.makedirs(os.path.dirname(self.copy))

    def landed_lane(self, landed=True, proven=None, units=(1, 0, 2)):
        _w(self.copy, HEAD.replace('a1b2c3d', GONE1) + f'- [x] U2 Colour the second series. done: {GONE2}\n')
        st = {'status': 'finished', 'goal': self.copy, 'progress': None, 'finished_reason': 'model reported DONE',
              'cycle': 4, 'max_cycles': 9, 'start_units': 0, 'units': list(units),
              'started': iso(self.now - 900), 'finished_at': iso(self.now - 120), 'start_sha': self.start,
              'branch': 'nightlane/x', 'worktree': self.wt, 'repo': self.wt, 'backend': 'cmux', 'launcher': 'run'}
        if landed:
            st['landed'] = {'into': 'main', 'sha': self.squash, 'at': iso(self.now - 60), 'repo': self.app}
            if proven is not None:
                st['landed']['proven'] = proven
        _wj(os.path.join(self.state, 'L1.json'), st)
        return st

    def assertSettled(self, st):
        data = self.build()
        lane = next((x for x in data['lanes'] if x['surface'] == 'L1'), None)
        self.assertIsNotNone(lane)
        self.assertIn('U2', lane['claimed'])  # the proof stays as it was at landing: still CLAIMED, only not a card
        self.assertEqual([i['message'] for i in data['attention'] if i['lane'] == 'L1' and i['kind'] == 'unverified'],
                         [])
        r, out = self.lane_report(st)
        self.assertIn('none needs you', out)  # the summary's count
        self.assertNotIn('needs you: check', out)  # no "needs you: check U2" outcome line
        self.assertNotIn('Check first:', out)  # no "check it" step either
        self.assertFalse(report.needs_you(r), out)
        body = report.render_pr_body([r], self.now)
        self.assertNotIn('Check the claimed unit', body)  # --pr-body agrees: nothing to check before merging

    def test_squash_landed_by_hand_reads_settled(self):
        # recorded by hand after a squash: no `proven` list, and U2 was ticked after the lane finished (units 1 of 2)
        self.assertSettled(self.landed_lane())

    def test_a_tick_the_landing_proof_left_out_reads_settled(self):
        # proof_at_landing ran once the branch was gone: U2 is not in `landed.proven`
        self.assertSettled(self.landed_lane(proven=['U1']))

    def test_guard_a_lane_that_did_not_land_keeps_its_card(self):
        st = self.landed_lane(landed=False)
        st.update(worktree=None, repo=self.app)  # its repo is still there; git has neither sha
        _wj(os.path.join(self.state, 'L1.json'), st)
        data = self.build()
        self.assertTrue([i for i in data['attention'] if i['lane'] == 'L1' and i['kind'] == 'unverified'])
        r, out = self.lane_report(st)
        self.assertTrue(report.needs_you(r), out)
        self.assertIn('Check the claimed unit', report.render_pr_body([r], self.now))


# ---------------------------------------------------------------- (3) landed, goal and copy both gone
class LandedGoalGone(Base):
    """(3) A landed lane whose goal file and archived copy are gone is not `goalmissing` / needs you."""

    def gone_lane(self, landed=True):
        st = {'status': 'finished', 'goal': self.goal, 'progress': self.prog, 'finished_reason': 'model reported DONE',
              'cycle': 4, 'max_cycles': 9, 'start_units': 0, 'started': iso(self.now - 900),
              'finished_at': iso(self.now - 120), 'branch': 'nightlane/x', 'worktree': self.wt, 'repo': self.wt}
        if landed:
            st['landed'] = {'into': 'main', 'sha': 'c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2', 'at': iso(self.now - 60),
                            'repo': os.path.join(self.tmp, 'app')}
        shutil.rmtree(self.wt)  # goal, progress and worktree gone; no copy under <state>/landed/
        _wj(os.path.join(self.state, 'L1.json'), st)
        return st

    def test_a_landed_lane_with_no_goal_is_not_needs_you(self):
        st = self.gone_lane()
        r, out = self.lane_report(st)
        self.assertNotEqual(r['verdict'], 'goalmissing', out)
        self.assertNotIn(r['verdict'], report.NEEDS_YOU, out)
        self.assertFalse(report.needs_you(r), out)
        self.assertIn('landed into main at c3d4e5f', out)
        body = report.render_pr_body([r], self.now)
        self.assertNotIn('The goal file is gone', body)  # --pr-body lists nothing under "Needs you" for it

    def test_guard_a_lane_that_did_not_land_is_still_goalmissing(self):
        r, out = self.lane_report(self.gone_lane(landed=False))
        self.assertEqual(r['verdict'], 'goalmissing', out)
        self.assertTrue(report.needs_you(r), out)
        self.assertIn('The goal file is gone', report.render_pr_body([r], self.now))


# ---------------------------------------------------------------- (4) an old question says how old it is
class OldQuestionSaysItsAge(Base):
    """(4) A question card older than question_stale_days (default 3) says how old it is and asks "still open?"."""

    def setUp(self):
        super().setUp()
        self.make_lane(ASKED, questions=[self.question('q1', Q), self.question('q3', UNTIED, at=self.now - DAY)])

    def items(self):
        model = self.build()
        return model, {i.get('qid'): i for i in model['attention'] if i['lane'] == 'L1'}

    def test_an_old_question_says_its_age_and_still_open(self):
        model, items = self.items()
        for key in ('q1', 'L1:U2'):  # the asked question and the goal's BLOCKED(owner) line, both 9 days old
            with self.subTest(card=key):
                self.assertEqual(items[key].get('stale_days'), 9)
                html = dp.need_card(model, items[key], self.now)
                self.assertIn('still open?', html)
                self.assertIn('9 days', html)

    def test_guard_a_new_question_looks_new(self):
        model, items = self.items()
        self.assertFalse(items['q3'].get('stale_days'))
        self.assertNotIn('still open?', dp.need_card(model, items['q3'], self.now))

    def test_a_knob_under_a_day_still_shows_the_note(self):
        # review round 1: question_stale_days 0.5 and a 13 h old question: whole days is 0, and a 0 hid the note
        self.make_lane(ASKED, questions=[self.question('q4', UNTIED, at=self.now - 13 * 3600)])
        with mock.patch.dict(os.environ, {'NIGHTLANE_QUESTION_STALE_DAYS': '0.5'}):
            model, items = self.items()
        self.assertEqual(items['q4'].get('stale_days'), 1)
        self.assertIn('still open?', dp.need_card(model, items['q4'], self.now))

    def test_the_age_note_is_not_hidden_by_the_page_css(self):
        # review round 2: the note was <p class="meta stale">, and the page's CSS has .stale{display:none} for its
        # "this page has not been refreshed" banner, so the note never showed on the real dashboard
        model, _ = self.items()
        page = dp.page(model)
        note = re.search(r'<p class="([^"]*)">(?:(?!</p>).)*?still open\?', page, re.S)
        self.assertTrue(note, 'no age note on the page')
        mine = set(note.group(1).split())
        css = ''.join(re.findall(r'<style>(.*?)</style>', page, re.S))
        self.assertIn('display:none', css)  # the page's own CSS was read
        for sel, body in re.findall(r'([^{}]+)\{([^{}]*)\}', css):
            if not re.search(r'display\s*:\s*none', body):
                continue
            for one in sel.split(','):
                last = re.split(r'[\s>+~]+', one.strip())[-1]  # the part that matches the element itself
                tag, rest = re.match(r'([a-z*]*)(.*)', last).groups()
                if re.sub(r'\.[\w-]+', '', rest) or tag not in ('', 'p', '*'):
                    continue  # an id, attribute, pseudo-class or other tag: not a plain class rule for the note
                with self.subTest(rule=one.strip()):
                    self.assertFalse(set(re.findall(r'\.([\w-]+)', rest)) <= mine, f'{one.strip()} hides the age note')

    def test_the_knob_moves_the_line(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_QUESTION_STALE_DAYS': '10'}):
            model, items = self.items()
        self.assertFalse(items['q1'].get('stale_days'))
        self.assertNotIn('still open?', dp.need_card(model, items['q1'], self.now))


if __name__ == '__main__':
    unittest.main()
