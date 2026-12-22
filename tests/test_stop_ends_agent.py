"""s33 (9 Dec): `NIGHTLANE_LANE=<id> nightlane stop` ended the lane record, but its claude agent kept working in the
tab; a restart on the same goal then put two agents in one worktree. A stop ends the agent too, through the lane's
backend: a headless lane's agent process group, a cmux lane's tab (the way finished tabs are closed). A tab the owner
took over (they typed in it, the lane paused) is left alone, and the stop says so."""
import io, json, os, signal, stat, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _w, _wj  # noqa: E402

CORE = os.path.join(HERE, '..', 'nightlane', 'core.py')

# a cmux that answers every call and logs it
FAKE = '''#!/usr/bin/env python3
import json, os, sys
open(os.path.join(os.environ["FAKE_DIR"], "calls"), "a").write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:2] == ["read-screen"]:  # the lane's prompt: empty, or the text in FAKE_DIR/draft
    d = os.path.join(os.environ["FAKE_DIR"], "draft")
    print("working...\\n> " + (open(d).read() if os.path.exists(d) else ""))
'''
BLOCK = 'import sys; sys.stdin.read()'  # a stand-in process that lives until it is killed (no sleep)


class _Lane(unittest.TestCase):
    """A sandboxed state dir, a fake cmux and helpers for one lane in tab S1."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        exe = os.path.join(self.tmp, 'cmux'); _w(exe, FAKE)
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('NIGHTLANE_', 'CMUX_', 'TMUX', 'HERDR_'))}
        self.env.update(HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_DASHBOARD_DIR=self.tmp,
                        NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_NO_CAFFEINATE='1',
                        NIGHTLANE_SUP_NO_DAEMON='1', NIGHTLANE_DRY_SPAWN='1', CMUX_BUNDLED_CLI_PATH=exe,
                        CMUX_SURFACE_ID='S1', FAKE_DIR=self.tmp)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md'); _w(self.goal, '# goal\n- [ ] U1 a\n- [ ] U2 b\n')
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
            p.stdin.close()

    def run_(self, *a, **extra):
        env = dict(self.env, **extra)
        for k in [k for k, v in env.items() if v is None]:
            del env[k]
        return subprocess.run([sys.executable, CORE, *a], env=env, capture_output=True, text=True, cwd=self.tmp)

    def fake_proc(self):
        p = subprocess.Popen([sys.executable, '-c', BLOCK], stdin=subprocess.PIPE, start_new_session=True)
        self.procs.append(p)
        return p

    def path(self):
        return os.path.join(self.tmp, 'S1.json')

    def state(self):
        return json.loads(_r(self.path()))

    def start(self, **change):
        r = self.run_('start', self.goal)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        st = self.state(); st.update(change); _wj(self.path(), st)

    def calls(self):
        p = os.path.join(self.tmp, 'calls')
        return [json.loads(x) for x in _r(p).splitlines()] if os.path.exists(p) else []

    def closed(self, start):
        return [c for c in self.calls()[start:] if c and c[0] in ('close-surface', 'workspace')]

    def finished(self):
        st = self.state()
        self.assertEqual((st['status'], st['finished_reason']), ('finished', 'stopped by command'))


class StopEndsAgent(_Lane):
    def test_headless_stop_ends_the_agent_process(self):
        runner, agent = self.fake_proc(), self.fake_proc()
        self.start(backend='headless', runner_pid=runner.pid, agent_pid=agent.pid)
        r = self.run_('stop', NIGHTLANE_LANE='S1', CMUX_SURFACE_ID='MGR')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.finished()
        self.assertEqual(agent.wait(timeout=10), -signal.SIGTERM)  # ended now, not at the runner's next poll
        self.assertIn(str(agent.pid), r.stdout)
        self.assertIn(str(agent.pid), _r(os.path.join(self.tmp, 'S1.log')).split('FINISHED')[-1])

    def test_headless_stop_with_no_live_agent_says_nothing_was_running(self):
        gone = self.fake_proc(); gone.kill(); gone.wait()
        self.start(backend='headless', agent_pid=gone.pid)
        r = self.run_('stop', NIGHTLANE_LANE='S1', CMUX_SURFACE_ID='MGR')
        self.finished()
        self.assertIn('stopped', r.stdout)
        self.assertNotIn('ended the agent', r.stdout)

    def test_cmux_stop_from_another_tab_closes_the_lane_tab(self):
        self.start(workspace='W1', launcher='run')
        n = len(self.calls())
        r = self.run_('stop', NIGHTLANE_LANE='S1', CMUX_SURFACE_ID='MGR')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.finished()
        self.assertIn(['close-surface', '--surface', 'S1', '--force'], self.closed(n))
        self.assertIn('S1', r.stdout.split('stopped', 1)[-1])
        self.assertIn('closed', r.stdout)
        self.assertIn('closed', _r(os.path.join(self.tmp, 'S1.log')).split('FINISHED')[-1])

    def test_cmux_stop_in_the_lane_tab_itself_leaves_the_tab(self):
        self.start(workspace='W1')
        n = len(self.calls())
        r = self.run_('stop')  # typed in the lane's own tab: closing it would close the caller's own screen
        self.finished()
        self.assertEqual(self.closed(n), [])
        self.assertIn('stopped', r.stdout)

    def test_a_tab_the_owner_took_keeps_its_agent(self):
        self.start(workspace='W1')
        st = self.state(); st.update(status='paused', paused_from='running', owner_took=1765400000.0); _wj(self.path(), st)
        n = len(self.calls())
        r = self.run_('stop', NIGHTLANE_LANE='S1', CMUX_SURFACE_ID='MGR')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.finished()
        self.assertEqual(self.closed(n), [])
        self.assertIn('left running', r.stdout)
        self.assertIn('typed', r.stdout)
        self.assertIn('left running', _r(os.path.join(self.tmp, 'S1.log')).split('FINISHED')[-1])


class RunnerRecordsAgentPid(unittest.TestCase):
    """headless.Runner.agent_pid: the runner writes its agent's pid into the live lane record (that is what `stop`
    ends), clears it after the call, and never writes into a record a stop already finished."""
    def setUp(self):
        from test_headless import Base  # noqa: F401  (its module sets the sandboxed state dir up)
        from nightlane import core, headless
        self.core, self.headless = core, headless
        self.s = 'pidlane'
        core.save({'status': 'running', 'backend': 'headless', 'surface': self.s}, self.s)

    def test_runner_records_and_clears_the_agent_pid_on_a_live_lane(self):
        st = self.core.load(self.s)
        r = self.headless.Runner(self.s, out=io.StringIO())
        r.agent_pid(st, 4242)
        self.assertEqual((st['agent_pid'], self.core.load(self.s)['agent_pid']), (4242, 4242))
        r.agent_pid(st, None)
        self.assertNotIn('agent_pid', st)
        self.assertNotIn('agent_pid', self.core.load(self.s))

    def test_runner_never_writes_the_pid_into_a_stopped_record(self):
        st = self.core.load(self.s)
        cur = dict(st, status='finished', finished_reason='stopped by command'); self.core.save(cur, self.s)
        self.headless.Runner(self.s, out=io.StringIO()).agent_pid(st, 4242)
        disk = self.core.load(self.s)
        self.assertEqual(disk['status'], 'finished')
        self.assertNotIn('agent_pid', disk)



class StartRefusesALiveAgent(_Lane):
    """U3: `start`/`run` refuse a goal or worktree whose earlier lane ended but whose agent still runs, naming the pid or
    tab and the command that ends it. A dead agent, or a pid reused after the record ended, does not block."""
    def ended_headless(self, pid, finished_at=None):
        self.start(backend='headless', agent_pid=pid)
        st = self.state()
        st.update(status='finished', finished_reason='stopped by command',
                  finished_at=finished_at or __import__('datetime').datetime.now().isoformat(timespec='seconds'))
        _wj(self.path(), st)

    def test_start_refuses_while_the_ended_headless_lanes_agent_runs(self):
        agent = self.fake_proc()
        self.ended_headless(agent.pid)
        r = self.run_('start', self.goal, CMUX_SURFACE_ID='S2')
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn(f'pid {agent.pid}', r.stdout)
        self.assertIn(f'kill -TERM -{agent.pid}', r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'S2.json')))

    def test_start_goes_ahead_once_that_agent_is_gone(self):
        gone = self.fake_proc(); gone.kill(); gone.wait()
        self.ended_headless(gone.pid)
        r = self.run_('start', self.goal, CMUX_SURFACE_ID='S2')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_pid_reused_after_the_lane_ended_does_not_block(self):
        other = self.fake_proc()  # started long after the record says the lane ended: not its agent
        self.ended_headless(other.pid, finished_at='2020-01-01T00:00:00')
        r = self.run_('start', self.goal, CMUX_SURFACE_ID='S2')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_stop_marks_a_tab_it_left_running(self):
        self.start(workspace='W1')
        st = self.state(); st.update(status='paused', paused_from='running', owner_took=1765400000.0); _wj(self.path(), st)
        self.run_('stop', NIGHTLANE_LANE='S1', CMUX_SURFACE_ID='MGR')
        self.assertTrue(self.state().get('agent_left'))


class AgentLeftAlive(unittest.TestCase):
    """core.lane_in_the_way in-process: the backend is faked (no cmux); a headless restart reuses its lane id."""
    def setUp(self):
        from test_headless import Base  # noqa: F401  (its module sets the sandboxed state dir up)
        from nightlane import core
        self.core = core
        self.tmp = tempfile.mkdtemp()
        self.goal = os.path.realpath(os.path.join(self.tmp, 'NIGHTLANE-y.md')); _w(self.goal, '# goal\n- [ ] U1 a\n')
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            p.kill(); p.wait(); p.stdin.close()
        for s in ('tabl', 'hl'):
            try:
                os.remove(os.path.join(self.core.STATE_DIR, s + '.json'))
            except OSError:
                pass

    def ended(self, s, **kw):
        st = {'status': 'finished', 'goal': self.goal, 'cwd': self.tmp, 'surface': s,
              'finished_at': __import__('datetime').datetime.now().isoformat(timespec='seconds')}
        st.update(kw)
        self.core.save(st, s)

    def fake_backend(self, state):
        from unittest import mock
        b = mock.Mock()
        b.agent_state.return_value = state
        b.tab_exists.return_value = state not in ('gone',) and None
        return mock.patch.multiple(self.core, backends=mock.Mock(for_lane=mock.Mock(return_value=b)),
                                   _caller_tab=mock.Mock(return_value='MGR'))

    def test_a_tab_the_stop_left_running_blocks_while_it_holds_an_agent(self):
        self.ended('tabl', backend='cmux', agent_left=True)
        with self.fake_backend('agent'):
            hit = self.core.lane_in_the_way(self.goal, None)
        self.assertEqual(hit[0], 'tabl')
        text = self.core.lane_in_the_way_text(hit)
        self.assertIn('tab tabl', text)
        self.assertIn('still runs', text)

    def test_that_tab_no_longer_blocks_once_only_a_shell_is_left(self):
        self.ended('tabl', backend='cmux', agent_left=True)
        with self.fake_backend('shell'):
            self.assertIsNone(self.core.lane_in_the_way(self.goal, None))

    def test_a_finished_tab_the_stop_closed_is_never_asked_about(self):
        self.ended('tabl', backend='cmux')  # no agent_left: the stop closed it (or it ended normally)
        with self.fake_backend('agent'):
            self.assertIsNone(self.core.lane_in_the_way(self.goal, None))

    def test_a_headless_restart_on_its_own_lane_id_is_still_refused(self):
        p = subprocess.Popen([sys.executable, '-c', BLOCK], stdin=subprocess.PIPE, start_new_session=True)
        self.procs.append(p)
        self.ended('hl', backend='headless', agent_pid=p.pid)
        hit = self.core.lane_in_the_way(self.goal, None, me='hl')
        self.assertEqual((hit[0], hit[2]), ('hl', f'agent pid {p.pid}'))


class StopKeepsATabItMayNotClose(_Lane):
    """R1 (review round 1): a stop closes a lane tab only when the finished-tab closer would: nightlane opened it
    (`launcher == 'run'`), the close_finished_tabs switch is on, and no unsent text sits in its prompt. Otherwise the
    tab stays, the stop says why, and `start`/`run` refuse the goal while its agent is still there (agent_left)."""
    def stop_kept(self, why, **extra):
        n = len(self.calls())
        r = self.run_('stop', NIGHTLANE_LANE='S1', CMUX_SURFACE_ID='MGR', **extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.finished()
        self.assertEqual(self.closed(n), [])
        self.assertIn('left running', r.stdout)
        self.assertIn(why, r.stdout)
        self.assertIn(why, _r(os.path.join(self.tmp, 'S1.log')).split('FINISHED')[-1])
        self.assertTrue(self.state().get('agent_left'))

    def test_stop_leaves_a_hand_started_tab(self):
        self.start(workspace='W1')  # `nightlane start` typed in the owner's own claude tab: no launcher
        self.stop_kept('not a tab nightlane opened')

    def test_stop_leaves_the_tab_when_close_finished_tabs_is_off(self):
        self.start(workspace='W1', launcher='run')
        self.stop_kept('close_finished_tabs is off', NIGHTLANE_CLOSE_FINISHED_TABS='off')

    def test_stop_leaves_a_tab_with_a_draft_in_its_prompt(self):
        self.start(workspace='W1', launcher='run')
        _w(os.path.join(self.tmp, 'draft'), 'half a message the owner is typing')
        self.stop_kept('unsent')


# the finished-tab closer, run on lane S1 the way a supervisor tick does: twice, CLOSE_GRACE apart, idle tab
CLOSER = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
from nightlane import core, supervisor as sup
sup.idle = lambda s, ws=None: True  # the stopped agent's turn is over
st = core.load('S1')
m = {'handoff': st['finished_at']}  # the stop's hand-off went out
print(json.dumps({'closable': sup.closable('S1', st, m, {}), 'blocker': sup.close_blocker('S1', st, m),
                  'closed': [sup.close_finished('S1', st, m, {}, at) for at in (1e9, 1e9 + sup.CLOSE_GRACE + 1)]}))
"""


class StopInItsOwnTabIsClosedLater(_Lane):
    """R2 (review round 1): a stop typed in the lane's own tab leaves the tab (it is the caller's screen) and marks it
    `agent_left`, so `start` refuses the goal while the tab holds an agent. No summary runs after a stop, so the
    finished-tab closer never took that tab and the goal stayed refused for good. The stop now marks the tab
    (`stopped_in_tab_at`) and the closer takes it with its own checks."""
    def closer(self):
        r = subprocess.run([sys.executable, '-c', CLOSER, os.path.join(HERE, '..')], env=self.env,
                           capture_output=True, text=True, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_the_closer_takes_a_tab_stopped_from_inside(self):
        self.start(workspace='W1', launcher='run')
        r = self.run_('stop')  # typed in the lane's own tab
        self.finished()
        self.assertTrue(self.state().get('stopped_in_tab_at'))
        self.assertTrue(self.state().get('agent_left'))
        n = len(self.calls())
        got = self.closer()
        self.assertEqual((got['closable'], got['blocker'], got['closed']), (True, None, [False, True]), r.stdout)
        self.assertIn(['close-surface', '--surface', 'S1', '--force'], self.closed(n))

    def test_a_tab_someone_typed_in_after_the_stop_stays(self):
        self.start(workspace='W1', launcher='run')
        self.run_('stop')
        st = self.state(); st['human_at'] = 1765400000.0; _wj(self.path(), st)
        n = len(self.calls())
        got = self.closer()
        self.assertEqual((got['closable'], got['closed']), (False, [False, False]))
        self.assertEqual(self.closed(n), [])

    def test_a_tab_a_stop_closed_from_outside_gets_no_mark(self):
        self.start(workspace='W1', launcher='run')
        self.run_('stop', NIGHTLANE_LANE='S1', CMUX_SURFACE_ID='MGR')
        self.assertIsNone(self.state().get('stopped_in_tab_at'))


# a `claude` that logs every call; `stop` answers with the exit code in FAKE_DIR/stop_rc (default 0)
FAKE_CLAUDE = '''#!/usr/bin/env python3
import json, os, sys
open(os.path.join(os.environ["FAKE_DIR"], "claude_calls"), "a").write(json.dumps(sys.argv[1:]) + "\\n")
rc = os.path.join(os.environ["FAKE_DIR"], "stop_rc")
sys.exit(int(open(rc).read()) if os.path.exists(rc) else 0)
'''


class StopEndsABackgroundSession(_Lane):
    """Review nit (round 1): a claude-bg lane runs on the headless runner (backend 'headless', via 'claude-bg') and its
    cycle is a `claude --bg` session, not a process with an agent_pid: the stop ended nothing until the runner's next
    poll (and nothing at all with the runner dead). It now stops the open session and says so."""
    def setUp(self):
        super().setUp()
        exe = os.path.join(self.tmp, 'claude'); _w(exe, FAKE_CLAUDE)
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        self.env['NIGHTLANE_CLAUDE_BIN'] = exe

    def claude_calls(self):
        p = os.path.join(self.tmp, 'claude_calls')
        return [json.loads(x) for x in _r(p).splitlines()] if os.path.exists(p) else []

    def test_stop_ends_the_open_background_session(self):
        self.start(backend='headless', via='claude-bg', bg_open={'id': 'abc123', 'key': '1:x'}, bg_session='abc123')
        r = self.run_('stop', NIGHTLANE_LANE='S1', CMUX_SURFACE_ID='MGR')
        self.finished()
        self.assertIn(['stop', 'abc123'], self.claude_calls())
        self.assertIn('ended the background session abc123', r.stdout)
        self.assertNotIn('tab', r.stdout.split('stopped')[-1])

    def test_a_session_that_will_not_stop_is_said(self):
        _w(os.path.join(self.tmp, 'stop_rc'), '1')
        self.start(backend='headless', via='claude-bg', bg_open={'id': 'abc123', 'key': '1:x'})
        r = self.run_('stop', NIGHTLANE_LANE='S1', CMUX_SURFACE_ID='MGR')
        self.finished()
        self.assertIn('could not end the background session abc123', r.stdout)
        self.assertIn('stop abc123', r.stdout)

    def test_no_open_session_means_nothing_to_end(self):
        self.start(backend='headless', via='claude-bg', bg_session='old999')  # the last cycle's session, read already
        r = self.run_('stop', NIGHTLANE_LANE='S1', CMUX_SURFACE_ID='MGR')
        self.finished()
        self.assertEqual(self.claude_calls(), [])
        self.assertNotIn('background session', r.stdout)


if __name__ == '__main__':
    unittest.main()
