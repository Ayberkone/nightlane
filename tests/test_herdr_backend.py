"""The herdr backend — requests per method against a fake herdr socket server, readiness from herdr's own
agent state, draft/blocked refusal, selection, the lane's recorded socket, and a real smoke test against an
ISOLATED throwaway herdr server (temp HOME / config / socket — never the owner's ~/.config/herdr/herdr.sock)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, socket, subprocess, sys, tempfile, threading, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
HOOK = os.path.join(ROOT, 'nightlane', 'core.py')
sys.path.insert(0, ROOT)
from nightlane import backends, core, supervisor  # noqa: E402
from nightlane.backends import herdr as herdrmod  # noqa: E402
from nightlane.backends.herdr import HerdrBackend, HerdrError  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
from _fsutil import _rj, _w, _wj  # noqa: E402

EMPTY_PROMPT = 'some output\n╭────────╮\n│ >      │\n╰────────╯\n'
DRAFT_PROMPT = 'some output\n────────\n> half-typed by the owner\n────────\n'


def short_tmp():
    # AF_UNIX paths are limited to ~104 bytes on macOS: keep sockets under /tmp, not a long $TMPDIR
    return tempfile.mkdtemp(prefix='aph', dir='/tmp' if os.path.isdir('/tmp') else None)


def stop_server(srv, thread):
    """Stop a listening socket and the thread blocked in its accept(). A plain close() does not wake that accept() on
    Linux: the thread lived on and, once the fd number was reused, could take a connection meant for another test's
    server (CI, 5 Dec: a later test's HTTP request read as a herdr request, and that test hung in shutdown())."""
    try:
        srv.shutdown(socket.SHUT_RDWR)  # Linux: the blocked accept() returns an error now
    except OSError:
        pass  # macOS: not connected; there close() alone ends the accept()
    srv.close()
    thread.join(10)


class FakeHerdr:
    """One request per connection, like herdr. `panes` = {pane_id: pane dict}; `screens` = {pane_id: text};
    `errors` = {method: code}; every request lands in `log`."""
    def __init__(self, path):
        self.path = path
        self.log = []
        self.panes = {'w1:p1': {'pane_id': 'w1:p1', 'agent_status': 'idle', 'agent': 'claude'}}
        self.screens = {'w1:p1': EMPTY_PROMPT}
        self.errors = {}
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path); self.srv.listen(16)
        self.t = threading.Thread(target=self.serve, daemon=True); self.t.start()

    def methods(self, skip_reads=True):
        reads = ('pane.get', 'pane.read')
        return [r['method'] for r in self.log if not (skip_reads and r['method'] in reads)]

    def reply(self, req):
        m, p = req['method'], req.get('params') or {}
        if m in self.errors:
            return {'error': {'code': self.errors[m], 'message': 'scripted'}}
        pid = p.get('pane_id') or p.get('target')
        if m in ('pane.get', 'pane.read', 'pane.send_text', 'pane.send_keys', 'pane.report_metadata') and \
                pid not in self.panes:
            return {'error': {'code': 'pane_not_found', 'message': f'pane {pid} not found'}}
        if m == 'pane.get':
            return {'result': {'type': 'pane_info', 'pane': self.panes[pid]}}
        if m == 'pane.read':
            return {'result': {'type': 'pane_read', 'read': {'pane_id': pid, 'text': self.screens.get(pid, '')}}}
        if m == 'tab.create':
            self.panes['w1:p9'] = {'pane_id': 'w1:p9', 'agent_status': 'unknown'}
            return {'result': {'type': 'tab_created', 'tab': {'tab_id': 'w1:t9'}, 'root_pane': self.panes['w1:p9']}}
        if m == 'agent.wait':
            return {'result': {'type': 'agent_info', 'agent': {'pane_id': pid, 'agent_status': 'blocked'}}}
        if m == 'agent.prompt':
            return {'result': {'type': 'agent_prompted', 'agent': {'pane_id': pid}}}
        return {'result': {'type': 'ok'}}

    def serve(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            with c:
                buf = b''
                while not buf.endswith(b'\n'):
                    chunk = c.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                if not buf:
                    continue
                req = json.loads(buf)
                self.log.append(req)
                out = dict(self.reply(req), id=req['id'])
                c.sendall((json.dumps(out) + '\n').encode())

    def close(self):
        stop_server(self.srv, self.t)


class FakeSocket(unittest.TestCase):
    def setUp(self):
        self.tmp = short_tmp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sock = os.path.join(self.tmp, 'h.sock')
        self.h = FakeHerdr(self.sock); self.addCleanup(self.h.close)
        p = mock.patch.dict(os.environ, NIGHTLANE_CONFIG=os.devnull)
        p.start(); self.addCleanup(p.stop)
        self.b = HerdrBackend(socket=self.sock); self.b.snap_wait = 0

    def params(self, method):
        return [r['params'] for r in self.h.log if r['method'] == method]


class Wire(FakeSocket):
    def test_request_envelope_and_error(self):
        self.assertEqual(self.b.request('pane.get', {'pane_id': 'w1:p1'})['type'], 'pane_info')
        req = self.h.log[0]
        self.assertEqual(set(req), {'id', 'method', 'params'})
        with self.assertRaises(HerdrError) as e:
            self.b.request('pane.get', {'pane_id': 'w7:p7'})
        self.assertEqual(e.exception.code, 'pane_not_found')
        self.assertNotEqual(self.h.log[0]['id'], self.h.log[1]['id'])

    def test_unreachable_server_degrades(self):
        b = HerdrBackend(socket=os.path.join(self.tmp, 'nope.sock'))
        self.assertIsNone(b.read_screen('w1:p1'))
        self.assertIsNone(b.readiness('w1:p1'))
        self.assertIsNone(b.tab_exists('w1:p1'))
        self.assertFalse(b.send_text('w1:p1', 'x'))
        self.assertFalse(b.paste('w1:p1', 'x'))
        self.assertFalse(b.set_status('w1:p1', 'x'))
        self.assertIsNone(b.new_tab())
        self.assertIsNone(b.wait_state('w1:p1', timeout=1))
        with self.assertRaises(HerdrError) as e:
            b.request('ping')
        self.assertEqual(e.exception.code, 'unreachable')


class Methods(FakeSocket):
    def test_send_text_and_submit(self):
        self.assertTrue(self.b.send_text('w1:p1', '/clear', submit=True))
        self.assertEqual(self.h.methods(), ['pane.send_text', 'pane.send_keys'])
        self.assertEqual(self.params('pane.send_text'), [{'pane_id': 'w1:p1', 'text': '/clear'}])
        self.assertEqual(self.params('pane.send_keys'), [{'pane_id': 'w1:p1', 'keys': ['Enter']}])

    def test_paste_uses_agent_prompt_when_an_agent_is_recognised(self):
        self.assertTrue(self.b.paste('w1:p1', 'line 1\nline 2'))
        self.assertEqual(self.h.methods(), ['agent.prompt'])
        self.assertEqual(self.params('agent.prompt'), [{'target': 'w1:p1', 'text': 'line 1\nline 2'}])

    def test_paste_without_an_agent_types_raw(self):
        self.h.panes['w1:p1'] = {'pane_id': 'w1:p1', 'agent_status': 'unknown'}
        self.assertTrue(self.b.paste('w1:p1', 'go on'))
        self.assertEqual(self.h.methods(), ['pane.send_text', 'pane.send_keys'])
        self.assertTrue(self.b.paste('w1:p1', 'no enter', submit=False))
        self.assertEqual(self.h.methods()[-1], 'pane.send_text')

    def test_agent_prompt_refusal_never_falls_through(self):
        self.h.errors['agent.prompt'] = 'agent_blocked'
        self.assertFalse(self.b.paste('w1:p1', 'go on'))
        self.assertEqual(self.h.methods(), ['agent.prompt'])

    def test_keys(self):
        for k in ('enter', 'escape', 'tab', 'ctrl+c'):
            self.assertTrue(self.b.send_key('w1:p1', k))
        self.assertEqual([p['keys'] for p in self.params('pane.send_keys')], [['Enter'], ['esc'], ['Tab'], ['ctrl+c']])

    def test_read_screen(self):
        self.assertEqual(self.b.read_screen('w1:p1'), EMPTY_PROMPT)
        self.assertEqual(self.params('pane.read')[0]['source'], 'visible')
        self.assertIsNone(self.b.read_screen('w5:p5'))

    def test_tab_exists(self):
        self.assertIs(self.b.tab_exists('w1:p1'), True)
        self.assertIs(self.b.tab_exists('w5:p5'), False)
        self.h.errors['pane.get'] = 'internal'
        self.assertIsNone(self.b.tab_exists('w1:p1'))

    def test_new_tab_runs_the_command(self):
        with mock.patch.object(herdrmod.time, 'sleep'):
            self.assertEqual(self.b.new_tab(cwd='/w', command='claude', name='lane'), 'w1:p9')
        self.assertEqual(self.params('tab.create'), [{'focus': False, 'cwd': '/w', 'label': 'lane'}])
        self.assertEqual(self.params('pane.send_text'), [{'pane_id': 'w1:p9', 'text': 'claude'}])

    def test_pill(self):
        self.assertTrue(self.b.set_status('w1:p1', 'U3 cycle 2', icon='bolt', color='#fff', progress=0.42))
        self.assertEqual(self.params('pane.report_metadata')[0],
                         {'pane_id': 'w1:p1', 'source': 'nightlane', 'title': 'U3 cycle 2 42%',
                          'tokens': {'nightlane': 'U3 cycle 2 42%'}})
        self.assertTrue(self.b.clear_status('w1:p1'))
        self.assertEqual(self.params('pane.report_metadata')[1],
                         {'pane_id': 'w1:p1', 'source': 'nightlane', 'clear_title': True,
                          'tokens': {'nightlane': None}})
        self.assertFalse(self.b.log_line('w1:p1', 'x'))

    def test_wait_state(self):
        self.assertEqual(self.b.wait_state('w1:p1', until=('blocked',), timeout=2), 'blocked')
        self.assertEqual(self.params('agent.wait'), [{'target': 'w1:p1', 'until': ['blocked'], 'timeout_ms': 2000}])
        self.h.errors['agent.wait'] = 'timeout'
        self.assertIsNone(self.b.wait_state('w1:p1', timeout=1))
        self.assertIsNone(backends.Backend().wait_state('x'))  # other backends: "cannot wait, poll"


class Readiness(FakeSocket):
    def test_herdr_agent_state_wins(self):
        for status, want in (('working', 'busy'), ('blocked', 'input'), ('idle', 'idle'), ('done', 'idle')):
            self.h.panes['w1:p1']['agent_status'] = status
            self.assertEqual(self.b.readiness('w1:p1'), want, status)
        self.assertEqual(self.b.is_busy('w1:p1'), False)
        self.assertFalse(self.params('pane.read'))  # no screen scrape when herdr knows

    def test_unknown_falls_back_to_the_screen(self):
        self.h.panes['w1:p1']['agent_status'] = 'unknown'
        self.h.screens['w1:p1'] = 'thinking… (12s · esc to interrupt)\n'
        self.assertEqual(self.b.readiness('w1:p1'), 'busy')
        self.h.screens['w1:p1'] = EMPTY_PROMPT
        self.assertEqual(self.b.readiness('w1:p1'), 'idle')

    def test_gone_pane_is_none(self):
        self.assertIsNone(self.b.readiness('w5:p5'))


class Refusal(FakeSocket):
    def test_owner_draft_wins(self):
        self.h.screens['w1:p1'] = DRAFT_PROMPT
        self.assertIs(self.b.has_draft('w1:p1'), True)
        self.assertFalse(self.b.send_text('w1:p1', '/clear', submit=True))
        self.assertFalse(self.b.paste('w1:p1', 'go on'))
        self.assertEqual(self.h.methods(), [])
        self.assertTrue(self.b.send_key('w1:p1', 'escape'))  # keys are not typing: still allowed

    def test_blocked_dialog_is_never_typed_into(self):
        self.h.panes['w1:p1']['agent_status'] = 'blocked'
        self.assertFalse(self.b.send_text('w1:p1', '/clear', submit=True))
        self.assertFalse(self.b.paste('w1:p1', 'go on'))
        self.assertEqual(self.h.methods(), [])


class Selection(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, NIGHTLANE_CONFIG=os.devnull)
        p.start(); self.addCleanup(p.stop)
        for k in ('NIGHTLANE_BACKEND', 'CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_ENV', 'HERDR_PANE_ID',
                  'HERDR_SOCKET_PATH', 'HERDR_SESSION', 'NIGHTLANE_HERDR_SOCKET'):
            os.environ.pop(k, None)
        backends._cache.clear(); self.addCleanup(backends._cache.clear)

    def test_detect(self):
        h = {'HERDR_ENV': '1', 'HERDR_PANE_ID': 'w1:p2'}
        self.assertEqual(backends.detect(h), 'herdr')
        self.assertEqual(backends.detect(dict(h, TMUX='/t/s,1,0', TMUX_PANE='%3')), 'herdr')
        self.assertEqual(backends.detect(dict(h, CMUX_SURFACE_ID='S')), 'cmux')
        self.assertEqual(backends.detect({'HERDR_PANE_ID': 'w1:p2'}), 'cmux')  # needs HERDR_ENV=1 too
        self.assertEqual(backends.target_id('herdr', h), 'w1:p2')
        self.assertIn('herdr', backends.names())

    def test_socket_resolution(self):
        self.assertEqual(HerdrBackend().socket_path(), os.path.expanduser('~/.config/herdr/herdr.sock'))
        with mock.patch.dict(os.environ, NIGHTLANE_HERDR_SOCKET='/c/cfg.sock'):
            self.assertEqual(HerdrBackend().socket_path(), '/c/cfg.sock')
            with mock.patch.dict(os.environ, HERDR_SOCKET_PATH='/h/env.sock'):
                self.assertEqual(HerdrBackend().socket_path(), '/h/env.sock')  # herdr's own injection wins
                self.assertEqual(HerdrBackend(socket='/lane.sock').socket_path(), '/lane.sock')

    def test_named_session_socket(self):
        out = json.dumps({'sessions': [{'name': 'default', 'socket_path': '/d.sock'},
                                       {'name': 'night', 'socket_path': '/n.sock'}]})
        with mock.patch.object(herdrmod.subprocess, 'run',
                               return_value=subprocess.CompletedProcess([], 0, out, '')) as run:
            self.assertEqual(herdrmod.socket_from_env({'HERDR_SESSION': 'night'}), '/n.sock')
            self.assertEqual(run.call_args[0][0][1:], ['session', 'list', '--json'])
            self.assertIsNone(herdrmod.socket_from_env({'HERDR_SESSION': 'other'}))
        with mock.patch.object(herdrmod.subprocess, 'run', side_effect=OSError('no herdr')):
            self.assertIsNone(herdrmod.socket_from_env({'HERDR_SESSION': 'night'}))
        self.assertEqual(herdrmod.socket_from_env({'HERDR_SOCKET_PATH': '/x.sock', 'HERDR_SESSION': 'n'}), '/x.sock')

    def test_env_and_lane(self):
        with mock.patch.dict(os.environ, HERDR_ENV='1', HERDR_PANE_ID='w2:p4'):
            self.assertEqual(backends.get().name, 'herdr')
            self.assertEqual(core.surface(), 'w2:p4')
        b = backends.for_lane({'backend': 'herdr', 'backend_socket': '/l.sock'})
        self.assertEqual((b.name, b.socket), ('herdr', '/l.sock'))

    def test_supervisor_reaches_a_herdr_lane(self):
        tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(core, 'STATE_DIR', tmp):
            core.save({'status': 'running', 'goal': 'g', 'backend': 'herdr', 'backend_socket': '/t/h'}, 'w1:p3')
            b = supervisor.bk('w1:p3')
            self.assertEqual((b.name, b.socket), ('herdr', '/t/h'))


class StartInHerdr(FakeSocket):
    """`core.py start` inside a herdr pane records the pane + socket; `core.py type` reaches it from outside herdr."""
    def run_hook(self, *args, **env):
        e = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_NO_NOTIFY='1',
                 NIGHTLANE_NO_CAFFEINATE='1', NIGHTLANE_SUP_NO_DAEMON='1', HERDR_ENV='1', HERDR_PANE_ID='w1:p1',
                 HERDR_SOCKET_PATH=self.sock)
        e.update(env)
        for k in ('CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'NIGHTLANE_BACKEND', 'TMUX', 'TMUX_PANE'):
            e.pop(k, None)
        for k in [k for k, v in e.items() if v == '']:
            e.pop(k)
        return subprocess.run([sys.executable, HOOK, *args], capture_output=True, text=True, env=e, cwd=self.tmp)

    def setUp(self):
        super().setUp()
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md')
        _w(self.goal, '# g\n- [ ] U1 a\n')

    def test_start_records_the_herdr_lane(self):
        r = self.run_hook('start', self.goal, '--for', '1h', '--backend', 'herdr')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        st = _rj(os.path.join(self.state, 'w1:p1.json'))
        self.assertEqual((st['backend'], st['backend_socket'], st['workspace'], st['surface']),
                         ('herdr', self.sock, 'w1:p1', 'w1:p1'))

    def test_type_reaches_the_lane_from_outside_herdr(self):
        _wj(os.path.join(self.state, 'w1:p1.json'), {'status': 'running', 'goal': self.goal, 'backend': 'herdr', 'backend_socket': self.sock})
        out = dict(HERDR_ENV='', HERDR_PANE_ID='', HERDR_SOCKET_PATH='')
        self.assertEqual(self.run_hook('type', 'herdr', 'w1:p1', 'clear', **out).returncode, 0)
        self.assertEqual(self.run_hook('type', 'herdr', 'w1:p1', 'paste', 'go on', **out).returncode, 0)
        self.assertEqual(self.h.methods(), ['pane.send_text', 'pane.send_keys', 'agent.prompt'])


HERDR = shutil.which('herdr')


@unittest.skipUnless(HERDR, 'herdr not installed')
class RealHerdr(unittest.TestCase):
    """A throwaway herdr server with its own HOME, config and socket: the owner's session is never touched."""
    @classmethod
    def setUpClass(cls):
        cls.tmp = short_tmp()
        home = os.path.join(cls.tmp, 'home'); cfg = os.path.join(cls.tmp, 'cfg')
        os.makedirs(home); os.makedirs(cfg)
        cls.sock = os.path.join(cls.tmp, 'h.sock')
        cls.env = dict(os.environ, HOME=home, HERDR_HOME=cfg, HERDR_CONFIG_PATH=os.path.join(cfg, 'config.toml'),
                       HERDR_SOCKET_PATH=cls.sock)
        for k in ('HERDR_ENV', 'HERDR_PANE_ID', 'HERDR_SESSION', 'HERDR_WORKSPACE_ID', 'HERDR_TAB_ID'):
            cls.env.pop(k, None)
        assert not cls.sock.startswith(os.path.expanduser('~'))
        cls.proc = subprocess.Popen([HERDR, 'server'], env=cls.env, cwd=cls.tmp, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)
        for _ in range(100):
            if os.path.exists(cls.sock):
                break
            time.sleep(0.1)
        cls.b = HerdrBackend(socket=cls.sock); cls.b.snap_wait = 0.5
        try:
            ws = cls.b.request('workspace.create', {'cwd': cls.tmp, 'focus': False})
            cls.pane = ws['root_pane']['pane_id']
        except Exception as e:  # pragma: no cover
            cls.tearDownClass()
            raise unittest.SkipTest(f'isolated herdr server did not come up: {e}')

    @classmethod
    def tearDownClass(cls):
        try:
            subprocess.run([HERDR, 'server', 'stop'], env=cls.env, capture_output=True, timeout=10)
        except Exception:
            pass
        try:
            cls.proc.wait(timeout=5)
        except Exception:
            cls.proc.kill()
        shutil.rmtree(cls.tmp, True)

    def screen_has(self, needle, pane=None):
        for _ in range(40):
            s = self.b.read_screen(pane or self.pane) or ''
            if needle in s:
                return True
            time.sleep(0.1)
        return False

    def test_type_read_and_keys(self):
        self.assertTrue(self.b.send_text(self.pane, 'echo ap-real-$((40+2))', submit=True))
        self.assertTrue(self.screen_has('ap-real-42'))
        self.assertTrue(self.b.paste(self.pane, 'echo pasted-ok'))  # no agent in the pane → raw text + Enter
        self.assertTrue(self.screen_has('pasted-ok'))
        self.assertTrue(self.b.send_key(self.pane, 'ctrl+c'))
        self.assertIs(self.b.tab_exists(self.pane), True)
        self.assertIs(self.b.tab_exists('w99:p99'), False)
        self.assertIn(self.b.readiness(self.pane), ('idle', 'busy'))  # 'unknown' agent → the screen fallback

    def test_new_tab_and_pill(self):
        p = self.b.new_tab(cwd=self.tmp, command='echo in-new-tab', name='lane2')
        self.assertTrue(p)
        self.assertTrue(self.screen_has('in-new-tab', p))
        self.assertTrue(self.b.set_status(p, 'U3', progress=0.5))
        info = self.b.pane(p)
        self.assertEqual((info.get('title'), (info.get('tokens') or {}).get('nightlane')), ('U3 50%', 'U3 50%'))
        self.assertTrue(self.b.clear_status(p))
        self.assertNotIn('nightlane', self.b.pane(p).get('tokens') or {})

    def test_draft_is_refused(self):
        p = self.b.new_tab(cwd=self.tmp, command="printf '> half typed\\n'; cat")  # a fake prompt line + a held tty
        self.assertTrue(self.screen_has('> half typed', p))
        self.assertIs(self.b.has_draft(p), True)
        self.assertFalse(self.b.send_text(p, 'should not land', submit=True))
        self.assertFalse(self.screen_has('should not land', p))


if __name__ == '__main__':
    unittest.main()
