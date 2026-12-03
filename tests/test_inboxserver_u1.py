"""fix-inbox-server U1 (W138): the health check cannot time out on a big state.

On a real 60-lane state dir /status.json took ~5.7 s, the 2 s probe of it missed, `running()` said "not running" and
keep_up spawned a new server every KEEP_UP_RETRY while the old ones kept serving. The server now answers GET /ping
(no lane reading) and the probe asks that; a recorded pid that is alive and is a dashboard serving this state dir
counts as running even when a probe misses."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import http.client, json, os, sys, threading, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from nightlane import dashboard_serve as ds  # noqa: E402
import test_inbox_u6 as u6  # noqa: E402


def ours(state):
    return f'/usr/bin/python3 -m nightlane dashboard --serve --host 127.0.0.1 --port 8765 --quiet --state-dir {state}'


class Server(u6.State):
    """A real loopback server whose /status.json blocks until the test ends (longer than any probe timeout)."""

    def setUp(self):
        super().setUp()
        ds._KEPT['tried'] = 0.0
        self.addCleanup(ds._KEPT.__setitem__, 'tried', 0.0)
        p = mock.patch.dict(os.environ, {'NIGHTLANE_INBOX_SERVER': '1'})
        p.start()
        self.addCleanup(p.stop)
        self.release = threading.Event()
        real = ds.render

        def slow(path, *a, **kw):
            if path == '/status.json':
                self.release.wait(30)
            return real(path, *a, **kw)
        p = mock.patch.object(ds, 'render', slow)
        p.start()
        self.addCleanup(p.stop)
        self.srv = ds.make_server('127.0.0.1', 0, '', self.state, quiet=True)
        self.port = self.srv.server_address[1]
        t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(self._stop, t)
        self.started = []

    def _stop(self, t):
        self.release.set()
        self.srv.shutdown()
        self.srv.server_close()
        t.join(5)

    def start(self, port):
        self.started.append(port)
        return 99999

    def get(self, path):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            c.request('GET', path, headers={'Host': f'127.0.0.1:{self.port}'})
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def test_ping_is_cheap_and_says_whose_server_it_is(self):
        with mock.patch('nightlane.dashboard_data.build', side_effect=AssertionError('ping read the lanes')):
            st, body = self.get('/ping')
        self.assertEqual(st, 200)
        info = json.loads(body)
        self.assertEqual(info['nightlane'], 'dashboard')
        self.assertEqual(info['pid'], os.getpid())
        self.assertEqual(info['state_dir'], os.path.realpath(self.state))

    def test_probe_answers_while_status_json_is_slow(self):
        self.assertTrue(ds._probe({'port': self.port}))

    def test_probe_of_another_state_dirs_server_is_no(self):
        with mock.patch.object(ds, '_core_state_dir', lambda: os.path.join(self.tmp, 'other')):
            self.assertFalse(ds._probe({'port': self.port}))

    def test_slow_status_json_no_second_spawn_over_many_ticks(self):
        ds.record('127.0.0.1', self.port, pid=os.getpid())
        for tick in range(12):  # 12 supervisor ticks, 5 min apart: one hour
            info = ds.keep_up(at=1000.0 + tick * ds.KEEP_UP_RETRY, starter=self.start)
            self.assertEqual((info or {}).get('port'), self.port)
        self.assertEqual(self.started, [])


class LivePid(u6.State):
    """A recorded pid that is alive and is our dashboard counts as running even when the probe misses."""

    def setUp(self):
        super().setUp()
        ds._KEPT['tried'] = 0.0
        self.addCleanup(ds._KEPT.__setitem__, 'tried', 0.0)
        p = mock.patch.dict(os.environ, {'NIGHTLANE_INBOX_SERVER': '1'})
        p.start()
        self.addCleanup(p.stop)
        self.started = []
        ds.record('127.0.0.1', 8765, pid=4242)

    def start(self, port):
        self.started.append(port)
        return 5151

    def run_(self, cmd, **kw):
        return ds.running(probe=lambda i: False, alive=lambda pid: True, cmdline=lambda pid: cmd, **kw)

    def test_our_dashboard_counts_when_the_probe_misses(self):
        self.assertEqual(self.run_(ours(self.state))['pid'], 4242)

    def test_the_real_path_of_the_state_dir_matches_too(self):
        self.assertEqual(self.run_(ours(os.path.realpath(self.state)))['pid'], 4242)

    def test_a_reused_pid_is_not_a_server(self):
        self.assertIsNone(self.run_('/bin/zsh -l'))
        self.assertIsNone(self.run_(None))  # ps could not tell

    def test_another_state_dirs_server_is_not_ours(self):
        self.assertIsNone(self.run_(ours(self.state + '-farm')))
        self.assertIsNone(self.run_(ours(os.path.join(self.tmp, 'elsewhere'))))

    def test_a_dead_pid_is_not_running_whatever_its_argv(self):
        self.assertIsNone(ds.running(probe=lambda i: True, alive=lambda pid: False, cmdline=lambda pid: ours(self.state)))

    def test_keep_up_never_spawns_while_the_recorded_server_lives(self):
        for tick in range(30):
            ds.keep_up(at=1000.0 + tick * 60.0, starter=self.start, alive=lambda pid: True, probe=lambda i: False,
                       cmdline=lambda pid: ours(self.state))
        self.assertEqual(self.started, [])

    def test_keep_up_starts_one_when_the_recorded_server_died(self):
        ds.keep_up(at=1000.0, starter=self.start, alive=lambda pid: False, probe=lambda i: False,
                   cmdline=lambda pid: None)
        self.assertEqual(len(self.started), 1)


class Cmdline(unittest.TestCase):
    def test_own_process_argv_is_readable(self):
        cmd = ds._cmdline(os.getpid())
        self.assertTrue(cmd)
        self.assertIn('python', cmd.lower())

    def test_no_such_pid(self):
        self.assertIsNone(ds._cmdline(0))
        self.assertIsNone(ds._cmdline('x'))


if __name__ == '__main__':
    unittest.main()
