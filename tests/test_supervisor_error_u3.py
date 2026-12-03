"""W41 U3: a supervisor error that repeats every tick is one log line (+ an hourly "repeated N times" line) and ONE
alert after 3 repeats, not 371 identical lines and silence. A different error or a recovery resets it."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import io, json, os, shutil, sys, tempfile, unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core, doctor, supervisor  # noqa: E402

T0 = 1_800_000_000  # fixed fake clock; no wall-clock in these tests
ERR = "KeyError('check')"


def hhmm(at):
    return f'{dt.datetime.fromtimestamp(at):%H:%M}'


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp, True)
        sup = os.path.join(self.tmp, 'supervisor')
        envp = mock.patch.dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_SUP_NO_DAEMON='1',
                               NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_LANG='en')
        envp.start(); self.addCleanup(envp.stop)
        for p in (mock.patch.object(core, 'STATE_DIR', self.tmp), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'MEM', os.path.join(sup, 'mem.json')),
                  mock.patch.object(supervisor, 'PID', os.path.join(sup, 'pid')),
                  mock.patch.object(supervisor, 'HEARTBEAT', os.path.join(sup, 'heartbeat.json')),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log'))):
            p.start(); self.addCleanup(p.stop)
        os.makedirs(sup)
        self.sent = []
        p = mock.patch.object(core, 'notify', side_effect=lambda text, **k: self.sent.append(text))
        p.start(); self.addCleanup(p.stop)

    def log(self):
        try:
            with open(supervisor.LOG) as f:
                return [ln for ln in f.read().splitlines() if ln.strip()]
        except OSError:
            return []

    def night(self, n, where='morning report', err=ERR, start=T0, step=60):
        """`n` ticks, one a minute, each failing the same way; every round is closed like run() does."""
        for i in range(n):
            supervisor.report_error(where, err, at=start + i * step)
            supervisor.errors_round_end(at=start + i * step)


class Collapse(Base):
    def test_371_identical_errors_one_alert_few_lines(self):
        self.night(371)  # 23:38 → 05:48, the 29/30 Nov night
        lines = self.log()
        errs = [ln for ln in lines if 'ERROR morning report' in ln]
        self.assertLessEqual(len(errs), 8, lines)  # first line + one an hour
        self.assertIn(f'ERROR morning report: {ERR}', errs[0])
        self.assertNotIn('repeated', errs[0])
        self.assertTrue(any(f'(repeated 61 times since {hhmm(T0)})' in ln for ln in errs[1:]), errs)
        self.assertEqual(len(self.sent), 1, self.sent)  # no manager → the owner's channels, once
        self.assertIn("the supervisor's morning report keeps failing", self.sent[0])
        self.assertIn(ERR, self.sent[0])
        self.assertIn(f'first seen {hhmm(T0)}', self.sent[0])
        self.assertIn('nightlane doctor', self.sent[0])

    def test_alert_on_third_not_before(self):
        self.night(2)
        self.assertEqual(self.sent, [])
        self.night(1, start=T0 + 120)
        self.assertEqual(len(self.sent), 1)

    def test_recovery_logged_once_and_told_when_alerted(self):
        self.night(5)
        supervisor.errors_round_end(at=T0 + 600)  # a round without that error: it works again
        supervisor.errors_round_end(at=T0 + 660)
        ok = [ln for ln in self.log() if 'works again' in ln]
        self.assertEqual(len(ok), 1, self.log())
        self.assertIn('morning report works again', ok[0])
        self.assertEqual(len(self.sent), 2)  # the alert, then the all-clear
        self.assertIn('morning report works again', self.sent[1])
        # it fails again later: a fresh episode, a fresh line and (after 3) a fresh alert
        self.night(3, start=T0 + 3600)
        self.assertEqual(len(self.sent), 3)

    def test_single_error_then_recovery_is_quiet(self):
        self.night(1)
        supervisor.errors_round_end(at=T0 + 60)
        self.assertFalse(any('works again' in ln for ln in self.log()))
        self.assertEqual(self.sent, [])

    def test_new_error_resets(self):
        self.night(2)
        self.night(2, err="ValueError('x')", start=T0 + 120)
        errs = [ln for ln in self.log() if 'ERROR morning report' in ln]
        self.assertEqual(len(errs), 2, errs)
        self.assertIn("ValueError('x')", errs[1])
        self.assertEqual(self.sent, [])  # 2 + 2, never 3 of the same
        self.night(1, err="ValueError('x')", start=T0 + 240)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("ValueError('x')", self.sent[0])

    def test_two_places_tracked_apart(self):
        for i in range(3):
            supervisor.report_error('heartbeat', ERR, at=T0 + i)
            supervisor.report_error('sidebar s1', ERR, at=T0 + i)
            supervisor.errors_round_end(at=T0 + i)
        self.assertEqual(len(self.sent), 2)

    def test_state_survives_a_restart(self):
        """The count lives in supervisor/errors.json, so an os.execv restart (U2) does not re-arm the alert."""
        self.night(3)
        with open(os.path.join(supervisor.SUP_DIR, 'errors.json')) as f:
            self.assertIn('morning report', json.load(f)['errors'])
        self.night(10, start=T0 + 180)
        self.assertEqual(len(self.sent), 1)


class Manager(Base):
    def setUp(self):
        super().setUp()
        supervisor.jsave(supervisor.QUEUE, {'manager_surface': 'mgr'})

    def test_manager_gets_the_wake_not_telegram(self):
        self.night(3)
        self.assertEqual(self.sent, [])
        state = supervisor.jload(os.path.join(supervisor.SUP_DIR, 'errors.json'), {})
        self.assertIn("morning report keeps failing", state.get('wake', ''))
        pasted = []
        be = mock.Mock(paste=lambda s, text: pasted.append(text) or True)
        with mock.patch.object(supervisor, 'idle', return_value=True), \
                mock.patch.object(supervisor, 'safe_to_clear', return_value=False), \
                mock.patch.object(supervisor, 'bk', return_value=be):
            supervisor.deliver_error_wake(supervisor.jload(supervisor.QUEUE, {}), at=T0 + 200)
            supervisor.deliver_error_wake(supervisor.jload(supervisor.QUEUE, {}), at=T0 + 260)
        self.assertEqual(len(pasted), 1)
        self.assertIn('keeps failing', pasted[0])

    def test_undelivered_wake_goes_to_owner_after_a_while(self):
        self.night(3)
        with mock.patch.object(supervisor, 'idle', return_value=False):  # manager tab busy / gone
            supervisor.deliver_error_wake(supervisor.jload(supervisor.QUEUE, {}), at=T0 + 300)
            self.assertEqual(self.sent, [])
            supervisor.deliver_error_wake(supervisor.jload(supervisor.QUEUE, {}), at=T0 + 120 + 16 * 60)
            supervisor.deliver_error_wake(supervisor.jload(supervisor.QUEUE, {}), at=T0 + 120 + 20 * 60)
        self.assertEqual(len(self.sent), 1, self.sent)
        self.assertIn('keeps failing', self.sent[0])


class Shown(Base):
    """`supervisor status` and `doctor` name a step that keeps failing (the alert sends people to doctor)."""
    def status(self):
        out = io.StringIO()
        with mock.patch.object(supervisor, 'running_pid', return_value=4242), \
                mock.patch.object(supervisor, 'old_code', return_value=None), redirect_stdout(out):
            supervisor.cli(['status'])
        return '\n'.join(ln for ln in out.getvalue().splitlines() if not ln.startswith('['))  # not the log tail

    def doctor(self):
        supervisor.jsave(supervisor.HEARTBEAT, {'ts': T0, 'pid': 4242})
        with mock.patch.object(doctor, '_pid_running', return_value=4242), \
                mock.patch.object(supervisor, 'old_code', return_value=None), \
                mock.patch.object(supervisor, 'live', return_value=True):
            return doctor.c_supervisor(T0 + 5)

    def test_named_while_failing(self):
        self.night(3)
        self.assertIn(f"the supervisor's morning report keeps failing: {ERR} (3 times since {hhmm(T0)})", self.status())
        c = self.doctor()
        self.assertEqual(c['status'], doctor.WARN)
        self.assertIn('morning report keeps failing', c['detail'])

    def test_quiet_before_the_alert_and_after_recovery(self):
        self.night(2)
        self.assertNotIn('keeps failing', self.status())
        self.assertEqual(self.doctor()['status'], doctor.OK)
        self.night(1, start=T0 + 120)
        supervisor.errors_round_end(at=T0 + 300)
        self.assertNotIn('keeps failing', self.status())
        self.assertEqual(self.doctor()['status'], doctor.OK)


class Wired(Base):
    def test_tick_errors_go_through_report_error(self):
        """tick()'s guarded steps log via report_error, so a failing morning report collapses."""
        with mock.patch.object(supervisor, 'morning_report', side_effect=KeyError('check')), \
                mock.patch.object(supervisor, 'lanes', return_value=[]), \
                mock.patch.object(supervisor, 'write_heartbeat'):
            for i in range(5):
                supervisor.tick(at=T0 + i * 60)
                supervisor.errors_round_end(at=T0 + i * 60)
        errs = [ln for ln in self.log() if 'ERROR morning report' in ln]
        self.assertEqual(len(errs), 1, self.log())
        self.assertEqual(len(self.sent), 1)


if __name__ == '__main__':
    unittest.main()
