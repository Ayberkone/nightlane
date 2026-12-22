"""The tab-agent finder and ender (core.tab_agents / core.end_tab_agent / core.proc_table): a tab lane's agent is found
from the process table by the tab id its environment inherited (cmux CMUX_SURFACE_ID, tmux TMUX_PANE, herdr
HERDR_PANE_ID), so the move to headless can end it while the terminal app does not answer (21 Dec).

Nothing here reads or signals a real process: the process table and the kill are injected, /proc is a temp tree and
`ps` is a faked subprocess.run."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, signal, subprocess, tempfile, unittest  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import core  # noqa: E402


def proc(pid, pgid, cmd, env=None, ppid=1):
    return {'pid': pid, 'pgid': pgid, 'ppid': ppid, 'cmd': cmd, 'env': dict(env or {})}


CMUX = {'backend': 'cmux'}


class Finder(unittest.TestCase):
    def find(self, st, procs, s='S1'):
        return core.tab_agents(st, s, procs)

    def test_cmux_agent_group_found_shell_and_tool_children_fold_into_it(self):
        procs = [proc(500, 500, '-zsh', {'CMUX_SURFACE_ID': 'S1'}),
                 proc(501, 501, 'claude --permission-mode auto', {'CMUX_SURFACE_ID': 'S1'}, ppid=500),
                 proc(502, 501, 'python3 -m unittest', {'CMUX_SURFACE_ID': 'S1'}, ppid=501),
                 proc(503, 501, 'claude -p "check"', {'CMUX_SURFACE_ID': 'S1'}, ppid=501)]
        self.assertEqual(self.find(CMUX, procs), [('group', 501)])

    def test_another_tab_and_a_tab_less_agent_are_not_found(self):
        procs = [proc(601, 601, 'claude', {'CMUX_SURFACE_ID': 'S2'}),
                 proc(701, 701, 'claude', {'CMUX_SURFACE_ID': 'S10'}),  # never a prefix match
                 proc(801, 801, 'claude -p --output-format stream-json')]
        self.assertEqual(self.find(CMUX, procs), [])

    def test_a_headless_agent_is_never_found_even_with_a_stray_tab_id(self):
        procs = [proc(801, 801, 'claude -p', {'CMUX_SURFACE_ID': 'S1', 'NIGHTLANE_HEADLESS': '1'})]
        self.assertEqual(self.find(CMUX, procs), [])

    def test_never_this_process_nor_its_own_group(self):
        procs = [proc(os.getpid(), 4242, 'claude', {'CMUX_SURFACE_ID': 'S1'}),
                 proc(os.getpid() + 1, os.getpgrp(), 'claude -p "summarise"', {'CMUX_SURFACE_ID': 'S1'}),
                 proc(9, 1, 'claude', {'CMUX_SURFACE_ID': 'S1'}),  # group 1 (launchd/init) never
                 proc(10, 0, 'claude', {'CMUX_SURFACE_ID': 'S1'})]
        self.assertEqual(self.find(CMUX, procs), [])

    def test_the_panel_variable_counts_for_cmux(self):
        self.assertEqual(self.find(CMUX, [proc(501, 501, 'claude', {'CMUX_PANEL_ID': 'S1'})]), [('group', 501)])

    def test_tmux_and_herdr_read_their_own_variable_only(self):
        procs = [proc(501, 501, 'claude', {'TMUX_PANE': '%3'}), proc(601, 601, 'claude', {'HERDR_PANE_ID': '%3'}),
                 proc(701, 701, 'claude', {'CMUX_SURFACE_ID': '%3'})]
        self.assertEqual(self.find({'backend': 'tmux'}, procs, '%3'), [('group', 501)])
        self.assertEqual(self.find({'backend': 'herdr'}, procs, '%3'), [('group', 601)])
        self.assertEqual(self.find({'backend': 'cmux-split'}, procs, '%3'), [('group', 701)])  # a cmux variant

    def test_the_same_pane_id_on_another_tmux_or_herdr_server_is_another_tab(self):
        """Pane ids repeat across servers: `%3` of a second tmux server (or herdr session) is never the lane's."""
        tmux = {'backend': 'tmux', 'backend_socket': '/tmp/tmux-501/lanes'}
        procs = [proc(501, 501, 'claude', {'TMUX_PANE': '%3', 'TMUX': '/tmp/tmux-501/lanes,900,0'}),
                 proc(601, 601, 'claude', {'TMUX_PANE': '%3', 'TMUX': '/tmp/tmux-501/default,800,0'})]
        self.assertEqual(self.find(tmux, procs, '%3'), [('group', 501)])
        herdr = {'backend': 'herdr', 'backend_socket': '/h/a.sock'}
        procs = [proc(501, 501, 'claude', {'HERDR_PANE_ID': 'w1:p1', 'HERDR_SOCKET_PATH': '/h/b.sock'}),
                 proc(601, 601, 'claude', {'HERDR_PANE_ID': 'w1:p1', 'HERDR_SOCKET_PATH': '/h/a.sock'})]
        self.assertEqual(self.find(herdr, procs, 'w1:p1'), [('group', 601)])
        # no socket on record, or none in the environment: the pane id alone decides (as before)
        self.assertEqual(self.find({'backend': 'tmux'}, [proc(501, 501, 'claude', {'TMUX_PANE': '%3'})], '%3'),
                         [('group', 501)])

    def test_proc_table_keeps_the_server_socket_variables(self):
        out = subprocess.CompletedProcess([], 0, '  501   501   500 claude TMUX_PANE=%3 TMUX=/t/s,9,0 HOME=/x\n', '')
        with mock.patch.object(core.os.path, 'isdir', return_value=False), \
                mock.patch.object(core.subprocess, 'run', return_value=out):
            self.assertEqual(core.proc_table()[0]['env'], {'TMUX_PANE': '%3', 'TMUX': '/t/s,9,0'})

    def test_an_unknown_backend_reads_every_tab_variable(self):
        procs = [proc(501, 501, 'claude', {'TMUX_PANE': 'X'}), proc(601, 601, 'claude', {'HERDR_PANE_ID': 'X'})]
        self.assertEqual(self.find({'backend': 'other'}, procs, 'X'), [('group', 501), ('group', 601)])

    def test_only_the_lanes_agent_command_counts(self):
        procs = [proc(501, 501, '/usr/local/bin/claude --resume x', {'CMUX_SURFACE_ID': 'S1'}),
                 proc(502, 502, 'node /opt/lib/node_modules/.bin/claude', {'CMUX_SURFACE_ID': 'S1'}),
                 proc(503, 503, 'vim GOAL.md', {'CMUX_SURFACE_ID': 'S1'}),
                 proc(504, 504, 'claudette', {'CMUX_SURFACE_ID': 'S1'}),
                 proc(505, 505, 'node server.js claude', {'CMUX_SURFACE_ID': 'S1'})]
        self.assertEqual(self.find(CMUX, procs), [('group', 501), ('group', 502)])

    def test_a_codex_lane_ends_codex_not_a_claude_in_the_same_tab(self):
        procs = [proc(501, 501, 'claude', {'CMUX_SURFACE_ID': 'S1'}), proc(601, 601, 'codex', {'CMUX_SURFACE_ID': 'S1'})]
        self.assertEqual(self.find({'backend': 'cmux', 'launch': {'agent': 'codex'}}, procs), [('group', 601)])

    def test_an_agent_in_its_tab_shells_group_is_signalled_alone_never_the_group(self):
        """A tab that started the agent without job control (seen in a real lane tab): `login`/zsh leads the group, the
        agent and its tools sit in it. Signalling the group would end the tab's shell, which is not the agent."""
        procs = [proc(400, 400, '/usr/bin/login -flp me /bin/zsh', {'CMUX_SURFACE_ID': 'S1'}),
                 proc(401, 400, '/home/me/.nvm/versions/node/v22/bin/claude --session-id x', {'CMUX_SURFACE_ID': 'S1'},
                      ppid=400),
                 proc(402, 400, 'caffeinate -i -t 300', {'CMUX_SURFACE_ID': 'S1'}, ppid=401),
                 proc(403, 400, 'claude -p "check"', {'CMUX_SURFACE_ID': 'S1'}, ppid=401)]
        self.assertEqual(self.find(CMUX, procs), [('pid', 401), ('pid', 403)])

    def test_an_agent_leading_its_group_folds_a_claude_p_child_into_the_group(self):
        procs = [proc(501, 501, 'claude', {'CMUX_SURFACE_ID': 'S1'}),
                 proc(502, 501, 'claude -p x', {'CMUX_SURFACE_ID': 'S1'}, ppid=501)]
        self.assertEqual(self.find(CMUX, procs), [('group', 501)])

    def test_no_tab_id_finds_nothing(self):
        self.assertEqual(self.find(CMUX, [proc(501, 501, 'claude', {'CMUX_SURFACE_ID': ''})], ''), [])


class Ender(unittest.TestCase):
    def setUp(self):
        self.procs, self.kills, self.pids, self.dies_on, self.refuse = [], [], [], set(), None

        def killpg(pgid, sig):
            self.kills.append((pgid, sig))
            if self.refuse:
                raise self.refuse
            if pgid in self.dies_on:
                self.procs = [p for p in self.procs if p['pgid'] != pgid]

        def kill(pid, sig):
            self.pids.append((pid, sig))
            if self.refuse:
                raise self.refuse
            if pid in self.dies_on:
                self.procs = [p for p in self.procs if p['pid'] != pid]
        for name, val in (('proc_table', lambda: [dict(p) for p in self.procs]), ('killpg', killpg), ('kill', kill),
                          ('TAB_END_GRACE', 0.05)):
            p = mock.patch.object(core, name, val)
            p.start(); self.addCleanup(p.stop)

    def lane_tab(self):
        return [proc(500, 500, '-zsh', {'CMUX_SURFACE_ID': 'S1'}),
                proc(501, 501, 'claude', {'CMUX_SURFACE_ID': 'S1'}, ppid=500),
                proc(502, 501, 'npm test', {'CMUX_SURFACE_ID': 'S1'}, ppid=501)]

    def test_no_agent_is_gone_and_nothing_is_signalled(self):
        self.procs = [proc(500, 500, '-zsh', {'CMUX_SURFACE_ID': 'S1'})]
        self.assertEqual(core.end_tab_agent(CMUX, 'S1'), ('gone', []))
        self.assertEqual(self.kills, [])

    def test_the_agent_group_gets_sigterm_and_ends(self):
        self.procs = self.lane_tab()
        self.dies_on = {501}
        self.assertEqual(core.end_tab_agent(CMUX, 'S1'), ('ended', [('group', 501)]))
        self.assertEqual(self.pids, [])
        self.assertEqual(self.kills, [(501, signal.SIGTERM)])  # the group, never the tab's shell

    def test_an_agent_alive_after_the_grace_is_reported_alive(self):
        self.procs = self.lane_tab()
        self.assertEqual(core.end_tab_agent(CMUX, 'S1'), ('alive', [('group', 501)]))
        self.assertEqual(self.kills, [(501, signal.SIGTERM)])

    def test_another_signal_can_be_asked_for(self):
        self.procs = self.lane_tab()
        self.dies_on = {501}
        core.end_tab_agent(CMUX, 'S1', sig=signal.SIGKILL)
        self.assertEqual(self.kills, [(501, signal.SIGKILL)])

    def test_a_refused_signal_is_alive(self):
        self.procs = self.lane_tab()
        self.refuse = PermissionError('not yours')
        self.assertEqual(core.end_tab_agent(CMUX, 'S1'), ('alive', [('group', 501)]))

    def test_a_group_gone_before_the_signal_is_ended(self):
        self.procs = self.lane_tab()
        self.refuse = ProcessLookupError()

        def table():
            return [] if self.kills else [dict(p) for p in self.procs]
        with mock.patch.object(core, 'proc_table', table):
            self.assertEqual(core.end_tab_agent(CMUX, 'S1'), ('ended', [('group', 501)]))

    def test_an_agent_in_the_shells_group_gets_its_own_signal_and_the_shell_lives(self):
        self.procs = [proc(400, 400, '-zsh', {'CMUX_SURFACE_ID': 'S1'}),
                      proc(401, 400, 'claude', {'CMUX_SURFACE_ID': 'S1'}, ppid=400)]
        self.dies_on = {401}
        self.assertEqual(core.end_tab_agent(CMUX, 'S1'), ('ended', [('pid', 401)]))
        self.assertEqual(self.kills, [])
        self.assertEqual(self.pids, [(401, signal.SIGTERM)])
        self.assertEqual([p['pid'] for p in self.procs], [400])

    def test_the_default_kill_is_os_killpg(self):
        with mock.patch.object(os, 'killpg') as k:  # the seam setUp replaced, called with os.killpg faked
            ORIGINAL_KILLPG(77, signal.SIGTERM)
        k.assert_called_once_with(77, signal.SIGTERM)
        with mock.patch.object(os, 'kill') as k:
            ORIGINAL_KILL(78, signal.SIGTERM)
        k.assert_called_once_with(78, signal.SIGTERM)


ORIGINAL_KILLPG, ORIGINAL_KILL = core.killpg, core.kill  # read at import, before any setUp patches them


class Table(unittest.TestCase):
    NAMES = {'CMUX_SURFACE_ID', 'TMUX_PANE', 'NIGHTLANE_HEADLESS'}

    def test_macos_ps_e_rows_keep_only_the_tab_variables(self):
        text = ('  501   501   500 claude --permission-mode auto TERM=xterm CMUX_SURFACE_ID=837C-AB SECRET=x\n'
                '  502   501   501 python3 -m unittest CMUX_SURFACE_ID=837C-AB NIGHTLANE_HEADLESS=1\n'
                'garbage line\n'
                '  600   600     1 -zsh\n')
        rows = core._parse_ps_env(text, self.NAMES)
        self.assertEqual([(r['pid'], r['pgid'], r['ppid']) for r in rows], [(501, 501, 500), (502, 501, 501),
                                                                            (600, 600, 1)])
        self.assertEqual(rows[0]['env'], {'CMUX_SURFACE_ID': '837C-AB'})  # never the rest of the environment
        self.assertTrue(rows[0]['cmd'].startswith('claude --permission-mode auto'))
        self.assertEqual(rows[1]['env'], {'CMUX_SURFACE_ID': '837C-AB', 'NIGHTLANE_HEADLESS': '1'})
        self.assertEqual(rows[2]['env'], {})

    def test_linux_proc_rows(self):
        root = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__('shutil').rmtree(root, ignore_errors=True))

        def add(pid, stat, cmdline, environ):
            d = os.path.join(root, str(pid))
            os.makedirs(d)
            for name, data in (('stat', stat), ('cmdline', cmdline), ('environ', environ)):
                with open(os.path.join(d, name), 'wb') as f:
                    f.write(data)
        add(501, b'501 (claude (x)) S 500 501 501 0', b'claude\0--permission-mode\0auto\0',
            b'TERM=xterm\0TMUX_PANE=%3\0SECRET=x\0')
        add(502, b'502 (bad', b'', b'')  # unparseable stat: skipped
        os.makedirs(os.path.join(root, 'self'))
        rows = core._proc_linux(root, self.NAMES)
        self.assertEqual(rows, [{'pid': 501, 'pgid': 501, 'ppid': 500, 'cmd': 'claude --permission-mode auto',
                                 'env': {'TMUX_PANE': '%3'}}])

    def test_proc_table_on_macos_runs_ps_e(self):
        out = subprocess.CompletedProcess([], 0, '  501   501   500 claude CMUX_SURFACE_ID=S1 HOME=/x\n', '')
        with mock.patch.object(core.os.path, 'isdir', return_value=False), \
                mock.patch.object(core.subprocess, 'run', return_value=out) as run:
            rows = core.proc_table()
        self.assertEqual(run.call_args[0][0][:3], ['ps', '-E', '-x'])  # -x: an agent whose tab went keeps no tty
        self.assertEqual(rows[0]['env'], {'CMUX_SURFACE_ID': 'S1'})

    def test_proc_table_is_empty_when_ps_fails(self):
        with mock.patch.object(core.os.path, 'isdir', return_value=False), \
                mock.patch.object(core.subprocess, 'run', side_effect=OSError('no ps')):
            self.assertEqual(core.proc_table(), [])


if __name__ == '__main__':
    unittest.main()
