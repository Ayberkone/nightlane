"""A lane always has a supervisor. `nightlane start` ensures the supervisor once the lane's
state is saved (oneshot's own ensure ran before that, saw no live lane and returned), and `nightlane status` says
`supervisor: not running — nightlane supervisor ensure` while a lane is live and no supervisor heartbeat is fresh."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, sys, tempfile, unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')))
from nightlane import core, i18n, supervisor  # noqa: E402

NOW = 1_800_000_000


class StartEnsures(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-demo.md')
        with open(self.goal, 'w') as f:
            f.write('# goal\n- [ ] U1 a\n')
        for p in (mock.patch.object(core, 'STATE_DIR', self.tmp),
                  mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'tab-u1', 'NIGHTLANE_NO_CAFFEINATE': '1',
                                               'HOME': self.tmp})):
            p.start()
            self.addCleanup(p.stop)

    def start(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = core.cli(['start', self.goal, '--for', '1h', '--no-baseline'])
        return rc, out.getvalue()

    def test_start_calls_ensure_once_after_the_state_is_saved(self):
        seen = []
        with mock.patch.object(supervisor, 'ensure', side_effect=lambda: seen.append(core.load('tab-u1'))) as ens:
            rc, out = self.start()
        self.assertEqual(rc, 0, out)
        ens.assert_called_once_with()
        self.assertEqual(seen[0]['status'], 'running')  # the lane was already on disk, so ensure() sees it live

    def test_a_failing_ensure_does_not_fail_the_start(self):
        err = io.StringIO()
        with mock.patch.object(supervisor, 'ensure', side_effect=OSError('boom')), redirect_stderr(err):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = core.cli(['start', self.goal, '--for', '1h', '--no-baseline'])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn('could not start the supervisor', err.getvalue())

    def test_a_refused_start_does_not_ensure(self):
        with mock.patch.object(supervisor, 'ensure') as ens:
            self.start()
            ens.reset_mock()
            rc, _ = self.start()  # already running in this tab
        self.assertEqual(rc, 1)
        ens.assert_not_called()


class DownLine(unittest.TestCase):
    def hb(self, ts):
        return mock.patch.object(supervisor, 'jload', side_effect=lambda path, d=None: (
            ({'ts': ts} if ts else {}) if path == supervisor.HEARTBEAT else d))

    def test_fresh_heartbeat_says_nothing(self):
        with self.hb(NOW - 30):
            self.assertIsNone(supervisor.down_line(at=NOW))

    def test_stale_or_missing_heartbeat_names_the_command(self):
        for ts in (NOW - 3600, None):
            with self.hb(ts), mock.patch.object(supervisor, 'running_pid', return_value=None):
                self.assertEqual(supervisor.down_line(at=NOW),
                                 'supervisor: not running — nightlane supervisor ensure')

    def test_a_held_lock_with_a_stale_heartbeat_is_a_long_tick_not_down(self):
        # 22 Dec: one tick at load ~96 ran past 3 ticks; status --all said "not running" while pid 66808 held the lock
        with self.hb(NOW - 300), mock.patch.object(supervisor, 'running_pid', return_value=66808):
            line = supervisor.down_line(at=NOW)
        self.assertNotIn('not running', line)
        self.assertEqual(line, 'supervisor: running (pid 66808), but its last tick ended 5 min ago: a tick runs long '
                               'under heavy load')
        with self.hb(None), mock.patch.object(supervisor, 'running_pid', return_value=66808):
            self.assertIsNone(supervisor.down_line(at=NOW))  # just started: no tick has ended yet
        with self.hb(NOW - 300), mock.patch.object(supervisor, 'running_pid', return_value=-1):
            self.assertIn('running (pid ?)', supervisor.down_line(at=NOW))

    def test_the_real_lock_holds_off_the_line(self):
        import fcntl
        import shutil
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        pid_file = os.path.join(d, 'pid')
        with mock.patch.object(supervisor, 'PID', pid_file), self.hb(NOW - 600):
            self.assertIn('not running', supervisor.down_line(at=NOW))
            with open(pid_file, 'w') as f:  # what run() does: the pid in the file, the flock held while it runs
                f.write('4242')
                f.flush()
                fcntl.flock(f, fcntl.LOCK_EX)
                self.assertIn('supervisor: running (pid 4242), but its last tick ended 10 min ago',
                              supervisor.down_line(at=NOW))

    def test_turkish_string_kept_in_step(self):
        self.assertIn('sup.not_running', i18n.STRINGS['tr'])
        self.assertIn('nightlane supervisor ensure', i18n.t('sup.not_running', 'tr'))


class StatusLine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-demo.md')
        with open(self.goal, 'w') as f:
            f.write('# goal\n- [ ] U1 a\n')
        for p in (mock.patch.object(core, 'STATE_DIR', self.tmp),
                  mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'tab-s'})):
            p.start()
            self.addCleanup(p.stop)

    def status(self, lane_status, down):
        core.save({'status': lane_status, 'goal': self.goal, 'cycle': 2, 'max_cycles': 9, 'surface': 'tab-s'}, 'tab-s')
        out = io.StringIO()
        with mock.patch.object(supervisor, 'down_line', return_value=down), redirect_stdout(out):
            core.cli(['status'])
        return out.getvalue()

    def test_live_lane_and_stale_heartbeat_prints_the_line(self):
        self.assertIn('supervisor: not running — nightlane supervisor ensure', self.status('running', 'supervisor: not running — nightlane supervisor ensure'))

    def test_fresh_heartbeat_prints_nothing(self):
        self.assertNotIn('supervisor:', self.status('running', None))

    def test_finished_lane_never_prints_it(self):
        self.assertNotIn('supervisor:', self.status('finished', 'supervisor: not running — nightlane supervisor ensure'))

    def test_status_all_prints_it_when_a_lane_is_live(self):
        core.save({'status': 'running', 'goal': self.goal, 'cycle': 2, 'max_cycles': 9}, 'tab-a')
        out = io.StringIO()
        with mock.patch.object(supervisor, 'down_line', return_value='supervisor: not running — nightlane supervisor ensure'), \
                redirect_stdout(out):
            core.cli(['status', '--all'])
        self.assertIn('supervisor: not running', out.getvalue())


if __name__ == '__main__':
    unittest.main()
