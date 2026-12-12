"""11 Dec: a lane sat 34 min in Claude Code's API retry loop while its local proxy could reach neither its upstream nor
DNS. The supervisor saw the unanswered requests within minutes but said so only at the 30-min long-reply limit, as
"network, proxy or API is likely down". Now one alert comes after api_down_min (5) for every lane in the loop, naming
the link that is down on the path the lane's agent uses, and one note says when the API answers again.
Real sockets on loopback for the probe; a temp transcript and an injected clock for the watch."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, socket, tempfile, threading, unittest
from unittest import mock

from nightlane import netcheck, supervisor as sup  # noqa: E402
from test_turnlog_retry_not_resumed import MIN, T0, msg, req, retry_loop  # noqa: E402


class PathFromEnv(unittest.TestCase):
    def test_the_proxy_without_credentials_and_the_api_host(self):
        p = netcheck.path_from_env({'HTTPS_PROXY': 'http://user:secret@127.0.0.1:18080'})
        self.assertEqual(p, {'api': 'api.anthropic.com', 'api_port': 443, 'proxy': 'http://127.0.0.1:18080'})
        self.assertNotIn('secret', json.dumps(p))

    def test_all_proxy_lowercase_and_a_bare_host(self):
        self.assertEqual(netcheck.path_from_env({'all_proxy': '10.0.0.1:3128'})['proxy'], 'http://10.0.0.1:3128')

    def test_no_proxy_and_a_base_url(self):
        self.assertIsNone(netcheck.path_from_env({})['proxy'])
        p = netcheck.path_from_env({'ANTHROPIC_BASE_URL': 'https://gw.example.invalid:8443/v1',
                                    'HTTPS_PROXY': 'http://127.0.0.1:1', 'NO_PROXY': '.example.invalid'})
        self.assertEqual((p['api'], p['api_port'], p['proxy']), ('gw.example.invalid', 8443, None))


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


class FakeProxy:
    """A loopback HTTP proxy that answers every CONNECT with `status`."""

    def __init__(self, status):
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(4)
        self.port, self.status = self.sock.getsockname()[1], status
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            with c:
                c.recv(1024)
                c.sendall(f'HTTP/1.1 {self.status}\r\n\r\n'.encode())

    def close(self):
        self.sock.close()


class Probe(unittest.TestCase):
    def path(self, port):
        return {'api': 'api.example.invalid', 'api_port': 443, 'proxy': f'http://127.0.0.1:{port}'}

    def test_nothing_listening_is_proxy_down(self):
        kind, detail = netcheck.probe(self.path(free_port()), timeout=2)
        self.assertEqual(kind, 'proxy_down')
        self.assertIn('127.0.0.1:', detail)

    def test_a_proxy_that_cannot_reach_the_api_is_its_upstream(self):
        p = FakeProxy('502 Bad Gateway')
        self.addCleanup(p.close)
        kind, detail = netcheck.probe(self.path(p.port), timeout=2)
        self.assertEqual(kind, 'proxy_upstream')
        self.assertIn('502', detail)

    def test_a_proxy_that_connects_is_ok(self):
        p = FakeProxy('200 Connection established')
        self.addCleanup(p.close)
        self.assertEqual(netcheck.probe(self.path(p.port), timeout=2)[0], 'ok')

    def test_no_proxy_and_a_host_that_does_not_resolve_is_dns(self):
        self.assertEqual(netcheck.probe({'api': 'nothing.invalid', 'proxy': None}, timeout=2)[0], 'dns')


class Watch(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, True)
        sd = os.path.join(self.state, 'supervisor')
        os.makedirs(sd)
        for obj, name, val in ((sup.ap, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sd),
                               (sup, 'LOG', os.path.join(sd, 'log'))):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {'NIGHTLANE_API_DOWN_MIN': ''})
        env.start()
        self.addCleanup(env.stop)
        self.notified = []
        p = mock.patch.object(sup.ap, 'notify', side_effect=lambda *a, **k: self.notified.append(a[0]))
        p.start()
        self.addCleanup(p.stop)
        self.probes = []
        p = mock.patch.object(sup.netcheck, 'probe', side_effect=lambda path: self.probes.append(path) or
                              ('proxy_upstream', '127.0.0.1:18080 → api.anthropic.com: HTTP/1.1 502 Bad Gateway'))
        p.start()
        self.addCleanup(p.stop)
        self.mem = {}

    def lane(self, name, recs):
        tp = os.path.join(self.state, f'{name}.jsonl')
        with open(tp, 'w') as f:
            f.write('\n'.join(json.dumps(r) for r in recs) + '\n')
        return name, {'status': 'running', 'goal': f'/r/NIGHTLANE-{name}.md', 'transcript_path': tp,
                      'net': {'api': 'api.anthropic.com', 'api_port': 443, 'proxy': 'http://127.0.0.1:18080'}}

    def test_one_alert_after_five_minutes_for_every_lane_naming_the_link(self):
        a = self.lane('a', retry_loop(T0, T0 + 4 * MIN))
        sup.api_watch([a], self.mem, T0 + 4 * MIN)
        self.assertEqual(self.notified, [])  # younger than api_down_min: not yet
        b = self.lane('b', [msg('user', T0), req(T0 + 1), msg('assistant', T0 + 30)])  # answered: fine
        c = self.lane('c', retry_loop(T0 + 2 * MIN, T0 + 6 * MIN))
        for mins in (6, 7, 9):
            a = self.lane('a', retry_loop(T0, T0 + mins * MIN))
            c = self.lane('c', retry_loop(T0 + 2 * MIN, T0 + mins * MIN))
            sup.api_watch([a, b, c], self.mem, T0 + mins * MIN)
        self.assertEqual(len(self.notified), 1)
        self.assertEqual(len(self.probes), 1)
        self.assertEqual(self.probes[0]['proxy'], 'http://127.0.0.1:18080')  # the lane's own path
        text = self.notified[0]
        self.assertIn('NIGHTLANE-a.md, NIGHTLANE-c.md', text)
        self.assertNotIn('NIGHTLANE-b.md', text)
        self.assertIn('cannot reach the API host', text)
        self.assertIn('502', text)
        self.assertEqual(self.mem['a']['wake_key'], f'api:{int(T0)}')  # the manager hears it once too

    def test_the_api_back_is_said_once_and_a_new_outage_alerts_again(self):
        a = self.lane('a', retry_loop(T0, T0 + 6 * MIN))
        sup.api_watch([a], self.mem, T0 + 6 * MIN)
        a = self.lane('a', retry_loop(T0, T0 + 6 * MIN) + [msg('assistant', T0 + 7 * MIN)])
        sup.api_watch([a], self.mem, T0 + 7 * MIN)
        sup.api_watch([a], self.mem, T0 + 8 * MIN)
        self.assertEqual(len(self.notified), 2)
        self.assertIn('answers again', self.notified[1])
        self.assertNotIn('~api', self.mem)
        a = self.lane('a', retry_loop(T0 + 60 * MIN, T0 + 66 * MIN))
        sup.api_watch([a], self.mem, T0 + 66 * MIN)
        self.assertEqual(len(self.notified), 3)

    def test_a_short_streak_that_ends_says_nothing(self):
        a = self.lane('a', retry_loop(T0, T0 + 3 * MIN))
        sup.api_watch([a], self.mem, T0 + 3 * MIN)
        a = self.lane('a', retry_loop(T0, T0 + 3 * MIN) + [msg('assistant', T0 + 4 * MIN)])
        sup.api_watch([a], self.mem, T0 + 4 * MIN)
        self.assertEqual(self.notified, [])
        self.assertEqual(self.probes, [])

    def test_a_finished_lane_is_not_watched(self):
        a = self.lane('a', retry_loop(T0, T0 + 9 * MIN))
        a[1]['status'] = 'finished'
        sup.api_watch([a], self.mem, T0 + 9 * MIN)
        self.assertEqual(self.notified, [])

    def test_the_hook_records_the_agents_path_without_credentials(self):
        from nightlane import core
        with open(os.path.join(self.state, 'L.json'), 'w') as f:
            json.dump({'status': 'running', 'goal': '/r/NIGHTLANE-a.md'}, f)
        with mock.patch.dict(os.environ, {'HTTPS_PROXY': 'http://u:pw@127.0.0.1:18080'}):
            core.heartbeat('L', {'session_id': 'sid'})
        st = core.load('L')
        self.assertEqual(st['net']['proxy'], 'http://127.0.0.1:18080')
        self.assertNotIn('pw', json.dumps(st['net']))


if __name__ == '__main__':
    unittest.main()
