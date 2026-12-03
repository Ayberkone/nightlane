"""fix-wake-once U2: the review walk. 30 supervisor ticks, one a minute, over 3 lanes that finish at different
times: the manager is woken exactly 3 times, once per lane, each wake naming only its own lane — also when the
supervisor is stopped right after every wake and a new one takes over. Fake clock passed in; no wall clock."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import unittest
from unittest import mock

import test_wake_once_u1 as u1  # noqa: E402  module import: its test classes must not run twice
from nightlane import supervisor  # noqa: E402

T0 = u1.T0
FINISH = {'A': 2, 'B': 11, 'C': 20}  # lane → the tick (minute) before which it finished


class Walk(u1.Base):
    def walk(self, tick):
        """30 ticks; each lane's finished state appears just before its tick. → the tick number of every wake."""
        woke_at = []
        for k in range(30):
            for name, n in FINISH.items():
                if n == k:
                    self.lane(name, T0 + 60 * k - 30)
            before = len(self.wakes)
            tick(T0 + 60 * k)
            woke_at += [k] * (len(self.wakes) - before)
        return woke_at

    def check(self, woke_at):
        self.assertEqual(len(self.wakes), 3, self.wakes)
        for name in FINISH:
            self.assertEqual(len(self.ends(name)), 1, self.wakes)
            self.assertEqual(self.log().count(f'ALERT end:NIGHTLANE-{name}.md'), 1, self.log())
            self.assertEqual(len(self.mem(name).get('woken') or []), 1)
            self.assertNotIn('wake', self.mem(name))
        for w in self.wakes:  # no wake repeats an earlier lane
            self.assertEqual(sum(f'NIGHTLANE-{n}.md finished' in w for n in FINISH), 1, w)
        self.assertEqual(len(set(woke_at)), 3, woke_at)  # three different ticks
        self.assertEqual(woke_at, sorted(woke_at))
        for k, n in zip(woke_at, sorted(FINISH.values())):
            self.assertGreaterEqual(k, n)  # never before its lane finished

    def test_30_ticks_3_lanes_finishing_at_different_times_wake_the_manager_exactly_3_times(self):
        self.check(self.walk(lambda at: supervisor.tick(at=at)))

    def test_the_same_walk_with_the_supervisor_stopped_right_after_every_wake_is_still_3_wakes(self):
        def tick(at):
            n = len(self.wakes)

            def tidy(*a, **k):
                if len(self.wakes) > n:  # this tick typed a wake: the process dies before the tick ends
                    raise u1.Killed()
            with mock.patch.object(supervisor, 'tidy_manager', side_effect=tidy):
                try:
                    supervisor.tick(at=at)
                except u1.Killed:
                    pass
        self.check(self.walk(tick))


if __name__ == '__main__':
    unittest.main()
