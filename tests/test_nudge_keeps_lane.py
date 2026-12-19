"""The owner's "continue" typed into a lane's tab keeps the lane going instead of pausing it.

The evidence, 17 Dec 18:47: the Mac woke from sleep mid-cycle and the owner typed "internet is back, continue" into a
lane's tab. hook_prompt took it as the owner taking the tab: the lane went PAUSED, the agent was told the turn was the
owner's conversation, and nothing would have typed into the tab again until `nightlane unpause` — the owner's "go on"
stopped the lane. A nudge (nudge phrase + filler, at most a short reason before it) now keeps the lane running, unpauses
a lane an earlier nudge (or a takeover with no conversation since) paused, and still counts as a nudge in selfcheck.
Fake state and goal, in-process hooks, no agent, no tab, no sleep."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import datetime as dt, io, json, os, shutil, sys, tempfile, unittest  # noqa: E402
from unittest import mock  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import core, selfcheck  # noqa: E402
import test_selfcheck_owner_nudge as tso  # noqa: E402  its transcript fixture (Base has no tests of its own)

GOAL_OPEN = "# g\n\n## Units\n\n- [x] U1 One. done: abc1234\n- [ ] U2 Two.\n  - verify: true\n"
NUDGES = ['internet is back, continue', 'continue', 'devam et', 'slept, go on', 'wifi was down, devam et',
          'the mac slept, please continue', 'back online now — keep going']
TAKEOVERS = ['continue with the CSV export, but use semicolons', 'can you explain U3?', 'what is left?',
             'rename the parser module to lexer, continue']
# R2: a negation, a stop or a later turns "continue" into its opposite; a go-word asked as a question is a decision
NOT_GO = ["don't continue", 'do not continue', "stop, don't continue", 'wait, do not continue', 'devam etme',
          'never continue', 'continue tomorrow', 'pause, continue later', 'dont go on', 'don\u2019t continue',
          'should I continue?', 'continue?', 'devam edelim mi?', 'no more, continue']
STILL_NUDGES = ["don't stop, keep going", 'durma, devam et', 'are you there?', 'stuck?', 'why did you stop? continue',
                'devam ediyor musun?']


class Shape(unittest.TestCase):
    def test_a_short_reason_before_the_nudge_is_still_a_nudge(self):
        for t in NUDGES:
            self.assertTrue(selfcheck.is_nudge(t), t)

    def test_real_work_and_questions_are_not_nudges(self):
        for t in TAKEOVERS:
            self.assertFalse(selfcheck.is_nudge(t), t)

    def test_the_old_work_lists_stay_work(self):
        for t in tso.WORK + tso.WORK_R3:
            self.assertFalse(selfcheck.is_nudge(t), t)

    def test_a_negation_a_later_or_a_go_question_is_not_a_nudge(self):
        for t in NOT_GO:
            self.assertFalse(selfcheck.is_nudge(t), t)

    def test_a_dont_stop_or_a_motion_question_is_still_a_nudge(self):
        for t in STILL_NUDGES:
            self.assertTrue(selfcheck.is_nudge(t), t)

    def test_more_than_twelve_words_is_never_a_nudge(self):
        self.assertFalse(selfcheck.is_nudge('ok ok ok ok ok ok ok ok ok ok ok please continue'))


class Base(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, True)
        p = mock.patch.object(core, 'STATE_DIR', self.state)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {'CMUX_SURFACE_ID': 'LANE', 'NIGHTLANE_STATE_DIR': self.state})
        p.start()
        self.addCleanup(p.stop)
        for name in ('notify', 'spawn_next_cycle', 'keep_awake', 'event'):
            p = mock.patch.object(core, name)
            p.start()
            self.addCleanup(p.stop)
        self.now = dt.datetime.now().replace(microsecond=0)

    def put(self, past=False, **kv):
        goal = os.path.join(self.state, 'NIGHTLANE-a.md')
        with open(goal, 'w') as fh:
            fh.write(GOAL_OPEN)
        start = self.now - dt.timedelta(hours=10)
        dl = start + dt.timedelta(hours=6) if past else self.now + dt.timedelta(hours=1)
        st = {'status': 'running', 'goal': goal, 'progress': goal + '.p', 'cycle': 5, 'max_cycles': 25,
              'deadline': dl.isoformat(timespec='seconds'), 'started': start.isoformat(timespec='seconds'),
              'surface': 'LANE', 'backend': 'cmux'}
        st.update(kv)
        core.save(st, 'LANE')
        return st

    def lane(self):
        return core.load('LANE')

    def lane_log(self):
        p = os.path.join(self.state, 'LANE.log')
        if not os.path.exists(p):
            return ''
        with open(p) as fh:
            return fh.read()

    def prompt(self, text):
        """Run hook-prompt for `text`; the additionalContext it gave the agent ('' for none)."""
        out = io.StringIO()
        with mock.patch.object(sys, 'stdin', io.StringIO(json.dumps({'prompt': text}))), \
                mock.patch.object(sys, 'stdout', out):
            core.cli(['hook-prompt'])
        raw = out.getvalue().strip()
        return json.loads(raw)['hookSpecificOutput']['additionalContext'] if raw.startswith('{') else ''

    def cli(self, *argv):
        with mock.patch.object(sys, 'stdout', io.StringIO()):
            return core.cli(list(argv))


class NudgeKeepsTheLane(Base):
    def test_a_nudge_leaves_a_running_lane_running(self):
        for t in ('internet is back, continue', 'continue', 'devam et'):
            self.put()
            self.prompt(t)
            st = self.lane()
            self.assertEqual(st['status'], 'running', t)
            self.assertNotIn('owner_took', st, t)

    def test_the_agent_is_told_to_carry_on_and_end_with_its_marker(self):
        self.put()
        ctx = self.prompt('internet is back, continue')
        self.assertNotIn('PAUSED', ctx)
        self.assertRegex(ctx.lower(), r'carry on')
        self.assertIn('NIGHTLANE: CONTINUE', ctx)
        self.assertIn('NIGHTLANE: DONE', ctx)

    def test_the_nudge_is_logged_as_not_paused(self):
        self.put()
        self.prompt('internet is back, continue')
        self.assertIn('owner nudged the lane ("internet is back, continue") — not paused', self.lane_log())
        self.assertNotIn('PAUSED', self.lane_log())

    def test_past_the_deadline_a_nudge_gives_a_fresh_window(self):
        self.put(past=True)
        self.prompt('internet is back, continue')
        dl = dt.datetime.fromisoformat(self.lane()['deadline'])
        self.assertGreater(dl, self.now + dt.timedelta(hours=5))
        self.assertIn('deadline moved', self.lane_log())

    def test_a_stalled_lane_is_not_paused_by_a_nudge(self):
        self.put(status='stalled')
        self.prompt('slept, go on')
        self.assertNotEqual(self.lane()['status'], 'paused')

    def test_a_nudge_recovers_a_stalled_lane(self):
        # the session answered the owner's nudge, so it is alive: stalled → running, and this turn is its cycle
        self.put(status='stalled')
        ctx = self.prompt('slept, go on')
        self.assertEqual(self.lane()['status'], 'running')
        self.assertIn('RECOVERED', self.lane_log())
        self.assertIn('NIGHTLANE: CONTINUE', ctx)

    def test_real_work_and_questions_still_pause(self):
        for t in ('continue with the CSV export, but use semicolons', 'can you explain U3?'):
            self.put()
            ctx = self.prompt(t)
            st = self.lane()
            self.assertEqual(st['status'], 'paused', t)
            self.assertTrue(st.get('owner_took'), t)
            self.assertIn('PAUSED', ctx, t)


    def test_stop_dont_continue_still_pauses(self):
        for t in NOT_GO:
            self.put()
            ctx = self.prompt(t)
            st = self.lane()
            self.assertEqual(st['status'], 'paused', t)
            self.assertTrue(st.get('owner_took'), t)
            self.assertIn('PAUSED', ctx, t)


class NudgeUnpauses(Base):
    def test_a_lane_an_earlier_nudge_paused_is_unpaused(self):
        # the 17 Dec state: paused by the pre-fix hook on "internet is back, continue"
        self.put(status='paused', paused_from='running', owner_took=1, spawn=None)
        with open(os.path.join(self.state, 'LANE.log'), 'a') as fh:
            fh.write('[18:47:03] PAUSED at cycle 5 (was running): the owner typed in the tab '
                     '("internet is back, continue")\n')
        self.prompt('continue')
        st = self.lane()
        self.assertEqual(st['status'], 'running')
        self.assertNotIn('owner_took', st)
        self.assertIn('UNPAUSED', self.lane_log())

    def test_a_takeover_with_no_conversation_since_is_unpaused(self):
        self.put()
        self.prompt('what is left?')
        self.assertEqual(self.lane()['status'], 'paused')
        self.prompt('ok, continue')
        st = self.lane()
        self.assertEqual(st['status'], 'running')
        self.assertNotIn('owner_took', st)

    def test_after_a_conversation_a_nudge_keeps_it_paused(self):
        self.put()
        self.prompt('what is left?')
        self.prompt('can you explain U3?')
        self.prompt('continue')
        self.assertEqual(self.lane()['status'], 'paused')

    def test_the_unpausing_nudge_is_this_turns_cycle_past_the_deadline(self):
        # unpaused in place: the agent carries on in this turn (no /clear), past the deadline with a fresh window,
        # and the cycle's end is no longer swallowed as the owner's conversation
        self.put(past=True, status='paused', paused_from='running', owner_took=1, spawn=None)
        ctx = self.prompt('internet is back, continue')
        self.assertNotIn('PAUSED', ctx)
        self.assertIn('NIGHTLANE: CONTINUE', ctx)
        core.spawn_next_cycle.assert_not_called()
        st = self.lane()
        self.assertGreater(dt.datetime.fromisoformat(st['deadline']), self.now + dt.timedelta(hours=5))
        self.assertNotIn('paused_from', st)
        self.assertNotIn('owner_turns', st)

    def test_a_lane_paused_by_the_pause_command_stays_paused(self):
        self.put()
        self.assertEqual(self.cli('pause'), 0)
        self.prompt('continue')
        st = self.lane()
        self.assertEqual(st['status'], 'paused')
        self.assertNotIn('UNPAUSED', self.lane_log())


class NudgeBetweenCycles(Base):
    """Review R1: a nudge typed after the cycle ended (or into a stalled lane, whose resume never acked) is answered
    by the same session; its ending must count as a cycle end, not be dropped as 'this cycle already ended'."""

    def ended(self, **kv):
        t0 = 1_700_000_000.0
        st = self.put(cycle_started=t0, ended_cycle_started=t0, ended_session='sess-a', ack='LANE:4:running', **kv)
        with open(st['progress'], 'w') as fh:
            fh.write('# progress\n')
        return t0

    def stop(self, sid='sess-a'):
        """The agent's reply to the nudge ends with the marker (it appended to the progress file first)."""
        os.utime(self.lane()['progress'], None)
        with mock.patch.object(core, 'running_background_tasks', return_value=[]), \
                mock.patch.object(core, 'end_cycle') as ec:
            core.hook_stop({'last_assistant_message': 'did U2\nNIGHTLANE: CONTINUE', 'session_id': sid})
        return ec

    def test_a_nudge_after_the_cycle_ended_counts_this_turns_ending(self):
        self.ended()
        self.prompt('slept, go on')
        self.assertTrue(self.stop().called)

    def test_a_nudge_into_a_stalled_lane_counts_its_ending(self):
        self.ended(status='stalled')
        self.prompt('internet is back, continue')
        self.assertEqual(self.lane()['status'], 'running')
        self.assertTrue(self.stop().called)

    def test_the_unpausing_nudge_between_cycles_counts_its_ending(self):
        self.ended(status='paused', paused_from='running', owner_took=1, owner_turns=1, spawn=None)
        self.prompt('continue')
        self.assertEqual(self.lane()['status'], 'running')
        self.assertTrue(self.stop().called)

    def test_a_nudge_stops_an_inflight_clear_and_resume(self):
        tok = 'LANE:5:running:123'
        self.ended(spawn=tok)
        self.prompt('continue')
        st = self.lane()
        self.assertIsNone(st.get('spawn'))
        self.assertEqual(st['ack'], 'LANE:5:running')
        self.assertEqual(self.cli('current', tok), 1)  # the spawn script sees it is superseded: types nothing

    def test_the_nudge_context_names_the_goal_and_progress(self):
        st = self.put()
        ctx = self.prompt('continue')
        self.assertIn(st['goal'], ctx)
        self.assertIn(st['progress'], ctx)

    def test_a_mid_cycle_nudge_keeps_the_cycle_going(self):
        t0 = 1_700_000_000.0
        self.put(cycle_started=t0, ended_cycle_started=t0 - 600, ended_session='sess-old', spawn='LANE:5:running:9')
        self.prompt('internet is back, continue')
        st = self.lane()
        self.assertEqual(st['cycle_started'], t0)  # the cycle's usage and progress check still count from its start
        self.assertEqual(st['ended_session'], 'sess-old')
        self.assertEqual(st['ack'], 'LANE:5:running')


class NudgeWithReviewPending(Base):
    """Review R3: a nudge typed after end_cycle scheduled the /clear + review prompt (review_pending set) stood the
    review prompt down and asked for a work cycle, whose reply was then read as the review answer (unreadable: a
    round used up, on the last round the lane ended DONE with no review). Between cycles the nudged turn is a work
    cycle and the review runs after it, as with a RESUME; mid-review the nudge carries on with the review."""
    ended = NudgeBetweenCycles.ended
    stop = NudgeBetweenCycles.stop

    def stop_review(self, sid='sess-a'):
        from nightlane import review
        with mock.patch.object(review, 'record', return_value='CONTINUE') as rec:
            ec = self.stop(sid)
        return rec, ec

    def test_a_nudge_before_the_review_prompt_makes_a_work_cycle(self):
        self.ended(review_pending=2, spawn='LANE:5:running:123')
        ctx = self.prompt('internet is back, continue')
        self.assertNotIn('review_pending', self.lane())
        self.assertIn('do the next unit', ctx)
        rec, ec = self.stop_review()
        self.assertFalse(rec.called)  # the work reply is not taken for the review answer
        self.assertTrue(ec.called)
        self.assertTrue(any('instead of the review prompt' in str(c) for c in core.event.call_args_list))

    def test_a_nudge_into_a_lane_stalled_on_the_review_prompt_makes_a_work_cycle(self):
        self.ended(status='stalled', review_pending=1)
        self.prompt('slept, go on')
        self.assertNotIn('review_pending', self.lane())
        rec, ec = self.stop_review()
        self.assertFalse(rec.called)
        self.assertTrue(ec.called)

    def test_the_unpausing_nudge_before_the_review_prompt_makes_a_work_cycle(self):
        self.ended(status='paused', paused_from='running', owner_took=1, owner_turns=1, review_pending=1)
        self.prompt('continue')
        st = self.lane()
        self.assertEqual(st['status'], 'running')
        self.assertNotIn('review_pending', st)
        rec, ec = self.stop_review()
        self.assertFalse(rec.called)

    def test_a_nudge_during_the_review_carries_on_with_the_review(self):
        t0 = 1_700_000_000.0
        self.put(cycle_started=t0 + 60, ended_cycle_started=t0, ended_session='sess-old', review_pending=2,
                 ack='LANE:5:running')
        with open(self.lane()['progress'], 'w') as fh:
            fh.write('# progress\n')
        ctx = self.prompt('internet is back, continue')
        self.assertEqual(self.lane()['review_pending'], 2)
        self.assertIn('REVIEW: CLEAN', ctx)
        self.assertNotIn('do the next unit', ctx)
        rec, ec = self.stop_review('sess-b')
        self.assertTrue(rec.called)  # the review's answer still goes to review.record


class SelfcheckCounts(tso.Base):
    def test_a_reason_plus_nudge_counts_as_an_owner_nudge(self):
        self.turn('lane', 'internet is back, continue')
        found = self.nudges()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['text'], 'internet is back, continue')


if __name__ == '__main__':
    unittest.main()
