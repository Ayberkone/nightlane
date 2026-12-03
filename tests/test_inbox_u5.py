"""fix-inbox U5 (W129): the page answers questions and approves / skips suggestions itself.

POST /answer, /suggest/approve, /suggest/skip — only on a loopback server, only with the per-page write token (constant
time compare), a loopback Host (no DNS rebinding) and an Origin equal to the page's own (no CSRF). JSON in, JSON out;
the page then reloads its data without a page reload. A LAN / tailnet server stays read-only: 405 as before, and its
cards say "answer on the Mac".
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, http.client, json, os, re, shutil, sys, tempfile, threading, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from _fsutil import _r, _w  # noqa: E402

from nightlane import ask, dashboard_page, dashboard_data, dashboard_serve as ds  # noqa: E402
from nightlane import core as ap  # noqa: E402

AT = dt.datetime(2026, 12, 2, 11, 30)
ENV = {'NIGHTLANE_CONFIG': '/dev/null', 'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_DRY_SPAWN': '1',
       'NIGHTLANE_SUP_NO_DAEMON': '1', 'NIGHTLANE_DASHBOARD_TOKEN': '', 'NIGHTLANE_LANG': 'en'}


class Served(unittest.TestCase):
    host = '127.0.0.1'
    token = ''

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        for p in (mock.patch.dict(os.environ, dict(ENV, NIGHTLANE_STATE_DIR=self.state)),
                  mock.patch.object(ap, 'STATE_DIR', self.state), mock.patch.object(ap, 'keep_awake', lambda st: None)):
            p.start()
            self.addCleanup(p.stop)
        for k in ('NIGHTLANE_LANE', 'NIGHTLANE_SPAWN'):
            os.environ.pop(k, None)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-demo.md')
        _w(self.goal, '# demo\n\n## Units\n\n- [ ] U1 first\n')
        self.progress = os.path.join(self.tmp, 'NIGHTLANE-demo-PROGRESS.md')
        _w(self.progress, '# progress\n')
        ap.save({'status': 'running', 'goal': self.goal, 'progress': self.progress, 'cycle': 2, 'max_cycles': 9,
                 'deadline': '2026-12-02T19:00:00', 'backend': 'headless'}, 'LANE-A')
        self.qid = ask.ask('Blue or green?', ['blue', 'green'], 2, lane='LANE-A', at=AT)
        self.srv = ds.make_server(self.host, 0, self.token, self.state, quiet=True)
        self.port = self.srv.server_address[1]
        t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(self._stop, t)

    def _stop(self, t):
        self.srv.shutdown()
        self.srv.server_close()
        t.join(5)

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=20)
        try:
            data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
            c.request(method, path, body=data, headers=headers or {})
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            c.close()

    def origin(self):
        return f'http://127.0.0.1:{self.port}'

    def good(self, **extra):
        h = {'Host': f'127.0.0.1:{self.port}', 'Origin': self.origin(), 'Content-Type': 'application/json',
             'X-Nightlane-Token': self.srv.write_token}
        h.update(extra)
        return {k: v for k, v in h.items() if v is not None}

    def post(self, path, body, **extra):
        st, h, raw = self.req('POST', path, body, self.good(**extra))
        return st, (json.loads(raw) if h.get('Content-Type', '').startswith('application/json') else raw)

    def q(self):
        return next(q for q in ap.load('LANE-A')['questions'] if q['id'] == self.qid)


class Writes(Served):
    def test_answer_by_option_number(self):
        st, js = self.post('/answer', {'id': self.qid, 'text': '2'})
        self.assertEqual(st, 200, js)
        self.assertTrue(js['ok'])
        self.assertEqual(js['id'], self.qid)
        self.assertEqual(js['answer'], 'green')
        self.assertEqual(js['how'], 'queued')  # a headless running lane: written to its progress file
        self.assertEqual(self.q()['answer'], 'green')
        self.assertIn(f'Owner answered {self.qid} (Blue or green?): green', _r(self.progress))
        self.assertTrue(js['message'])

    def test_answer_free_text_and_twice(self):
        st, js = self.post('/answer', {'id': self.qid, 'text': 'teal, <b>not</b> blue'})
        self.assertEqual(st, 200, js)
        self.assertEqual(self.q()['answer'], 'teal, <b>not</b> blue')
        st, js = self.post('/answer', {'id': self.qid, 'text': 'blue'})
        self.assertEqual(st, 409)
        self.assertFalse(js['ok'])
        self.assertIn(self.qid, js['error'])

    def test_bad_answers_are_400(self):
        for body in ({'id': 'q999', 'text': 'x'}, {'id': self.qid, 'text': '  '}, {'id': self.qid, 'text': '7'},
                     {'id': self.qid}, {'text': 'x'}, ['not', 'an', 'object'], {'id': 5, 'text': 'x'}):
            st, js = self.post('/answer', body)
            self.assertEqual(st, 400, body)
            self.assertFalse(js['ok'])
            self.assertTrue(js['error'])
        self.assertNotIn('answered', self.q())

    def test_bad_bodies(self):
        st = self.req('POST', '/answer', b'{not json', self.good())[0]
        self.assertEqual(st, 400)
        st = self.req('POST', '/answer', b'id=q1&text=2', self.good(**{'Content-Type': 'application/x-www-form-urlencoded'}))[0]
        self.assertEqual(st, 415)  # a plain HTML form (the classic CSRF shape) is not accepted
        st = self.req('POST', '/answer', b'{"id":"' + b'x' * 70000 + b'"}', self.good())[0]
        self.assertEqual(st, 413)
        self.assertNotIn('answered', self.q())

    def test_suggest_skip_and_approve(self):
        sid = ask.suggest('Land fix-inbox now', cmd='nightlane status', project=self.tmp, at=AT)
        st, js = self.post('/suggest/skip', {'id': sid})
        self.assertEqual(st, 200, js)
        self.assertEqual(js['how'], 'skipped')
        self.assertEqual(ask.suggestions(all_=True)[0]['status'], 'skipped')
        st, js = self.post('/suggest/skip', {'id': sid})
        self.assertEqual(st, 409)
        sid2 = ask.suggest('Start fix-docs', cmd='nightlane status', project=self.tmp, at=AT)
        with mock.patch.object(ask, 'decide', return_value=({'id': sid2, 'status': 'approved'}, 'ran')) as d:
            st, js = self.post('/suggest/approve', {'id': sid2})
        self.assertEqual(st, 200, js)
        self.assertEqual(js['how'], 'ran')
        self.assertEqual(d.call_args[0][:2], (sid2, True))
        with mock.patch.object(ask, 'decide', side_effect=ValueError('no manager tab')):
            st, js = self.post('/suggest/approve', {'id': sid2})
        self.assertEqual(st, 400)
        self.assertEqual(js['error'], 'no manager tab')

    def test_an_unexpected_error_is_500_and_the_server_lives(self):
        with mock.patch.object(ask, 'answer', side_effect=RuntimeError('boom')), \
                mock.patch('sys.stderr', new_callable=lambda: open(os.devnull, 'w')) as err:
            st, js = self.post('/answer', {'id': self.qid, 'text': '1'})
            err.close()
        self.assertEqual(st, 500)
        self.assertFalse(js['ok'])
        self.assertNotIn('boom', js['error'])
        self.assertEqual(self.req('GET', '/')[0], 200)


class Guards(Served):
    def assertRefused(self, status, path='/answer', body=None, **hdr):
        st, _ = self.post(path, body or {'id': self.qid, 'text': '1'}, **hdr)
        self.assertEqual(st, status, hdr)
        self.assertNotIn('answered', self.q())

    def test_token_is_required_and_compared_in_constant_time(self):
        self.assertRefused(403, **{'X-Nightlane-Token': None})
        self.assertRefused(403, **{'X-Nightlane-Token': ''})
        self.assertRefused(403, **{'X-Nightlane-Token': self.srv.write_token[:-1] + '!'})
        with mock.patch.object(ds.hmac, 'compare_digest', wraps=ds.hmac.compare_digest) as cd:
            self.post('/answer', {'id': 'q999', 'text': '1'})
        self.assertTrue(cd.called)

    def test_origin_must_be_the_page_itself(self):
        self.assertRefused(403, Origin=None)
        self.assertRefused(403, Origin='null')
        self.assertRefused(403, Origin='http://evil.example')
        self.assertRefused(403, Origin=f'http://127.0.0.1:{self.port + 1}')
        self.assertRefused(403, Origin=f'https://127.0.0.1:{self.port}')
        self.assertRefused(403, **{'Sec-Fetch-Site': 'cross-site'})

    def test_host_must_be_loopback(self):
        self.assertRefused(403, Host=f'evil.example:{self.port}', Origin=f'http://evil.example:{self.port}')

    def test_only_the_write_routes_take_post(self):
        for p in ('/', '/status.json', '/nope', '/answer/x'):
            st, h, _ = self.req('POST', p, b'{}', self.good())
            self.assertEqual(st, 405, p)
            self.assertEqual(h['Allow'], 'GET, HEAD')
        for m in ('PUT', 'DELETE', 'PATCH'):
            self.assertEqual(self.req(m, '/answer', b'{}', self.good())[0], 405, m)
        self.assertEqual(self.req('GET', '/answer')[0], 404)

    def test_write_token_is_per_server_and_long(self):
        other = ds.make_server('127.0.0.1', 0, '', self.state, quiet=True)
        try:
            self.assertGreaterEqual(len(self.srv.write_token), 24)
            self.assertNotEqual(other.write_token, self.srv.write_token)
        finally:
            other.server_close()


class Page(Served):
    def test_page_carries_the_token_and_write_mode(self):
        _, _, body = self.req('GET', '/')
        html = body.decode()
        self.assertIn('data-mode="write"', html)
        self.assertIn(f'<meta name="nl-write" content="{self.srv.write_token}">', html)
        self.assertIn(f'data-q="{self.qid}"', html)
        for path in ('/status.json', '/status.js'):
            self.assertNotIn(self.srv.write_token, self.req('GET', path)[2].decode(), path)

    def test_js_posts_and_reloads(self):
        js = dashboard_page.APP_JS
        for s in ('fetch(', '"X-Nightlane-Token"', '"answer"', '"suggest/"', 'load()', 'credentials:"same-origin"'):
            self.assertIn(s, js)
        self.assertNotRegex(js, r'innerHTML\s*=\s*(r|j|res|js)\.(message|error)')  # replies are shown as text

    def test_static_page_still_copies(self):
        html = dashboard_page.page(dashboard_data.build(self.state))
        self.assertIn('data-mode=""', html)
        self.assertNotIn('<meta name="nl-write"', html)
        self.assertIn('this page is the offline copy, so it cannot send', html)

    def test_cards_have_the_read_only_line(self):
        sid = ask.suggest('Land it', project=self.tmp, at=AT)
        html = self.req('GET', '/')[2].decode()
        self.assertEqual(html.count('class="ro"'), 2, sid)  # one on the question, one on the suggestion
        self.assertIn('Answer on the Mac', html)


class LanReadOnly(Served):
    host = '0.0.0.0'
    token = 'lan-tok-123'

    def auth(self):
        return {'Authorization': f'Bearer {self.token}'}

    def test_post_is_405_even_with_every_token(self):
        h = self.good(**self.auth())
        h['Host'] = f'127.0.0.1:{self.port}'
        st, hd, _ = self.req('POST', '/answer', json.dumps({'id': self.qid, 'text': '1'}).encode(), h)
        self.assertEqual(st, 405)
        self.assertEqual(hd['Allow'], 'GET, HEAD')
        self.assertNotIn('answered', self.q())

    def test_page_is_read_mode_without_a_write_token(self):
        html = self.req('GET', '/', None, self.auth())[2].decode()
        self.assertIn('data-mode="read"', html)
        self.assertNotIn('<meta name="nl-write"', html)
        self.assertNotIn(self.srv.write_token or 'x' * 40, html)
        self.assertIn('Answer on the Mac', html)
        self.assertIn('html[data-mode=read] .ro', dashboard_page.CSS)


class LoopbackWithAccessToken(Served):
    token = 'acc-tok-9'

    def test_post_needs_the_access_token_too(self):
        st, _ = self.post('/answer', {'id': self.qid, 'text': '1'})
        self.assertEqual(st, 401)
        self.assertNotIn('answered', self.q())
        st, js = self.post('/answer', {'id': self.qid, 'text': '1'}, Cookie=f'ap_token={self.token}')
        self.assertEqual(st, 200, js)
        self.assertEqual(self.q()['answer'], 'blue')


class I18n(unittest.TestCase):
    def test_en_and_tr(self):
        from nightlane import i18n
        for k in ('dash.inbox.on_the_mac', 'dash.inbox.sending', 'dash.inbox.sent', 'dash.inbox.failed'):
            self.assertNotEqual(i18n.t(k, 'en'), k)
            self.assertNotEqual(i18n.t(k, 'tr'), k)
            self.assertNotEqual(i18n.t(k, 'en'), i18n.t(k, 'tr'))


if __name__ == '__main__':
    unittest.main()
