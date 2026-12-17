"""The supervisor watches the machine's load so nobody has to (s43: "check load stays < 3x cores while 4 lanes run").
Each tick keeps today's peak 1-min load with the lanes running then, and the load at the most lanes at once;
`supervisor status` prints it; a load over LOAD_FACTOR x cores for LOAD_SECS alerts once a day. Fake load, fake clock."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, unittest  # noqa: E401
from unittest import mock

from nightlane import supervisor  # noqa: E402

T0 = dt.datetime(2026, 12, 16, 9, 0).timestamp()
RUN, DONE = {'status': 'running', 'goal': 'g'}, {'status': 'finished', 'goal': 'g'}


class LoadWatch(unittest.TestCase):
    def setUp(self):
        for name, v in (('LOAD_FACTOR', 3), ('LOAD_SECS', 300)):
            p = mock.patch.object(supervisor, name, v)
            p.start()
            self.addCleanup(p.stop)
        self.notify = mock.patch.object(supervisor.ap, 'notify').start()
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(supervisor, 'slog').start()

    def watch(self, mem, at, load, lanes):
        return supervisor.watch_load([(f's{i}', st) for i, st in enumerate(lanes)], mem, at, load=load, cores=14)

    def test_the_suite_never_reads_the_machines_load(self):
        """16 Dec: lanes beside the suite put the machine at load 114; four supervisor tests that count notices got a
        real load notice. The sandbox's NIGHTLANE_SUP_LOAD stands in for the machine's load."""
        self.assertEqual(_os.environ.get('NIGHTLANE_SUP_LOAD'), '0')
        mem = {}
        with mock.patch.object(supervisor.os, 'getloadavg', return_value=(500.0, 500.0, 500.0)):
            for k in range(4):
                supervisor.watch_load([('s0', RUN)], mem, T0 + 200 * k, cores=14)
        self.notify.assert_not_called()
        self.assertEqual(mem['~load']['peak'], 0)

    def test_a_set_load_stands_in_for_the_machines(self):
        mem = {}
        with mock.patch.dict(_os.environ, {'NIGHTLANE_SUP_LOAD': '50'}), \
                mock.patch.object(supervisor.os, 'getloadavg', return_value=(1.0, 1.0, 1.0)):
            for k in range(3):
                supervisor.watch_load([('s0', RUN)], mem, T0 + 200 * k, cores=14)
        self.assertEqual(mem['~load']['peak'], 50)
        self.assertEqual(self.notify.call_count, 1)

    def test_peak_and_the_most_lanes_at_once_are_kept_for_the_day(self):
        mem = {}
        self.watch(mem, T0, 6.0, [RUN])
        self.watch(mem, T0 + 60, 11.2, [RUN, RUN, DONE])
        self.watch(mem, T0 + 120, 9.5, [RUN, RUN, RUN, RUN])
        w = self.watch(mem, T0 + 180, 8.0, [RUN, RUN, RUN, RUN])
        self.assertEqual((w['peak'], w['peak_lanes']), (11.2, 2))
        self.assertEqual((w['most_lanes'], w['most_lanes_load']), (4, 9.5))
        self.notify.assert_not_called()

    def test_a_new_day_starts_over(self):
        mem = {}
        self.watch(mem, T0, 30.0, [RUN])
        w = self.watch(mem, T0 + 86400, 2.0, [])
        self.assertEqual((w['peak'], w['most_lanes']), (2.0, 0))

    def test_load_over_three_times_cores_for_five_minutes_alerts_once(self):
        mem = {}
        for k in range(0, 600, 60):
            self.watch(mem, T0 + k, 50.0, [RUN] * 4)
        self.assertEqual(self.notify.call_count, 1)
        self.assertIn('50', self.notify.call_args.args[0])
        self.assertIn('14', self.notify.call_args.args[0])

    def test_a_short_spike_does_not_alert(self):
        mem = {}
        self.watch(mem, T0, 50.0, [RUN])
        self.watch(mem, T0 + 120, 50.0, [RUN])
        self.watch(mem, T0 + 180, 10.0, [RUN])  # back under: the clock restarts
        self.watch(mem, T0 + 240, 50.0, [RUN])
        self.watch(mem, T0 + 480, 50.0, [RUN])
        self.notify.assert_not_called()

    def test_factor_zero_never_alerts(self):
        supervisor.LOAD_FACTOR = 0
        mem = {}
        for k in range(0, 900, 60):
            self.watch(mem, T0 + k, 500.0, [RUN])
        self.notify.assert_not_called()

    def test_status_line(self):
        mem = {}
        now = dt.datetime.now().timestamp()
        self.watch(mem, now, 11.2, [RUN] * 4)
        line = supervisor.load_line(mem)
        self.assertIn('load today: peak 11.2', line)
        self.assertIn('(4 lanes running)', line)
        self.assertIn('most lanes at once: 4', line)
        self.assertIn('alert over 42 (3× 14 cores)', line)
        self.assertIsNone(supervisor.load_line({'~load': {'day': '2000-01-01', 'peak': 1}}))
        one = {}
        self.watch(one, now, 3.0, [RUN])
        self.assertIn('(1 lane running)', supervisor.load_line(one))

    def test_the_tick_watches_the_load(self):
        with mock.patch.object(supervisor, 'watch_load', side_effect=RuntimeError('x')) as wl, \
                mock.patch.object(supervisor, 'report_error') as re_:
            supervisor.tick(at=T0)  # the sandbox's empty state: no lane, no tab, no manager
        wl.assert_called_once()
        self.assertEqual(re_.call_args_list[0].args[0], 'load watch')


if __name__ == '__main__':
    unittest.main()
