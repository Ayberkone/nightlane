"""fix-disaster-recovery U2 (W116): tell an agent tab from a bare shell. `Backend.agent_state(tab)` → 'agent' |
'shell' | 'gone' | None (cannot tell). cmux: the tab's tty from `cmux tree --json --id-format both`, then the
foreground process group on it (`ps -t`). The typing path refuses a `shell` tab with exit code 5 and a log line; the
supervisor never resumes (or wakes) a `shell` tab and says "agent gone" instead of "stalled"."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, subprocess, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))

from nightlane import backends  # noqa: E402
from nightlane.backends import classify_foreground  # noqa: E402
from nightlane.backends.cmux import CmuxBackend  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402
from nightlane.backends.tmux import TmuxBackend  # noqa: E402
from nightlane.backends import claude_bg  # noqa: E402

AGENT = 'B4D83028-C6DB-4687-807F-C4D1D5B4401F'
SHELL = 'DF3C8CF0-C18E-4020-B2D4-719F7622F680'
NOTTY = '0E5C7B7A-1111-2222-3333-444455556666'


def surface(uuid, ref, tty, title):  # the keys a real `cmux tree --all --json --id-format both` surface carries
    return {'active': False, 'focused': False, 'here': False, 'id': uuid, 'index': 0, 'index_in_pane': 0,
            'pane_id': 'EBDA44A6-9B7B-4638-956A-C8DE9829EB79', 'pane_ref': 'pane:1000050000', 'ref': ref,
            'render_health': 'not_started', 'selected': True, 'selected_in_pane': True, 'title': title, 'tty': tty,
            'type': 'terminal', 'url': None}


TREE = {'active': {}, 'caller': {}, 'windows': [{'id': 'W1', 'workspaces': [
    {'id': 'WS1', 'ref': 'workspace:1', 'title': 'nightlane', 'panes': [
        {'id': 'P1', 'surfaces': [surface(AGENT, 'surface:1', 'ttys015', 'lane a'),
                                  surface(SHELL, 'surface:2', 'ttys020', 'lane b')]},
        {'id': 'P2', 'surfaces': [surface(NOTTY, 'surface:3', None, 'browser')]}]}]}]}

# `ps -t <tty> -o pid=,pgid=,tpgid=,args=`, shaped like the live output of 2 Dec 2026
PS_AGENT = """ 69991 69991 75907 /usr/bin/login -pfl ayberk /bin/zsh
 70007 70007 75907 -/bin/zsh
 75907 75907 75907 /Users/x/.nvm/versions/node/v22.22.0/bin/claude --resume abc
 76804 75907 75907 /Applications/cmux.app/Contents/Resources/bin/cmux tree
"""
PS_SHELL = """ 69991 69991 70007 /usr/bin/login -pfl ayberk /bin/zsh
 70007 70007 70007 -zsh
"""
PS_TEST = """ 70007 70007 70100 -zsh
 70100 70100 70100 python3 -m unittest discover
"""


def cmux_with(tree=TREE, ps=None, tree_rc=0):
    b = CmuxBackend()
    calls = []

    def run(*args, timeout=None):
        calls.append(args)
        if args[:1] == ('tree',):
            return subprocess.CompletedProcess(args, tree_rc, json.dumps(tree) if tree_rc == 0 else '', '')
        return subprocess.CompletedProcess(args, 0, '', '')
    b.run = run
    b.ps = lambda tty: (ps or {}).get(tty)
    b.calls = calls
    return b


class Classify(unittest.TestCase):
    def test_agent_in_front(self):
        self.assertEqual(classify_foreground(PS_AGENT), 'agent')

    def test_only_a_shell_in_front(self):
        self.assertEqual(classify_foreground(PS_SHELL), 'shell')

    def test_something_else_in_front_cannot_tell(self):
        self.assertIsNone(classify_foreground(PS_TEST))

    def test_agent_run_by_node(self):
        self.assertEqual(classify_foreground(' 5 5 5 node /usr/local/lib/node_modules/@openai/codex/bin/codex\n'),
                         'agent')

    def test_gemini_and_login_group(self):
        self.assertEqual(classify_foreground(' 4 4 4 /usr/bin/login -pfl a gemini\n 5 4 4 gemini\n'), 'agent')

    def test_nothing_readable(self):
        self.assertIsNone(classify_foreground(''))
        self.assertIsNone(classify_foreground(None))
        self.assertIsNone(classify_foreground('garbage line\n'))


class CmuxAgentState(unittest.TestCase):
    def test_agent_shell_gone(self):
        b = cmux_with(ps={'ttys015': PS_AGENT, 'ttys020': PS_SHELL})
        self.assertEqual(b.agent_state(AGENT), 'agent')
        self.assertEqual(b.agent_state(SHELL), 'shell')
        self.assertEqual(b.agent_state('surface:2'), 'shell')  # a ref works too
        self.assertEqual(b.agent_state('99999999-0000-0000-0000-000000000000'), 'gone')
        self.assertIn(('tree', '--all', '--json', '--id-format', 'both'), b.calls)

    def test_unreadable_tree_or_tty_or_ps(self):
        self.assertIsNone(cmux_with(tree_rc=1).agent_state(AGENT))
        self.assertIsNone(cmux_with(ps={}).agent_state(AGENT))  # ps gave nothing
        self.assertIsNone(cmux_with(ps={'ttys015': PS_AGENT}).agent_state(NOTTY))  # no tty (a browser surface)
        self.assertIsNone(cmux_with(tree={'windows': []}).agent_state(AGENT))  # an empty tree proves nothing

    def test_ps_argv(self):
        b = CmuxBackend()
        with mock.patch('subprocess.run') as run:
            run.return_value = subprocess.CompletedProcess([], 0, PS_SHELL, '')
            self.assertEqual(b.ps('ttys020'), PS_SHELL)
        self.assertEqual(run.call_args[0][0], ['ps', '-t', 'ttys020', '-o', 'pid=,pgid=,tpgid=,args='])
        with mock.patch('subprocess.run', side_effect=OSError('no ps')):
            self.assertIsNone(b.ps('ttys020'))


class OtherBackends(unittest.TestCase):
    def test_base_and_fake(self):
        self.assertIsNone(backends.Backend().agent_state('x'))
        f = FakeBackend(agents={'a': 'shell'})
        self.assertEqual(f.agent_state('a'), 'shell')
        self.assertIsNone(f.agent_state('b'))

    def test_tmux_pane_command(self):
        b = TmuxBackend()
        outs = {'%1': (0, 'zsh\n'), '%2': (0, 'claude\n'), '%3': (0, 'vim\n'), '%4': (1, '')}
        b.run = lambda *a, **k: subprocess.CompletedProcess(a, outs[a[3]][0], outs[a[3]][1], '')
        b.tab_exists = lambda t: False
        self.assertEqual([b.agent_state(p) for p in ('%1', '%2', '%3', '%4')], ['shell', 'agent', None, 'gone'])

    def test_claude_bg_session(self):
        b = claude_bg.ClaudeBgBackend()
        for state, want in (('working', 'agent'), ('waiting', 'agent'), ('done', 'agent'), ('gone', 'gone'),
                            ('stopped', 'gone'), ('failed', 'gone'), (None, None)):
            b.state = lambda t, s=state: s
            self.assertEqual(b.agent_state('sid'), want, state)


class TypingRefusesAShell(unittest.TestCase):
    def setUp(self):
        from nightlane import core
        self.core = core
        self.fake = FakeBackend(agents={'SURF': 'shell', 'OK': 'agent'})
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.logs = []
        p = mock.patch.object(core, 'log', lambda msg, s=None: self.logs.append((s, msg)))
        p.start()
        self.addCleanup(p.stop)
        p2 = mock.patch.object(core, 'load', lambda s: None)
        p2.start()
        self.addCleanup(p2.stop)

    def test_shell_tab_exit_5_nothing_typed(self):
        self.assertEqual(self.core.type_cmd(['cmux', 'SURF', 'paste', 'hello']), 5)
        self.assertEqual(self.core.type_cmd(['cmux', 'SURF', 'clear']), 5)
        self.assertEqual(self.fake.sent(), [])
        self.assertTrue(any('shell' in m and 'SURF' in m for _, m in self.logs), self.logs)

    def test_agent_tab_types(self):
        self.assertEqual(self.core.type_cmd(['cmux', 'OK', 'paste', 'hello']), 0)
        self.assertEqual(self.fake.sent(), [('paste', 'OK', 'hello', True)])

    def test_spawn_script_stops_on_5(self):
        with open(os.path.join(HERE, '..', 'nightlane', 'core.py')) as f:
            src = f.read()
        self.assertIn('[ "$r" -eq 5 ] && exit 0', src)


class SupervisorSaysAgentGone(unittest.TestCase):
    def setUp(self):
        from nightlane import supervisor
        self.sup = supervisor
        self.alerts = []
        for name, fn in (('alert', lambda m, key, msg, *a, **k: self.alerts.append((key, msg))),
                         ('run_resume', lambda *a: self.fail('resumed a shell tab')),
                         ('slog', lambda *a: None)):
            p = mock.patch.object(supervisor, name, fn)
            p.start()
            self.addCleanup(p.stop)

    def test_shell_tab_is_agent_gone_not_resumed(self):
        backends.use(FakeBackend(agents={'S': 'shell'}, tabs={'S'}))
        self.addCleanup(backends.use, None)
        st = {'status': 'stalled', 'cycle': 3}
        # W118: with automatic recovery on, a shell first marks a restart; this is the alert once recovery was tried
        self.assertTrue(self.sup.gone_or_unreadable('S', st, {'recover_tried': 990}, 'lane-b', '3', 1000))
        self.assertEqual(len(self.alerts), 1)
        key, msg = self.alerts[0]
        self.assertTrue(key.startswith('agentgone:lane-b'), key)
        self.assertIn('agent', msg)
        self.assertNotIn('stalled', msg)

    def test_agent_tab_goes_on(self):
        backends.use(FakeBackend(agents={'S': 'agent'}, tabs={'S'}))
        self.addCleanup(backends.use, None)
        self.assertFalse(self.sup.gone_or_unreadable('S', {'status': 'stalled', 'cycle': 3}, {}, 'lane-b', '3'))
        self.assertEqual(self.alerts, [])

    def test_manager_shell_is_never_woken(self):
        fake = FakeBackend(agents={'M': 'shell'}, ready={'M': 'idle'})
        backends.use(fake)
        self.addCleanup(backends.use, None)
        self.assertFalse(self.sup.wake_manager('M', 'lane done.', {}))
        self.assertEqual(fake.sent(), [])


if __name__ == '__main__':
    unittest.main()
