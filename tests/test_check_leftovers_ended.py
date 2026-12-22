"""A check command that exits leaves nothing running behind it.

22 Dec: a test's `nightlane dashboard --serve --host 0.0.0.0` server had run for 10 days after its suite, its temp
folder long gone: the suite's process ended without its cleanups, and nightlane's check runners killed the command's
process group only on a timeout. Now `verify.run_verify` (gate and land checks) and `baseline._run_plain` (baseline,
final and slot runs) also end what the command left in its group after a normal exit: SIGTERM, then SIGKILL after a
short grace. A faked Popen (a test's Mock with a made-up pid) is never signalled. Every process these tests start is
a dummy sleep of their own, ended in cleanup if a check fails."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os
import shlex
import shutil
import signal
import sys
import tempfile
import time
import unittest
from unittest import mock

from nightlane import baseline, verify  # noqa: E402

PY = shlex.quote(sys.executable)
WAIT_FILE = 'i=0; while [ ! -s pid ] && [ $i -lt 200 ]; do sleep 0.05; i=$((i+1)); done'
# A leftover that ignores SIGTERM: it writes its pid only once SIG_IGN is set, and the command waits for that
STUBBORN = (f"{PY} -c 'import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            f"open(\"pid\", \"w\").write(str(os.getpid())); time.sleep(300)' >/dev/null 2>&1 & {WAIT_FILE}")
# A leftover that goes on SIGTERM, as the dashboard server does
PLAIN = 'sleep 300 >/dev/null 2>&1 & echo $! > pid'


@unittest.skipUnless(os.name == 'posix', 'process groups are POSIX')
class LeftoversEnded(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def left_pid(self):
        with open(os.path.join(self.tmp, 'pid')) as f:
            pid = int(f.read().strip())
        self.addCleanup(self.kill_quietly, pid)
        return pid

    @staticmethod
    def kill_quietly(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass

    @staticmethod
    def alive(pid):
        """Running (not gone and not a zombie waiting for launchd/init to reap it)."""
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        import subprocess
        r = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True)
        return bool(r.stdout.strip()) and not r.stdout.strip().startswith('Z')

    def gone_soon(self, pid, secs=5.0):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            if not self.alive(pid):
                return True
            time.sleep(0.05)
        return False

    def test_run_verify_ends_a_leftover_child(self):
        res = verify.run_verify(PLAIN, self.tmp, 60)
        pid = self.left_pid()
        self.assertTrue(res['ok'], res)
        self.assertTrue(self.gone_soon(pid), f'pid {pid} outlived its verify command')

    def test_baseline_run_ends_a_leftover_child(self):
        rc, _ = baseline._run_plain(PLAIN, self.tmp, 60)
        pid = self.left_pid()
        self.assertEqual(rc, 0)
        self.assertTrue(self.gone_soon(pid), f'pid {pid} outlived its baseline command')

    def test_a_failed_command_ends_its_leftover_too(self):
        res = verify.run_verify(PLAIN + '; exit 3', self.tmp, 60)
        pid = self.left_pid()
        self.assertEqual(res['rc'], 3, res)
        self.assertTrue(self.gone_soon(pid))

    def test_a_leftover_that_ignores_sigterm_is_killed_after_the_grace(self):
        with mock.patch.object(baseline, 'LEFTOVER_GRACE', 0.3):
            t0 = time.monotonic()
            rc, _ = baseline._run_plain(STUBBORN, self.tmp, 60)
            took = time.monotonic() - t0
        pid = self.left_pid()
        self.assertEqual(rc, 0)
        self.assertTrue(self.gone_soon(pid), f'pid {pid} ignored SIGTERM and was never killed')
        self.assertLess(took, 30)

    def test_nothing_left_costs_no_wait(self):
        t0 = time.monotonic()
        res = verify.run_verify('true', self.tmp, 60)
        self.assertTrue(res['ok'], res)
        self.assertLess(time.monotonic() - t0, baseline.LEFTOVER_GRACE)

    def test_a_faked_popen_is_never_signalled(self):
        fake = mock.Mock(pid=4242, returncode=0)
        with mock.patch.object(baseline.os, 'killpg') as killpg:
            self.assertFalse(baseline.end_leftovers(fake))
        killpg.assert_not_called()

    def test_a_command_still_running_is_not_touched(self):
        import subprocess
        p = subprocess.Popen(['sleep', '300'], start_new_session=True)
        self.addCleanup(p.wait)
        self.addCleanup(self.kill_quietly, p.pid)
        with mock.patch.object(baseline.os, 'killpg') as killpg:
            self.assertFalse(baseline.end_leftovers(p))  # returncode None: not ended yet, not this helper's call
        killpg.assert_not_called()


if __name__ == '__main__':
    unittest.main()
