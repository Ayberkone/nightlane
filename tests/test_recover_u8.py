"""fix-disaster-recovery U8 (W122): after a reboot. On supervisor start, live tab lanes whose heartbeat predates the
boot are recovered like after a cmux crash; cmux not running → said once, the headless fallback rule applies.
`nightlane doctor` gets one `recovery:` line."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from _fsutil import _wj  # noqa: E402

from nightlane import backends, doctor, recover  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402
from test_recover_u3 import CrashedCmux  # noqa: E402
from test_recover_u4 import surfaces  # noqa: E402

BEAT = dt.datetime(2026, 12, 1, 22, 50).timestamp()   # the lanes' last heartbeat
BOOT = dt.datetime(2026, 12, 1, 23, 5).timestamp()    # the Mac came back
AT = BOOT + 120                                        # the first supervisor tick (launchd at login)
DEADLINE = '2026-12-02T07:00:00'


class BootTime(unittest.TestCase):
    def test_macos_sysctl(self):
        out = '{ sec = 1795824069, usec = 980804 } Sat Nov 28 03:01:09 2026\n'
        run = lambda argv, **k: subprocess.CompletedProcess(argv, 0, out, '')  # noqa: E731
        self.assertEqual(recover.boot_time(run, proc='/nonexistent'), 1795824069.0)

    def test_linux_proc_stat(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, 'stat')
        with open(p, 'w') as f:
            f.write('cpu 1 2 3\nbtime 1700000000\nprocesses 9\n')
        self.assertEqual(recover.boot_time(lambda *a, **k: None, proc=p), 1700000000.0)

    def test_unknown(self):
        def boom(*a, **k):
            raise OSError('no sysctl')
        self.assertIsNone(recover.boot_time(boom, proc='/nonexistent'))
        bad = lambda argv, **k: subprocess.CompletedProcess(argv, 1, '', 'x')  # noqa: E731
        self.assertIsNone(recover.boot_time(bad, proc='/nonexistent'))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        sup_dir = os.path.join(self.state, 'supervisor')
        os.makedirs(sup_dir)
        self.alerts, self.resumed, self.logs = [], [], []
        self.tree = surfaces('A', 'B', 'C', 'M')
        for mod, name, val in ((ap, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sup_dir),
                               (sup, 'QUEUE', os.path.join(sup_dir, 'queue.json')),
                               (sup, 'MEM', os.path.join(sup_dir, 'mem.json')),
                               (sup, 'slog', self.logs.append),
                               (sup, 'alert', lambda m, key, msg, en, **k: self.alerts.append((key, msg))),
                               (sup, 'run_resume', lambda s, name, why, crash_at=None:
                                self.resumed.append((s, crash_at))),
                               (sup, 'booted', lambda: BOOT),
                               (recover, 'app_pid', lambda: None),
                               (recover, 'tree', lambda b: list(self.tree) if self.tree else None)):
            p = mock.patch.object(mod, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(backends.use, None)
        for k in ('NIGHTLANE_SUP_AUTO_RECOVER', 'NIGHTLANE_SUP_FALLBACK_AFTER'):
            os.environ.pop(k, None)
        self.lane('A', BEAT)
        self.lane('B', BEAT - 300)
        self.lane('C', BOOT + 60)  # already alive again after the boot (started by hand): not part of it
        _wj(sup.QUEUE, {'manager_surface': 'M', 'manager_session': 'sid-m'})
        self.fake = CrashedCmux({'A': 'shell', 'B': 'shell', 'C': 'agent', 'M': 'shell'})
        backends.use(self.fake)
        self.mem = {}

    def lane(self, tab, beat, **extra):
        st = {'goal': f'/w/lane-{tab}/NIGHTLANE-lane-{tab}.md', 'status': 'running', 'cycle': 4,
              'deadline': DEADLINE, 'backend': 'cmux', 'repo': f'/w/lane-{tab}', 'agent_session': f'sid-{tab}',
              'heartbeat': int(beat), 'cycle_started': int(beat) - 60,
              'launch': {'cwd': f'/w/lane-{tab}', 'env': {}, 'permission_mode': 'auto', 'agent': 'claude'}}
        st.update(extra)
        _wj(os.path.join(self.state, f'{tab}.json'), st)

    def tick(self, at, hold=None):
        return sup.auto_recover(list(sup.lanes()), self.mem, at, hold)

    def typed(self):
        return [c[1] for c in self.fake.calls if c[0] in ('send_text', 'paste', 'send_key', 'new_tab')]


class AfterReboot(Base):
    def test_lanes_older_than_the_boot_come_back(self):
        self.assertEqual(self.tick(AT), set())        # restart seen; tabs settle first
        self.assertEqual(self.typed(), [])
        self.assertIn('restarted at 23:05', ' '.join(self.logs))
        done = self.tick(AT + 31)
        self.assertEqual(done, {'A', 'B', 'M'})
        self.assertEqual(self.typed(), ['A', 'B', 'M'])  # C runs an agent: never typed into
        self.assertEqual([s for s, _ in self.resumed], ['A', 'B'])
        self.assertEqual({c for _, c in self.resumed}, {BEAT})  # crash time = the last heartbeat before the boot
        self.assertEqual(len(self.alerts), 1)
        self.assertIn('restarted at 22:50', self.alerts[0][1])

    def test_once_per_boot(self):
        self.tick(AT)
        self.tick(AT + 31)
        n = len(self.typed())
        self.fake.agents.update(A='shell')            # later the lane turns shell again → no second boot recovery
        self.assertEqual(self.tick(AT + 600), set())
        self.assertEqual(len(self.typed()), n)
        self.assertEqual(self.mem['~recover'].get('boot'), BOOT)

    def test_no_lane_older_than_the_boot_does_nothing(self):
        self.lane('A', BOOT + 10)
        self.lane('B', BOOT + 10)
        self.tick(AT)
        self.assertEqual(self.tick(AT + 400), set())
        self.assertEqual(self.typed(), [])
        self.assertEqual(self.alerts, [])

    def test_boot_unknown_does_nothing(self):
        with mock.patch.object(sup, 'booted', lambda: None):
            self.tick(AT)
            self.assertEqual(self.tick(AT + 400), set())
        self.assertEqual(self.typed(), [])

    def test_auto_recover_off(self):
        os.environ['NIGHTLANE_SUP_AUTO_RECOVER'] = '0'
        self.addCleanup(os.environ.pop, 'NIGHTLANE_SUP_AUTO_RECOVER', None)
        self.tick(AT)
        self.assertEqual(self.tick(AT + 400), set())
        self.assertEqual(self.typed(), [])

    def test_finished_and_headless_lanes_are_not_part_of_it(self):
        self.lane('A', BEAT, status='done')
        self.lane('B', BEAT, backend='headless')
        self.assertEqual(recover.before_boot(BOOT, AT), [])


class CmuxNotRunning(Base):
    def setUp(self):
        super().setUp()
        self.tree = None
        self.mem['~backend'] = {'cmux:': {'state': 'down', 'why': 'socket gone', 'since': AT, 'name': 'cmux'}}

    def test_said_once_with_the_headless_time(self):
        self.tick(AT)
        self.tick(AT + 60)
        self.tick(AT + 120)
        boot_alerts = [a for a in self.alerts if a[0].startswith('reboot:')]
        self.assertEqual(len(boot_alerts), 1)
        self.assertEqual(boot_alerts[0][1], 'the computer restarted at 23:05 and cmux is not running — 2 lanes wait '
                                            'for it: open cmux and they come back in their tabs, else they carry on '
                                            'headless at 23:22')
        self.assertEqual(self.typed(), [])            # nothing typed while cmux is down

    def test_fallback_off_says_so(self):
        with mock.patch.object(sup, 'fallback_after', lambda: None):
            self.tick(AT)
        self.assertIn('moving to headless is off', self.alerts[0][1])

    def test_turkish(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANG': 'tr'}):
            from nightlane.i18n import t
            msg = t('sup.reboot_down', at='23:05', backend='cmux', n=2, move='23:22')
        self.assertIn('yeniden başladı', msg)


class DoctorLine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.agents = os.path.join(self.tmp, 'LaunchAgents')
        os.makedirs(self.agents)
        p = mock.patch.object(ap, 'STATE_DIR', self.state)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop('NIGHTLANE_SUP_AUTO_RECOVER', None)
        self.env = {'NIGHTLANE_LAUNCHD_DIR': self.agents}
        _wj(os.path.join(self.state, 'A.json'), {
            'goal': '/w/lane-a/NIGHTLANE-lane-a.md', 'status': 'running', 'deadline': DEADLINE, 'backend': 'cmux',
            'agent_session': 'sid-a', 'launch': {'agent': 'claude'}})

    def plist(self):
        with open(os.path.join(self.agents, f'{sup.LAUNCHD_LABEL}.plist'), 'w') as f:
            f.write('<plist/>')

    def check(self):
        return doctor.c_recovery('darwin', self.env, now=BOOT)

    def test_ready(self):
        self.plist()
        r = self.check()
        self.assertEqual((r['name'], r['status']), ('recovery', 'ok'))
        self.assertTrue(r['detail'].startswith('ready'))

    def test_no_launchd(self):
        r = self.check()
        self.assertEqual(r['status'], 'warn')
        self.assertIn('no supervisor starts at login', r['detail'])
        self.assertIn('nightlane supervisor install-launchd', r['fix'])

    def test_lane_without_session_id(self):
        self.plist()
        _wj(os.path.join(self.state, 'B.json'), {
            'goal': '/w/lane-b/NIGHTLANE-lane-b.md', 'status': 'running', 'deadline': DEADLINE, 'backend': 'cmux'})
        r = self.check()
        self.assertEqual(r['status'], 'warn')
        self.assertIn('1 live lane(s) without a recorded session id (lane-b)', r['detail'])

    def test_linux_unit(self):
        d = os.path.join(self.tmp, 'systemd')
        os.makedirs(d)
        r = doctor.c_recovery('linux', {'NIGHTLANE_SYSTEMD_DIR': d}, now=BOOT)
        self.assertIn('install-systemd', r['fix'])
        open(os.path.join(d, sup.SYSTEMD_UNIT), 'w').close()
        self.assertEqual(doctor.c_recovery('linux', {'NIGHTLANE_SYSTEMD_DIR': d}, now=BOOT)['status'], 'ok')

    def test_supervisor_refused_by_cmux_is_not_ready(self):
        self.plist()
        sup_dir = os.path.join(self.tmp, 'sup')
        os.makedirs(sup_dir)
        hb = os.path.join(sup_dir, 'heartbeat.json')
        _wj(hb, {'backends': {'cmux:': {'state': 'refused', 'name': 'cmux'}}})
        with mock.patch.object(sup, 'HEARTBEAT', hb):
            r = self.check()
        self.assertEqual(r['status'], 'warn')
        self.assertIn('cannot reach cmux', r['detail'])

    def test_auto_recover_off(self):
        self.plist()
        with mock.patch.dict(os.environ, {'NIGHTLANE_SUP_AUTO_RECOVER': 'off'}):
            r = self.check()
        self.assertIn('automatic recovery is off', r['detail'])

    def test_in_diagnose_only_with_lanes(self):
        self.assertIn('recovery', doctor.LANE_ONLY)


if __name__ == '__main__':
    unittest.main()
