"""fix-inbox-server U2 (W138): one inbox server per state dir.

A starting loopback server that finds a live server of its state dir exits without serving (one line). keep_up,
while the recorded server lives, stops the extra servers of its own state dir that a keep_up / `nightlane inbox`
spawned (argv `... --host 127.0.0.1 ... --quiet --state-dir <this dir>`), and never touches another state dir's."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, signal, sys, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from nightlane import dashboard_serve as ds  # noqa: E402
import test_inbox_u6 as u6  # noqa: E402


def spawned(state, port=0):
    return (f'/usr/bin/python3 -m nightlane dashboard --serve --host 127.0.0.1 --port {port} --quiet '
            f'--state-dir {state}')


class Base(u6.State):
    def setUp(self):
        super().setUp()
        ds._KEPT['tried'] = 0.0
        self.addCleanup(ds._KEPT.__setitem__, 'tried', 0.0)
        p = mock.patch.dict(os.environ, {'NIGHTLANE_INBOX_SERVER': '1'})
        p.start()
        self.addCleanup(p.stop)
        self.started, self.killed = [], []
        self.other = os.path.join(self.tmp, 'farm')
        os.makedirs(self.other)

    def start(self, port):
        self.started.append(port)
        return 5151

    def kill(self, pid, sig):
        self.killed.append((pid, sig))


class Extras(Base):
    def setUp(self):
        super().setUp()
        ds.record('127.0.0.1', 8765, pid=4242)
        self.procs = [
            (4242, spawned(self.state, 8765)),       # the recorded one: kept
            (4300, spawned(self.state)),             # leaked by an older keep_up: stopped
            (4301, spawned(os.path.realpath(self.state))),  # same dir by its real path: stopped
            (4400, spawned(self.other)),             # another state dir's server: never touched
            (4401, spawned(self.state + '-farm')),   # a dir whose name only starts like ours: never touched
            (4500, f'/usr/bin/python3 -m nightlane dashboard --serve --host 0.0.0.0 --port 9000 --state-dir {self.state}'),
            (4501, '/bin/zsh -l'),
            (os.getpid(), spawned(self.state)),      # never this process
        ]

    def tick(self, at=1000.0, **kw):
        return ds.keep_up(at=at, starter=self.start, alive=lambda pid: True, probe=lambda i: True,
                          procs=lambda: list(self.procs), kill=self.kill, **kw)

    def test_extras_of_this_state_dir_are_stopped(self):
        info = self.tick()
        self.assertEqual(info['pid'], 4242)
        self.assertEqual(sorted(self.killed), [(4300, signal.SIGTERM), (4301, signal.SIGTERM)])
        self.assertEqual(self.started, [])

    def test_extras_finds_only_our_spawned_servers(self):
        self.assertEqual(sorted(ds.extras(4242, procs=lambda: list(self.procs))), [4300, 4301])

    def test_another_state_dir_keeps_all_its_servers(self):
        with mock.patch.object(ds, '_core_state_dir', lambda: self.other):
            self.assertEqual(ds.extras(4400, procs=lambda: list(self.procs)), [])
            self.assertEqual(ds.extras(9999, procs=lambda: list(self.procs)), [4400])

    def test_twenty_ticks_one_server(self):
        live = {4242, 4300, 4301}

        def kill(pid, sig):
            self.killed.append((pid, sig))
            live.discard(pid)
        procs = lambda: [p for p in self.procs if p[0] in live or p[0] not in (4300, 4301)]  # noqa: E731
        for i in range(20):
            ds.keep_up(at=1000.0 + i * 60, starter=self.start, alive=lambda pid: True, probe=lambda i: True,
                       procs=procs, kill=kill)
        self.assertEqual(live, {4242})
        self.assertEqual(len(self.killed), 2)  # each extra once
        self.assertEqual(self.started, [])

    def test_a_kill_that_fails_does_not_break_the_tick(self):
        def kill(pid, sig):
            raise ProcessLookupError(pid)
        info = ds.keep_up(at=1000.0, starter=self.start, alive=lambda pid: True, probe=lambda i: True,
                          procs=lambda: list(self.procs), kill=kill)
        self.assertEqual(info['pid'], 4242)

    def test_no_live_record_stops_nothing(self):
        # a freshly spawned server has not recorded itself yet: never stop it before it can
        ds.keep_up(at=1000.0, starter=self.start, alive=lambda pid: False, probe=lambda i: False,
                   cmdline=lambda pid: None, procs=lambda: list(self.procs), kill=self.kill)
        self.assertEqual(self.killed, [])
        self.assertEqual(len(self.started), 1)

    def test_switched_off_does_nothing(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_INBOX_SERVER': '0'}):
            self.assertIsNone(self.tick())
        self.assertEqual(self.killed, [])


class Procs(unittest.TestCase):
    def test_ps_lists_this_process(self):
        got = dict(ds._procs())
        self.assertIn(os.getpid(), got)
        self.assertIn('python', got[os.getpid()].lower())


class StartingServer(Base):
    """`nightlane dashboard --serve` on loopback exits at once when its state dir already has a live server."""

    def serve(self, argv, live):
        made = []

        def make(*a, **kw):
            made.append(a)
            raise OSError('fake bind')  # cli says it cannot serve, rc 2
        with mock.patch.object(ds, 'running', lambda *a, **kw: live), mock.patch.object(ds, 'make_server', make):
            rc, out, err = self.call(ds.cli, argv)
        return rc, out, err, made

    def test_a_second_server_exits_without_serving(self):
        live = {'pid': 4242, 'port': 8765, 'url': 'http://127.0.0.1:8765/'}
        rc, out, err, made = self.serve(['--serve', '--port', '0', '--quiet', '--state-dir', self.state], live)
        self.assertEqual(rc, 0)
        self.assertEqual(made, [])
        lines = (out + err).strip().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn('http://127.0.0.1:8765/', lines[0])
        self.assertIn('4242', lines[0])

    def test_a_lan_server_is_not_stopped_by_the_loopback_one(self):
        live = {'pid': 4242, 'port': 8765, 'url': 'http://127.0.0.1:8765/'}
        rc, out, err, made = self.serve(['--serve', '--host', '0.0.0.0', '--port', '0', '--token', 'x',
                                         '--state-dir', self.state], live)
        self.assertEqual(len(made), 1)  # it went on to bind (the fake refused)

    def test_own_record_is_not_another_server(self):
        live = {'pid': os.getpid(), 'port': 8765, 'url': 'http://127.0.0.1:8765/'}
        rc, out, err, made = self.serve(['--serve', '--port', '0', '--state-dir', self.state], live)
        self.assertEqual(len(made), 1)


if __name__ == '__main__':
    unittest.main()
