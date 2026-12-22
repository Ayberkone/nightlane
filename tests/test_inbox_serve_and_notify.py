"""`nightlane inbox` serves the page on loopback once and opens it; a new question sends one message with
the page's link (at most one per lane per 5 minutes); doctor shows the link while the page runs."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, datetime as dt, io, json, os, shutil, signal, sys, tempfile, threading, time, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from _fsutil import _r, _w  # noqa: E402

from nightlane import ask, cli, doctor, i18n, dashboard_serve as ds  # noqa: E402
from nightlane import core as ap  # noqa: E402

AT = dt.datetime(2026, 12, 2, 11, 30)
ENV = {'NIGHTLANE_CONFIG': '/dev/null', 'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_DRY_SPAWN': '1',
       'NIGHTLANE_DASHBOARD_TOKEN': '', 'NIGHTLANE_LANG': 'en'}


class State(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.sent = []
        for p in (mock.patch.dict(os.environ, dict(ENV, NIGHTLANE_STATE_DIR=self.state)),
                  mock.patch.object(ap, 'STATE_DIR', self.state),
                  mock.patch.object(ap, 'notify', lambda text, st=None, **kw: self.sent.append(text))):
            p.start()
            self.addCleanup(p.stop)
        for k in ('NIGHTLANE_LANE', 'NIGHTLANE_SPAWN'):
            os.environ.pop(k, None)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-demo.md')
        _w(self.goal, '# demo\n\n## Units\n\n- [ ] U1 first\n')
        for lane in ('LANE-A', 'LANE-B'):
            ap.save({'status': 'running', 'goal': self.goal, 'cycle': 1, 'deadline': '2026-12-02T19:00:00'}, lane)

    def call(self, fn, *a, **kw):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = fn(*a, **kw)
        return rc, out.getvalue(), err.getvalue()


class Record(State):
    def test_record_running_and_forget(self):
        info = ds.record('127.0.0.1', 8765, pid=4242, at=AT)
        self.assertEqual(info['url'], 'http://127.0.0.1:8765/')
        self.assertEqual(os.stat(ds.server_file()).st_mode & 0o777, 0o600)  # the URL may carry the access token
        self.assertEqual(ds.running(probe=lambda i: True, alive=lambda p: True)['pid'], 4242)
        self.assertIsNone(ds.running(probe=lambda i: True, alive=lambda p: False))  # the process is gone
        self.assertIsNone(ds.running(probe=lambda i: False, alive=lambda p: True))  # the pid is something else now
        ds.forget(pid=1)  # not ours: kept
        self.assertTrue(os.path.exists(ds.server_file()))
        ds.forget(pid=4242)
        self.assertFalse(os.path.exists(ds.server_file()))
        self.assertIsNone(ds.running(probe=lambda i: True, alive=lambda p: True))

    def test_a_token_rides_in_the_link(self):
        self.assertEqual(ds.record('127.0.0.1', 9000, token='t k')['url'], 'http://127.0.0.1:9000/?token=t%20k')

    def test_a_real_server_is_found_by_its_probe(self):
        srv = ds.make_server('127.0.0.1', 0, '', self.state, quiet=True)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close(), t.join(5)))
        ds.record('127.0.0.1', srv.server_address[1])
        self.assertEqual(ds.inbox_url(), f'http://127.0.0.1:{srv.server_address[1]}/')


class Inbox(State):
    def run_inbox(self, argv, running_pid=None, start_records=True):
        opened, started = [], []
        if running_pid:
            ds.record('127.0.0.1', 8765, pid=running_pid)

        def starter(port):
            started.append(port)
            if start_records:
                ds.record('127.0.0.1', port or 50123, pid=777)
            return 777
        clock = iter(range(0, 1000))
        rc, out, err = self.call(ds.inbox_cli, argv, opener=opened.append, starter=starter, probe=lambda i: True,
                                 alive=lambda p: True, sleep=lambda s: None, clock=lambda: next(clock))
        return rc, out, err, opened, started

    def test_starts_once_and_opens(self):
        with mock.patch.object(ds, '_port_free', lambda p: True):
            rc, out, _, opened, started = self.run_inbox([])
        self.assertEqual((rc, started, opened), (0, [8765], ['http://127.0.0.1:8765/']))
        self.assertIn('http://127.0.0.1:8765/', out)
        self.assertIn('pid 777', out)

    def test_already_running_just_opens(self):
        rc, out, _, opened, started = self.run_inbox([], running_pid=555)
        self.assertEqual((rc, started, opened), (0, [], ['http://127.0.0.1:8765/']))
        self.assertIn('already running', out)

    def test_a_taken_port_falls_back_to_any_free_one(self):
        with mock.patch.object(ds, '_port_free', lambda p: False):
            rc, _, _, opened, started = self.run_inbox([])
        self.assertEqual((rc, started, opened), (0, [0], ['http://127.0.0.1:50123/']))

    def test_no_open_prints_only(self):
        with mock.patch.object(ds, '_port_free', lambda p: True):
            rc, out, _, opened, _ = self.run_inbox(['--no-open'])
        self.assertEqual((rc, opened), (0, []))
        self.assertIn('http://127.0.0.1:8765/', out)

    def test_a_server_that_never_says_where_it_listens_is_an_error(self):
        with mock.patch.object(ds, '_port_free', lambda p: True):
            rc, _, err, opened, _ = self.run_inbox([], start_records=False)
        self.assertEqual((rc, opened), (1, []))
        self.assertIn('server.log', err)

    def test_bad_options(self):
        self.assertEqual(self.call(ds.inbox_cli, ['--port', 'x'])[0], 2)
        self.assertEqual(self.call(ds.inbox_cli, ['--nope'])[0], 2)
        rc, out, _ = self.call(ds.inbox_cli, ['--help'])
        self.assertEqual(rc, 0)
        self.assertIn('nightlane inbox', out)

    def test_cli_knows_the_command(self):
        self.assertIn('inbox', cli.PUBLIC)
        self.assertIn('inbox [--no-open]', cli.USAGE)
        with mock.patch.object(ds, 'inbox_cli', lambda rest: 7):
            self.assertEqual(cli.main(['inbox', '--no-open']), 7)

    def test_spawn_serves_this_state_dir_on_loopback(self):
        """A real detached `nightlane dashboard --serve` (no claude, no tab): it records itself, answers, and is
        found by `running()`; stopping it drops the record."""
        pid = ds.spawn(0)
        self.addCleanup(lambda: _kill(pid))
        end = time.monotonic() + 20
        info = None
        while time.monotonic() < end and not info:
            info = ds.running()
            if not info:
                time.sleep(0.1)
        self.assertIsNotNone(info, _r(os.path.join(ask.inbox_dir(), 'server.log')) if os.path.exists(
            os.path.join(ask.inbox_dir(), 'server.log')) else 'no log')
        self.assertEqual(info['pid'], pid)
        self.assertEqual(info['host'], '127.0.0.1')
        os.kill(pid, signal.SIGTERM)  # SIGINT may be ignored when the suite itself runs in the background
        end = time.monotonic() + _fsutil.scaled(30)
        while time.monotonic() < end and os.path.exists(ds.server_file()):
            time.sleep(0.1)
        self.assertFalse(os.path.exists(ds.server_file()))


def _kill(pid):
    pr = ds._SPAWNED.pop(pid, None)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
    if pr:
        pr.wait(10)


class Notify(State):
    def ask_cli(self, argv, at=AT):
        return self.call(ask.cli, argv, at=at)

    def test_a_new_question_sends_one_message_with_the_link(self):
        with mock.patch.object(ds, 'inbox_url', lambda: 'http://127.0.0.1:8765/'):
            rc, out, _ = self.ask_cli(['Blue or green?', '--option', 'blue', '--option', 'green', '--lane', 'LANE-A'])
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.sent), 1)
        self.assertIn('demo asks (q1): Blue or green?', self.sent[0])
        self.assertIn('http://127.0.0.1:8765/', self.sent[0])

    def test_no_page_running_says_how_to_open_it(self):
        with mock.patch.object(ds, 'inbox_url', lambda: None):
            self.ask_cli(['Port?', '--lane', 'LANE-A'])
        self.assertIn('run nightlane inbox', self.sent[0])

    def test_at_most_one_per_lane_per_five_minutes(self):
        with mock.patch.object(ds, 'inbox_url', lambda: None):
            self.ask_cli(['First?', '--lane', 'LANE-A'])
            self.ask_cli(['First?', '--lane', 'LANE-A'], at=AT + dt.timedelta(seconds=10))  # the same one again
            self.ask_cli(['Second?', '--lane', 'LANE-A'], at=AT + dt.timedelta(minutes=4))  # too soon
            self.ask_cli(['Other lane?', '--lane', 'LANE-B'], at=AT + dt.timedelta(minutes=4))
            self.ask_cli(['Third?', '--lane', 'LANE-A'], at=AT + dt.timedelta(minutes=6))
        self.assertEqual(len(self.sent), 3, self.sent)
        self.assertIn('First?', self.sent[0])
        self.assertIn('Other lane?', self.sent[1])
        self.assertIn('Third?', self.sent[2])
        st = ap.load('LANE-A')
        self.assertEqual(len(ask.open_questions(st)), 3)  # the quiet ones are still on the page

    def test_a_notifier_error_never_fails_the_ask(self):
        def boom(*a, **kw):
            raise RuntimeError('down')
        with mock.patch.object(ap, 'notify', boom), mock.patch.object(ds, 'inbox_url', lambda: None):
            rc, out, _ = self.ask_cli(['Still asked?', '--lane', 'LANE-A'])
        self.assertEqual(rc, 0)
        self.assertIn('q1', out)


class Doctor(State):
    def test_doctor_shows_the_link_only_while_it_runs(self):
        with mock.patch.object(ds, 'running', lambda: None):
            self.assertEqual(doctor.c_inbox(), [])
        with mock.patch.object(ds, 'running', lambda: {'url': 'http://127.0.0.1:8765/', 'pid': 12}):
            (r,) = doctor.c_inbox()
        self.assertEqual((r['name'], r['status']), ('inbox', doctor.OK))
        self.assertIn('http://127.0.0.1:8765/', r['detail'])

    def test_diagnose_includes_it(self):
        with mock.patch.object(ds, 'running', lambda: {'url': 'http://127.0.0.1:8765/', 'pid': 12}):
            names = [r['name'] for r in doctor.diagnose(self.tmp)]
        self.assertIn('inbox', names)


class Words(unittest.TestCase):
    def test_tr_has_every_inbox_string(self):
        en = [k for k in i18n.STRINGS['en'] if k.startswith('inbox.')]
        self.assertGreaterEqual(len(en), 6)
        self.assertEqual([k for k in en if k not in i18n.STRINGS['tr']], [])

    def test_docs(self):
        guide = _r(os.path.join(ROOT, 'docs', 'guides', 'inbox.md'))
        for word in ('nightlane inbox', 'Needs you', 'Suggested next', 'Running', 'Done', 'read-only', '5 minutes'):
            self.assertIn(word, guide)
        self.assertIn('docs/guides/inbox.md', _r(os.path.join(ROOT, 'README.md')))
        self.assertIn('guides/inbox.md', _r(os.path.join(ROOT, 'docs', 'index.md')))
        self.assertIn('nightlane inbox', _r(os.path.join(ROOT, 'docs', 'reference', 'cli.md')))


if __name__ == '__main__':
    unittest.main()
