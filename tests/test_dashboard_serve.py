"""`nightlane dashboard --serve` — a real local HTTP server, read-only, token off loopback."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, http.client, json, os, queue, shutil, socket, subprocess, sys, tempfile, threading, time, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from nightlane import cli, dashboard_serve as ds  # noqa: E402

ENV = {'NIGHTLANE_CONFIG': '/dev/null', 'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_DRY_SPAWN': '1',
       'NIGHTLANE_SUP_NO_DAEMON': '1', 'NIGHTLANE_DASHBOARD_TOKEN': ''}


def iso(t):
    return dt.datetime.fromtimestamp(t).isoformat(timespec='seconds')


class Base(unittest.TestCase):
    token = ''

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        p = mock.patch.dict(os.environ, dict(ENV, NIGHTLANE_STATE_DIR=self.state))
        p.start()
        self.addCleanup(p.stop)
        self.lane('night-lane')
        self.srv = ds.make_server('127.0.0.1', 0, self.token, self.state, quiet=True)
        self.port = self.srv.server_address[1]
        t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(self._stop, t)

    def _stop(self, t):
        self.srv.shutdown()
        self.srv.server_close()
        t.join(5)

    def lane(self, name):
        goal = os.path.join(self.tmp, f'{name}.md')
        with open(goal, 'w') as f:
            f.write('# g\n\n- [ ] U1 do it\n  - verify: `true`\n')
        now = time.time()
        st = {'status': 'running', 'goal': goal, 'progress': goal + '.progress', 'cycle': 3, 'max_cycles': 20,
              'started': iso(now - 3600), 'deadline': iso(now + 3600), 'surface': name, 'backend': 'headless',
              'heartbeat': int(now)}
        with open(os.path.join(self.state, f'{name}.json'), 'w') as f:
            json.dump(st, f)

    def req(self, method, path, headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            c.request(method, path, headers=headers or {})
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            c.close()


class LoopbackNoToken(Base):
    def test_page_is_rendered_fresh_per_request(self):
        st, h, body = self.req('GET', '/')
        self.assertEqual(st, 200)
        self.assertTrue(h['Content-Type'].startswith('text/html'))
        self.assertIn(b'<!doctype html>', body)
        self.assertIn(b'night-lane', body)
        self.assertNotIn(b'second-lane', body)
        self.lane('second-lane')  # no writer loop: the next request sees the new lane
        self.assertIn(b'second-lane', self.req('GET', '/index.html')[2])

    def test_status_js_and_json(self):
        st, h, body = self.req('GET', '/status.js?t=123')
        self.assertEqual(st, 200)
        self.assertTrue(h['Content-Type'].startswith('application/javascript'))
        self.assertTrue(body.startswith(b'window.__AP='))
        self.assertIn(b'window.__APV=', body)
        st, h, body = self.req('GET', '/status.json')
        self.assertEqual(st, 200)
        model = json.loads(body)
        self.assertEqual(len(model['lanes']), 1)
        self.assertIn('night-lane', json.dumps(model['lanes'][0]))

    def test_security_headers(self):
        _, h, _ = self.req('GET', '/')
        self.assertEqual(h['Cache-Control'], 'no-store')
        self.assertEqual(h['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(h['Referrer-Policy'], 'no-referrer')
        self.assertEqual(h['X-Frame-Options'], 'DENY')

    def test_head_has_no_body(self):
        st, h, body = self.req('HEAD', '/')
        self.assertEqual(st, 200)
        self.assertEqual(body, b'')
        self.assertGreater(int(h['Content-Length']), 1000)

    def test_read_only(self):
        # On loopback, POST /answer and /suggest/* exist now — but only with the page's write
        # token and its own Origin (tests/test_inbox_page_writes.py); everything else stays 405 and nothing here writes.
        before = sorted(os.listdir(self.state))
        for m in ('POST', 'PUT', 'DELETE', 'PATCH', 'OPTIONS'):
            st, h, _ = self.req(m, '/status.json')
            self.assertEqual(st, 405, m)
            self.assertEqual(h['Allow'], 'GET, HEAD')
        for p in ('/answer', '/suggest/approve', '/suggest/skip'):  # no write token, no Origin → refused
            self.assertEqual(self.req('POST', p)[0], 403, p)
        self.assertEqual(sorted(os.listdir(self.state)), before)

    def test_unknown_path_and_traversal(self):
        for p in ('/nope', '/../state/night-lane.json', '/night-lane.json', '/status.json/x'):
            self.assertEqual(self.req('GET', p)[0], 404, p)

    def test_dns_rebinding_guard(self):
        self.assertEqual(self.req('GET', '/', {'Host': 'evil.example:8765'})[0], 403)
        for host in ('localhost:1', '127.0.0.1', '[::1]:8765'):
            self.assertEqual(self.req('GET', '/', {'Host': host})[0], 200, host)

    def test_broken_state_file_does_not_kill_the_server(self):
        with open(os.path.join(self.state, 'bad.json'), 'w') as f:
            f.write('{not json')
        self.assertEqual(self.req('GET', '/')[0], 200)
        with mock.patch.object(ds, 'render', side_effect=RuntimeError('boom')), \
                mock.patch('sys.stderr', new_callable=lambda: open(os.devnull, 'w')) as err:
            self.assertEqual(self.req('GET', '/')[0], 500)
            err.close()
        self.assertEqual(self.req('GET', '/')[0], 200)


class WithToken(Base):
    token = 'tok-SeCrEt_123'

    def test_missing_or_wrong_token_is_401(self):
        for path, hdr in (('/', {}), ('/status.json', {}), ('/?token=nope', {}),
                          ('/', {'Cookie': 'ap_token=nope'}), ('/', {'Authorization': 'Bearer nope'})):
            st, h, body = self.req('GET', path, hdr)
            self.assertEqual(st, 401, (path, hdr))
            self.assertEqual(h['WWW-Authenticate'], 'Bearer')
            self.assertNotIn(b'night-lane', body)
            self.assertNotIn(self.token.encode(), body)

    def test_query_token_becomes_cookie_and_clean_redirect(self):
        st, h, body = self.req('GET', f'/?token={self.token}')
        self.assertEqual(st, 303)
        self.assertEqual(h['Location'], '/')
        self.assertIn(f'ap_token={self.token}', h['Set-Cookie'])
        for attr in ('HttpOnly', 'SameSite=Strict', 'Path=/'):
            self.assertIn(attr, h['Set-Cookie'])
        st, _, body = self.req('GET', '/', {'Cookie': f'ap_token={self.token}'})
        self.assertEqual(st, 200)
        self.assertIn(b'night-lane', body)
        # the page's own poll (relative status.js) rides on the cookie
        self.assertEqual(self.req('GET', '/status.js?t=1', {'Cookie': f'ap_token={self.token}'})[0], 200)

    def test_redirect_keeps_other_query_params(self):
        _, h, _ = self.req('GET', f'/status.json?a=1&token={self.token}')
        self.assertEqual(h['Location'], '/status.json?a=1')

    def test_bearer(self):
        st, _, body = self.req('GET', '/status.json', {'Authorization': f'Bearer {self.token}'})
        self.assertEqual(st, 200)
        self.assertEqual(len(json.loads(body)['lanes']), 1)

    def test_garbage_cookie(self):
        self.assertEqual(self.req('GET', '/', {'Cookie': '"; =;;\x7f'})[0], 401)

    def test_token_still_read_only(self):
        self.assertEqual(self.req('POST', f'/?token={self.token}')[0], 405)
        # U5: the access token alone is not enough to write — the write token + Origin are needed too
        self.assertEqual(self.req('POST', '/answer', {'Authorization': f'Bearer {self.token}'})[0], 403)


class Helpers(unittest.TestCase):
    def test_is_loopback(self):
        for h in ('127.0.0.1', '127.8.9.1', '::1', '[::1]', 'localhost', 'LOCALHOST'):
            self.assertTrue(ds.is_loopback(h), h)
        for h in ('0.0.0.0', '::', '', '192.168.1.5', '100.64.0.1', 'example.com', 'localhost.evil.com'):
            self.assertFalse(ds.is_loopback(h), h)

    def test_host_name(self):
        self.assertEqual(ds._host_name('127.0.0.1:8765'), '127.0.0.1')
        self.assertEqual(ds._host_name('[::1]:8765'), '::1')
        self.assertEqual(ds._host_name('localhost'), 'localhost')
        self.assertEqual(ds._host_name(None), '')

    def test_non_loopback_needs_a_token(self):
        with self.assertRaises(ValueError):
            ds.make_server('0.0.0.0', 0, '')

    def test_non_loopback_with_token_binds(self):
        srv = ds.make_server('0.0.0.0', 0, 'x', quiet=True)
        try:
            self.assertGreater(srv.server_address[1], 0)
        finally:
            srv.server_close()

    def test_urls(self):
        self.assertEqual(ds.urls('127.0.0.1', 9, ''), ['http://127.0.0.1:9/'])
        self.assertEqual(ds.urls('::1', 9, 'a b'), ['http://[::1]:9/?token=a%20b'])
        self.assertTrue(all(u.endswith(':9/?token=t') for u in ds.urls('0.0.0.0', 9, 't')))
        with mock.patch.object(ds.socket, 'getaddrinfo', side_effect=AssertionError('no DNS on bind-all')):
            self.assertTrue(ds.urls('0.0.0.0', 9, 't'))
        ip = ds.lan_ip()
        self.assertTrue(ip is None or not ip.startswith('127.'))


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = dict(os.environ, **ENV, HOME=self.tmp, NIGHTLANE_STATE_DIR=os.path.join(self.tmp, 's'),
                        PYTHONPATH=ROOT)

    def serve(self, *args, want=2, until=''):
        p = subprocess.Popen([sys.executable, '-m', 'nightlane', 'dashboard', '--serve', '--port', '0', '--quiet', *args],
                             env=self.env, cwd=self.tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def stop():
            p.terminate()
            p.wait(10)
            p.stdout.close()
            p.stderr.close()
        self.addCleanup(stop)
        q = queue.Queue()
        threading.Thread(target=lambda: [q.put(l.strip()) for l in iter(p.stdout.readline, '')], daemon=True).start()
        lines = []
        while len(lines) < want or (until and not any(until in l for l in lines)):
            try:
                lines.append(q.get(timeout=20))
            except queue.Empty:
                break
        self.assertGreaterEqual(len(lines), want, lines)
        return p, lines

    def get(self, url, headers=None):
        u = url.split('://', 1)[1]
        hostport, path = u.split('/', 1)
        host, port = hostport.rsplit(':', 1)
        c = http.client.HTTPConnection(host.strip('[]'), int(port), timeout=10)
        try:
            c.request('GET', '/' + path, headers=headers or {})
            r = c.getresponse()
            r.read()
            return r.status, dict(r.getheaders())
        finally:
            c.close()

    def test_loopback_cli(self):
        _, lines = self.serve()
        self.assertIn('serving answers and approvals from this Mac only on 127.0.0.1:', lines[0])  # U5
        self.assertRegex(lines[1], r'^http://127\.0\.0\.1:\d+/$')
        self.assertEqual(self.get(lines[1])[0], 200)

    def test_explicit_token_cli(self):
        _, lines = self.serve('--token', 'abc123')
        self.assertTrue(lines[1].endswith('/?token=abc123'))
        st, h = self.get(lines[1])
        self.assertEqual(st, 303)
        self.assertEqual(self.get(lines[1].split('?')[0])[0], 401)

    def test_non_loopback_generates_a_token(self):
        _, lines = self.serve('--host', '0.0.0.0', until='token generated')
        self.assertIn('serving read-only on 0.0.0.0:', lines[0])
        allout = '\n'.join(lines)
        self.assertIn('token generated for this run', allout)
        url = next(l.strip() for l in allout.splitlines() if '?token=' in l)
        port = url.split('?')[0].rsplit(':', 1)[1].rstrip('/')
        tok = url.split('?token=')[1]
        self.assertGreaterEqual(len(tok), 24)
        local = f'http://127.0.0.1:{port}/'
        self.assertEqual(self.get(local)[0], 401)
        self.assertEqual(self.get(local + '?token=' + tok)[0], 303)

    def test_env_token(self):
        self.env['NIGHTLANE_DASHBOARD_TOKEN'] = 'from-env'
        _, lines = self.serve()
        self.assertTrue(lines[1].endswith('?token=from-env'))

    def test_bad_port(self):
        r = subprocess.run([sys.executable, '-m', 'nightlane', 'dashboard', '--serve', '--port', '70000'],
                           env=self.env, cwd=self.tmp, capture_output=True, text=True, timeout=_fsutil.scaled(30))
        self.assertEqual(r.returncode, 2)
        self.assertIn('--port must be 0-65535', r.stderr)
        with socket.socket() as busy:  # a port already taken → a clear error, rc 2
            busy.bind(('127.0.0.1', 0))
            busy.listen(1)
            r = subprocess.run([sys.executable, '-m', 'nightlane', 'dashboard', '--serve', '--port',
                                str(busy.getsockname()[1])], env=self.env, cwd=self.tmp, capture_output=True,
                               text=True, timeout=_fsutil.scaled(30))
        self.assertEqual(r.returncode, 2)
        self.assertIn('cannot serve', r.stderr)

    def test_help_and_docs(self):
        self.assertIn('dashboard --serve', cli.USAGE)
        with open(os.path.join(ROOT, 'docs', 'reference', 'dashboard.md')) as f:
            d = f.read()
        for s in ('--serve', 'HttpOnly', 'Tailscale', '405', 'NIGHTLANE_DASHBOARD_TOKEN'):
            self.assertIn(s, d)
        with open(os.path.join(ROOT, 'docs', 'reference', 'configuration.md')) as f:
            self.assertIn('NIGHTLANE_DASHBOARD_TOKEN', f.read())

    def test_static_dashboard_unchanged(self):
        r = subprocess.run([sys.executable, '-m', 'nightlane', 'dashboard'], env=dict(
            self.env, NIGHTLANE_DASHBOARD_DIR=os.path.join(self.tmp, 'd')), cwd=self.tmp, capture_output=True,
            text=True, timeout=_fsutil.scaled(60))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.strip().endswith('index.html'))


if __name__ == '__main__':
    unittest.main()
