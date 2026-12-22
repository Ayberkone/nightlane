"""R3 (finished-but-wanted): a tick gap is not always the Mac asleep.

slept_deadline (U2a) moved every live lane's deadline by any gap since the last saved tick. The gap also appears when
the supervisor was simply not running (Mac awake, lanes working), and when a lane was started after the gap began:
a 6 h lane started Monday after the supervisor stopped on Friday got a deadline on Wednesday. Now only the part of
the gap the Mac really slept (wall gap − monotonic gap) and the lane existed moves its deadline. Same harness as
test_nightlane_supervisor.py (fake cmux, no real agent, no sleep)."""
import datetime as dt, os, sys, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_nightlane_supervisor as base  # noqa: E402
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _rj, _wj  # noqa: E402
from nightlane import core  # noqa: E402  (mono_now: the monotonic clock the supervisor reads)


class OnlyRealSleepMovesDeadline(unittest.TestCase):
    def setUp(self):
        base.Supervisor.setUp(self)

    def setmem(self, **kv):
        p = os.path.join(self.state, 'supervisor', 'mem.json')
        os.makedirs(os.path.dirname(p), exist_ok=True)
        m = _rj(p) if os.path.exists(p) else {}
        m.update(kv); _wj(p, m)

    def deadline(self, s='LANE'):
        return dt.datetime.fromisoformat(self.st(s)['deadline'])

    def age(self, hours):
        self.patch(started=(dt.datetime.now() - dt.timedelta(hours=hours)).isoformat(timespec='seconds'))

    def test_supervisor_down_with_the_mac_awake_leaves_the_deadline_alone(self):
        self.start(); self.age(8)
        before = self.st()['deadline']
        # 6 h on the wall clock and 6 h on the monotonic clock: the Mac was awake, only the supervisor was gone
        self.setmem(**{'~tick': {'at': time.time() - 6 * 3600, 'mono': core.mono_now() - 6 * 3600}})
        self.sup('tick')
        self.assertEqual(self.st()['deadline'], before)
        self.assertNotIn('deadline moved', self.lane_log())

    def test_real_sleep_inside_the_gap_moves_the_deadline_by_the_sleep_only(self):
        self.start(); self.age(8)
        before = self.deadline()
        # 3 h wall gap, 1 h of it awake → slept 2 h
        self.setmem(**{'~tick': {'at': time.time() - 3 * 3600, 'mono': core.mono_now() - 3600}})
        self.sup('tick')
        self.assertAlmostEqual((self.deadline() - before).total_seconds(), 7200, delta=90)
        self.assertRegex(self.lane_log(), r'deadline moved to \d\d:\d\d \(slept 1[12]\d min\)')

    def test_a_lane_started_after_a_weekend_asleep_keeps_its_window(self):
        self.start()  # started just now
        before = self.st()['deadline']
        # the Mac slept 60 h since the supervisor's last tick, all before this lane existed
        self.setmem(**{'~tick': {'at': time.time() - 60 * 3600, 'mono': core.mono_now() - 30}})
        self.sup('tick')
        self.assertEqual(self.st()['deadline'], before)

    def test_a_lane_started_mid_sleep_gets_only_its_own_part(self):
        self.start(); self.age(2)
        before = self.deadline()
        self.setmem(**{'~tick': {'at': time.time() - 10 * 3600, 'mono': core.mono_now() - 30}})
        self.sup('tick')
        self.assertAlmostEqual((self.deadline() - before).total_seconds(), 7200, delta=90)

    def test_the_tick_saves_the_monotonic_clock(self):
        self.start()
        self.sup('tick')
        p = os.path.join(self.state, 'supervisor', 'mem.json')
        self.assertIsInstance(_rj(p)['~tick'].get('mono'), (int, float))


for _n, _f in vars(base.Supervisor).items():  # borrow the helpers, not the tests
    if callable(_f) and not _n.startswith('test_') and _n not in OnlyRealSleepMovesDeadline.__dict__:
        setattr(OnlyRealSleepMovesDeadline, _n, _f)


if __name__ == '__main__':
    unittest.main()
