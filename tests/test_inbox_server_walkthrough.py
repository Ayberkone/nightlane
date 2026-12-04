"""Walk-through of one inbox server per state dir and the wake prompt naming `nightlane suggest`.

A temp state dir, a real loopback inbox server whose /status.json is slower than any probe, and the supervisor's own
tick call (`supervisor.keep_inbox`, which calls `dashboard_serve.keep_up()` with no arguments) run for 20 simulated
ticks, 5 minutes apart. The process table is simulated (spawn adds a process, a kill removes it): no real process is
started or stopped. Each night ends with exactly one inbox server for this state dir, another state dir's servers are
never touched, and `nightlane doctor` has nothing to warn about. The wake-up prompt names `nightlane suggest`,
and the CHANGELOG says both."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import _changelog  # noqa: E402
import contextlib, io, os, re, signal, sys, threading, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from nightlane import dashboard_serve as ds, doctor, supervisor  # noqa: E402
import test_inbox_serve_and_notify as u6  # noqa: E402

TICKS = 20


def argv(state, port=0):
    """spawn()'s own command line."""
    return (f'/usr/bin/python3 -m nightlane dashboard --serve --host 127.0.0.1 --port {port} --quiet '
            f'--state-dir {state}')


class Night(u6.State):
    """The world: a real slow server answering for whichever simulated pid is recorded, and a fake process table."""

    def setUp(self):
        super().setUp()
        ds._KEPT['tried'] = 0.0
        self.addCleanup(ds._KEPT.__setitem__, 'tried', 0.0)
        p = mock.patch.dict(os.environ, {'NIGHTLANE_INBOX_SERVER': '1'})
        p.start()
        self.addCleanup(p.stop)
        self.release = threading.Event()
        real = ds.render

        def slow(path, *a, **kw):  # /status.json takes longer than the probe's timeout (a real 60-lane state: ~5.7 s)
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
        self.other = os.path.join(self.tmp, 'farm')
        os.makedirs(self.other)
        self.procs = {4501: '/bin/zsh -l'}
        self.next_pid = 6000
        self.spawns, self.killed, self.errors = [], [], []

    def _stop(self, t):
        self.release.set()
        self.srv.shutdown()
        self.srv.server_close()
        t.join(5)

    # --- the simulated world -----------------------------------------------------------------------------------
    def spawn(self, port):
        """What spawn() + the new server do: a process with spawn()'s argv that records itself in server.json."""
        self.next_pid += 1
        pid = self.next_pid
        self.spawns.append(pid)
        self.procs[pid] = argv(self.state, port)
        ds.record('127.0.0.1', self.port, pid=pid)  # the real server answers /ping for it
        return pid

    def kill(self, pid, sig):
        if pid not in self.procs:
            raise ProcessLookupError(pid)
        if sig:
            self.killed.append(pid)
            del self.procs[pid]

    def ours(self):
        return sorted(pid for pid, cmd in self.procs.items() if ds.serves_here(cmd))

    def night(self, ticks=TICKS, during=None):
        clock = {'now': 50000.0}
        with mock.patch.object(ds, 'spawn', self.spawn), \
                mock.patch.object(ds, '_procs', lambda: sorted(self.procs.items())), \
                mock.patch.object(ds, '_alive', lambda pid: pid in self.procs), \
                mock.patch.object(ds, '_cmdline', lambda pid: self.procs.get(pid)), \
                mock.patch.object(ds.os, 'kill', self.kill), \
                mock.patch.object(supervisor, 'report_error', lambda *a: self.errors.append(a)), \
                mock.patch('time.monotonic', lambda: clock['now']), \
                contextlib.redirect_stderr(io.StringIO()):
            for tick in range(ticks):
                if during:
                    during(tick)
                supervisor.keep_inbox()
                clock['now'] += ds.KEEP_UP_RETRY
        self.assertEqual(self.errors, [])

    def assert_one(self):
        self.assertEqual(len(self.ours()), 1, self.procs)
        self.assertEqual(ds.running(alive=lambda pid: pid in self.procs)['pid'], self.ours()[0])
        with mock.patch.object(ds, '_procs', lambda: sorted(self.procs.items())):
            self.assertEqual(doctor.c_inbox_servers(), [])


class Walk(Night):
    def test_a_fresh_night_with_a_slow_status_starts_exactly_one_server(self):
        self.night()
        self.assertEqual(len(self.spawns), 1)
        self.assert_one()

    def test_the_incident_five_leaked_servers_become_one_and_stay_one(self):
        # 17:00, 2 Dec: five live servers on one state dir, all answering; one of them is recorded
        for pid in (5001, 5002, 5003, 5004, 5005):
            self.procs[pid] = argv(self.state)
        ds.record('127.0.0.1', self.port, pid=5003)
        self.procs[5100] = argv(self.other)   # another state dir's servers: never touched
        self.procs[5101] = argv(self.other)
        self.night()
        self.assertEqual(self.spawns, [])
        self.assertEqual(sorted(self.killed), [5001, 5002, 5004, 5005])
        self.assertEqual(self.ours(), [5003])
        self.assertIn(5100, self.procs)
        self.assertIn(5101, self.procs)
        self.assert_one()

    def test_a_server_that_dies_mid_night_is_replaced_once(self):
        def during(tick):
            if tick == 10:
                del self.procs[self.ours()[0]]
        self.night(during=during)
        self.assertEqual(len(self.spawns), 2)
        self.assert_one()

    def test_a_probe_that_always_misses_still_starts_no_second_server(self):
        with mock.patch.object(ds, '_probe', lambda info: False):
            self.night()
        self.assertEqual(len(self.spawns), 1)
        self.assertEqual(len(self.ours()), 1)

    def test_a_second_starting_server_of_this_state_dir_does_not_serve(self):
        self.night(ticks=1)
        with mock.patch.object(ds, '_alive', lambda pid: pid in self.procs), \
                mock.patch.object(ds, 'make_server', side_effect=AssertionError('a second server bound a port')):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                rc = ds.cli(['--serve', '--host', '127.0.0.1', '--port', '0', '--quiet', '--state-dir', self.state])
        self.assertEqual(rc, 0)
        self.assertIn('already served by pid', out.getvalue())


class Wording(unittest.TestCase):
    def test_wake_prompt_names_nightlane_suggest(self):
        pasted = []

        class Fake:
            def paste(self, s, text):
                pasted.append(text)
                return True
        with mock.patch.object(supervisor, 'agent_state', lambda s: 'claude'), \
                mock.patch.object(supervisor, 'idle', lambda s, ws=None: True), \
                mock.patch.object(supervisor, 'safe_to_clear', lambda s: False), \
                mock.patch.object(supervisor, 'bk', lambda s=None: Fake()), \
                mock.patch.object(supervisor, 'slog', lambda *a, **k: None):
            supervisor.wake_manager('MGR', 'lane x finished.', {'handoff': '/h/PLAN.md'})
        self.assertRegex(pasted[0], r'SUPERVISOR EVENT .*`nightlane suggest "<what>"`')

    def test_changelog_says_w138_and_w135(self):
        with open(os.path.join(ROOT, 'CHANGELOG.md'), encoding='utf-8') as f:
            text = f.read()
        if _changelog.released(text):  # the cut strips the ids: the lines are still there, by what they say
            section = _changelog.current(text)
            for word in ('/ping', 'one inbox server', 'background', 'doctor', 'nightlane suggest'):
                self.assertIn(word, section)
            return
        w138 = re.findall(r'^- \*\*W138: [^\n]*', text, re.M)
        self.assertGreaterEqual(len(w138), 3)
        joined = '\n'.join(w138)
        for word in ('/ping', 'one inbox server', 'background', 'doctor'):
            self.assertIn(word, joined)
        self.assertRegex(text, r'(?m)^- \*\*W135: [^\n]*nightlane suggest')


if __name__ == '__main__':
    unittest.main()
