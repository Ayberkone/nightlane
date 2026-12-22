"""A tab lane's detached `rules-end` (the tick checks: minutes to hours of Verify-all) keeps what the hooks wrote to the
lane state while it ran. It loads the state, claims the cycle, runs the checks, then ends the cycle; before this fix it
saved the copy it loaded and took back only `status`, so an owner's nudge typed into the tab during the check (a new
cycle on disk: fresh `cycle_started`, `ended_session` None, `spawn` None, a new `ack`) was saved over, and a /clear +
RESUME followed the turn the owner had just started.

Every test drives `core.cli(['rules-end', <id>])` with `check_ticks` patched to do the hook's write in the middle, as a
real hook would, and `spawn_next_cycle` / `finish` patched: nothing types into a tab."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, io, os, re, shutil, subprocess, sys, tempfile, time, unittest  # noqa: E401
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import core  # noqa: E402


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def read(path):
    with open(path) as f:
        return f.read()


GATE_RECORD = [{'unit': 'U2', 'ok': True, 'failed': None, 'action': None}]


class Base(unittest.TestCase):
    """A running cmux tab lane at cycle 3 whose Stop hook handed the cycle end to a detached rules-end: the cycle has
    ended (`ended_cycle_started == cycle_started`), `rules_end` is pending, U1 is ticked and checked, U2 was ticked this
    cycle, U3 is open."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-rules-end-hooks-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'repo')
        self.goal = os.path.join(self.repo, 'G.md')
        self.progress = os.path.join(self.repo, 'G-PROGRESS.md')
        write(self.goal, '# g\n\n- [x] U1 first. done: 0000000\n- [ ] U2 second\n- [ ] U3 third\n')
        write(self.progress, '# p\n\n### cycle 3 — U2\nResult: x\n**Next:** U3\n')
        self.s = 'tab-rules-end-hooks'
        env = {'HOME': os.path.join(self.tmp, 'home'), 'NIGHTLANE_STATE_DIR': self.state,
               'NIGHTLANE_CONFIG': os.devnull, 'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_DRY_SPAWN': '1',
               'CMUX_SURFACE_ID': self.s, 'NIGHTLANE_CMUX_SIDEBAR': '0'}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        for k in ('NIGHTLANE_RUN', 'CLAUDE_CODE_RETRY_WATCHDOG', 'NIGHTLANE_RULES_INLINE', 'NIGHTLANE_LANE'):
            os.environ.pop(k, None)
        pt = mock.patch.object(core, 'STATE_DIR', self.state)
        pt.start()
        self.addCleanup(pt.stop)
        self.started = time.time() - 600
        st = {'status': 'running', 'goal': self.goal, 'progress': self.progress, 'cycle': 3, 'max_cycles': 10,
              'max_agents': 3, 'agents_this_cycle': 2, 'started': '2026-12-03T09:00:00',
              'deadline': '2099-01-01T08:00:00', 'surface': self.s, 'backend': 'cmux', 'cwd': self.repo,
              'repo': self.repo, 'cycle_started': self.started, 'ended_cycle_started': self.started,
              'ended_session': 'sess-cycle-3', 'ack': f'{self.s}:3:running', 'spawn': None,
              'ticked_before': ['U1'], 'cycles': [{'cycle': 3, 'marker': 'CONTINUE'}],
              'rules_end': {'marker': 'CONTINUE', 'streak': 0, 'cycle': 3}}
        core.save(st, self.s)
        self.claimed = None  # the state as rules-end's claim saved it (what a hook loads mid-check)

    def fake_checks(self, hook=None):
        """check_ticks as the real one ends (ticks recorded, a gate record on the cycle), with `hook` run in the
        middle, while the claim is on disk."""
        def checks(st, s):
            self.claimed = core.load(s)
            if hook:
                hook()
            st['ticked_before'] = ['U1', 'U2']
            st['cycles'][-1]['rules'] = [dict(r) for r in GATE_RECORD]
            return []
        return checks

    def rules_end(self, hook=None):
        with mock.patch.object(core, 'check_ticks', side_effect=self.fake_checks(hook)), \
                mock.patch.object(core, 'spawn_next_cycle') as spawn, mock.patch.object(core, 'finish') as fin:
            rc = core.cli(['rules-end', self.s])
        self.assertEqual(rc, 0)
        return spawn, fin

    def disk_write(self, **fields):
        """A hook's write: load the state fresh, change some fields, save."""
        st = core.load(self.s)
        st.update(fields)
        core.save(st, self.s)
        return st

    def lane_log(self):
        path = os.path.join(self.state, f'{self.s}.log')
        return read(path) if os.path.exists(path) else ''


class NudgeDuringCheck(Base):
    """(a) The owner types `continue` into the tab while the checks run: the real prompt hook starts a new cycle on
    disk. rules-end records cycle 3's end and schedules nothing: the nudge turn is the next cycle."""

    def nudge(self):
        self.nudged = {}
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(core.hook_prompt({'prompt': 'continue'}), 0)
        self.assertIn('owner typed a nudge', out.getvalue())
        self.nudged = core.load(self.s)

    def test_the_nudge_turn_is_the_next_cycle(self):
        spawn, fin = self.rules_end(self.nudge)
        self.assertNotEqual(self.nudged['cycle_started'], self.started)  # the hook did start a new cycle
        self.assertIsNone(self.nudged['ended_session'])
        st = core.load(self.s)
        self.assertEqual(st['status'], 'running')
        self.assertEqual(st['cycle_started'], self.nudged['cycle_started'])
        self.assertEqual(st['ack'], self.nudged['ack'])
        self.assertIsNone(st['spawn'])
        self.assertIsNone(st['ended_session'])
        self.assertEqual(st['ended_cycle_started'], self.started)  # cycle 3's end stays recorded
        self.assertNotIn('rules_end', st)
        self.assertNotIn('doing', st)
        self.assertEqual(st['ticked_before'], ['U1', 'U2'])  # the checks' own result
        spawn.assert_not_called()
        fin.assert_not_called()
        self.assertRegex(self.lane_log(), r'cycle 3 ended[^\n]*nudge')

    def test_the_nudge_turn_is_cycle_4_with_its_own_subagents(self):
        """The nudge turn counts as cycle 4 (as a nudge after a normal cycle end would), and a subagent it started
        while the checks ran counts against cycle 4's cap, not cycle 3's two."""
        def nudge_then_agent():
            self.nudge()
            self.disk_write(agents_this_cycle=core.load(self.s)['agents_this_cycle'] + 1)  # hook_agent's write
        spawn, _ = self.rules_end(nudge_then_agent)
        spawn.assert_not_called()
        st = core.load(self.s)
        self.assertEqual(st['cycle'], 4)
        self.assertEqual(st['agents_this_cycle'], 1)
        self.assertIn('cycle 4 — nothing scheduled', self.lane_log())

    def test_no_review_round_while_the_nudge_turn_runs(self):
        """Every work unit ticked: the review round is not started over the owner's turn (its own end asks again)."""
        write(self.goal, '# g\n\n- [x] U1 first. done: 0000000\n- [x] U2 second. done: 1111111\n'
                         '- [ ] U3 Review: read the diff\n')
        from nightlane import review
        p = mock.patch.dict(os.environ, {'NIGHTLANE_LANE_REVIEW': 'on'})  # the sandbox turns review off
        p.start()
        self.addCleanup(p.stop)
        self.assertTrue(review.due(core.load(self.s)))  # without the nudge this end would start round 1
        spawn, fin = self.rules_end(self.nudge)
        spawn.assert_not_called()
        fin.assert_not_called()
        st = core.load(self.s)
        self.assertNotIn('review_pending', st)
        self.assertTrue(review.due(st))

    def test_done_still_runs_the_final_check_and_finishes(self):
        st = core.load(self.s)
        st['rules_end']['marker'] = 'DONE'
        core.save(st, self.s)
        with mock.patch.object(core, 'final_marker', side_effect=lambda st, s, m: m) as final, \
                mock.patch('nightlane.review.hold_done', side_effect=lambda st, s, m: m), \
                mock.patch('nightlane.review.due', return_value=False):
            spawn, fin = self.rules_end(self.nudge)
        final.assert_called_once()
        spawn.assert_not_called()
        fin.assert_called_once()

    def test_done_whose_final_run_fails_schedules_nothing(self):
        """DONE, a nudge (and a subagent it starts) mid-check, then the final Verify-all saves and fails (CONTINUE):
        the nudge turn is still cycle 4 with its own subagent, and nothing is typed into its tab."""
        st = core.load(self.s)
        st['rules_end']['marker'] = 'DONE'
        core.save(st, self.s)

        def nudge_then_agent():
            self.nudge()
            self.disk_write(agents_this_cycle=core.load(self.s)['agents_this_cycle'] + 1)  # hook_agent's write

        def final(st, s, m):  # the real final_marker saves the state before it answers
            core.save(st, s)
            return 'CONTINUE'
        with mock.patch.object(core, 'final_marker', side_effect=final) as fm:
            spawn, fin = self.rules_end(nudge_then_agent)
        fm.assert_called_once()
        spawn.assert_not_called()
        fin.assert_not_called()
        st = core.load(self.s)
        self.assertEqual(st['cycle'], 4)
        self.assertEqual(st['agents_this_cycle'], 1)
        self.assertIsNone(st['ended_session'])
        self.assertNotIn('review_pending', st)
        self.assertIn('cycle 4 — nothing scheduled', self.lane_log())

    def test_a_spent_budget_still_finishes(self):
        st = core.load(self.s)
        st['max_cycles'] = 3
        core.save(st, self.s)
        spawn, fin = self.rules_end(self.nudge)
        spawn.assert_not_called()
        fin.assert_called_once()

    def test_the_nudge_turns_stop_ends_it_as_a_cycle(self):
        """After rules-end the nudge turn is a live cycle: its own Stop is not read as already ended. The real Stop
        records cycle 4's end and hands it to a new detached rules-end, as any cycle end."""
        self.rules_end(self.nudge)
        st = core.load(self.s)
        self.assertNotEqual(st.get('ended_cycle_started'), st.get('cycle_started'))
        time.sleep(0.01)
        write(self.progress, read(self.progress) + '\n### cycle 4 — nudge\nResult: y\n**Next:** U3\n')
        write(self.goal, read(self.goal).replace('- [ ] U3 third', '- [x] U3 third. done: 2222222'))
        real, detached = subprocess.Popen, []

        def popen(cmd, *a, **k):  # git runs for real; a detached `rules-end` is recorded, never started
            if 'rules-end' in cmd:
                detached.append(cmd)
                return mock.Mock()
            return real(cmd, *a, **k)
        env = {k: v for k, v in os.environ.items() if k != 'NIGHTLANE_DRY_SPAWN'}  # the real hand-off, not inline
        with mock.patch.dict(os.environ, env, clear=True), mock.patch('subprocess.Popen', side_effect=popen), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(core.hook_stop({'last_assistant_message': 'did U3\nNIGHTLANE: CONTINUE',
                                             'session_id': 'sess-nudge', 'cwd': self.repo}), 0)
        self.assertNotIn('block', out.getvalue())  # counted as a cycle end, not blocked
        st = core.load(self.s)
        self.assertEqual(st['ended_cycle_started'], st['cycle_started'])  # cycle 4 has ended now
        self.assertEqual(st['ended_session'], 'sess-nudge')
        self.assertEqual(st['cycles'][-1]['n'], 4)
        self.assertEqual(st['rules_end']['cycle'], 4)
        self.assertEqual(len(detached), 1)  # one rules-end checks the tick the nudge turn made


class HookFieldsSurvive(Base):
    """(b) What other hooks write mid-check (heartbeat, human_at, a fresh window) survives; what rules-end set itself
    (ticked_before, the gate record, `doing` cleared) is rules-end's, also on a clash."""

    def test_hook_fields_survive(self):
        hb = int(time.time())
        human = time.time()
        self.rules_end(lambda: self.disk_write(heartbeat=hb, human_at=human, deadline='2099-06-01T08:00:00',
                                               window=7200))
        st = core.load(self.s)
        self.assertGreaterEqual(st['heartbeat'], hb)
        self.assertEqual(st['human_at'], human)
        self.assertEqual(st['deadline'], '2099-06-01T08:00:00')
        self.assertEqual(st['window'], 7200)

    def test_hook_fields_survive_the_final_run(self):
        """A DONE cycle's final Verify-all (final_marker, its own saves) keeps what a hook wrote while it ran."""
        st = core.load(self.s)
        st['rules_end']['marker'] = 'DONE'
        core.save(st, self.s)
        human = time.time()

        def gate(st, s, state_dir, head=None):
            self.disk_write(human_at=human, deadline='2099-06-01T08:00:00', window=7200)
            return (True, None, 'all tests passed'), []
        with mock.patch.object(core, 'final_sha', return_value='a' * 40), \
                mock.patch('nightlane.rules.final_gate', side_effect=gate):
            self.rules_end()
        st = core.load(self.s)
        self.assertEqual(st['human_at'], human)
        self.assertEqual(st['deadline'], '2099-06-01T08:00:00')
        self.assertEqual(st['window'], 7200)
        self.assertNotIn('doing', st)

    def test_rules_end_fields_are_its_own(self):
        self.rules_end(lambda: self.disk_write(heartbeat=int(time.time()), ticked_before=['stale']))
        st = core.load(self.s)
        self.assertEqual(st['ticked_before'], ['U1', 'U2'])
        self.assertEqual(st['cycles'][-1]['rules'], GATE_RECORD)
        self.assertNotIn('doing', st)
        self.assertNotIn('rules_end', st)
        self.assertIn('doing', self.claimed)  # the claim showed `checking`; the end cleared it


class NudgeTickChecked(Base):
    """R1: the real check_ticks. A unit the nudge turn ticks while the checks run was not looked at, so it is not
    recorded as checked (`ticked_before`): it stays pending for the nudge turn's own end."""

    def test_a_tick_made_meanwhile_stays_pending(self):
        write(self.goal, '# g\n\n- [x] U1 first. done: 0000000\n- [x] U2 second. done: 1111111\n- [ ] U3 third\n')
        looked = []

        def check_cycle(goal, repo, before, *a, **k):
            looked.append(sorted(before))
            NudgeDuringCheck.nudge(self)  # the owner's nudge; that turn ticks U3 while the check still runs
            write(self.goal, read(self.goal).replace('- [ ] U3 third', '- [x] U3 third. done: 2222222'))
            return [{'unit': 'U2', 'ok': True, 'checks': [(True, 'commit', 'ok')], 'drift': []}]
        with mock.patch('nightlane.rules.check_cycle', side_effect=check_cycle), \
                mock.patch.object(core, 'spawn_next_cycle') as spawn, mock.patch.object(core, 'finish'), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(core.cli(['rules-end', self.s]), 0)
        self.assertEqual(looked, [['U1']])
        spawn.assert_not_called()
        st = core.load(self.s)
        self.assertEqual(st['ticked_before'], ['U1', 'U2'])  # U2 was checked; U3 was not
        self.assertTrue(core.rules_pending(st))  # the nudge turn's end checks U3


class StopDuringCheck(Base):
    """R2: the nudge turn ends while the checks still run. Its real Stop must not start a second rules-end (two
    Verify-all runs) or schedule a /clear + RESUME of its own: the running rules-end takes that end over, checks the
    nudge turn's ticks, and ends once with one spawn."""

    def nudge_and_end(self):
        if getattr(self, 'ended', False):
            return  # the take-over's own check of the nudge turn's ticks: nothing more happens meanwhile
        self.ended = True
        NudgeDuringCheck.nudge(self)
        time.sleep(0.01)
        write(self.progress, read(self.progress) + '\n### cycle 4 — nudge\nResult: y\n**Next:** U3\n')
        real, self.detached = subprocess.Popen, []

        def popen(cmd, *a, **k):  # git runs for real; a detached `rules-end` is recorded, never started
            if 'rules-end' in cmd:
                self.detached.append(cmd)
                return mock.Mock()
            return real(cmd, *a, **k)
        transcript = os.path.join(self.tmp, 'nudge.jsonl')  # the nudge turn's one API response: 700 tokens
        at = (core.now() + core.dt.timedelta(seconds=5)).isoformat(timespec='seconds')
        write(transcript, '{"type": "assistant", "timestamp": "%s", "requestId": "r1", "message": {"id": "m1", '
                          '"usage": {"input_tokens": 500, "output_tokens": 200}}}\n' % at)
        with mock.patch('subprocess.Popen', side_effect=popen), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(core.hook_stop({'last_assistant_message': 'did U2\nNIGHTLANE: CONTINUE',
                                             'session_id': 'sess-nudge', 'cwd': self.repo,
                                             'transcript_path': transcript}), 0)
        self.assertNotIn('block', out.getvalue())  # the Stop counted (progress written), not blocked
        self.queued = core.load(self.s)

    def test_one_end_one_spawn(self):
        with mock.patch.object(core, 'check_ticks', side_effect=self.fake_checks(self.nudge_and_end)) as checks, \
                mock.patch.object(core, 'spawn_next_cycle') as spawn, mock.patch.object(core, 'finish') as fin, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(core.cli(['rules-end', self.s]), 0)
        self.assertEqual(self.detached, [])  # no second detached rules-end
        self.assertEqual(self.queued['rules_end']['marker'], 'CONTINUE')  # the Stop handed its end over
        self.assertEqual(self.queued['ended_session'], 'sess-nudge')
        self.assertEqual(checks.call_count, 2)  # cycle 3's ticks, then the nudge turn's
        fin.assert_not_called()
        spawn.assert_called_once()
        st = core.load(self.s)
        self.assertEqual(spawn.call_args[0][0]['cycle'], 5)  # 3, the nudge turn 4, then 5
        self.assertEqual(st['cycle'], 5)
        self.assertNotIn('rules_end', st)
        self.assertNotIn('doing', st)
        self.assertEqual(st['ended_session'], 'sess-nudge')
        log = self.lane_log()
        self.assertIn('takes this end over', log)
        self.assertRegex(log, r'cycle 3 ended \(CONTINUE\)[^\n]*cycle 4[^\n]*ended \(CONTINUE\)')
        self.assertIn('cycle 5 scheduled', log)

    def test_the_nudge_turns_cycle_fact_survives(self):
        """R3: `cycles` is written on both sides (the checks put their record on cycle 3, the nudge turn's Stop appends
        its own fact with its tokens). Both stay, the history matches the token totals, and the nudge turn's fact is
        cycle 4 with its own check record."""
        with mock.patch.object(core, 'check_ticks', side_effect=self.fake_checks(self.nudge_and_end)), \
                mock.patch.object(core, 'spawn_next_cycle'), mock.patch.object(core, 'finish'), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(core.cli(['rules-end', self.s]), 0)
        self.assertEqual(len(self.queued['cycles']), 2)  # the Stop did append its fact
        st = core.load(self.s)
        self.assertEqual(len(st['cycles']), 2)
        first, nudge = st['cycles']
        self.assertEqual(first['cycle'], 3)
        self.assertEqual(first['rules'], GATE_RECORD)  # cycle 3's check record stays on cycle 3
        self.assertEqual(nudge['n'], 4)  # the nudge turn was cycle 4, not a second cycle 3
        self.assertEqual(nudge['marker'], 'CONTINUE')
        self.assertTrue(nudge['progress'])
        self.assertEqual(nudge['rules'], GATE_RECORD)  # the take-over checked its ticks
        self.assertEqual(nudge['tokens']['main']['input'], 500)
        self.assertEqual(nudge['tokens'], st['tokens'])  # the totals and the history agree
        self.assertEqual(st['no_progress'], 0)

    def test_a_second_rules_end_leaves_the_end_to_the_first(self):
        """A second `rules-end` process started while one runs (a Stop from an older nightlane) touches nothing."""
        def second():
            if getattr(self, 'ran', False):
                return  # the take-over's own check
            self.ran = True
            self.disk_write(rules_end={'marker': 'CONTINUE', 'streak': 0, 'cycle': 3})
            before = core.load(self.s)
            self.assertEqual(core.cli(['rules-end', self.s]), 0)
            self.assertEqual(core.load(self.s), before)
        spawn, fin = self.rules_end(second)
        spawn.assert_called_once()  # the first one ended the queued end once
        self.assertNotIn('rules_end', core.load(self.s))

    def test_a_queued_end_for_another_cycle_is_logged_when_dropped(self):
        """R6: a queued end that is not the lane's next cycle is dropped, but the lane log says so."""
        spawn, fin = self.rules_end(lambda: self.disk_write(rules_end={'marker': 'CONTINUE', 'streak': 0, 'cycle': 7}))
        spawn.assert_called_once()  # cycle 3's own end goes on as before
        self.assertNotIn('rules_end', core.load(self.s))
        self.assertIn('a queued cycle end for cycle 7 (CONTINUE) dropped: the lane is at cycle 3', self.lane_log())


    def test_a_stale_copy_of_this_end_is_not_taken_over(self):
        """U5: a hook that loaded the state before the claim and saves it mid-check writes back this very cycle's
        pending end. No nudge started a cycle, so it is not a nudge turn's end: one check, one spawn at cycle 4."""
        pre = core.load(self.s)  # as the Stop left it: rules_end pending for cycle 3

        done = []

        def stale_save():  # once: a stale save each pass would loop the take-over forever (it did, before U5)
            if not done:
                done.append(1)
                pre['heartbeat'] = int(time.time())
                core.save(pre, self.s)
        with mock.patch.object(core, 'check_ticks', side_effect=self.fake_checks(stale_save)) as checks, \
                mock.patch.object(core, 'spawn_next_cycle') as spawn, mock.patch.object(core, 'finish') as fin:
            self.assertEqual(core.cli(['rules-end', self.s]), 0)
        self.assertEqual(checks.call_count, 1)
        fin.assert_not_called()
        spawn.assert_called_once()
        st = core.load(self.s)
        self.assertEqual(st['cycle'], 4)
        self.assertEqual(len(st['cycles']), 1)
        self.assertNotIn('rules_end', st)
        self.assertNotIn("owner's nudge", self.lane_log())
        self.assertIn('a queued cycle end for cycle 3 (CONTINUE) dropped: no nudge started a cycle while the checks '
                      'ran (a stale copy of this end)', self.lane_log())

class NothingMeanwhile(Base):
    """(c) No hook write during the checks: rules-end ends the cycle as before, one /clear + resume for cycle 4."""

    def test_one_spawn_and_the_cycle_end_as_before(self):
        spawn, fin = self.rules_end()
        fin.assert_not_called()
        spawn.assert_called_once()
        st = core.load(self.s)
        self.assertEqual(spawn.call_args[0][0]['cycle'], 4)
        self.assertEqual(st['cycle'], 4)
        self.assertEqual(st['agents_this_cycle'], 0)
        self.assertEqual(st['cycle_started'], self.started)
        self.assertEqual(st['ended_cycle_started'], self.started)
        self.assertEqual(st['ended_session'], 'sess-cycle-3')
        self.assertEqual(st['ticked_before'], ['U1', 'U2'])
        self.assertEqual(st['cycles'][-1]['rules'], GATE_RECORD)
        self.assertNotIn('rules_end', st)
        self.assertNotIn('doing', st)
        self.assertIn('doing', self.claimed)
        self.assertNotIn('rules_end', self.claimed)
        self.assertTrue(re.search(r'cycle 4 scheduled', self.lane_log()))


class StopMeanwhile(Base):
    """(d) The lane is stopped while the checks run: rules-end returns early and the stop's own save stands."""

    def test_the_stops_save_stands(self):
        stopped = {}
        spawn, fin = self.rules_end(lambda: stopped.update(self.disk_write(status='stopped', reason='stopped by owner')))
        spawn.assert_not_called()
        fin.assert_not_called()
        self.assertEqual(core.load(self.s), stopped)


if __name__ == '__main__':
    unittest.main()
