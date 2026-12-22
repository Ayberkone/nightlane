"""U2a (finished-but-wanted): time the Mac slept does not use up a lane's deadline.

Real cases: lanes revived after a sleep found their window gone and finished "deadline reached" one cycle later
with units open. The supervisor already sees the sleep (a tick gap > SLEEP_GAP × INTERVAL); it now moves every live
lane's deadline by the gap. Same harness as test_nightlane_supervisor.py (fake cmux, no real agent, no sleep)."""
import datetime as dt, os, sys, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_nightlane_supervisor as base  # noqa: E402
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _rj, _wj  # noqa: E402


class SleepMovesDeadline(unittest.TestCase):
    def setUp(self):
        base.Supervisor.setUp(self)

    def setmem(self, **kv):
        p = os.path.join(self.state, 'supervisor', 'mem.json')
        os.makedirs(os.path.dirname(p), exist_ok=True)
        m = _rj(p) if os.path.exists(p) else {}
        m.update(kv); _wj(p, m)

    def deadline(self, s='LANE'):
        return dt.datetime.fromisoformat(self.st(s)['deadline'])

    def test_a_two_hour_sleep_moves_a_live_lanes_deadline_by_two_hours(self):
        self.start()
        self.patch(started=(dt.datetime.now() - dt.timedelta(hours=3)).isoformat(timespec='seconds'))  # alive in it
        before = self.deadline()
        self.setmem(**{'~tick': {'at': time.time() - 7200}})
        self.sup('tick')
        moved = (self.deadline() - before).total_seconds()
        self.assertAlmostEqual(moved, 7200, delta=60)
        self.assertRegex(self.lane_log(), r'deadline moved to \d\d:\d\d \(slept 1[12]\d min\)')

    def test_a_two_minute_gap_leaves_the_deadline_alone(self):
        self.start()
        before = self.st()['deadline']
        self.setmem(**{'~tick': {'at': time.time() - 120}})
        self.sup('tick')
        self.assertEqual(self.st()['deadline'], before)
        self.assertNotIn('deadline moved', self.lane_log())

    def test_a_finished_lane_keeps_its_deadline(self):
        self.start(); self.patch(status='finished', finished_at=int(time.time()) - 9000)
        before = self.st()['deadline']
        self.setmem(**{'~tick': {'at': time.time() - 7200}})
        self.sup('tick')
        self.assertEqual(self.st()['deadline'], before)


for _n, _f in vars(base.Supervisor).items():  # borrow the helpers, not the tests
    if callable(_f) and not _n.startswith('test_') and _n not in SleepMovesDeadline.__dict__:
        setattr(SleepMovesDeadline, _n, _f)


if __name__ == '__main__':
    unittest.main()
