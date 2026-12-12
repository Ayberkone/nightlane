"""The supervisor knows which code it runs — package version + a fingerprint of the installed files, taken
at startup, in heartbeat.json; `supervisor status` and `doctor` warn when the files on disk changed since."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, shutil, sys, tempfile, unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
import nightlane  # noqa: E402
from nightlane import core, doctor, supervisor  # noqa: E402


class Fingerprint(unittest.TestCase):
    def setUp(self):
        self.pkg = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.pkg, True)
        os.makedirs(os.path.join(self.pkg, 'backends'))
        os.makedirs(os.path.join(self.pkg, '__pycache__'))
        for p in ('a.py', 'backends/b.py', '__pycache__/a.cpython-39.pyc', 'notes.txt'):
            with open(os.path.join(self.pkg, p), 'w') as f:
                f.write('x = 1\n')

    def fp(self):
        return supervisor.code_fingerprint(self.pkg)

    def test_same_files_same_fingerprint(self):
        self.assertEqual(self.fp(), self.fp())

    def test_a_changed_file_changes_it(self):
        before = self.fp()
        with open(os.path.join(self.pkg, 'backends', 'b.py'), 'w') as f:
            f.write('x = 22\n')
        self.assertNotEqual(before, self.fp())

    def test_a_touched_file_changes_it(self):
        before = self.fp()
        p = os.path.join(self.pkg, 'a.py')
        st = os.stat(p)
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        self.assertNotEqual(before, self.fp())

    def test_a_new_file_changes_it(self):
        before = self.fp()
        with open(os.path.join(self.pkg, 'c.py'), 'w') as f:
            f.write('')
        self.assertNotEqual(before, self.fp())

    def test_bytecode_and_other_files_do_not_count(self):
        before = self.fp()
        for p in ('__pycache__/a.cpython-39.pyc', 'notes.txt'):
            with open(os.path.join(self.pkg, p), 'w') as f:
                f.write('changed')
        self.assertEqual(before, self.fp())

    def test_real_package_has_one(self):
        self.assertTrue(supervisor.code_fingerprint())


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp, True)
        sup = os.path.join(self.tmp, 'supervisor')
        envp = mock.patch.dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_SUP_NO_DAEMON='1',
                               NIGHTLANE_CONFIG=os.devnull)
        envp.start(); self.addCleanup(envp.stop)
        for p in (mock.patch.object(core, 'STATE_DIR', self.tmp), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'MEM', os.path.join(sup, 'mem.json')),
                  mock.patch.object(supervisor, 'PID', os.path.join(sup, 'pid')),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')),
                  mock.patch.object(supervisor, 'HEARTBEAT', os.path.join(sup, 'heartbeat.json')),
                  mock.patch.object(supervisor, '_STARTED', None),
                  # This suite runs in a lane's worktree; `ensure` would start the installed copy instead
                  mock.patch.object(supervisor, 'lane_copy', return_value=False)):
            p.start(); self.addCleanup(p.stop)
        self.now = 1_800_000_000

    def beat(self, fp_at_start, fp_now):
        with mock.patch.object(supervisor, 'code_fingerprint', return_value=fp_at_start):
            supervisor.write_heartbeat(self.now - 30, [])
        hb = supervisor.jload(supervisor.HEARTBEAT, {})
        hb['pid'] = 4242  # the supervisor these tests say holds the lock wrote it
        supervisor.jsave(supervisor.HEARTBEAT, hb)
        return mock.patch.object(supervisor, 'code_fingerprint', return_value=fp_now)


class Warn(Base):

    def test_heartbeat_carries_version_and_fingerprint(self):
        with mock.patch.object(supervisor, 'code_fingerprint', return_value='abc123'):
            supervisor.write_heartbeat(self.now, [])
        hb = supervisor.jload(supervisor.HEARTBEAT, {})
        self.assertEqual(hb['version'], nightlane.__version__)
        self.assertEqual(hb['code'], 'abc123')
        self.assertIsInstance(hb['started'], int)

    def test_old_code_named_when_files_changed(self):
        with self.beat('old', 'new'):
            msg = supervisor.old_code()
        self.assertIn('older code than is installed', msg)
        self.assertIn('nightlane supervisor ensure', msg)

    def test_quiet_when_equal(self):
        with self.beat('same', 'same'):
            self.assertIsNone(supervisor.old_code())

    def test_quiet_without_a_heartbeat_or_an_old_one(self):
        self.assertIsNone(supervisor.old_code())
        supervisor.jsave(supervisor.HEARTBEAT, {'ts': self.now, 'pid': 1, 'version': 'v2-u12'})
        self.assertIsNone(supervisor.old_code())

    def status(self):
        out = io.StringIO()
        with mock.patch.object(supervisor, 'running_pid', return_value=4242), redirect_stdout(out):
            supervisor.cli(['status'])
        return out.getvalue()

    def test_status_warns_on_mismatch(self):
        with self.beat('old', 'new'):
            self.assertIn('older code than is installed', self.status())

    def test_status_quiet_when_equal(self):
        with self.beat('same', 'same'):
            self.assertNotIn('older code', self.status())

    def doctor(self):
        with mock.patch.object(doctor, '_pid_running', return_value=4242), \
                mock.patch.object(supervisor, 'live', return_value=True):
            return doctor.c_supervisor(self.now)

    def test_doctor_warns_on_mismatch(self):
        with self.beat('old', 'new'):
            c = self.doctor()
        self.assertEqual(c['status'], doctor.WARN)
        self.assertIn('older code than is installed', c['detail'] + ' ' + str(c.get('fix')))

    def test_doctor_ok_when_equal(self):
        with self.beat('same', 'same'):
            self.assertEqual(self.doctor()['status'], doctor.OK)


class EnsureRestartsOldCode(Base):
    def test_ensure_stops_an_old_supervisor_and_starts_a_new_one(self):
        with self.beat('old', 'new'), mock.patch.object(supervisor, 'running_pid', side_effect=[4242, None, None]), \
                mock.patch.object(supervisor, 'live', return_value=True), \
                mock.patch.object(supervisor.os, 'kill') as kill, \
                mock.patch.object(supervisor.subprocess, 'Popen') as popen, \
                mock.patch.dict(os.environ, NIGHTLANE_SUP_NO_DAEMON='', NIGHTLANE_LANE=''):
            supervisor.ensure()
        kill.assert_called_once_with(4242, supervisor.signal.SIGTERM)
        popen.assert_called_once()

    def test_ensure_leaves_a_current_supervisor_alone(self):
        with self.beat('same', 'same'), mock.patch.object(supervisor, 'running_pid', return_value=4242), \
                mock.patch.object(supervisor.os, 'kill') as kill, \
                mock.patch.object(supervisor.subprocess, 'Popen') as popen, \
                mock.patch.dict(os.environ, NIGHTLANE_SUP_NO_DAEMON=''):
            supervisor.ensure()
        kill.assert_not_called(); popen.assert_not_called()


if __name__ == '__main__':
    unittest.main()
