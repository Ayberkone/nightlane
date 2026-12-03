"""fix-wake-once U1: one manager wake per lane event, also when the supervisor is stopped right after the wake.

The evidence, 3 Dec: a lane finished 11:18:56 and its end alert was raised once (11:23:32). At 11:29:54 the supervisor
typed the wake into the manager tab, and in the same second `ensure` stopped it to start newer code. The tick saved
its memory only at its very end, so the stop came between "wake typed" and "wake remembered": the next supervisor
read the wake as still pending and typed it again at 11:31:03.

Now the memory is saved right after the wake reached the manager, and a stop signal that arrives while the wake is
being typed waits until that save is done. Fake clock passed in; no wall clock."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, signal, unittest
from unittest import mock

import test_handoff2_u1 as h1  # noqa: E402  module import: its test classes must not run twice
from nightlane import supervisor  # noqa: E402

T0 = h1.T0


class Killed(BaseException):
    """The supervisor process dying mid-tick: not an Exception, so no guard in tick() swallows it."""


class Base(h1.Base):
    def mem(self, s):
        return supervisor.jload(supervisor.MEM, {}).get(s) or {}

    def save(self, s, st):
        with open(os.path.join(self.state, f'{s}.json'), 'w') as f:
            json.dump(st, f)

    def ticks(self, start, n):
        for k in range(n):
            supervisor.tick(at=start + 60 * k)

    def ends(self, name):
        return [w for w in self.wakes if f'NIGHTLANE-{name}.md finished' in w]


class FinishedOnce(Base):
    def test_a_lane_that_finished_once_wakes_the_manager_once_over_30_ticks(self):
        self.lane('A', T0 + 10)
        self.ticks(T0, 30)
        self.assertEqual(len(self.ends('A')), 1, self.wakes)
        self.assertEqual(self.log().count('ALERT end:NIGHTLANE-A.md'), 1, self.log())

    def test_a_lane_resumed_and_finished_again_wakes_once_per_finish(self):
        st = self.lane('A', T0 + 10)
        self.ticks(T0, 10)
        self.assertEqual(len(self.ends('A')), 1, self.wakes)
        st.update(finished_at=h1.iso(T0 + 900), deadline=h1.iso(T0 + 4500), cycle=5)  # resumed, finished again
        self.save('A', st)
        self.ticks(T0 + 900, 20)
        self.assertEqual(len(self.ends('A')), 2, self.wakes)
        self.assertEqual(len(self.mem('A').get('woken') or []), 2)


class StoppedRightAfterTheWake(Base):
    def test_3_dec_a_supervisor_stopped_after_the_wake_but_before_the_end_of_its_tick_does_not_wake_again(self):
        self.lane('A', T0 + 10)
        supervisor.tick(at=T0)
        with mock.patch.object(supervisor, 'tidy_manager', side_effect=Killed):  # dies after the wake step
            with self.assertRaises(Killed):
                supervisor.tick(at=T0 + 300)
        self.assertEqual(len(self.ends('A')), 1, self.wakes)
        self.assertNotIn('wake', self.mem('A'))  # remembered as delivered although the tick never ended
        self.assertEqual(len(self.mem('A').get('woken') or []), 1)
        self.ticks(T0 + 360, 10)  # the next supervisor
        self.assertEqual(len(self.ends('A')), 1, self.wakes)

    def test_the_memory_is_saved_before_anything_after_the_wake_runs(self):
        self.lane('A', T0 + 10)
        seen = []
        real = supervisor.tidy_manager

        def tidy(q, mem, at):
            seen.append(dict(self.mem('A')))  # what a supervisor starting now would read
            return real(q, mem, at)
        supervisor.tick(at=T0)
        with mock.patch.object(supervisor, 'tidy_manager', side_effect=tidy):
            supervisor.tick(at=T0 + 300)
        self.assertEqual(len(self.ends('A')), 1, self.wakes)
        self.assertNotIn('wake', seen[-1])
        self.assertEqual(len(seen[-1].get('woken') or []), 1)

    def test_a_busy_manager_keeps_the_wake_pending_and_gets_it_once(self):
        busy = [True]

        def wake(mgr, text, q):
            if busy[0]:
                return False
            self.wakes.append(text)
            return True
        self.lane('A', T0 + 10)
        with mock.patch.object(supervisor, 'wake_manager', side_effect=wake):
            self.ticks(T0, 8)
            self.assertEqual(self.wakes, [])
            self.assertTrue(self.mem('A').get('wake'))
            busy[0] = False
            self.ticks(T0 + 480, 8)
        self.assertEqual(len(self.ends('A')), 1, self.wakes)


@unittest.skipUnless(hasattr(signal, 'pthread_sigmask'), 'needs pthread_sigmask')
class StopSignalWhileTyping(Base):
    """`ensure` stops an old supervisor with SIGTERM. One that arrives while the wake is being typed is held back
    until the wake is remembered on disk."""
    def setUp(self):
        super().setUp()
        self.at_signal = []

        def on_term(_sig, _frame):
            self.at_signal.append(dict(self.mem('A')))
            raise Killed()
        old = signal.signal(signal.SIGTERM, on_term)
        self.addCleanup(signal.signal, signal.SIGTERM, old)

        def wake(mgr, text, q):
            self.wakes.append(text)
            os.kill(os.getpid(), signal.SIGTERM)  # the stop lands in the same moment as the wake
            return True
        p = mock.patch.object(supervisor, 'wake_manager', side_effect=wake)
        p.start(); self.addCleanup(p.stop)

    def test_a_stop_signal_during_the_wake_waits_for_the_save(self):
        self.lane('A', T0 + 10)
        supervisor.tick(at=T0)
        with self.assertRaises(Killed):
            supervisor.tick(at=T0 + 300)
        self.assertEqual(len(self.at_signal), 1)
        self.assertNotIn('wake', self.at_signal[0])  # on disk before the process could die
        self.assertEqual(len(self.at_signal[0].get('woken') or []), 1)
        self.assertEqual(signal.pthread_sigmask(signal.SIG_BLOCK, set()) & {signal.SIGTERM}, set())  # mask restored
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        with mock.patch.object(supervisor, 'wake_manager', side_effect=lambda m, t, q: self.wakes.append(t) or True):
            self.ticks(T0 + 360, 10)
        self.assertEqual(len(self.ends('A')), 1, self.wakes)


class DirectCalls(Base):
    def test_deliver_wakes_without_a_save_function_writes_no_memory_file(self):
        m = {}
        supervisor.alert(m, 'end:NIGHTLANE-A.md:2026-12-03T11:18:56', 'm', 'A finished', tg=False)
        self.assertTrue(supervisor.deliver_wakes({'S': m}, {'manager_surface': 'MGR'}))
        self.assertEqual(self.wakes, ['A finished'])
        self.assertFalse(os.path.exists(supervisor.MEM))

    def test_deliver_wakes_says_when_nothing_went_out(self):
        self.assertFalse(supervisor.deliver_wakes({'S': {}}, {'manager_surface': 'MGR'}))


if __name__ == '__main__':
    unittest.main()
