"""R1 (finished-but-wanted review): a second revive past the deadline gets the lane's original window again, not
deadline − started (which after the first revive holds the whole dead gap and keeps growing). Fake state and goal,
no agent, no tab, no sleep."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import datetime as dt, unittest
from unittest import mock

from test_finished_but_wanted_u2c import Base, GOAL_OPEN, core  # noqa: E402


class SecondRevive(Base):
    def test_a_second_revive_gets_the_original_window_not_a_bigger_one(self):
        # started 10 h ago with a 6 h window; revived once 4 h ago (deadline then 2 h ago)
        first = self.now - dt.timedelta(hours=2)
        self.put(GOAL_OPEN, status='paused', owner_took=1, paused_from='running', window=6 * 3600,
                 deadline=first.isoformat(timespec='seconds'))
        self.cli('unpause')
        self.assertAlmostEqual((self.deadline() - self.now).total_seconds(), 6 * 3600, delta=60)
        self.assertIn('a fresh 360 min window', self.lane_log())

    def test_a_record_without_window_keeps_the_first_span_for_later_revives(self):
        self.put(GOAL_OPEN, status='paused', owner_took=1, paused_from='running')  # 6 h window, no `window` key
        self.cli('unpause')
        self.assertEqual(core.load('LANE')['window'], 6 * 3600)
        later = self.now + dt.timedelta(hours=9)  # the fresh deadline passed again, revived 3 h after it
        st = core.load('LANE')
        st.update(status='paused', owner_took=1, paused_from='running')
        core.save(st, 'LANE')
        with mock.patch.object(core, 'now', return_value=later):
            self.cli('unpause')
        self.assertAlmostEqual((self.deadline() - later).total_seconds(), 6 * 3600, delta=60)

    def test_start_records_the_window(self):
        goal = self.put(GOAL_OPEN)['goal']
        with mock.patch.object(core, 'load', return_value=None), \
                mock.patch.object(core, 'lane_in_the_way', return_value=None), \
                mock.patch.object(core, 'save') as save:
            self.cli('start', goal, '--for', '3h')
        st = save.call_args[0][0]
        self.assertAlmostEqual(st['window'], 3 * 3600, delta=5)

if __name__ == '__main__':
    unittest.main()
