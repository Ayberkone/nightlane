"""herdr, event-driven — `HerdrBackend.watch` (`events.subscribe` on `pane.agent_status_changed`), the
supervisor waking early on a kick or a herdr event (`wait_next`, `supervisor kick`), a blocked herdr lane alerted
at once, and the plugin's `[[events]]` hook. Fake streaming socket servers, plus a real ISOLATED herdr server
(temp HOME / config / socket under /tmp — never the owner's ~/.config/herdr/herdr.sock)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import importlib.util, json, os, shutil, socket, subprocess, sys, tempfile, threading, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import supervisor as sup  # noqa: E402
from nightlane.backends.herdr import HerdrBackend  # noqa: E402
from test_herdr_backend import stop_server  # noqa: E402

PLUGIN = os.path.join(ROOT, 'integrations', 'herdr')
spec = importlib.util.spec_from_file_location('herdr_launcher_u31', os.path.join(PLUGIN, 'launcher.py'))
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)
HERDR = shutil.which('herdr')
try:
    import tomllib
except ImportError:  # 3.9/3.10
    tomllib = None


def short_tmp():
    return tempfile.mkdtemp(prefix='aph', dir='/tmp' if os.path.isdir('/tmp') else None)


def ev(pane, status, name='pane.agent_status_changed'):
    return {'event': name, 'data': {'pane_id': pane, 'workspace_id': 'w1', 'agent_status': status, 'agent': 'claude'}}


class StreamServer:
    """A fake herdr socket that answers a subscribe with `first`, then streams `events` (with `delay` between),
    then keeps the connection open (or closes it with `close=True`)."""

    def __init__(self, events=(), first=None, delay=0.05, close=False):
        self.dir = short_tmp()
        self.path = os.path.join(self.dir, 'h.sock')
        self.events, self.delay, self.close = list(events), delay, close
        self.first = first if first is not None else {'id': 'x', 'result': {'type': 'subscription_started'}}
        self.requests = []
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(self.path)
        self.srv.listen(4)
        self.done = threading.Event()
        self.t = threading.Thread(target=self.serve, daemon=True)
        self.t.start()

    def serve(self):
        try:
            c, _ = self.srv.accept()
        except OSError:
            return
        with c:
            buf = b''
            while not buf.endswith(b'\n'):
                chunk = c.recv(65536)
                if not chunk:
                    return
                buf += chunk
            self.requests.append(json.loads(buf.decode()))
            try:
                c.sendall((json.dumps(self.first) + '\n').encode())
                for e in self.events:
                    time.sleep(self.delay)
                    c.sendall((json.dumps(e) + '\n').encode())
                if not self.close:
                    self.done.wait(10)
            except OSError:
                pass

    def stop(self):
        self.done.set()
        stop_server(self.srv, self.t)
        shutil.rmtree(self.dir, True)


class Watch(unittest.TestCase):
    def run_watch(self, server, panes=('w1:p1',), **kw):
        self.addCleanup(server.stop)
        return HerdrBackend(socket=server.path).watch(list(panes), **kw)

    def test_subscribes_to_each_pane_and_returns_the_first_settled_status(self):
        srv = StreamServer([ev('w9:p9', 'blocked'), ev('w1:p1', 'working'), ev('w1:p2', 'blocked')])
        self.assertEqual(self.run_watch(srv, ('w1:p1', 'w1:p2', 'w1:p1'), timeout=5), ('w1:p2', 'blocked'))
        req = srv.requests[0]
        self.assertEqual(req['method'], 'events.subscribe')
        self.assertEqual(req['params'], {'subscriptions': [
            {'type': 'pane.agent_status_changed', 'pane_id': 'w1:p1'},
            {'type': 'pane.agent_status_changed', 'pane_id': 'w1:p2'}]})

    def test_idle_and_done_count_and_the_underscore_spelling_too(self):
        srv = StreamServer([ev('w1:p1', 'done', 'pane_agent_status_changed')])
        self.assertEqual(self.run_watch(srv, timeout=5), ('w1:p1', 'done'))
        srv = StreamServer([ev('w1:p1', 'idle')])
        self.assertEqual(self.run_watch(srv, timeout=5), ('w1:p1', 'idle'))

    def test_times_out_with_none(self):
        srv = StreamServer([ev('w1:p1', 'working')])
        t0 = time.monotonic()
        self.assertIsNone(self.run_watch(srv, timeout=0.6, step=0.1))
        self.assertLess(time.monotonic() - t0, 3)

    def test_stop_ends_the_wait(self):
        srv = StreamServer()
        calls = []
        stop = lambda: calls.append(1) or len(calls) >= 3  # noqa: E731
        t0 = time.monotonic()
        self.assertIsNone(self.run_watch(srv, timeout=30, stop=stop, step=0.05))
        self.assertLess(time.monotonic() - t0, 5)

    def test_refused_subscription_closed_server_unreachable_and_no_panes_are_none(self):
        srv = StreamServer(first={'id': 'x', 'error': {'code': 'unknown_method', 'message': 'no'}})
        self.assertIsNone(self.run_watch(srv, timeout=5))
        srv = StreamServer([ev('w1:p1', 'working')], close=True)
        self.assertIsNone(self.run_watch(srv, timeout=5))
        self.assertIsNone(HerdrBackend(socket='/nonexistent/h.sock').watch(['w1:p1'], timeout=1))
        self.assertIsNone(HerdrBackend(socket='/nonexistent/h.sock').watch([], timeout=1))


class SupBase(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        sd = os.path.join(self.state, 'supervisor')
        for obj, name, val in ((sup.ap, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sd),
                               (sup, 'KICK', os.path.join(sd, 'kick.json')), (sup, 'LOG', os.path.join(sd, 'log')),
                               (sup, 'MEM', os.path.join(sd, 'mem.json')), (sup, 'QUEUE', os.path.join(sd, 'queue.json')),
                               (sup, 'KICK_GAP', 5), (sup, 'INTERVAL', 60)):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.state, True)

    def lane(self, s, **kw):
        st = {'status': 'running', 'goal': '/r/NIGHTLANE-a.md', 'cycle': 3, 'heartbeat': time.time(),
              'deadline': (sup.dt.datetime.now() + sup.dt.timedelta(hours=2)).isoformat(timespec='seconds')}
        st.update(kw)
        with open(os.path.join(self.state, f'{s}.json'), 'w') as f:
            json.dump(st, f)
        return st


class Clock:
    def __init__(self, t=1_000_000.0, on_sleep=None):
        self.t, self.sleeps, self.on_sleep = t, [], on_sleep

    def now(self):
        return self.t

    def sleep(self, secs):
        self.sleeps.append(secs)
        self.t += secs
        if self.on_sleep:
            self.on_sleep(len(self.sleeps))


class KickAndWait(SupBase):
    def test_kick_only_for_a_live_lanes_pane(self):
        self.lane('w1:p1', backend='herdr', workspace='w1:p1')
        self.lane('old', status='stopped', backend='herdr', workspace='w1:p7')
        self.assertFalse(sup.kick('w9:p9', 'blocked'))
        self.assertFalse(sup.kick('w1:p7', 'idle'))
        self.assertFalse(os.path.exists(sup.KICK))
        self.assertTrue(sup.kick('w1:p1', 'blocked', at=5))
        with open(sup.KICK) as f:
            self.assertEqual(json.load(f), {'ts': 5, 'pane': 'w1:p1', 'status': 'blocked'})
        self.assertTrue(sup.kick())  # no pane: always

    def test_cli_kick_writes_and_does_not_start_a_daemon_here(self):
        self.lane('w1:p1', backend='herdr', workspace='w1:p1')
        with mock.patch.dict(os.environ, {'NIGHTLANE_SUP_NO_DAEMON': '1'}):
            self.assertEqual(sup.cli(['kick', 'w1:p1', 'idle']), 0)
        self.assertTrue(os.path.exists(sup.KICK))

    def test_no_kick_sleeps_to_the_interval(self):
        c = Clock()
        self.assertEqual(sup.wait_next(c.t, now=c.now, sleep=c.sleep, watcher=False), 'timeout')
        self.assertAlmostEqual(sum(c.sleeps), 60)
        self.assertLessEqual(max(c.sleeps), 1.0)

    def test_a_kick_wakes_early_but_not_before_the_gap(self):
        c = Clock(on_sleep=lambda n: n == 2 and sup.kick())
        last = c.t
        self.assertEqual(sup.wait_next(last, now=c.now, sleep=c.sleep, watcher=False), 'kick')
        self.assertAlmostEqual(c.t - last, 5)  # kicked at +2 s, ticks at last + KICK_GAP
        c = Clock(on_sleep=lambda n: n == 30 and sup.kick())
        last = c.t
        self.assertEqual(sup.wait_next(last, now=c.now, sleep=c.sleep, watcher=False), 'kick')
        self.assertAlmostEqual(c.t - last, 30)  # past the gap: at once

    def test_a_herdr_event_wakes_early_and_watches_the_live_herdr_panes(self):
        self.lane('a', backend='herdr', workspace='w1:p1', backend_socket='/s/h.sock')
        self.lane('b', backend='herdr', workspace='w1:p2', backend_socket='/s/h.sock', status='stalled')
        self.lane('c', backend='herdr', workspace='w1:p3', backend_socket='/s/h.sock', status='finished')
        self.lane('d', backend='tmux', workspace='%3')
        self.assertEqual({k: sorted(v) for k, v in sup.herdr_lanes().items()}, {'/s/h.sock': ['w1:p1', 'w1:p2']})
        c = Clock()
        seen = {}

        def watcher(panes, timeout, stop):
            seen.update(panes=sorted(panes), timeout=timeout, stop=stop())
            c.t += 1
            return 'w1:p2', 'blocked'
        self.assertEqual(sup.wait_next(c.t, now=c.now, sleep=c.sleep, watcher=watcher), 'herdr:w1:p2:blocked')
        self.assertEqual(seen, {'panes': ['w1:p1', 'w1:p2'], 'timeout': 60, 'stop': False})
        self.assertAlmostEqual(sum(c.sleeps), 4)  # topped up to KICK_GAP

    def test_an_unreachable_herdr_falls_back_to_sleeping(self):
        self.lane('a', backend='herdr', workspace='w1:p1')
        c = Clock()
        self.assertEqual(sup.wait_next(c.t, now=c.now, sleep=c.sleep, watcher=lambda *a, **k: None), 'timeout')
        self.assertAlmostEqual(sum(c.sleeps), 60)

    def test_the_default_watcher_is_the_lanes_herdr_socket(self):
        self.lane('a', backend='herdr', workspace='w1:p1', backend_socket='/s/h.sock')
        made = []

        class FakeHerdr:
            def __init__(self, socket=None):
                made.append(socket)

            def watch(self, panes, timeout, stop):
                return None
        c = Clock()
        with mock.patch('nightlane.backends.herdr.HerdrBackend', FakeHerdr):
            sup.wait_next(c.t, now=c.now, sleep=c.sleep)
        self.assertEqual(made, ['/s/h.sock'])


class BlockedAtOnce(SupBase):
    def act(self, st, ready):
        m = {}
        with mock.patch.object(sup, 'readiness', return_value=ready) as r, \
                mock.patch.object(sup.ap, 'notify') as n:
            sup.act('w1:p1', st, m, {}, time.time())
        return m, r, n

    def test_a_blocked_herdr_lane_is_alerted_inside_the_quiet_window(self):
        st = self.lane('w1:p1', backend='herdr', workspace='w1:p1')
        m, r, n = self.act(st, 'input')
        self.assertEqual(m.get('alerts'), ['input:NIGHTLANE-a.md:3'])
        self.assertNotIn('wake', m)
        n.assert_called_once()
        r.assert_called_once_with('w1:p1', 'w1:p1')

    def test_a_working_herdr_lane_and_a_quiet_tmux_lane_are_left_alone(self):
        m, _, n = self.act(self.lane('w1:p1', backend='herdr', workspace='w1:p1'), 'busy')
        self.assertFalse(m.get('alerts'))
        m, r, n = self.act(self.lane('w1:p1', backend='tmux', workspace='%1'), 'input')
        self.assertFalse(m.get('alerts'))
        r.assert_not_called()  # within SILENT a non-herdr lane is not even read
        n.assert_not_called()


class PluginEvent(unittest.TestCase):
    def run_event(self, payload, **env):
        calls = []

        def runner(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, '', '')
        e = {'NIGHTLANE_BIN': 'ap', 'HERDR_PLUGIN_EVENT': 'pane.agent_status_changed'}
        if payload is not None:
            e['HERDR_PLUGIN_EVENT_JSON'] = payload if isinstance(payload, str) else json.dumps(payload)
        e.update(env)
        self.assertEqual(L.main(['event'], env=e, runner=runner), 0)
        return calls

    def test_settled_statuses_kick_the_supervisor(self):
        for status in ('blocked', 'idle', 'done'):
            payload = {'event': 'pane_agent_status_changed', 'data': {'pane_id': 'w1:p1', 'agent_status': status}}
            self.assertEqual(self.run_event(payload), [['ap', 'supervisor', 'kick', 'w1:p1', status]])

    def test_working_garbage_and_a_missing_cli_do_nothing(self):
        self.assertEqual(self.run_event(ev('w1:p1', 'working')), [])
        self.assertEqual(self.run_event('{not json'), [])
        self.assertEqual(self.run_event(None), [])
        calls = []
        from unittest import mock
        with mock.patch.object(L.os, 'access', return_value=False):  # a pipx install on this machine is not "missing"
            rc = L.event({'HERDR_PLUGIN_EVENT_JSON': json.dumps(ev('w1:p1', 'blocked'))}, None,
                         runner=lambda c, **k: calls.append(c), which=lambda n: None)
        self.assertEqual((rc, calls), (0, []))

    def test_a_failing_cli_still_exits_zero(self):
        def boom(cmd, **kw):
            raise OSError('nope')
        e = {'NIGHTLANE_BIN': 'ap', 'HERDR_PLUGIN_EVENT_JSON': json.dumps(ev('w1:p1', 'blocked'))}
        self.assertEqual(L.main(['event'], env=e, runner=boom), 0)

    @unittest.skipUnless(tomllib, 'the manifest needs tomllib (Python 3.11+)')
    def test_the_manifest_declares_the_hook(self):
        with open(os.path.join(PLUGIN, 'herdr-plugin.toml'), 'rb') as f:
            m = tomllib.load(f)
        self.assertEqual(m['events'], [{'on': 'pane.agent_status_changed',
                                        'command': ['python3', 'launcher.py', 'event']}])


@unittest.skipUnless(HERDR, 'herdr not installed')
class RealHerdrEvents(unittest.TestCase):
    """A throwaway herdr server with its own HOME, config and socket, with the plugin linked: the owner's session
    is never touched."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = short_tmp()
        home, cfg = os.path.join(cls.tmp, 'home'), os.path.join(cls.tmp, 'cfg')
        os.makedirs(home)
        os.makedirs(cfg)
        cls.kicks = os.path.join(cls.tmp, 'kicks.log')
        fake = os.path.join(cls.tmp, 'fake-nightlane')
        with open(fake, 'w') as f:
            f.write(f'#!/bin/sh\necho "$*" >> {cls.kicks}\n')
        os.chmod(fake, 0o755)
        cls.sock = os.path.join(cls.tmp, 'h.sock')
        cls.env = dict(os.environ, HOME=home, HERDR_HOME=cfg, HERDR_CONFIG_PATH=os.path.join(cfg, 'config.toml'),
                       HERDR_SOCKET_PATH=cls.sock, NIGHTLANE_BIN=fake)
        for k in ('HERDR_ENV', 'HERDR_PANE_ID', 'HERDR_SESSION', 'HERDR_WORKSPACE_ID', 'HERDR_TAB_ID'):
            cls.env.pop(k, None)
        assert not cls.sock.startswith(os.path.expanduser('~'))
        link = subprocess.run([HERDR, 'plugin', 'link', PLUGIN], env=cls.env, capture_output=True, text=True,
                              timeout=_fsutil.scaled(30))
        cls.proc = subprocess.Popen([HERDR, 'server'], env=cls.env, cwd=cls.tmp, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)
        for _ in range(100):
            if os.path.exists(cls.sock):
                break
            time.sleep(0.1)
        cls.b = HerdrBackend(socket=cls.sock)
        try:
            if link.returncode != 0:
                raise RuntimeError(link.stdout + link.stderr)
            cls.pane = cls.b.request('workspace.create', {'cwd': cls.tmp, 'focus': False})['root_pane']['pane_id']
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

    def report(self, state, delay=0.0):
        def go():
            time.sleep(delay)
            self.b.request('pane.report_agent', {'pane_id': self.pane, 'source': 'nightlane-test', 'agent': 'claude',
                                                 'state': state})
        threading.Thread(target=go, daemon=True).start()

    def test_watch_and_the_plugin_hook_see_a_real_status_change(self):
        self.report('working')
        time.sleep(0.3)
        self.report('blocked', delay=0.5)
        t0 = time.monotonic()
        self.assertEqual(self.b.watch([self.pane], timeout=10), (self.pane, 'blocked'))
        self.assertLess(time.monotonic() - t0, 5)
        for _ in range(100):  # the [[events]] hook runs launcher.py event → `<nightlane> supervisor kick <pane> blocked`
            if os.path.exists(self.kicks):
                with open(self.kicks) as f:
                    if 'blocked' in f.read():
                        break
            time.sleep(0.1)
        with open(self.kicks) as f:
            lines = f.read().splitlines()
        self.assertIn(f'supervisor kick {self.pane} blocked', lines)
        self.assertNotIn(f'supervisor kick {self.pane} working', lines)  # working is not a kick


if __name__ == '__main__':
    unittest.main()
