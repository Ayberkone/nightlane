"""s81: a release's full test suite waits for a machine-wide test slot like every other full suite.

19 Dec 03:01: a release was cut during a night of three lanes. scripts/release.sh ran its 15-minute full suite as a
plain `python3 -m unittest discover -s tests`, one suite more than the slots count (load 208 on 14 cores; timing
tests fail from load alone). The release now runs it through `python3 -m nightlane.slots --label "release X.Y.Z" --
<cmd>`: it queues for a slot, shows as "release X.Y.Z" (kind release, no lane) in the held slot file, and still runs
when slots are off or the slot folder cannot be used. Every command here is a python one-liner; nothing sleeps."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import contextlib  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import slots  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
LABEL = 'release 9.9.9'
# what the command sees while it runs: the held slot files of the folder, printed as JSON on stdout
SHOW_SLOTS = ("import json, os, sys; d = os.environ['NIGHTLANE_SUITE_SLOTS_DIR']; "
              "recs = [open(os.path.join(d, n)).read() for n in sorted(os.listdir(d)) if n.startswith('slot-')]; "
              "print(json.dumps([json.loads(r) for r in recs if r.strip()])); "
              "print('err-line', file=sys.stderr); sys.exit(int(sys.argv[1]))")


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='nl-release-slots-')
        self.addCleanup(shutil.rmtree, self.d, True)

    def env(self, **extra):
        e = dict(os.environ, PYTHONPATH=ROOT, NIGHTLANE_SUITE_SLOTS_DIR=os.path.join(self.d, 'slots'),
                 NIGHTLANE_SUITE_SLOTS='2', NIGHTLANE_LANE='manager-tab-7')  # a release cut from a manager's tab
        e.update(extra)
        return e

    def run_entry(self, *args, env=None):
        return subprocess.run([PY, '-m', 'nightlane.slots', *args], cwd=ROOT, env=env or self.env(),
                              capture_output=True, text=True, timeout=20)


class RunsInASlot(Base):
    def test_the_command_runs_inside_a_slot_named_for_the_release_and_keeps_its_exit_code(self):
        for code in (0, 3):
            p = self.run_entry('--label', LABEL, '--', PY, '-c', SHOW_SLOTS, str(code))
            self.assertEqual(p.returncode, code, p.stderr)
            self.assertNotIn('Traceback', p.stderr)
            self.assertIn('err-line', p.stderr)  # the command's stderr passes through
            held = json.loads(p.stdout.strip().splitlines()[-1])  # ... and its stdout
            self.assertEqual(len(held), 1, held)
            self.assertEqual(held[0]['label'], LABEL)
            self.assertEqual(held[0]['kind'], 'release')
            self.assertEqual(held[0].get('lane'), '')  # not the manager tab it was cut from
            self.assertNotIn('branch', held[0])  # a release is no land of a lane
        left = [n for n in os.listdir(os.path.join(self.d, 'slots')) if n.startswith('wait-')]
        self.assertEqual(left, [])  # no ticket left behind
        self.assertEqual(slots.running(os.path.join(self.d, 'slots'), 2), 0)  # the slot is free again

    def test_a_command_killed_by_a_signal_exits_128_plus_the_signal(self):
        # child.wait() gives -9 for a SIGKILL (the mem-watchdog's kill); sys.exit(-9) would show as 247 in the shell
        p = self.run_entry('--label', LABEL, '--', PY, '-c',
                           'import os, signal; os.kill(os.getpid(), signal.SIGKILL)')
        self.assertEqual(p.returncode, 128 + signal.SIGKILL, p.stderr)
        self.assertEqual(slots.running(os.path.join(self.d, 'slots'), 2), 0)  # the slot is free again

    def test_slots_off_still_runs_the_command(self):
        p = self.run_entry('--label', LABEL, '--', PY, '-c', 'print("ran")',
                           env=self.env(NIGHTLANE_SUITE_SLOTS='0'))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.strip(), 'ran')

    def test_an_unusable_slot_folder_still_runs_the_command(self):
        blocker = os.path.join(self.d, 'a-file')
        _fsutil._w(blocker, 'not a folder')
        p = self.run_entry('--label', LABEL, '--', PY, '-c', 'import sys; print("ran"); sys.exit(4)',
                           env=self.env(NIGHTLANE_SUITE_SLOTS_DIR=os.path.join(blocker, 'slots')))
        self.assertEqual(p.returncode, 4, p.stderr)
        self.assertEqual(p.stdout.strip(), 'ran')
        self.assertIn('running without waiting', p.stderr)
        self.assertNotIn('Traceback', p.stderr)

    def test_no_command_is_a_usage_error_not_a_crash(self):
        for args in (('--label', LABEL), ('--label', LABEL, '--')):
            p = self.run_entry(*args)
            self.assertEqual(p.returncode, 2, (args, p.stderr))
            self.assertNotIn('Traceback', p.stderr)
            self.assertIn('usage', p.stderr.lower())


    def test_log_takes_the_command_output_and_leaves_the_wait_lines_on_stderr(self):
        log, blocker = os.path.join(self.d, 'suite.log'), os.path.join(self.d, 'a-file')
        _fsutil._w(blocker, 'not a folder')  # a slot line ("running without waiting") goes to stderr
        p = self.run_entry('--label', LABEL, '--log', log, '--', PY, '-c',
                           'import sys; print("out-line"); print("err-line", file=sys.stderr); sys.exit(5)',
                           env=self.env(NIGHTLANE_SUITE_SLOTS_DIR=os.path.join(blocker, 'slots')))
        self.assertEqual(p.returncode, 5, p.stderr)
        self.assertIn('running without waiting', p.stderr)
        self.assertEqual(p.stdout, '')
        got = _fsutil._r(log)
        self.assertIn('out-line', got)
        self.assertIn('err-line', got)
        self.assertNotIn('err-line', p.stderr)


class WaitsForAFreeSlot(Base):
    def test_with_every_slot_held_it_queues_says_so_and_runs_once_one_frees(self):
        where = os.path.join(self.d, 'slots')
        os.makedirs(where)
        held = slots.Slot('lane x: Verify-all', say=lambda _: None, sleep=self.fail, n=1, where=where,
                          lane='lane-x').__enter__()
        self.addCleanup(held.__exit__, None, None, None)
        marker = os.path.join(self.d, 'ran')
        tickets = []

        def sleep(_):
            tickets.extend(_fsutil._rj(os.path.join(where, n)) for n in os.listdir(where) if n.startswith('wait-'))
            held.__exit__(None, None, None)  # the other suite ends

        err = io.StringIO()
        with mock.patch.dict(os.environ, {'NIGHTLANE_SUITE_SLOTS_DIR': where, 'NIGHTLANE_SUITE_SLOTS': '1'}), \
                contextlib.redirect_stderr(err):
            code = slots.main(['--label', LABEL, '--', PY, '-c', f'open({marker!r}, "w").close()'], sleep=sleep)
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(marker), 'the command never ran')
        self.assertEqual([(t['label'], t.get('kind'), t.get('lane')) for t in tickets], [(LABEL, 'release', '')])
        self.assertIn('waiting for a test slot', err.getvalue())
        self.assertEqual([n for n in os.listdir(where) if n.startswith('wait-')], [])


class CtrlCEndsTheCommandFirst(Base):
    """R1: Ctrl-C while the command runs ends the command before the slot frees, so no other suite can start
    beside a release suite that is still running (the at-most-N cap)."""

    def test_the_command_is_ended_while_the_slot_is_still_held(self):
        where = os.path.join(self.d, 'slots')
        seen = []

        class Child:
            def __init__(self, *a, **k):
                self.done = False

            def poll(self):
                return 0 if self.done else None

            def wait(self, timeout=None):
                if not self.done:
                    if timeout is None:
                        raise KeyboardInterrupt  # Ctrl-C while the suite runs
                    self.done = True
                return -2

            def terminate(self):
                seen.append(slots.running(where, 1))  # how many slots are held when the command is told to end
                self.done = True

            kill = terminate

        with mock.patch.dict(os.environ, {'NIGHTLANE_SUITE_SLOTS_DIR': where, 'NIGHTLANE_SUITE_SLOTS': '1'}), \
                mock.patch.object(slots.subprocess, 'Popen', Child), contextlib.redirect_stderr(io.StringIO()):
            code = slots.main(['--label', LABEL, '--', 'the-suite'], sleep=self.fail)
        self.assertEqual(code, 130)  # 128 + SIGINT
        self.assertEqual(seen, [1], 'the slot was freed before the command was ended')
        self.assertEqual(slots.running(where, 1), 0)  # ... and it is free afterwards
        self.assertEqual([n for n in os.listdir(where) if n.startswith('wait-')], [])

    def test_a_second_signal_while_the_command_ends_still_waits_for_it_before_the_slot_frees(self):
        """R5: a second Ctrl-C or SIGTERM during the grace wait must not cut `_end` short: it kills the command at
        once and waits for it, and only then does the slot free."""
        where = os.path.join(self.d, 'slots')
        seen = []

        class Child:
            def __init__(self, *a, **k):
                self.state = 'running'  # -> 'terminated' (ignores TERM for now) -> 'dead'

            def poll(self):
                return -9 if self.state == 'dead' else None

            def wait(self, timeout=None):
                if self.state == 'running':
                    raise KeyboardInterrupt  # first Ctrl-C while the suite runs
                if self.state == 'terminated':
                    raise KeyboardInterrupt  # second Ctrl-C during the grace wait
                seen.append(('reaped', slots.running(where, 1)))
                return -9

            def terminate(self):
                self.state = 'terminated'

            def kill(self):
                seen.append(('kill', slots.running(where, 1)))
                self.state = 'dead'

        with mock.patch.dict(os.environ, {'NIGHTLANE_SUITE_SLOTS_DIR': where, 'NIGHTLANE_SUITE_SLOTS': '1'}), \
                mock.patch.object(slots.subprocess, 'Popen', Child), contextlib.redirect_stderr(io.StringIO()):
            code = slots.main(['--label', LABEL, '--', 'the-suite'], sleep=self.fail)
        self.assertEqual(code, 130)
        self.assertEqual(seen, [('kill', 1), ('reaped', 1)],
                         'the slot was freed before the command was killed and reaped')
        self.assertEqual(slots.running(where, 1), 0)
        self.assertEqual([n for n in os.listdir(where) if n.startswith('wait-')], [])


class RealSignals(Base):
    """R2: a real SIGTERM or SIGINT to the entry, while the command runs or while it waits, ends the command (no
    orphan left running), drops the ticket, frees the slot and exits 128+signal. The command blocks on reading its
    stdin and the test reads the entry's output lines, so nothing sleeps."""
    # prints its pid, then blocks until its stdin closes
    BLOCK = "import os, sys; print('ready', os.getpid(), flush=True); sys.stdin.read()"

    def start(self, *args, env=None):
        # SIGINT back to its default before exec: a suite run as a background job inherits it ignored, and Python
        # then never turns it into KeyboardInterrupt
        p = subprocess.Popen([PY, '-m', 'nightlane.slots', *args], cwd=ROOT, env=env or self.env(),
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        self.addCleanup(self.reap, p)
        return p

    @staticmethod
    def reap(p):
        if p.poll() is None:
            p.kill()
            p.wait()
        for f in (p.stdin, p.stdout, p.stderr):
            f.close()

    @staticmethod
    def gone(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        os.kill(pid, signal.SIGKILL)  # do not leave it running after a failed test (it holds the output pipes)
        return False

    def stop(self, p, sig, pid=None):
        """Send `sig`, wait for the entry; returns (exit code or None, the command left running, stderr). Whatever
        is still alive is killed before stderr is read, so a broken handler fails the test instead of hanging it."""
        p.send_signal(sig)
        try:
            code = p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            code = None
            p.kill()
            p.wait()
        left = pid is not None and not self.gone(pid)
        return code, left, p.stderr.read()

    def test_a_signal_while_the_command_runs_ends_it_and_frees_the_slot(self):
        where = os.path.join(self.d, 'slots')
        for sig in (signal.SIGTERM, signal.SIGINT):
            p = self.start('--label', LABEL, '--', PY, '-c', self.BLOCK)
            line = p.stdout.readline().split()
            self.assertEqual(line[:1], ['ready'], p.stderr.read() if not line else line)
            pid = int(line[1])
            self.assertEqual(slots.running(where, 2), 1)  # it holds a slot while the command runs
            code, left, err = self.stop(p, sig, pid)
            self.assertEqual(code, 128 + int(sig), (sig, err))
            self.assertFalse(left, f'{sig!r}: the command was left running')
            self.assertEqual(slots.running(where, 2), 0, sig)
            self.assertEqual([n for n in os.listdir(where) if n.startswith('wait-')], [], sig)
            self.assertNotIn('Traceback', err)

    def test_a_signal_while_it_waits_drops_the_ticket_and_never_runs_the_command(self):
        where = os.path.join(self.d, 'slots')
        os.makedirs(where)
        held = slots.Slot('lane x: Verify-all', say=lambda _: None, sleep=self.fail, n=1, where=where,
                          lane='lane-x').__enter__()
        self.addCleanup(held.__exit__, None, None, None)
        marker = os.path.join(self.d, 'ran')
        for sig in (signal.SIGTERM, signal.SIGINT):
            p = self.start('--label', LABEL, '--', PY, '-c', f'open({marker!r}, "w").close()',
                           env=self.env(NIGHTLANE_SUITE_SLOTS='1'))
            first = p.stderr.readline()  # the ticket is written before this line
            self.assertIn('waiting for a test slot', first)
            self.assertEqual(len([n for n in os.listdir(where) if n.startswith('wait-')]), 1)
            code, _, err = self.stop(p, sig)
            self.assertEqual(code, 128 + int(sig), (sig, err))
            self.assertEqual([n for n in os.listdir(where) if n.startswith('wait-')], [], sig)
            self.assertFalse(os.path.exists(marker), 'the command ran after the wait was stopped')
            self.assertEqual(slots.running(where, 1), 1)  # the other suite still holds its slot
            self.assertNotIn('Traceback', err)


class ReleaseScript(unittest.TestCase):
    def test_the_release_full_suite_runs_through_a_test_slot(self):
        src = _fsutil._r(os.path.join(ROOT, 'scripts', 'release.sh'))
        lines = [ln for ln in src.splitlines() if 'unittest discover -s tests' in ln and not ln.lstrip().startswith('#')]
        self.assertEqual(len(lines), 1, lines)
        self.assertRegex(lines[0], r'cd "\$RC"')  # the release's own nightlane code is imported
        self.assertRegex(lines[0], re.escape('python3 -m nightlane.slots --label "release $ver" ')
                         + r'(--log "\$RC\.suite\.log" )?-- python3 -m unittest discover -s tests')
        self.assertNotRegex(lines[0], r'unittest discover -s tests[^|]*2>&1')  # the wait lines stay on the terminal


if __name__ == '__main__':
    unittest.main()
