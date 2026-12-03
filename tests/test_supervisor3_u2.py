"""W62 U2: a restart whose code is gone falls back. On 30 Nov the supervisor ran from a lane's worktree; the manager
removed it, and at "new nightlane code installed: restarting" the exec ran python on the removed supervisor.py, which
died with "can't open file" — nothing watched the lanes. Now: a missing file → exec the installed nightlane's
`supervisor.py run`; none (or that exec fails too) → one ALERT to the owner and a clean exit, no loop."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, unittest  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import supervisor  # noqa: E402
from test_supervisor_restart_u2 import Base, Exec  # noqa: E402


class GoneRestart(Base):
    def setUp(self):
        super().setUp()
        self.gone = os.path.join(self.tmp, 'lane', 'nightlane', 'supervisor.py')  # never created: removed worktree
        self.inst = [os.path.join(self.tmp, 'venv', 'bin', 'python'), os.path.join(self.tmp, 'inst', 'supervisor.py'),
                     'run']
        self.lock = open(supervisor.PID, 'a+')
        self.addCleanup(self.lock.close)
        self.sent = []
        for p in (mock.patch.object(supervisor, '_script', return_value=self.gone),
                  mock.patch.object(supervisor.ap, 'notify', side_effect=lambda text, **k: self.sent.append(text))):
            p.start(); self.addCleanup(p.stop)

    def restart(self, inst, execv):
        with mock.patch.object(supervisor, 'installed_runner', return_value=inst), \
                mock.patch.object(supervisor.os, 'execv', side_effect=execv) as ex:
            try:
                supervisor.restart_self(self.lock)
            except (Exec, SystemExit) as e:
                return ex, e
        return ex, None

    def test_missing_file_execs_the_installed_copy(self):
        def execv(exe, argv):
            self.inheritable = os.get_inheritable(int(os.environ[supervisor.LOCK_FD_ENV]))
            raise Exec
        ex, _ = self.restart(self.inst, execv)
        ex.assert_called_once_with(self.inst[0], self.inst)
        self.assertTrue(self.inheritable)  # the pid-file lock still goes over
        self.assertIn(f'{self.gone} is gone: restarting from the installed nightlane {self.inst[1]}', self.log())
        self.assertEqual(self.sent, [])

    def test_no_installed_copy_alerts_once_and_exits(self):
        ex, e = self.restart(None, Exec)
        ex.assert_not_called()  # never exec a python on a file that is not there
        self.assertIsInstance(e, SystemExit)
        self.assertEqual(len(self.sent), 1)
        self.assertIn(self.gone, self.sent[0])
        self.assertEqual(self.log().count('ALERT restart-gone:'), 1)
        self.assertNotIn(supervisor.LOCK_FD_ENV, os.environ)

    def test_installed_exec_fails_alerts_once_and_exits(self):
        ex, e = self.restart(self.inst, OSError('exec format error'))
        ex.assert_called_once()
        self.assertIsInstance(e, SystemExit)
        self.assertEqual(len(self.sent), 1)
        self.assertIn('exec format error', self.log())
        self.assertEqual(self.log().count('ALERT restart-gone:'), 1)

    def test_present_file_still_restarts_itself(self):
        here = os.path.abspath(supervisor.__file__)
        with mock.patch.object(supervisor, '_script', return_value=here):
            ex, _ = self.restart(self.inst, Exec)
        ex.assert_called_once_with(sys.executable, [sys.executable, here, 'run'])
        self.assertNotIn('is gone', self.log())


class NoCrashLoop(Base):
    """run(): with the file gone and nothing installed, the loop ends after one alert instead of retrying each tick."""

    def test_run_exits_after_one_alert(self):
        sent, ticks = [], []
        codes = iter(['new'] * 10)
        with mock.patch.object(supervisor, 'code_fingerprint', side_effect=lambda: next(codes)), \
                mock.patch.object(supervisor, '_script', return_value=os.path.join(self.tmp, 'gone.py')), \
                mock.patch.object(supervisor, 'installed_runner', return_value=None), \
                mock.patch.object(supervisor.ap, 'notify', side_effect=lambda text, **k: sent.append(text)), \
                mock.patch.object(supervisor, 'tick', side_effect=lambda: ticks.append(1)), \
                mock.patch.object(supervisor, 'live', return_value=True), \
                mock.patch.object(supervisor, 'refresh_page'), \
                mock.patch.object(supervisor, 'wait_next', return_value='timeout'), \
                mock.patch.object(supervisor.os, 'execv', side_effect=Exec) as ex:
            with self.assertRaises(SystemExit):
                supervisor.run()
        ex.assert_not_called()
        self.assertEqual(len(sent), 1)
        self.assertEqual(ticks, [1])  # the first tick ran; the restart at the next one ended the process


if __name__ == '__main__':
    unittest.main()
