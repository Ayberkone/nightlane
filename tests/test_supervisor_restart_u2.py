"""W41 U2: the supervisor restarts itself (os.execv, between ticks) when the installed nightlane files changed and
stayed the same for two checks in a row; never on a single change, never when nothing changed."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core, supervisor  # noqa: E402


class Exec(BaseException):
    """Stands in for os.execv (which never returns, so run()'s error guard must not swallow it)."""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp, True)
        sup = os.path.join(self.tmp, 'supervisor')
        envp = mock.patch.dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_SUP_NO_DAEMON='1',
                               NIGHTLANE_CONFIG=os.devnull)
        envp.start(); self.addCleanup(envp.stop)
        os.environ.pop(supervisor.LOCK_FD_ENV, None)
        for p in (mock.patch.object(core, 'STATE_DIR', self.tmp), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'PID', os.path.join(sup, 'pid')),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')),
                  mock.patch.object(supervisor, 'HEARTBEAT', os.path.join(sup, 'heartbeat.json')),
                  mock.patch.object(supervisor, '_STARTED', {'code': 'old', 'at': 1_800_000_000})):
            p.start(); self.addCleanup(p.stop)
        os.makedirs(sup)

    def log(self):
        try:
            with open(supervisor.LOG) as f:
                return f.read()
        except OSError:
            return ''


class Due(Base):
    def checks(self, *codes):
        seen = {}
        return [supervisor.new_code_due(seen, c) for c in codes]

    def test_changed_twice_is_due(self):
        self.assertEqual(self.checks('new', 'new'), [False, True])

    def test_changed_once_is_not(self):
        self.assertEqual(self.checks('new'), [False])

    def test_unchanged_is_never_due(self):
        self.assertEqual(self.checks('old', 'old', 'old'), [False, False, False])

    def test_still_changing_waits(self):
        self.assertEqual(self.checks('half', 'full', 'full'), [False, False, True])

    def test_changed_then_back_resets(self):
        self.assertEqual(self.checks('new', 'old', 'new'), [False, False, False])


class Loop(Base):
    """run() with tick/wait mocked: the fingerprint each loop is fed in, os.execv raises to end the loop."""

    def run_loop(self, codes):
        ticks = []
        it = iter(codes)
        self.inheritable = None

        def execv(exe, argv):
            self.inheritable = os.get_inheritable(int(os.environ[supervisor.LOCK_FD_ENV]))
            raise Exec

        def wait(last):
            return 'timeout'

        def tick():
            ticks.append(1)
            if len(ticks) >= len(codes):
                raise KeyboardInterrupt  # end the endless loop after the last fed fingerprint

        with mock.patch.object(supervisor, 'code_fingerprint', side_effect=lambda: next(it)), \
                mock.patch.object(supervisor, 'tick', side_effect=tick), \
                mock.patch.object(supervisor, 'live', return_value=True), \
                mock.patch.object(supervisor, 'refresh_page'), \
                mock.patch.object(supervisor, 'wait_next', side_effect=wait), \
                mock.patch.object(supervisor.os, 'execv', side_effect=execv) as execv:
            try:
                supervisor.run()
            except (Exec, KeyboardInterrupt):
                pass
        return execv, len(ticks)

    def test_changed_twice_execs_once_before_the_tick(self):
        execv, ticks = self.run_loop(['new', 'new', 'new'])
        execv.assert_called_once()
        self.assertEqual(ticks, 1)  # the second loop's tick never ran: the restart comes first
        exe, argv = execv.call_args[0]
        self.assertEqual(exe, sys.executable)
        self.assertEqual(argv, [sys.executable, os.path.abspath(supervisor.__file__), 'run'])
        self.assertIn('new nightlane code installed: restarting', self.log())
        self.assertTrue(self.inheritable)  # the pid-file lock goes over to the new process

    def test_changed_once_no_exec(self):
        execv, ticks = self.run_loop(['new', 'old', 'old'])
        execv.assert_not_called()
        self.assertEqual(ticks, 3)

    def test_a_failed_exec_keeps_the_old_code_running(self):
        with mock.patch.object(supervisor.os, 'execv', side_effect=OSError('nope')):
            f = open(supervisor.PID, 'a+')
            self.addCleanup(f.close)
            with self.assertRaises(OSError):
                supervisor.restart_self(f)
        self.assertNotIn(supervisor.LOCK_FD_ENV, os.environ)
        self.assertFalse(os.get_inheritable(f.fileno()))

    def test_unchanged_no_exec(self):
        execv, _ = self.run_loop(['old', 'old', 'old'])
        execv.assert_not_called()
        self.assertNotIn('restarting', self.log())


class LockHandover(Base):
    def test_the_new_process_keeps_the_handed_over_lock(self):
        fd = os.open(supervisor.PID, os.O_RDWR | os.O_CREAT | os.O_APPEND)
        os.set_inheritable(fd, True)
        os.environ[supervisor.LOCK_FD_ENV] = str(fd)
        got = supervisor._inherited_lock()
        self.assertIsNotNone(got)
        self.addCleanup(got.close)
        self.assertEqual(got.fileno(), fd)
        self.assertNotIn(supervisor.LOCK_FD_ENV, os.environ)
        self.assertFalse(os.get_inheritable(got.fileno()))

    def test_a_foreign_fd_is_ignored(self):
        other = tempfile.TemporaryFile()
        self.addCleanup(other.close)
        open(supervisor.PID, 'a').close()
        os.environ[supervisor.LOCK_FD_ENV] = str(other.fileno())
        self.assertIsNone(supervisor._inherited_lock())

    def test_garbage_is_ignored(self):
        os.environ[supervisor.LOCK_FD_ENV] = 'x'
        self.assertIsNone(supervisor._inherited_lock())


if __name__ == '__main__':
    unittest.main()
