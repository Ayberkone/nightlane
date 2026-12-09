"""The terminal backend seam — protocol, cmux argv (unchanged from v2), selection, fake, and the callers."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, stat, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import backends, core, supervisor  # noqa: E402
from nightlane.backends.cmux import CmuxBackend  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
from _fsutil import _r, _w  # noqa: E402

# records each call's argv (one JSON list per line); `read-screen` prints $FAKE_SCREEN; `FAKE_FAIL=<cmd>` exits 1
FAKE = '''#!/usr/bin/env python3
import json, os, sys
open(os.environ["FAKE_LOG"], "a").write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1] == os.environ.get("FAKE_FAIL") or os.environ.get("FAKE_FAIL_ARG") in sys.argv:
    sys.exit(1)
out = {"read-screen": os.environ.get("FAKE_SCREEN", ""), "tree": os.environ.get("FAKE_TREE", ""),
       "workspace": os.environ.get("FAKE_WS", ""), "new-workspace": "OK workspace:7"}.get(sys.argv[1], "")
sys.stdout.write(out)
'''


class CmuxArgv(unittest.TestCase):
    """Each protocol method → the exact cmux CLI call v2 made."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        exe = os.path.join(self.tmp, 'cmux'); _w(exe, FAKE)
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        self.log = os.path.join(self.tmp, 'calls')
        p = mock.patch.dict(os.environ, CMUX_BUNDLED_CLI_PATH=exe, FAKE_LOG=self.log)
        p.start(); self.addCleanup(p.stop)
        self.b = CmuxBackend(); self.b.snap_wait = 0

    def calls(self):
        return [json.loads(x) for x in _r(self.log).splitlines(True)] if os.path.exists(self.log) else []

    def test_typing(self):
        self.assertTrue(self.b.send_text('S1', '/clear', submit=True))
        self.assertTrue(self.b.paste('S1', 'hello world'))
        self.assertTrue(self.b.paste('S1', 'draft', submit=False))
        self.assertTrue(self.b.send_key('S1', 'escape'))
        self.assertEqual(self.calls(), [['send', '--surface', 'S1', '/clear\\n'],
                                        ['paste', '--surface', 'S1', '--submit', 'hello world'],
                                        ['paste', '--surface', 'S1', 'draft'],
                                        ['send-key', '--surface', 'S1', 'escape']])

    def test_refused_call_is_false_not_an_exception(self):
        with mock.patch.dict(os.environ, FAKE_FAIL='paste'):
            self.assertFalse(self.b.paste('S1', 'x'))

    def test_missing_binary_degrades(self):
        with mock.patch.dict(os.environ, CMUX_BUNDLED_CLI_PATH=os.path.join(self.tmp, 'nope')):
            self.assertFalse(self.b.send_text('S1', 'x'))
            self.assertIsNone(self.b.read_screen('S1'))
            self.assertIsNone(self.b.readiness('S1', 'WS'))
            self.assertIsNone(self.b.tab_exists('S1'))
            self.assertIsNone(self.b.new_tab())
            self.assertFalse(self.b.set_status('WS', 'x'))

    def test_readiness_prefers_workspace_signals(self):
        sig = lambda run, inp: json.dumps({'signals': {'any_agent_running': run, 'any_agent_needs_input': inp}})
        for (run, inp), want in (((False, False), 'idle'), ((True, False), 'busy'), ((True, True), 'input')):
            with mock.patch.dict(os.environ, FAKE_WS=sig(run, inp)):
                self.assertEqual(self.b.readiness('S1', 'WS'), want)
                self.assertEqual(self.b.is_busy('S1', 'WS'), want != 'idle')
        # busy / input come from the signals alone; only an "idle" signal (readiness + is_busy) looks at the screen
        self.assertEqual([c[0] for c in self.calls()].count('read-screen'), 2)

    def test_a_dialog_the_signals_miss_is_input(self):
        """8 Dec: a cross-session message waited for acceptance in the manager tab, cmux said idle, and the
        supervisor's wake prompt answered the dialog → the message was declined. A visible dialog is 'input'."""
        dialog = ('Message from another session\n Deliver it to this session?\n\n ❯ 1. Yes\n   2. No\n\n'
                  ' Esc to cancel\n')
        idle = json.dumps({'signals': {'any_agent_running': False, 'any_agent_needs_input': False}})
        with mock.patch.dict(os.environ, FAKE_WS=idle, FAKE_SCREEN=dialog):
            self.assertEqual(self.b.readiness('S1', 'WS'), 'input')
            self.assertTrue(self.b.is_busy('S1', 'WS'))
        with mock.patch.dict(os.environ, FAKE_SCREEN=dialog):
            self.assertEqual(self.b.readiness('S1', None), 'input')  # the screen path too
        for screen in ('> \n', '❯ \n', '● Done.\n  1. first\n  2. second\n\n❯ \n'):
            with mock.patch.dict(os.environ, FAKE_WS=idle, FAKE_SCREEN=screen):
                self.assertEqual(self.b.readiness('S1', 'WS'), 'idle', screen)
        with mock.patch.dict(os.environ, FAKE_WS=idle, FAKE_FAIL='read-screen'):
            self.assertEqual(self.b.readiness('S1', 'WS'), 'idle')  # an unreadable screen keeps the signal's word

    def test_readiness_falls_back_to_the_screen(self):
        with mock.patch.dict(os.environ, FAKE_SCREEN='> \n'):
            self.assertEqual(self.b.readiness('S1', None), 'idle')
        with mock.patch.dict(os.environ, FAKE_SCREEN='✻ Thinking… (12s · esc to interrupt)\n'):
            self.assertEqual(self.b.readiness('S1', None), 'busy')
        with mock.patch.dict(os.environ, FAKE_WS='garbage', FAKE_SCREEN='> \n'):
            self.assertEqual(self.b.readiness('S1', 'WS'), 'idle')  # unparsable signals → screen

    def test_lanes_are_told_never_to_message_another_session(self):
        """A lane's SendMessage waits behind an accept dialog in the manager tab and is lost when declined (8 Dec)."""
        st = {'max_agents': 3, 'deadline': '2026-12-08T23:00:00', 'cycle': 1, 'max_cycles': 9}
        self.assertIn('Never message another session', core.rules(st))

    def test_tab_exists_from_the_tree(self):
        tree = json.dumps({'windows': [{'workspaces': [{'surfaces': [{'id': 'UUID-A', 'ref': 'surface:1'}]}]}]})
        with mock.patch.dict(os.environ, FAKE_TREE=tree):
            self.assertTrue(self.b.tab_exists('UUID-A'))
            self.assertFalse(self.b.tab_exists('UUID-GONE'))
        self.assertEqual(self.calls()[0], ['tree', '--all', '--json', '--id-format', 'both'])

    def test_tab_exists_unsure_when_only_the_plain_tree_answers(self):
        # Seen 1 Dec: `tree --id-format both` failed once (cmux busy), the plain tree lists only refs, so a
        # live lane tab named by its UUID read as gone → the typer quit and the lane sat idle for 50 min
        plain = json.dumps({'windows': [{'workspaces': [{'surfaces': [{'ref': 'surface:1'}]}]}]})
        with mock.patch.dict(os.environ, FAKE_FAIL_ARG='--id-format', FAKE_TREE=plain):
            self.assertIsNone(self.b.tab_exists('B817E462-41DE-4159-914D-4935C8975438'))
            self.assertTrue(self.b.tab_exists('surface:1'))
            self.assertFalse(self.b.tab_exists('surface:9'))  # a ref the plain tree can answer for

    def test_close_tab_closes_the_surface_first(self):
        self.assertTrue(self.b.close_tab('S1', 'WS'))
        self.assertEqual(self.calls(), [['close-surface', '--surface', 'S1', '--force']])

    def test_close_tab_falls_back_to_the_workspace_found_in_the_tree(self):
        # real cmux 29 Nov: "Cannot close the last surface" → the workspace; it needs --force over the live agent
        tree = json.dumps({'windows': [{'workspaces': [{'id': 'WS-UUID', 'panes': [
            {'surfaces': [{'id': 'UUID-A', 'ref': 'surface:1'}]}]}]}]})
        with mock.patch.dict(os.environ, FAKE_FAIL='close-surface', FAKE_TREE=tree):
            self.assertTrue(self.b.close_tab('UUID-A'))
            self.assertFalse(self.b.close_tab('UUID-GONE'))
        self.assertIn(['workspace', 'close', '--workspace', 'WS-UUID', '--force'], self.calls())
        self.assertEqual(sum(c[:2] == ['workspace', 'close'] for c in self.calls()), 1)

    def test_new_tab(self):
        with mock.patch.dict(os.environ, NIGHTLANE_CMUX_GROUP='off', NIGHTLANE_CMUX_LAYOUT='workspace'):  # own tests
            self.assertEqual(self.b.new_tab(cwd='/w', command='claude', name='lane'), 'workspace:7')
        self.assertEqual(self.calls(), [['new-workspace', '--name', 'lane', '--cwd', '/w', '--command', 'claude']])

    def test_status_pill(self):
        self.b.set_status('WS', 'running · g', icon='bolt.fill', color='#34C759', progress=0.5, label='1/2 units')
        self.b.clear_status('WS')
        self.b.log_line('WS', 'g: hi', 'warning')
        self.assertEqual(self.calls(), [
            ['set-status', 'nightlane', 'running · g', '--icon', 'bolt.fill', '--color', '#34C759', '--priority', '50',
             '--workspace', 'WS'],
            ['set-progress', '0.500', '--label', '1/2 units', '--workspace', 'WS'],
            ['clear-status', 'nightlane', '--workspace', 'WS'], ['clear-progress', '--workspace', 'WS'],
            ['log', '--level', 'warning', '--source', 'nightlane', '--workspace', 'WS', '--', 'g: hi']])


class Selection(unittest.TestCase):
    def tearDown(self):
        backends.use(None)

    def test_default_and_unknown_names_are_cmux(self):
        with mock.patch.dict(os.environ, NIGHTLANE_CONFIG=os.devnull):
            for k in ('NIGHTLANE_BACKEND', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV'):
                os.environ.pop(k, None)
            self.assertEqual(backends.get().name, 'cmux')
            self.assertEqual(backends.get('no-such').name, 'cmux')
            with mock.patch.dict(os.environ, NIGHTLANE_BACKEND='cmux'):
                self.assertEqual(backends.get().name, 'cmux')

    def test_override_for_tests(self):
        f = FakeBackend()
        backends.use(f)
        self.assertIs(backends.get(), f)
        self.assertIs(supervisor.bk(), f)
        self.assertIs(core.backend(), f)

    def test_base_backend_never_raises(self):
        b = backends.Backend()
        self.assertFalse(b.send_text('x', 'y')); self.assertFalse(b.paste('x', 'y'))
        self.assertIsNone(b.readiness('x')); self.assertIsNone(b.is_busy('x')); self.assertIsNone(b.has_draft('x'))


class Callers(unittest.TestCase):
    """supervisor + core sidebar reach the tab only through the backend."""
    def setUp(self):
        self.f = FakeBackend()
        backends.use(self.f)
        self.addCleanup(backends.use, None)
        p = mock.patch.object(supervisor, 'CLEAR_WAIT', 0); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(supervisor, 'slog'); p.start(); self.addCleanup(p.stop)

    def test_begin_clears_then_pastes_the_start_prompt(self):
        m = {}
        supervisor.begin('S1', m, 1_000_000, {'goal': '/g/NIGHTLANE-x.md', 'hours': 2})
        self.assertEqual(self.f.sent()[0], ('send_text', 'S1', '/clear', True))
        self.assertEqual(self.f.sent()[1][:2], ('paste', 'S1'))
        self.assertIn('/g/NIGHTLANE-x.md', self.f.sent()[1][2])
        self.assertEqual(m['pending']['tries'], 1)

    def test_idle_and_tab_exists_delegate(self):
        self.f.ready['S1'] = 'input'
        self.f.tabs = {'S1'}
        self.assertFalse(supervisor.idle('S1', 'WS'))
        self.assertEqual(supervisor.readiness('S1', 'WS'), 'input')
        self.assertTrue(supervisor.tab_exists('S1'))
        self.assertFalse(supervisor.tab_exists('S2'))

    def test_screen_heuristic_runs_on_any_backend(self):
        self.f.screens['S1'] = ['> a', '> a']
        self.assertTrue(supervisor.idle('S1'))
        self.f.screens['S1'] = ['> a', '> b']
        self.assertFalse(supervisor.idle('S1'))
        self.assertIsNone(supervisor.idle('S9'))  # unreadable

    def test_manager_wake_and_safe_clear(self):
        self.f.ready['MGR'] = 'idle'
        self.f.screens['MGR'] = 'done.\nSafe to /clear\n'
        m = {'wake': 'lane x finished.'}
        supervisor.deliver_wake('LANE', m, {'manager_surface': 'MGR'})
        self.assertEqual([c[0] for c in self.f.sent()], ['send_text', 'paste'])
        self.assertIn('SUPERVISOR EVENT — lane x finished.', self.f.sent()[1][2])
        self.assertNotIn('wake', m)

    def test_refused_wake_is_kept_for_the_next_tick(self):
        self.f.ready['MGR'] = 'idle'
        self.f.refuse.add('paste')
        m = {'wake': 'x'}
        supervisor.deliver_wake('LANE', m, {'manager_surface': 'MGR'})
        self.assertEqual(m['wake'], 'x')

    def test_sidebar_paints_through_the_backend(self):
        tmp = tempfile.mkdtemp(); goal = os.path.join(tmp, 'NIGHTLANE-x.md')
        _w(goal, '- [x] U1 a\n- [ ] U2 b\n')
        with mock.patch.dict(os.environ, NIGHTLANE_CMUX_SIDEBAR='1'):
            st = {'goal': goal, 'status': 'running', 'cycle': 2, 'max_cycles': 9, 'workspace': 'WS'}
            self.assertTrue(core.sidebar(st, 'S1', line='cycle 2 done', level='progress'))
            st['status'] = 'finished'
            core.sidebar(st, 'S1')
        names = [c[0] for c in self.f.calls]
        self.assertEqual(names, ['log_line', 'set_status', 'clear_status'])
        self.assertEqual(self.f.calls[0], ('log_line', 'WS', 'NIGHTLANE-x: cycle 2 done', 'progress'))
        _, ws, text, icon, color, progress, label = self.f.calls[1]
        self.assertEqual((ws, text, progress, label), ('WS', 'running · NIGHTLANE-x · U 1/2 · c 2/9', 0.5, '1/2 units'))


class TypeCommand(unittest.TestCase):
    """`core.py type` is the spawn script's way into the tab."""
    def test_type_clear_and_paste_reach_cmux(self):
        tmp = tempfile.mkdtemp(); log = os.path.join(tmp, 'calls'); exe = os.path.join(tmp, 'cmux')
        _w(exe, FAKE); os.chmod(exe, 0o755)
        env = dict(os.environ, CMUX_BUNDLED_CLI_PATH=exe, FAKE_LOG=log, NIGHTLANE_STATE_DIR=tmp,
                   NIGHTLANE_CONFIG=os.devnull)
        hook = os.path.join(ROOT, 'hooks', 'nightlane.py')
        run = lambda *a: subprocess.run([sys.executable, hook, 'type', *a], env=env, capture_output=True).returncode
        self.assertEqual(run('cmux', 'S1', 'clear'), 0)
        self.assertEqual(run('cmux', 'S1', 'paste', 'next cycle'), 0)
        self.assertEqual(run('cmux', 'S1'), 2)
        env['FAKE_FAIL'] = 'paste'
        self.assertEqual(run('cmux', 'S1', 'paste', 'x'), 1)
        calls = [json.loads(x) for x in _r(log).splitlines(True)]
        calls = [c for c in calls if c[:1] != ['tree']]  # the read-only shell check before typing
        self.assertEqual(calls[:2], [['send', '--surface', 'S1', '/clear\\n'],
                                     ['paste', '--surface', 'S1', '--submit', 'next cycle']])


class NoDirectCmux(unittest.TestCase):
    def test_only_the_backend_runs_the_cmux_binary(self):
        for mod in ('core.py', 'supervisor.py'):
            src = _r(os.path.join(ROOT, 'nightlane', mod))
            body = src.split('class _LoneCmux', 1)[0] + src.split('def __getattr__', 1)[-1] if mod == 'core.py' else src
            self.assertNotIn("CMUX_BUNDLED_CLI_PATH') or 'cmux'", body, mod)
            self.assertNotIn("cmux('", body, mod)


if __name__ == '__main__':
    unittest.main()
