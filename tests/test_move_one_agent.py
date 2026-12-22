"""Moving a tab lane to headless never leaves a second agent in its worktree, and the moved tab and the "down" record
clear once the terminal answers again.

21 Dec: the terminal app's socket refused connections for about an hour while the app and every tab kept running.
The supervisor moved four lanes to headless; in three the tab's agent was still mid-turn and went on working beside the
new headless agent in the same worktree (one committed a unit 42 min after the move). The move never ended the tab's
agent: closing a tab goes through the terminal app, the very thing that was down. The moved tab was never closed once
the app answered (a move sets no summary/stop mark), and the "down" record never cleared (only backends with running
tab lanes were pinged, and the move took them all).

The tab's agent is found without the terminal app: everything started in a tab inherits the tab id in its environment
(cmux CMUX_SURFACE_ID). These tests inject the process table (`core.proc_table`) and the kill (`core.killpg`): nothing
here reads or signals a real process. Fake backend, fake clock, temp state dir."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, signal, unittest  # noqa: E402
from unittest import mock  # noqa: E402

import test_supervisor_headless_fallback as hf  # noqa: E402  module import: its test classes must not run twice
from nightlane import core, headless, supervisor  # noqa: E402

T0, MIN = hf.T0, hf.MIN
VAR = 'CMUX_SURFACE_ID'
WAITING = 'not moving GOAL.md (S1) to headless'


def proc(pid, pgid, cmd, tab=None, ppid=1):
    """One row of the fake process table: what `ps -E` (macOS) or /proc (Linux) gives for a process."""
    return {'pid': pid, 'pgid': pgid, 'ppid': ppid, 'cmd': cmd, 'env': {VAR: tab, 'CMUX_PANEL_ID': tab} if tab else {}}


def lane_tab():
    """Lane S1's tab: its shell, its agent (own process group) and a tool command the agent runs (same group)."""
    return [proc(500, 500, '-zsh', 'S1'),
            proc(501, 501, 'claude --permission-mode auto', 'S1', ppid=500),
            proc(502, 501, 'python3 -m unittest discover -s tests', 'S1', ppid=501)]


def others():
    """Processes the move must never signal: another lane's tab, the manager's tab, a headless runner and its agent
    (headless.py strips the tab id), and the supervisor itself (even started from S1's tab, it is not the agent)."""
    return [proc(600, 600, '-zsh', 'S2'), proc(601, 601, 'claude --permission-mode auto', 'S2', ppid=600),
            proc(701, 701, 'claude', 'MGR'),
            proc(800, 800, 'python3 -m nightlane headless /w/b/GOAL.md'),
            proc(801, 801, 'claude -p --output-format stream-json', ppid=800),
            proc(os.getpid(), os.getpgrp(), 'python3 -m nightlane supervisor run', 'S1'),
            proc(os.getpid() + 1, os.getpgrp(), 'claude -p "summarise"', 'S1')]  # in the supervisor's own group


class Base(hf.Base):
    def setUp(self):
        super().setUp()
        self.procs = []
        self.kills = []  # (pgid, signal, headless spawns so far)
        self.dies_on = set()  # process groups that end when signalled

        def killpg(pgid, sig):
            self.kills.append((pgid, sig, len(self.spawned)))
            if pgid in self.dies_on:
                self.procs = [p for p in self.procs if p['pgid'] != pgid]
        for name, val in (('proc_table', lambda: [dict(p) for p in self.procs]), ('killpg', killpg),
                          ('TAB_END_GRACE', 0.05)):
            p = mock.patch.object(core, name, val, create=True)
            p.start(); self.addCleanup(p.stop)

    def update(self, s='S1', **kw):
        st = self.state(s)
        st.update(kw)
        with open(os.path.join(self.tmp, f'{s}.json'), 'w') as f:
            json.dump(st, f)
        return st

    def turn_ended(self):
        st = self.state('S1')
        return self.update(ended_cycle_started=st['cycle_started'])

    def mem(self):
        try:
            with open(supervisor.MEM) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def waiting_lines(self):
        return [ln for ln in self.log().splitlines() if WAITING in ln]


class WaitsForTheTurn(Base):
    def test_a_turn_in_flight_with_a_live_tab_agent_holds_the_move(self):
        """(a) the cycle is in flight and the tab's agent lives: no headless lane past fallback_after."""
        self.procs = lane_tab()
        self.ticks(T0, 26, 'down')  # 11 min past the 15-min fallback
        self.assertEqual(self.spawned, [], self.log())
        self.assertEqual(self.kills, [])  # a turn in flight is not cut short before the cap
        self.assertEqual(self.state('S1')['status'], 'running')
        self.assertEqual(len(self.waiting_lines()), 1, self.log())  # one line per reason, not one per tick
        self.assertIn('agent', self.waiting_lines()[0])

    def test_once_the_turn_end_is_recorded_the_move_ends_the_tab_agent_then_spawns(self):
        """(b) the same lane once its turn ends: the agent's process group gets SIGTERM, then the headless start."""
        self.procs = lane_tab()
        self.dies_on = {501}
        self.ticks(T0, 20, 'down')
        self.assertEqual(self.spawned, [], self.log())
        self.turn_ended()
        self.ticks(T0 + 20 * MIN, 1, 'down')
        self.assertEqual(self.kills, [(501, signal.SIGTERM, 0)], self.log())  # ended before the spawn
        self.assertEqual(len(self.spawned), 1, self.log())
        self.assertEqual(self.state(headless.lane_id(self.goal))['backend'], 'headless')
        self.assertEqual(self.state('S1')['status'], 'finished')

    def test_a_turn_already_ended_moves_on_the_fallback_tick_after_ending_the_agent(self):
        self.procs = lane_tab()
        self.dies_on = {501}
        self.turn_ended()
        self.ticks(T0, 17, 'down')
        self.assertEqual(self.kills, [(501, signal.SIGTERM, 0)], self.log())
        self.assertEqual(len(self.spawned), 1, self.log())

    def test_the_alert_says_the_tab_agent_was_ended(self):
        self.procs = lane_tab()
        self.dies_on = {501}
        self.turn_ended()
        self.ticks(T0, 17, 'down')
        self.assertEqual(len(self.sent), 1, self.sent)
        self.assertRegex(self.sent[0], r"tab's agent .*(ended|stopped)", self.sent)

    def test_a_turn_still_in_flight_past_the_cap_is_ended_and_the_lane_moves(self):
        """(f) the turn runs past the lane's long-turn limit: the cap ends the agent and the lane moves."""
        self.procs = lane_tab()
        self.dies_on = {501}
        with mock.patch.dict(os.environ, NIGHTLANE_LONG_TURN_MIN='20'):
            self.ticks(T0, 41, 'down')
        self.assertEqual(len(self.spawned), 1, self.log())
        self.assertTrue(self.kills, self.log())
        self.assertEqual(self.kills[0][:2], (501, signal.SIGTERM), self.kills)
        self.assertEqual(self.kills[0][2], 0)  # the agent was ended before the headless start
        self.assertEqual({k[0] for k in self.kills}, {501})


class NoTabAgent(Base):
    def test_no_process_carries_the_tab_id_moves_at_once_and_kills_nothing(self):
        """(c) the app and its tabs are gone: nothing to end, the move happens on the fallback tick."""
        self.procs = others()
        self.ticks(T0, 16, 'down')  # T0 … T0+15 min
        self.assertEqual(len(self.spawned), 1, self.log())
        self.assertEqual(self.kills, [])
        self.assertEqual(len(self.sent), 1, self.sent)
        self.assertRegex(self.sent[0], r"tab's agent .*(gone|ended)", self.sent)


class AgentWillNotEnd(Base):
    def test_an_agent_that_outlives_the_grace_holds_the_move_and_a_later_tick_tries_again(self):
        """(d) SIGTERM sent, the agent still runs after the grace: no headless start this tick, one log line, retry."""
        self.procs = lane_tab()
        self.turn_ended()
        self.ticks(T0, 16, 'down')  # the fallback tick (T0+15) tries
        self.assertEqual(self.spawned, [], self.log())
        self.assertTrue(self.kills, self.log())
        self.assertEqual(self.kills[0][:2], (501, signal.SIGTERM), self.kills)
        self.assertEqual(len(self.waiting_lines()), 1, self.log())
        self.assertIn('agent', self.waiting_lines()[0])
        tried = len(self.kills)
        self.ticks(T0 + 16 * MIN, 5, 'down')
        self.assertGreater(len(self.kills), tried)  # later ticks try again …
        self.assertEqual(self.spawned, [])
        self.assertEqual(len(self.waiting_lines()), 1, self.log())  # … without a log line each
        self.dies_on = {501}
        self.ticks(T0 + 21 * MIN, 1, 'down')
        self.assertEqual(len(self.spawned), 1, self.log())
        self.assertEqual({k[0] for k in self.kills}, {501})


class NeverTheWrongProcess(Base):
    def test_only_the_lanes_own_agent_group_is_signalled(self):
        """(e) another tab, the manager's tab, a headless runner and agent, the supervisor (and anything in its process
        group) are never signalled; nor is the lane tab's own shell."""
        self.procs = lane_tab() + others()
        self.dies_on = {501}
        self.turn_ended()
        self.ticks(T0, 17, 'down')
        self.assertEqual(len(self.spawned), 1, self.log())
        self.assertEqual([k[0] for k in self.kills], [501], self.kills)

    def test_with_only_wrong_processes_alive_nothing_is_signalled_even_past_the_cap(self):
        self.procs = others()
        with mock.patch.dict(os.environ, NIGHTLANE_LONG_TURN_MIN='20'):
            self.ticks(T0, 41, 'down')
        self.assertEqual(len(self.spawned), 1, self.log())
        self.assertEqual(self.kills, [])


class AfterTheMove(Base):
    def setUp(self):
        super().setUp()
        self.lane(status='running', launcher='run', human_at=None)  # a tab `nightlane run` opened, nobody typed in it
        self.cmux.ready['S1'] = 'idle'
        self.cmux.screens['S1'] = 'working on U2 …\n\n> \n'
        self.resumed = []
        p = mock.patch.object(supervisor, 'run_resume',
                              side_effect=lambda s, *a, **k: self.resumed.append(s))
        p.start(); self.addCleanup(p.stop)

    def moved(self):
        self.ticks(T0, 16, 'down')  # no process carries the tab id: the move happens at T0+15
        self.assertEqual(len(self.spawned), 1, self.log())
        self.assertEqual(self.state('S1').get('moved_to'), headless.lane_id(self.goal))

    def closes(self):
        return [c for c in self.cmux.calls if c[0] == 'close_tab']

    def test_the_moved_tab_closes_once_the_terminal_answers(self):
        """(g) the finished-tab closer takes the moved tab once the app answers again."""
        self.moved()
        self.ticks(T0 + 16 * MIN, int(supervisor.CLOSE_GRACE // MIN) + 5, 'ok')
        self.assertEqual([c[1] for c in self.closes()], ['S1'], self.log())

    def test_a_moved_tab_the_owner_typed_in_stays(self):
        self.moved()
        self.update(human_at='2027-01-15T21:00:00')
        self.ticks(T0 + 16 * MIN, int(supervisor.CLOSE_GRACE // MIN) + 5, 'ok')
        self.assertEqual(self.closes(), [], self.log())

    def test_the_down_record_clears_once_the_terminal_answers(self):
        """(h) no running tab lane is left on the backend, yet the next answer is seen, said once, and the record
        clears; recover does not bring the moved lane back into its old tab."""
        self.moved()
        self.assertEqual(self.mem().get('~backend', {}).get('cmux:', {}).get('state'), 'down')
        self.ticks(T0 + 16 * MIN, 8, 'ok')
        self.assertEqual(self.log().count('cmux answers again (it did not'), 1, self.log())  # not the restart line
        self.assertNotIn('~backend', self.mem())
        self.assertEqual(self.resumed, [])
        self.assertFalse([c for c in self.cmux.calls if c[0] in ('new_tab', 'send_text', 'paste')
                          and (len(c) < 2 or c[1] in ('S1', None))], self.cmux.calls)
        self.assertEqual(self.state('S1')['status'], 'finished')
        self.assertEqual(self.state(headless.lane_id(self.goal))['status'], 'running')


if __name__ == '__main__':
    unittest.main()
