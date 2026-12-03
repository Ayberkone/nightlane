"""fix-tile-lanes U1 (W93): a lane always has a supervisor. `nightlane start` ensures the supervisor once the lane's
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
            with self.hb(ts):
                self.assertEqual(supervisor.down_line(at=NOW),
                                 'supervisor: not running — nightlane supervisor ensure')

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
