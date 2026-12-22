"""A lane the supervisor moved to headless during a terminal outage moves back into a tab once the terminal has
answered steadily again.

21 Dec: the terminal app's socket refused connections for about an hour under load. The supervisor moved four tab lanes
to headless (supervisor.move_to_headless) and they ran headless, with no pane, for the rest of the night, out of the
owner's sight. Wanted: once the old tab's backend has answered for a steady window, each moved lane goes back into a
tab of its project's workspace at its next cycle boundary. One agent per worktree at every step: the supervisor asks the
headless runner to leave at the top of its loop (a `move_back` mark on the record), waits until the runner and its agent
are gone, and only then opens the tab with a fresh agent. A lane started headless on purpose is never touched;
`[sup] move_back = off` keeps today's behaviour.

Fake backend, fake clock, fake process table (`core.proc_table`, `headless.pid_alive`, `headless.cmdline`), recorded
kills (`core.killpg`, `core.kill`) and spawns (`headless.spawn`): nothing here reads or signals a real process, opens a
real tab or starts a real runner."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import glob, io, json, os, unittest  # noqa: E402
from unittest import mock  # noqa: E402

import test_supervisor_headless_fallback as hf  # noqa: E402  module import: its test classes must not run twice
from nightlane import core, headless, recover, supervisor  # noqa: E402

T0, MIN = hf.T0, hf.MIN
REAL_WATCHDOG = supervisor.watchdog  # hf.Base mocks it; OneAgent puts it back for one test
STEADY = getattr(supervisor, 'MOVE_BACK_STEADY', 10 * MIN)  # seconds the terminal must answer before a move back
PROMPT_WAIT = getattr(supervisor, 'MOVE_BACK_PROMPT_WAIT', 180)  # seconds for the new tab's agent to reach its prompt
NEW = 'S9'  # the tab id the fake terminal hands out for the moved-back lane
RUNNER, AGENT = 99801, 99802  # the headless runner's and its agent's pids (fake process table only)
LAUNCH = {'cwd': None, 'env': {'NIGHTLANE_TEST_FLAG': 'on'}, 'permission_mode': 'auto', 'agent': 'claude'}


def proc(pid, cmd, tab=None, pgid=None):
    return {'pid': pid, 'pgid': pgid or pid, 'ppid': 1, 'cmd': cmd,
            'env': {'CMUX_SURFACE_ID': tab, 'CMUX_PANEL_ID': tab} if tab else {}}


class Cmux(hf.Cmux):
    """hf's cmux, whose new tabs get a fixed id (NEW) unless `fail_tab` is set."""

    def __init__(self):
        super().__init__()
        self.fail_tab = False

    def new_tab(self, cwd=None, command=None, name=None, description=None):
        self._rec('new_tab', cwd, command, name)
        return None if self.fail_tab else NEW


class Base(hf.Base):
    def setUp(self):
        super().setUp()
        self.cmux = Cmux()
        supervisor.backends.use(self.cmux)
        for k in ('NIGHTLANE_SUP_MOVE_BACK', 'NIGHTLANE_DRY_SPAWN'):
            os.environ.pop(k, None)
        LAUNCH['cwd'] = self.repo
        self.lane(status='running', launcher='run', human_at=None, launch=dict(LAUNCH))
        self.procs = []
        self.kills = []  # (pgid or pid, signal, headless spawns so far)
        self.dies_on = set()

        def killpg(pgid, sig):
            self.kills.append((pgid, sig, len(self.spawned)))
            if pgid in self.dies_on:
                self.procs = [p for p in self.procs if p['pgid'] != pgid]

        def kill(pid, sig):
            self.kills.append((pid, sig, len(self.spawned)))
            if pid in self.dies_on:
                self.procs = [p for p in self.procs if p['pid'] != pid]

        def alive(pid):
            try:
                return any(p['pid'] == int(pid) for p in self.procs)
            except (TypeError, ValueError):
                return False

        def cmdline(pid):
            return next((p['cmd'] for p in self.procs if p['pid'] == pid), None)
        for obj, name, val in ((core, 'proc_table', lambda: [dict(p) for p in self.procs]), (core, 'killpg', killpg),
                               (core, 'kill', kill), (core, 'TAB_END_GRACE', 0.05),
                               (headless, 'pid_alive', alive), (headless, 'cmdline', cmdline),
                               (recover, 'WAIT_PROMPT', 0.05), (recover, 'POLL', 0.01)):
            p = mock.patch.object(obj, name, val, create=True)
            p.start(); self.addCleanup(p.stop)
        self.resumed = []
        p = mock.patch.object(supervisor, 'run_resume', side_effect=lambda s, *a, **k: self.resumed.append(s))
        p.start(); self.addCleanup(p.stop)
        self.hid = headless.lane_id(self.goal)
        self.at = T0

    # ---------------------------------------------------------------- helpers
    def run_ticks(self, minutes, answer=None):
        self.ticks(self.at, minutes, answer)
        self.at += minutes * MIN

    def update(self, s, **kw):
        st = self.state(s)
        st.update(kw)
        with open(os.path.join(self.tmp, f'{s}.json'), 'w') as f:
            json.dump(st, f)
        return st

    def moved(self):
        """The outage: cmux down past fallback_after, no tab agent left → the lane moves to headless at T0+15; its
        runner (RUNNER) then starts and records its pid."""
        self.run_ticks(16, 'down')
        self.assertEqual(len(self.spawned), 1, self.log())
        self.assertEqual(self.state('S1').get('moved_to'), self.hid)
        self.update(self.hid, runner_pid=RUNNER, heartbeat=self.at)
        self.procs = [proc(RUNNER, f'python3 -m nightlane headless {self.goal}')]
        with open(os.path.join(self.tmp, f'{self.hid}.log'), 'a') as f:
            f.write('cycle 4 ran headless\n')

    def answers(self, minutes=None):
        """cmux answers again for the steady window and a bit."""
        self.run_ticks(int(STEADY // MIN) + 2 if minutes is None else minutes, 'ok')

    def runner_leaves(self):
        """What the runner does at its loop top on the mark (U2): it records that it left and exits."""
        self.update(self.hid, move_back_ready=self.at)
        self.procs = [p for p in self.procs if p['pid'] not in (RUNNER, AGENT)]

    def tab_ready(self):
        self.cmux.agents[NEW] = 'agent'
        self.cmux.ready[NEW] = 'idle'

    def new_tabs(self):
        return [c for c in self.cmux.calls if c[0] == 'new_tab']

    def asked(self):
        return bool(self.state(self.hid).get('move_back'))

    def live_records(self):
        out = []
        for f in glob.glob(os.path.join(self.tmp, '*.json')):
            if f.count('.') > 1:
                continue  # sidecars (.checks.json, .baseline.json)
            try:
                with open(f) as fh:
                    st = json.load(fh)
            except (OSError, ValueError):
                continue
            if isinstance(st, dict) and st.get('goal') == self.goal and st.get('status') in core.LIVE:
                out.append((os.path.basename(f)[:-5], st))
        return out

    def moved_back(self):
        """The whole happy path up to the new tab's resume prompt."""
        self.moved()
        self.answers()
        self.assertTrue(self.asked(), self.log())
        self.runner_leaves()
        self.tab_ready()
        self.run_ticks(2, 'ok')
        self.assertEqual(len(self.new_tabs()), 1, self.log())
        self.assertEqual(self.resumed, [NEW], self.log())


class MovesBack(Base):
    def test_steady_answer_asks_the_runner_to_leave_and_opens_nothing_yet(self):
        self.moved()
        self.answers()
        self.assertTrue(self.asked(), self.log())
        self.assertEqual(self.state(self.hid)['status'], 'running')
        self.assertEqual(self.new_tabs(), [])  # the runner still lives: no second agent
        self.assertEqual(self.kills, [])

    def test_once_the_runner_left_a_tab_opens_with_a_fresh_agent_and_the_lane_follows_it(self):
        self.moved()
        before = self.state(self.hid)
        sent = len(self.sent)
        self.answers()
        self.runner_leaves()
        self.tab_ready()
        self.run_ticks(2, 'ok')
        tabs = self.new_tabs()
        self.assertEqual(len(tabs), 1, self.log())
        _, cwd, command, _name = tabs[0]
        self.assertEqual(cwd, self.repo)
        self.assertIn('claude', command)
        self.assertIn('--permission-mode auto', command)
        self.assertIn('NIGHTLANE_TEST_FLAG=on', command)
        self.assertNotIn('--resume', command)  # a headless session is one `claude -p` cycle's: start afresh
        self.assertNotIn('--continue', command)
        new = self.state(NEW)
        self.assertEqual((new['status'], new['backend'], new['surface'], new['launcher'], new['moved_from']),
                         ('running', 'cmux', NEW, 'run', self.hid))
        for k in ('goal', 'cycle', 'deadline', 'max_cycles', 'max_agents', 'permission_mode', 'repo'):
            self.assertEqual(new.get(k), before.get(k), k)
        self.assertIn('backend_socket', new)
        for k in ('runner_pid', 'agent_pid', 'move_back', 'move_back_ready'):
            self.assertFalse(new.get(k), k)
        old = self.state(self.hid)
        self.assertEqual((old['status'], old['moved_to']), ('finished', NEW))
        self.assertTrue(old.get('finished_at'))
        self.assertRegex(old.get('finished_reason') or '', r'(?i)tab')
        with open(os.path.join(self.tmp, f'{NEW}.log')) as f:
            self.assertIn('cycle 4 ran headless', f.read())  # the lane's files follow the new tab id
        q = supervisor.jload(supervisor.QUEUE, {})
        self.assertEqual((q.get('tabs') or {}).get(NEW, {}).get('backend'), 'cmux', q)
        self.assertEqual(self.resumed, [NEW])
        self.assertEqual(len(self.spawned), 1)  # no headless start
        self.assertEqual(len(self.sent), sent + 1, self.sent)  # one alert to the manager
        self.assertIn('GOAL.md', self.sent[-1])
        self.assertEqual([s for s, _ in self.live_records()], [NEW])  # `nightlane status` shows one live row

    def test_the_resume_prompt_waits_for_the_tabs_idle_prompt(self):
        self.moved()
        self.answers()
        self.runner_leaves()
        self.run_ticks(1, 'ok')  # the tab opens; its agent is still starting
        self.assertEqual(len(self.new_tabs()), 1, self.log())
        self.cmux.agents[NEW] = 'agent'
        self.cmux.ready[NEW] = 'busy'
        self.run_ticks(1, 'ok')
        self.assertEqual(self.resumed, [])
        self.cmux.ready[NEW] = 'idle'
        self.run_ticks(3, 'ok')
        self.assertEqual(self.resumed, [NEW], self.log())  # once, not once a tick
        self.assertEqual(len(self.new_tabs()), 1)

    def test_nothing_happens_twice(self):
        self.moved_back()
        self.run_ticks(int(STEADY // MIN) + 5, 'ok')
        self.assertEqual(len(self.new_tabs()), 1, self.log())
        self.assertEqual(self.resumed, [NEW])
        self.assertEqual(len(self.spawned), 1)


    def test_the_lanes_keep_awake_process_follows_it_into_the_tab(self):
        """The runner left without ending its keep-awake process (the lane goes on): the tab record holds it, so the
        tab lane's next cycle or its finish ends it, and the finished headless record no longer does."""
        self.moved()
        self.update(self.hid, caffeinate_pid=55501)
        self.moved_back()
        self.assertEqual(self.state(NEW).get('caffeinate_pid'), 55501)
        self.assertFalse(self.state(self.hid).get('caffeinate_pid'))


class WaitsForTheCycle(Base):
    def test_while_the_runners_cycle_runs_nothing_opens_and_nothing_is_killed(self):
        self.moved()
        self.update(self.hid, agent_pid=AGENT)
        self.procs.append(proc(AGENT, 'claude -p --output-format json', pgid=AGENT))
        self.answers()
        self.assertTrue(self.asked(), self.log())
        lines = len(self.log().splitlines())
        self.run_ticks(20, 'ok')
        self.assertEqual(self.new_tabs(), [], self.log())
        self.assertEqual(self.kills, [])
        self.assertEqual(self.state(self.hid)['status'], 'running')
        self.assertFalse(os.path.exists(os.path.join(self.tmp, f'{NEW}.json')))
        self.assertEqual(len(self.log().splitlines()), lines, self.log())  # one line per reason, not one per tick

    def test_the_runners_loop_top_leaves_without_starting_a_cycle(self):
        st = self.lane(self.hid, backend='headless', surface=self.hid, moved_from='S1', workspace=None,
                       deadline='2099-01-01T00:00:00', cwd=self.repo, move_back=T0)
        st.pop('spawn', None)
        cycles = []

        def cycle(runner, cur):  # today's runner starts the cycle; end the lane so its loop returns
            cycles.append(cur.get('cycle'))
            done = dict(runner.load(), status='finished', finished_reason='test')
            core.save(done, runner.s)
            return 'error', None
        out = io.StringIO()
        with mock.patch.object(headless.Runner, 'cycle', cycle), mock.patch.object(headless, 'SLEEP', lambda s: None):
            rc = headless.Runner(self.hid, out=out).run()
        self.assertEqual(cycles, [], out.getvalue())
        self.assertEqual(rc, 0)
        after = self.state(self.hid)
        self.assertEqual(after['status'], 'running')  # not finished before the tab exists
        self.assertTrue(after.get('move_back_ready'), after)
        self.assertRegex(out.getvalue(), r'(?i)tab')  # its log says why it left


class SteadyWindow(Base):
    def test_an_answer_younger_than_the_window_moves_nothing(self):
        self.moved()
        self.answers(int(STEADY // MIN) - 2)
        self.assertFalse(self.asked(), self.log())
        self.runner_leaves()
        self.run_ticks(1, 'ok')
        self.assertEqual(self.new_tabs(), [])

    def test_down_again_inside_the_window_starts_it_afresh(self):
        self.moved()
        self.answers(int(STEADY // MIN) - 2)
        self.run_ticks(1, 'down')
        self.answers(int(STEADY // MIN) - 2)
        self.assertFalse(self.asked(), self.log())
        self.assertEqual(self.new_tabs(), [])
        self.answers(4)  # a full window since it came back the second time
        self.assertTrue(self.asked(), self.log())

    def test_the_answer_is_watched_although_no_tab_lane_uses_the_backend(self):
        """After the move no running tab lane is left on cmux and its down record has cleared; a new outage after the
        record cleared still restarts the window."""
        self.moved()
        self.answers(3)
        self.assertNotIn('~backend', supervisor.jload(supervisor.MEM, {}))
        self.run_ticks(1, 'down')
        self.answers(int(STEADY // MIN) - 2)
        self.assertFalse(self.asked(), self.log())


class NeverStartedHeadless(Base):
    def test_a_lane_started_headless_is_never_touched(self):
        os.remove(os.path.join(self.tmp, 'S1.json'))
        self.lane(self.hid, backend='headless', surface=self.hid, workspace=None, cwd=self.repo, runner_pid=RUNNER,
                  launcher=None)
        self.procs = [proc(RUNNER, f'python3 -m nightlane headless {self.goal}')]
        self.run_ticks(int(STEADY // MIN) + 5, 'ok')
        self.update(self.hid, move_back_ready=self.at)  # even a stray mark from elsewhere opens nothing
        self.procs = []
        self.run_ticks(3, 'ok')
        self.assertNotIn('move_back', self.state(self.hid))
        self.assertEqual(self.new_tabs(), [])
        self.assertEqual(self.kills, [])

    def stays(self, **kw):
        self.moved()
        self.update(self.hid, **kw)
        self.answers()
        self.runner_leaves()
        self.run_ticks(2, 'ok')
        self.assertFalse(self.asked(), self.log())
        self.assertEqual(self.new_tabs(), [], self.log())

    def test_a_paused_moved_lane_stays(self):
        self.stays(status='paused')  # the owner paused it

    def test_a_blocked_moved_lane_stays(self):
        self.stays(status='blocked')

    def test_a_quarantined_moved_lane_stays(self):
        self.stays(status='quarantined')

    def test_a_finished_moved_lane_stays(self):
        self.stays(status='finished', finished_at='2027-01-15T20:00:00')

    def test_paused_after_its_runner_left_stays_paused_and_headless(self):
        """Called off after the runner left: the marks go, the lane keeps the owner's pause, no tab opens; the
        watchdog restarts its runner the usual way."""
        self.moved()
        self.answers()
        self.assertTrue(self.asked(), self.log())
        self.runner_leaves()
        self.update(self.hid, status='paused')
        self.run_ticks(2, 'ok')
        st = self.state(self.hid)
        self.assertEqual((st['status'], st['backend']), ('paused', 'headless'))
        self.assertFalse(st.get('move_back') or st.get('move_back_ready'), st)
        self.assertEqual(self.new_tabs(), [])
        self.assertEqual(len(self.spawned), 1, self.log())

    def test_a_lane_near_its_deadline_stays(self):
        self.moved()
        end = self.at + STEADY + 5 * MIN  # within 10 min of the deadline once the window has passed
        self.update(self.hid, deadline=hf.dt.datetime.fromtimestamp(end).isoformat(timespec='seconds'))
        self.answers()
        self.runner_leaves()
        self.run_ticks(2, 'ok')
        self.assertFalse(self.asked(), self.log())
        self.assertEqual(self.new_tabs(), [])


class Off(Base):
    def test_off_keeps_moved_lanes_headless(self):
        for off in ('off', '0', 'no', 'false', 'never'):
            with self.subTest(off=off), mock.patch.dict(os.environ, NIGHTLANE_SUP_MOVE_BACK=off):
                if not self.spawned:
                    self.moved()
                self.answers()
                self.assertFalse(self.asked(), self.log())
                self.assertEqual(self.new_tabs(), [])

    def test_on_by_default(self):
        self.moved()
        self.answers()
        self.assertTrue(self.asked(), self.log())


class TabFails(Base):
    def test_no_tab_the_lane_goes_back_to_headless_once(self):
        self.moved()
        self.answers()
        sent, lines = len(self.sent), self.log()
        self.cmux.fail_tab = True
        self.runner_leaves()
        self.run_ticks(2, 'ok')
        self.assertEqual(len(self.new_tabs()), 1, self.log())
        self.assertEqual(len(self.spawned), 2, self.log())  # its runner respawned
        argv, cwd, lane = self.spawned[-1]
        self.assertEqual((lane, cwd), (self.hid, self.repo))
        self.assertIn(self.goal, argv)
        self.assertEqual([s for s, _ in self.live_records()], [self.hid])
        st = self.state(self.hid)
        self.assertEqual((st['status'], st['backend']), ('running', 'headless'))
        self.assertFalse(st.get('move_back') or st.get('move_back_ready'), st)  # its next loop top runs a cycle
        self.assertEqual(len(self.sent), sent + 1, self.sent)  # one alert
        new_lines = self.log()[len(lines):].splitlines()
        self.assertEqual(len([ln for ln in new_lines if 'GOAL.md' in ln]), 1, new_lines)  # one log line
        self.update(self.hid, runner_pid=RUNNER)
        self.procs = [proc(RUNNER, f'python3 -m nightlane headless {self.goal}')]
        self.answers(int(STEADY // MIN) + 5)  # no second try for that outage
        self.assertFalse(self.asked(), self.log())
        self.assertEqual(len(self.new_tabs()), 1)

    def test_no_prompt_within_the_wait_ends_the_tab_agent_then_respawns_the_runner(self):
        self.moved()
        self.answers()
        sent = len(self.sent)
        self.runner_leaves()
        self.run_ticks(1, 'ok')
        self.assertEqual(len(self.new_tabs()), 1, self.log())
        self.procs.append(proc(77001, 'claude --permission-mode auto', NEW))  # the new tab's agent, never at a prompt
        self.dies_on = {77001}
        self.cmux.agents[NEW] = 'agent'
        self.cmux.ready[NEW] = 'busy'
        self.run_ticks(int(PROMPT_WAIT // MIN) + 3, 'ok')
        self.assertEqual(self.resumed, [])
        self.assertEqual(len(self.spawned), 2, self.log())
        self.assertTrue(self.kills, self.log())
        self.assertEqual({k[0] for k in self.kills}, {77001})  # only the new tab's agent
        self.assertEqual(self.kills[0][2], 1)  # ended before the runner's respawn
        self.assertEqual([s for s, _ in self.live_records()], [self.hid])
        self.assertEqual(self.state(self.hid)['backend'], 'headless')
        self.assertEqual(len(self.sent), sent + 1, self.sent)
        self.answers(int(STEADY // MIN) + 5)
        self.assertEqual(len(self.new_tabs()), 1)


    def test_a_lane_stopped_while_its_tab_waits_stays_stopped(self):
        """`nightlane stop` in the new tab before its prompt came: the wait ends there, nothing is respawned."""
        self.moved()
        self.answers()
        self.runner_leaves()
        self.run_ticks(1, 'ok')
        self.assertEqual(len(self.new_tabs()), 1, self.log())
        self.update(NEW, status='finished', finished_reason='stopped by command')
        self.run_ticks(int(PROMPT_WAIT // MIN) + 3, 'ok')
        self.assertEqual(len(self.spawned), 1, self.log())  # only the move to headless's runner
        self.assertEqual(self.kills, [])
        self.assertEqual(self.live_records(), [])
        self.assertEqual(self.resumed, [])


class OneAgent(Base):
    def test_no_tab_while_the_runner_lives(self):
        self.moved()
        self.answers()
        self.update(self.hid, move_back_ready=self.at)  # it said it left, but its process is still exiting
        self.run_ticks(5, 'ok')
        self.assertEqual(self.new_tabs(), [], self.log())
        self.procs = []
        self.run_ticks(1, 'ok')
        self.assertEqual(len(self.new_tabs()), 1, self.log())

    def test_no_tab_while_the_lanes_agent_lives(self):
        self.moved()
        self.answers()
        self.update(self.hid, move_back_ready=self.at, agent_pid=AGENT)
        self.procs = [proc(AGENT, 'claude -p --output-format json')]
        self.run_ticks(5, 'ok')
        self.assertEqual(self.new_tabs(), [], self.log())
        self.assertEqual(self.kills, [])
        self.procs = []
        self.run_ticks(1, 'ok')
        self.assertEqual(len(self.new_tabs()), 1, self.log())

    def test_a_reused_runner_pid_is_not_the_runner(self):
        self.moved()
        self.answers()
        self.update(self.hid, move_back_ready=self.at)
        self.procs = [proc(RUNNER, '/usr/bin/some-other-program')]  # the number now belongs to something else
        self.run_ticks(1, 'ok')
        self.assertEqual(len(self.new_tabs()), 1, self.log())
        self.assertEqual(self.kills, [])

    def test_the_watchdog_does_not_restart_a_runner_that_left_for_the_tab(self):
        self.moved()
        self.answers()
        self.update(self.hid, move_back_ready=self.at, agent_pid=AGENT, heartbeat=self.at - 3600)
        self.procs = [proc(AGENT, 'claude -p --output-format json')]
        with mock.patch.object(supervisor, 'watchdog', REAL_WATCHDOG):
            self.run_ticks(10, 'ok')
            self.assertEqual(len(self.spawned), 1, self.log())
            self.assertEqual(self.new_tabs(), [])
            self.procs = []
            self.tab_ready()
            self.run_ticks(2, 'ok')
        self.assertEqual(len(self.spawned), 1, self.log())
        self.assertEqual(len(self.new_tabs()), 1, self.log())


    def test_a_lost_mark_after_the_runner_left_still_ends_in_one_agent(self):
        """The runner left (`move_back_ready`) but its `move_back` mark was lost (a save that raced the supervisor's):
        the watchdog skips a runner that left, so the move back must go on, or the lane has no agent at all."""
        self.moved()
        self.answers()
        self.runner_leaves()
        st = self.state(self.hid)
        st.pop('move_back', None)
        with open(os.path.join(self.tmp, f'{self.hid}.json'), 'w') as f:
            json.dump(st, f)
        self.tab_ready()
        with mock.patch.object(supervisor, 'watchdog', REAL_WATCHDOG):
            self.run_ticks(2, 'ok')
        self.assertEqual(len(self.new_tabs()), 1, self.log())
        self.assertEqual(self.resumed, [NEW], self.log())

    def test_a_lost_mark_while_the_terminal_is_down_again_respawns_the_runner(self):
        self.moved()
        self.answers()
        self.runner_leaves()
        st = self.state(self.hid)
        st.pop('move_back', None)
        with open(os.path.join(self.tmp, f'{self.hid}.json'), 'w') as f:
            json.dump(st, f)
        with mock.patch.object(supervisor, 'watchdog', REAL_WATCHDOG):
            self.run_ticks(2, 'down')
        self.assertEqual(self.new_tabs(), [], self.log())
        self.assertEqual(len(self.spawned), 2, self.log())  # the move's runner, then this one: never no agent
        self.assertEqual(self.state(self.hid)['status'], 'running')
        self.assertFalse(self.state(self.hid).get('move_back_ready'))


    def test_a_runner_that_left_with_no_tab_record_to_go_back_to_is_restarted(self):
        self.moved()
        self.answers()
        self.runner_leaves()
        self.update('S1', moved_to='somewhere-else')  # the old tab record no longer points at this lane
        with mock.patch.object(supervisor, 'watchdog', REAL_WATCHDOG):
            self.run_ticks(2, 'ok')
        self.assertEqual(self.new_tabs(), [], self.log())
        self.assertEqual(len(self.spawned), 2, self.log())
        self.assertFalse(self.state(self.hid).get('move_back_ready'))


class OneLanesTrouble(Base):
    """A move back that raises for one lane (its resume's subprocess, a kill, the queue lock) never stops the others:
    the next lane still goes on, the steady-answer memory is still tidied, and the lane in trouble is still left alone
    by the rest of the tick (handle / watchdog)."""

    def test_a_failing_resume_for_one_lane_leaves_the_next_lane_to_go_on(self):
        lanes = []
        for s in ('S7', 'S8'):
            lanes.append((s, self.lane(s, status='running', launcher='run', moved_from=self.hid)))
            self.cmux.agents[s] = 'agent'
            self.cmux.ready[s] = 'idle'
        wait = {'until': self.at + PROMPT_WAIT, 'from': self.hid, 'tab': 'S1', 'backend': 'cmux', 'since': self.at}
        mem = {'S7': {'move_back_wait': dict(wait)}, 'S8': {'move_back_wait': dict(wait)},
               '~backend_ok': {'cmux:old': {'since': self.at - 3600, 'at': self.at - 3600}}}

        def resume(s, *a, **k):
            if s == 'S7':
                raise OSError('resume failed')
            self.resumed.append(s)
        supervisor.run_resume.side_effect = resume
        skip = supervisor.move_back_to_tab(lanes, mem, self.at)
        self.assertEqual(skip, {'S7', 'S8'})  # both new tabs are left alone by the rest of the tick
        self.assertEqual(self.resumed, ['S8'])
        self.assertNotIn('~backend_ok', mem)  # the tidy-up after the loop still ran
        self.assertIn('ERROR move back S7', self.log())

    def test_a_failing_resume_right_as_the_tab_opens_keeps_the_old_lane_from_the_watchdog(self):
        self.moved()
        self.answers()
        self.runner_leaves()
        self.tab_ready()
        supervisor.run_resume.side_effect = OSError('resume failed')
        with mock.patch.object(supervisor, 'watchdog') as wd:
            self.run_ticks(1, 'ok')
        self.assertEqual(len(self.new_tabs()), 1, self.log())
        self.assertNotIn(self.hid, [c.args[0] for c in wd.call_args_list])  # finished now: not a runner to restart
        self.assertEqual(len(self.spawned), 1, self.log())
        self.assertEqual([s for s, _ in self.live_records()], [NEW])


class PingsOnce(Base):
    """A down terminal is pinged once a tick, however many moved lanes wait on it: each ping may wait out a socket
    timeout, on the nights the machine already runs at load 50–100."""

    def count_pings(self, minutes, answer):
        pings = []
        real = self.cmux.ping

        def ping():
            pings.append(self.at)
            return real()
        with mock.patch.object(self.cmux, 'ping', ping):
            self.run_ticks(minutes, answer)
        return len(pings)

    def test_a_down_answer_is_not_asked_again_by_the_move_back(self):
        self.moved()  # cmux still down: its `~backend` record makes watch_backends ping it each tick
        self.assertIn('~backend', supervisor.jload(supervisor.MEM, {}))
        self.assertEqual(self.count_pings(3, 'down'), 3, self.log())

    def test_an_answer_is_asked_once_a_tick_too(self):
        self.moved()
        self.assertEqual(self.count_pings(3, 'ok'), 3, self.log())

    def test_the_window_still_starts_when_it_answers_after_a_down_tick(self):
        self.moved()
        self.run_ticks(2, 'down')
        self.answers()
        self.assertTrue(self.asked(), self.log())


class HeldResumes(Base):
    """While the tick holds every resume (the usage-limit breaker, or the Mac just slept) the moved-back tab gets no
    resume prompt, and its prompt wait starts again afterwards: neither the limit nor a sleep ends a tab whose prompt
    simply was not read yet and sends the lane back to headless."""

    def breaker(self, until):
        mem = supervisor.jload(supervisor.MEM, {})
        mem['~breaker'] = {'until': until}
        supervisor.jsave(supervisor.MEM, mem)

    def opened(self):
        self.moved()
        self.answers()
        self.runner_leaves()
        self.run_ticks(1, 'ok')  # the tab opens; its agent is still starting
        self.assertEqual(len(self.new_tabs()), 1, self.log())

    def test_no_resume_while_the_breaker_holds_and_the_tab_is_not_sent_back(self):
        self.opened()
        self.tab_ready()
        until = self.at + PROMPT_WAIT + 10 * MIN  # the limit outlasts the prompt wait
        self.breaker(until)
        self.run_ticks(int((until - self.at) // MIN), 'ok')
        self.assertEqual(self.resumed, [], self.log())  # straight into the usage limit otherwise
        self.assertEqual(self.kills, [])
        self.assertEqual(len(self.spawned), 1, self.log())  # not sent back to headless
        self.assertEqual([s for s, _ in self.live_records()], [NEW])
        self.run_ticks(2, 'ok')  # the breaker is over
        self.assertEqual(self.resumed, [NEW], self.log())
        self.assertEqual(len(self.spawned), 1)

    def test_a_sleep_past_the_wait_does_not_end_a_tab_whose_prompt_was_not_read_yet(self):
        self.opened()
        self.cmux.agents[NEW] = 'agent'
        self.cmux.ready[NEW] = 'busy'  # its prompt not read yet when the Mac goes to sleep
        self.at += PROMPT_WAIT + 30 * MIN  # the Mac slept
        self.run_ticks(1, 'ok')  # the wake tick holds resumes
        self.assertIn('slept', self.log())
        self.assertEqual(self.kills, [])
        self.assertEqual(len(self.spawned), 1, self.log())
        self.assertEqual(self.resumed, [])
        self.cmux.ready[NEW] = 'idle'
        self.run_ticks(1, 'ok')
        self.assertEqual(self.resumed, [NEW], self.log())
        self.assertEqual(self.kills, [])
        self.assertEqual(len(self.spawned), 1)


class MovesAgain(Base):
    def test_a_moved_back_lane_moves_to_headless_again_in_the_next_outage(self):
        self.moved_back()
        self.procs = []
        sent = len(self.sent)
        self.update(NEW, cycle_started=self.at, ended_cycle_started=self.at)
        self.run_ticks(17, 'down')
        self.assertEqual(len(self.spawned), 2, self.log())
        self.assertEqual(self.state(NEW).get('moved_to'), self.hid)
        st = self.state(self.hid)
        self.assertEqual((st['status'], st['backend'], st['moved_from']), ('running', 'headless', NEW))
        self.assertFalse(st.get('move_back') or st.get('move_back_ready'), st)
        self.assertEqual(len(self.sent), sent + 1, self.sent)
        self.assertEqual([s for s, _ in self.live_records()], [self.hid])

    def test_a_tab_id_the_terminal_hands_out_again_starts_with_fresh_memory(self):
        # tmux pane ids start again from %0 after a server restart: the moved-back tab can get the old tab's id, whose
        # memory still says `moved`. Kept, it made watch_backends skip the lane in every later outage.
        with mock.patch.dict(globals(), {'NEW': 'S1'}):
            self.moved_back()
            m = supervisor.jload(supervisor.MEM, {}).get('S1') or {}
            self.assertFalse(m.get('moved'), m)
            self.procs = []
            self.update('S1', cycle_started=self.at, ended_cycle_started=self.at)
            self.run_ticks(17, 'down')
            self.assertEqual(len(self.spawned), 2, self.log())
            self.assertEqual(self.state('S1').get('moved_to'), self.hid)
            self.assertEqual([s for s, _ in self.live_records()], [self.hid])


if __name__ == '__main__':
    unittest.main()
