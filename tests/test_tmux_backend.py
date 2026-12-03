"""v3 U7: the tmux backend — argv per method (fake tmux), draft/busy from the captured pane, selection, the lane's
recorded backend, and a real smoke test against a throwaway tmux server (`tmux -L nightlane-test-<pid>`)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, stat, subprocess, sys, tempfile, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
HOOK = os.path.join(ROOT, 'nightlane', 'core.py')
sys.path.insert(0, ROOT)
from nightlane import backends, core, supervisor  # noqa: E402
from nightlane.backends import tmux as tmuxmod  # noqa: E402
from nightlane.backends.tmux import TmuxBackend, screen_draft  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
from _fsutil import _r, _rj, _w, _wj  # noqa: E402

# records argv + stdin (one JSON object per line); capture-pane prints $FAKE_SCREEN; FAKE_FAIL=<cmd> exits 1
FAKE = '''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
stdin = sys.stdin.read() if "load-buffer" in args else None
open(os.environ["FAKE_LOG"], "a").write(json.dumps({"argv": args, "stdin": stdin}) + "\\n")
cmd = next((a for a in args if not a.startswith("-") and a not in (os.environ.get("FAKE_SOCK", ""), "srv")), "")
if cmd == os.environ.get("FAKE_FAIL"):
    sys.exit(1)
out = {"capture-pane": os.environ.get("FAKE_SCREEN", ""), "list-panes": "%1\\n%2\\n%5\\n", "new-window": "%9\\n"}.get(cmd, "")
sys.stdout.write(out)
'''

EMPTY_PROMPT = 'some output\n╭────────╮\n│ >      │\n╰────────╯\n  ? for shortcuts\n'
DRAFT_PROMPT = 'some output\n────────\n> half-typed by the owner\n────────\n'


class FakeTmux(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        exe = os.path.join(self.tmp, 'tmux'); _w(exe, FAKE)
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        self.exe = exe
        self.log = os.path.join(self.tmp, 'calls')
        p = mock.patch.dict(os.environ, NIGHTLANE_TMUX_BIN=exe, FAKE_LOG=self.log, FAKE_SCREEN=EMPTY_PROMPT,
                            FAKE_SOCK='/s/sock', NIGHTLANE_CONFIG=os.devnull)
        p.start(); self.addCleanup(p.stop)
        self.b = TmuxBackend(socket='/s/sock'); self.b.snap_wait = 0; self.b.submit_delay = 0

    def calls(self):
        return [json.loads(x) for x in _r(self.log).splitlines(True)] if os.path.exists(self.log) else []

    def argv(self, skip_reads=True):
        return [c['argv'][2:] for c in self.calls() if not (skip_reads and 'capture-pane' in c['argv'])]


class Argv(FakeTmux):
    def test_every_call_names_the_server(self):
        self.b.read_screen('%1')
        self.assertEqual(self.calls()[0]['argv'][:2], ['-S', '/s/sock'])
        with mock.patch.dict(os.environ, NIGHTLANE_TMUX_SERVER='srv'):
            TmuxBackend().read_screen('%1')
        self.assertEqual(self.calls()[1]['argv'][:2], ['-L', 'srv'])

    def test_typing(self):
        self.assertTrue(self.b.send_text('%1', '/clear', submit=True))
        self.assertTrue(self.b.send_text('%1', 'no enter'))
        self.assertTrue(self.b.send_key('%1', 'escape'))
        self.assertTrue(self.b.send_key('%1', 'ctrl+c'))
        self.assertEqual(self.argv(), [['send-keys', '-t', '%1', '-l', '--', '/clear'], ['send-keys', '-t', '%1', 'Enter'],
                                       ['send-keys', '-t', '%1', '-l', '--', 'no enter'],
                                       ['send-keys', '-t', '%1', 'Escape'], ['send-keys', '-t', '%1', 'C-c']])

    def test_paste_is_one_bracketed_block_then_enter(self):
        self.assertTrue(self.b.paste('%1', 'line one\nline two'))
        calls = [c for c in self.calls() if 'capture-pane' not in c['argv']]
        self.assertEqual(calls[0]['argv'][2:4], ['load-buffer', '-b'])
        self.assertEqual(calls[0]['stdin'], 'line one\nline two')
        buf = calls[0]['argv'][4]
        self.assertEqual(calls[1]['argv'][2:], ['paste-buffer', '-p', '-d', '-b', buf, '-t', '%1'])
        self.assertEqual(calls[2]['argv'][2:], ['send-keys', '-t', '%1', 'Enter'])
        self.assertTrue(self.b.paste('%1', 'x', submit=False))
        self.assertEqual(self.argv()[-1][0], 'paste-buffer')  # no Enter

    def test_owner_draft_refuses_typing_like_cmux(self):
        with mock.patch.dict(os.environ, FAKE_SCREEN=DRAFT_PROMPT):
            self.assertTrue(self.b.has_draft('%1'))
            self.assertFalse(self.b.send_text('%1', '/clear', submit=True))
            self.assertFalse(self.b.paste('%1', 'prompt'))
        self.assertEqual(self.argv(), [])  # nothing typed over the owner's text

    def test_failures_are_false_not_exceptions(self):
        with mock.patch.dict(os.environ, FAKE_FAIL='paste-buffer'):
            self.assertFalse(self.b.paste('%1', 'x'))
        self.assertEqual(self.argv()[-1][0], 'delete-buffer')  # no stray buffer left behind
        with mock.patch.dict(os.environ, NIGHTLANE_TMUX_BIN=os.path.join(self.tmp, 'nope')):
            self.assertFalse(self.b.send_text('%1', 'x'))
            self.assertIsNone(self.b.read_screen('%1'))
            self.assertIsNone(self.b.readiness('%1'))
            self.assertIsNone(self.b.has_draft('%1'))
            self.assertIsNone(self.b.tab_exists('%1'))
            self.assertIsNone(self.b.new_tab())
            self.assertFalse(self.b.set_status('%1', 'x'))

    def test_busy_and_idle_from_the_captured_pane(self):
        self.assertEqual(self.b.readiness('%1'), 'idle')
        with mock.patch.dict(os.environ, FAKE_SCREEN='✻ Thinking… (12s · esc to interrupt)\n'):
            self.assertEqual(self.b.readiness('%1'), 'busy')
            self.assertTrue(self.b.is_busy('%1'))
        self.assertIn(['capture-pane', '-p', '-J', '-t', '%1'], self.argv(skip_reads=False))

    def test_tabs(self):
        self.assertTrue(self.b.tab_exists('%2'))
        self.assertFalse(self.b.tab_exists('%7'))
        self.assertEqual(self.b.new_tab(cwd='/w', command='claude', name='lane'), '%9')
        self.assertEqual(self.argv()[-1], ['new-window', '-d', '-P', '-F', '#{pane_id}', '-n', 'lane', '-c', '/w', 'claude'])

    def test_pill_is_a_pane_option(self):
        self.b.set_status('%1', 'running · g · 1/3', icon='bolt.fill', color='#34C759', progress=0.333)
        self.b.clear_status('%1')
        self.assertFalse(self.b.log_line('%1', 'x'))
        self.assertEqual(self.argv(), [['set-option', '-p', '-t', '%1', '@nightlane_status', 'running · g · 1/3 33%'],
                                       ['set-option', '-p', '-u', '-t', '%1', '@nightlane_status']])


class Draft(unittest.TestCase):
    def test_screen_draft(self):
        self.assertFalse(screen_draft(EMPTY_PROMPT))
        self.assertTrue(screen_draft(DRAFT_PROMPT))
        self.assertTrue(screen_draft('│ > fix the build │\n'))
        self.assertFalse(screen_draft('> Try "refactor foo.py"\n'))  # the empty prompt's dim hint
        self.assertFalse(screen_draft('❯ \n'))
        self.assertIsNone(screen_draft('no prompt here\n'))
        self.assertIsNone(screen_draft(None))


class Selection(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, NIGHTLANE_CONFIG=os.devnull)
        p.start(); self.addCleanup(p.stop)
        for k in ('NIGHTLANE_BACKEND', 'CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV'):
            os.environ.pop(k, None)

    def test_detect(self):
        self.assertEqual(backends.detect({'TMUX': '/t/s,1,0', 'TMUX_PANE': '%3'}), 'tmux')
        self.assertEqual(backends.detect({'TMUX': '/t/s,1,0', 'TMUX_PANE': '%3', 'CMUX_SURFACE_ID': 'S'}), 'cmux')
        self.assertEqual(backends.detect({}), 'cmux')
        self.assertEqual(backends.target_id('tmux', {'TMUX_PANE': '%3'}), '%3')
        self.assertEqual(backends.target_id('cmux', {'TMUX_PANE': '%3'}), '')

    def test_env_and_explicit_names(self):
        with mock.patch.dict(os.environ, TMUX='/t/sock,1,0', TMUX_PANE='%3'):
            b = backends.get()
            self.assertEqual((b.name, b.socket), ('tmux', '/t/sock'))
            self.assertEqual(core.surface(), '%3')
        with mock.patch.dict(os.environ, NIGHTLANE_BACKEND='tmux'):
            self.assertEqual(backends.get().name, 'tmux')
        self.assertEqual(backends.get('tmux').name, 'tmux')
        self.assertEqual(core.surface(), '')

    def test_for_lane_uses_the_recorded_backend_and_socket(self):
        b = backends.for_lane({'backend': 'tmux', 'backend_socket': '/t/lane'})
        self.assertEqual((b.name, b.socket), ('tmux', '/t/lane'))
        self.assertEqual(backends.for_lane({'surface': 'S'}).name, 'cmux')  # a v2 lane
        self.assertEqual(backends.for_lane(None).name, 'cmux')

    def test_supervisor_reaches_each_lane_through_its_own_backend(self):
        tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(core, 'STATE_DIR', tmp):
            core.save({'status': 'running', 'goal': 'g', 'backend': 'tmux', 'backend_socket': '/t/x'}, '%4')
            core.save({'status': 'running', 'goal': 'g'}, 'CMUX-UUID')
            self.assertEqual((supervisor.bk('%4').name, supervisor.bk('%4').socket), ('tmux', '/t/x'))
            self.assertEqual(supervisor.bk('CMUX-UUID').name, 'cmux')
            self.assertEqual(supervisor.bk('no-lane').name, 'cmux')


class StartInTmux(FakeTmux):
    """`core.py start` inside a tmux pane: the lane id is the pane, and the backend + socket are recorded."""
    def run_hook(self, *args, **env):
        e = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_NO_NOTIFY='1',
                 NIGHTLANE_NO_CAFFEINATE='1', NIGHTLANE_SUP_NO_DAEMON='1', TMUX='/t/sock,42,0', TMUX_PANE='%5')
        e.update(env)
        for k in ('CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'NIGHTLANE_BACKEND', 'HERDR_ENV', 'HERDR_PANE_ID'):
            e.pop(k, None)
        return subprocess.run([sys.executable, HOOK, *args], capture_output=True, text=True, env=e, cwd=self.tmp)

    def setUp(self):
        super().setUp()
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md')
        _w(self.goal, '# g\n- [ ] U1 a\n')

    def test_start_records_the_tmux_lane(self):
        r = self.run_hook('start', self.goal, '--for', '1h')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        st = _rj(os.path.join(self.state, '%5.json'))
        self.assertEqual((st['backend'], st['backend_socket'], st['workspace'], st['surface']),
                         ('tmux', '/t/sock', '%5', '%5'))
        r = self.run_hook('status')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_forced_backend_that_disagrees_with_the_tab_is_refused(self):
        r = self.run_hook('start', self.goal, '--backend', 'cmux')
        self.assertEqual(r.returncode, 2)
        self.assertIn('NIGHTLANE_BACKEND=cmux', r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.state, '%5.json')))

    def test_outside_any_terminal_says_so(self):
        r = self.run_hook('start', self.goal, TMUX='', TMUX_PANE='')
        self.assertEqual(r.returncode, 2)
        self.assertIn('tmux', r.stdout)

    def test_spawn_script_types_through_the_lanes_tmux_server(self):
        # the spawn script's `core.py type <backend> <pane> …` from an env with no $TMUX (e.g. the supervisor's):
        # the lane file's recorded socket still reaches the right server
        _wj(os.path.join(self.state, '%5.json'), {'status': 'running', 'goal': self.goal, 'backend': 'tmux', 'backend_socket': '/s/sock'})
        self.assertEqual(self.run_hook('type', 'tmux', '%5', 'clear', TMUX='', TMUX_PANE='').returncode, 0)
        self.assertEqual(self.run_hook('type', 'tmux', '%5', 'paste', 'go on', TMUX='', TMUX_PANE='').returncode, 0)
        typed = [c['argv'] for c in self.calls() if not {'capture-pane', 'display-message'} & set(c['argv'])]  # W116 probe
        self.assertTrue(all(a[:2] == ['-S', '/s/sock'] for a in typed), typed)
        self.assertEqual(typed[0][2:], ['send-keys', '-t', '%5', '-l', '--', '/clear'])
        self.assertIn('paste-buffer', [a[2] for a in typed])
        with mock.patch.dict(os.environ, FAKE_SCREEN=DRAFT_PROMPT):  # the owner's draft → exit 1 (refused)
            self.assertEqual(self.run_hook('type', 'tmux', '%5', 'clear').returncode, 1)


TMUX = shutil.which('tmux')


@unittest.skipUnless(TMUX, 'tmux not installed')
class RealTmux(unittest.TestCase):
    """Against a real, throwaway tmux server (never the owner's): type, read, draft refusal, tabs, the pill."""
    def setUp(self):
        self.server = f'nightlane-test-{os.getpid()}'
        self.addCleanup(subprocess.run, [TMUX, '-L', self.server, 'kill-server'], capture_output=True)
        r = subprocess.run([TMUX, '-L', self.server, '-f', os.devnull, 'new-session', '-d', '-x', '120', '-y', '30',
                            '-P', '-F', '#{pane_id}', 'cat'], capture_output=True, text=True,
                           env=dict(os.environ, TMUX=''))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.pane = r.stdout.strip()
        self.b = TmuxBackend(server=self.server); self.b.snap_wait = 0.2; self.b.submit_delay = 0.1

    def wait_screen(self, needle, pane=None, secs=5):
        end = time.time() + secs
        while time.time() < end:
            s = self.b.read_screen(pane or self.pane) or ''
            if needle in s:
                return s
            time.sleep(0.05)
        self.fail(f'{needle!r} never appeared: {s!r}')

    def test_type_paste_read(self):
        self.assertTrue(self.b.send_text(self.pane, 'hello-nightlane', submit=True))
        s = self.wait_screen('hello-nightlane\nhello-nightlane')  # typed line + cat's echo
        self.assertTrue(self.b.paste(self.pane, 'pasted block'))
        self.wait_screen('pasted block\npasted block')
        self.assertTrue(self.b.tab_exists(self.pane))
        self.assertFalse(self.b.tab_exists('%999'))
        self.assertEqual(self.b.readiness(self.pane), 'idle')  # quiet pane, no "esc to interrupt"
        self.assertIn('hello', s)

    def test_draft_refusal_and_tabs_and_pill(self):
        pane = self.b.new_tab(command="printf '│ > owner draft │\\n'; exec cat", name='lane')
        self.assertTrue(pane and pane.startswith('%'), pane)
        self.wait_screen('owner draft', pane)
        self.assertTrue(self.b.has_draft(pane))
        self.assertFalse(self.b.send_text(pane, '/clear', submit=True))
        self.assertTrue(self.b.set_status(pane, 'running · g', progress=0.5))
        v = subprocess.run([TMUX, '-L', self.server, 'show-options', '-p', '-v', '-t', pane, '@nightlane_status'],
                           capture_output=True, text=True).stdout.strip()
        self.assertEqual(v, 'running · g 50%')
        self.assertTrue(self.b.clear_status(pane))


if __name__ == '__main__':
    unittest.main()
