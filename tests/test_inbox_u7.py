"""fix-inbox U7: the whole flow end to end, over real HTTP, in a temp state dir with the fake backend.

An agent asks (`nightlane ask`, the agent's path: NIGHTLANE_LANE) → one notify with the page's link → the served page
shows the question (escaped: agents' text is untrusted) with the write token → the page's POST /answer → an idle fake
agent gets "Owner answered …" typed; a finished lane gets the line in its progress file and is resumed. A suggestion is
approved / skipped from the page the same way. CHANGELOG names W126–W129.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import _changelog  # noqa: E402
import contextlib, datetime as dt, http.client, io, json, os, re, shutil, sys, tempfile, threading, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from _fsutil import _r, _w  # noqa: E402

from nightlane import ask, backends, dashboard_serve as ds  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

AT = dt.datetime(2026, 12, 2, 11, 30)
ENV = {'NIGHTLANE_CONFIG': '/dev/null', 'NIGHTLANE_DRY_SPAWN': '1', 'NIGHTLANE_SUP_NO_DAEMON': '1',
       'NIGHTLANE_DASHBOARD_TOKEN': '', 'NIGHTLANE_LANG': 'en'}
EVIL = 'Ship it? <img src=x onerror=alert(1)>'


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.notes = []
        for p in (mock.patch.dict(os.environ, dict(ENV, NIGHTLANE_STATE_DIR=self.state)),
                  mock.patch.object(ap, 'STATE_DIR', self.state), mock.patch.object(ap, 'keep_awake', lambda st: None),
                  mock.patch.object(ap, 'notify', lambda text, st=None, *a, **k: self.notes.append(text))):
            p.start()
            self.addCleanup(p.stop)
        for k in ('NIGHTLANE_LANE', 'NIGHTLANE_SPAWN', 'NIGHTLANE_CRASH_AT', 'NIGHTLANE_NO_NOTIFY'):
            os.environ.pop(k, None)
        self.fake = FakeBackend(ready={'LANE-A': 'idle', 'LANE-B': 'idle'},
                                agents={'LANE-A': 'agent', 'LANE-B': 'agent'}, tabs={'LANE-A', 'LANE-B'})
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.prog = {}
        for s, name in (('LANE-A', 'alpha'), ('LANE-B', 'beta')):
            goal = os.path.join(self.tmp, f'NIGHTLANE-{name}.md')
            _w(goal, f'# {name}\n\n## Units\n\n- [x] U1 first\n  - done: abc1234\n- [ ] U2 second\n')
            self.prog[s] = os.path.join(self.tmp, f'NIGHTLANE-{name}-PROGRESS.md')
            _w(self.prog[s], '# progress\n\n### cycle 1 — U1\n**Next:** U2\n')
            ap.save({'status': 'running', 'goal': goal, 'progress': self.prog[s], 'cycle': 2, 'max_cycles': 9,
                     'max_agents': 3, 'deadline': '2026-12-02T19:00:00', 'backend': 'fake',
                     'cycle_started': 100.0, 'ended_cycle_started': None}, s)
        self.srv = ds.make_server('127.0.0.1', 0, '', self.state, quiet=True)
        self.port = self.srv.server_address[1]
        th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(self._stop, th)

    def _stop(self, th):
        self.srv.shutdown()
        self.srv.server_close()
        th.join(5)

    # -- what the agent and the browser do
    def agent_asks(self, lane, *argv):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE': lane}), contextlib.redirect_stdout(out):
            rc = ask.cli(list(argv), at=AT)
        self.assertEqual(rc, 0)
        return out.getvalue().split()[0]

    def http(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=20)
        try:
            c.request(method, path, body=body, headers=headers or {})
            r = c.getresponse()
            return r.status, r.read().decode('utf-8')
        finally:
            c.close()

    def page(self):
        st, html = self.http('GET', '/', headers={'Host': f'127.0.0.1:{self.port}'})
        self.assertEqual(st, 200)
        return html

    def post(self, path, obj, html=None):
        """POST as the page's own JS does: its write token from the page's meta, same origin, JSON."""
        m = re.search(r'<meta name="nl-write" content="([^"]+)"', html or self.page())
        self.assertTrue(m, 'the served loopback page carries its write token')
        st, raw = self.http('POST', path, json.dumps(obj).encode(), {
            'Host': f'127.0.0.1:{self.port}', 'Origin': f'http://127.0.0.1:{self.port}',
            'Sec-Fetch-Site': 'same-origin', 'Content-Type': 'application/json', 'X-Nightlane-Token': m.group(1)})
        return st, json.loads(raw)

    def pastes(self):
        return [c[2] for c in self.fake.sent() if c[0] == 'paste']

    def model(self):
        st, raw = self.http('GET', '/status.json', headers={'Host': f'127.0.0.1:{self.port}'})
        self.assertEqual(st, 200)
        return raw

    # -- the flow
    def test_ask_notifies_once_and_the_page_shows_it_escaped(self):
        qid = self.agent_asks('LANE-A', EVIL, '--option', 'yes', '--option', 'not yet', '--recommend', '1')
        self.assertEqual(len(self.notes), 1)
        self.assertIn(qid, self.notes[0])
        self.assertIn('nightlane inbox', self.notes[0])  # no page running for this state dir → how to open it
        self.assertEqual(self.agent_asks('LANE-A', EVIL, '--option', 'yes', '--option', 'not yet'), qid)
        self.assertEqual(len(self.notes), 1)  # the same question again: same id, no second message
        html = self.page()
        self.assertIn('data-mode="write"', html)
        self.assertNotIn('<img src=x', html)
        self.assertIn('&lt;img src=x onerror=alert(1)&gt;', html)
        self.assertIn(qid, html)

    def test_page_answer_is_typed_into_the_idle_agent(self):
        qid = self.agent_asks('LANE-A', 'Blue or green?', '--option', 'blue', '--option', 'green', '--recommend', '2')
        html = self.page()
        self.assertIn('Blue or green?', html)
        st, js = self.post('/answer', {'id': qid, 'text': '2'}, html)
        self.assertEqual(st, 200, js)
        self.assertEqual(js['how'], 'typed')
        self.assertEqual(self.pastes(), [f'Owner answered {qid} (Blue or green?): green'])
        self.assertIn(f'data-q="{qid}"', html)
        self.assertNotIn(f'data-q="{qid}"', self.page())  # its card is gone on the next load (the log keeps it)
        st, js = self.post('/answer', {'id': qid, 'text': '1'})
        self.assertEqual(st, 409)  # a second click (or another tab) cannot answer twice
        self.assertEqual(len(self.pastes()), 1)

    def test_a_busy_agent_gets_it_with_its_next_cycle(self):
        self.fake.ready['LANE-A'] = 'busy'
        qid = self.agent_asks('LANE-A', 'Which port?')
        st, js = self.post('/answer', {'id': qid, 'text': 'use 8123'})
        self.assertEqual((st, js['how']), (200, 'queued'))
        self.assertEqual(self.pastes(), [])
        self.assertEqual([p['id'] for p in ap.load('LANE-A')['answers_pending']], [qid])

    def test_a_shell_tab_never_gets_typed_into(self):
        self.fake.agents['LANE-A'] = 'shell'
        qid = self.agent_asks('LANE-A', 'Which port?')
        st, js = self.post('/answer', {'id': qid, 'text': '8123'})
        self.assertEqual(st, 200, js)
        self.assertEqual(self.pastes(), [])

    def test_finished_lane_gets_the_progress_line_and_is_resumed(self):
        qid = self.agent_asks('LANE-B', 'Keep the old flag?', '--option', 'keep', '--option', 'drop')
        st0 = ap.load('LANE-B')
        st0.update(status='finished', finished_reason='needs you: U2', finished_at='2026-12-02T11:40:00',
                   summary_at=1.0)
        ap.save(st0, 'LANE-B')
        self.assertIn('Keep the old flag?', self.page())  # an open question keeps a finished lane on the page
        with mock.patch.object(ap, 'spawn_next_cycle') as spawn:
            st, js = self.post('/answer', {'id': qid, 'text': '2'})
        self.assertEqual(st, 200, js)
        self.assertIn(f'Owner answered {qid} (Keep the old flag?): drop', _r(self.prog['LANE-B']))
        spawn.assert_called_once()
        self.assertEqual(ap.load('LANE-B')['status'], 'running')
        self.assertEqual(self.pastes(), [])

    def test_suggestions_are_approved_and_skipped_from_the_page(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ask.suggest_cli(['Land alpha', '--cmd', 'nightlane status', '--project', self.tmp],
                                             at=AT), 0)
            self.assertEqual(ask.suggest_cli(['Start a docs lane', '--cmd', 'nightlane status'], at=AT), 0)
        a, b = [x['id'] for x in ask.suggestions()]
        html = self.page()
        self.assertIn('Land alpha', html)
        ran = []
        with mock.patch.object(ask, '_run_cmd', lambda argv: ran.append(argv) or (0, 'ok')):
            st, js = self.post('/suggest/approve', {'id': a}, html)
            self.assertEqual((st, js['how']), (200, 'ran'), js)
            st, js = self.post('/suggest/skip', {'id': b})
            self.assertEqual((st, js['how']), (200, 'skipped'), js)
            st, js = self.post('/suggest/approve', {'id': a})
            self.assertEqual(st, 409)  # decided already: never runs twice
        self.assertEqual(len(ran), 1)
        self.assertEqual(ran[0][-1], 'status')
        self.assertIn(f'data-key="{a}"', html)
        later = self.page()
        self.assertNotIn(f'data-key="{a}"', later)
        self.assertNotIn(f'data-key="{b}"', later)

    def test_a_foreign_origin_cannot_answer(self):
        qid = self.agent_asks('LANE-A', 'Which port?')
        m = re.search(r'<meta name="nl-write" content="([^"]+)"', self.page())
        st, _ = self.http('POST', '/answer', json.dumps({'id': qid, 'text': '1'}).encode(), {
            'Host': f'127.0.0.1:{self.port}', 'Origin': 'http://evil.example', 'Content-Type': 'application/json',
            'X-Nightlane-Token': m.group(1)})
        self.assertEqual(st, 403)
        self.assertTrue(ask.is_open(next(q for q in ap.load('LANE-A')['questions'] if q['id'] == qid)))


class FoundInReview(unittest.TestCase):
    """What the U7 click-through found, pinned."""
    def test_a_done_lane_that_ticked_nothing_new_says_done_of_total(self):
        from nightlane import dashboard_page as dp
        lane = {'surface': 'C', 'goal_name': 'gamma', 'status': 'finished', 'run_units': [],
                'units': {'done': 5, 'total': 5}, 'finished_at': '2026-12-02T11:00:00'}
        h = dp.done_row(lane, 1796210000)
        self.assertIn('5/5 units', h)
        self.assertNotIn('0 units', h)

    def test_a_refusal_reads_as_a_sentence(self):
        from nightlane import dashboard_page as dp
        self.assertIn('m.charAt(0).toUpperCase()', _r(dp.__file__))

    def test_type_closes_its_devnull(self):
        import warnings
        with warnings.catch_warnings(record=True) as w, mock.patch.object(ap, 'type_cmd', lambda argv: 0), \
                mock.patch.object(ap, 'backend', lambda st: mock.Mock(name='fake')):
            warnings.simplefilter('always')
            ask._type({}, 'S', 'x')
            import gc
            gc.collect()
        self.assertFalse([x for x in w if issubclass(x.category, ResourceWarning)])


class Changelog(unittest.TestCase):
    def test_names_w126_to_w129(self):
        text = _r(os.path.join(ROOT, 'CHANGELOG.md'))
        for w in ('W126', 'W127', 'W128', 'W129', 'nightlane ask', 'nightlane answer', 'nightlane suggest'):
            self.assertTrue(_changelog.has(text, w), w)
        self.assertTrue(_changelog.has(text, 'nightlane inbox'))


if __name__ == '__main__':
    unittest.main()
