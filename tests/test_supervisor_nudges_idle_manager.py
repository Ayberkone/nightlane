"""An idle manager is asked once to start the next lane; the supervisor stays up while a manager tab exists.

The evidence, 8 Dec: three managers (one per repo) sat idle for hours with every lane finished. Only a lane's end
woke a manager; once it answered that wake and stopped, nothing asked it again. And at 12:39 the supervisor itself
exited ("nothing to supervise for 30 min"), so even a new lane end would have reached nobody.

Now a manager whose repo has had no lane running for MGR_NUDGE s is woken, asked again with backoff unless it replied
"nothing can start", re-armed when a lane of its repo runs again; and the supervisor does not exit while a registered manager tab still exists. Fake clock; no wall clock."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, unittest
from unittest import mock

import test_handoff_only_new_ends as h1  # noqa: E402  module import: its test classes must not run twice
from nightlane import supervisor  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = h1.T0


class Base(h1.Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(supervisor, 'MGR_NUDGE', 900)  # h1.Base turns it off for the older wake counts
        p.start(); self.addCleanup(p.stop)

    def nudges(self):
        return [w for w in self.wakes if w.startswith('nothing has run')]

    def ticks(self, start, n):
        for k in range(n):
            supervisor.tick(at=start + 60 * k)


class IdleManager(Base):
    def test_no_lane_for_15_min_wakes_the_manager_once_over_two_hours(self):
        # a manager that answers "nothing can start" rests (4 h); one that says nothing is asked again (busy_means_working)
        said = FakeBackend(ready={'MGR': 'idle'}, screens={'MGR': '⏺ Nothing can start: all wait on the owner.\n\n❯ '})
        with mock.patch.object(supervisor, 'bk', lambda s=None: said):
            self.ticks(T0, 120)
        self.assertEqual(len(self.nudges()), 1, self.wakes)

    def test_not_before_15_min(self):
        self.ticks(T0, 14)
        self.assertEqual(self.nudges(), [])

    def test_a_running_lane_holds_the_nudge_and_its_end_rearms_it(self):
        q, mem = {'manager_surface': 'MGR'}, {}
        running = [('A', {'status': 'running', 'goal': 'g'})]
        finished = [('A', {'status': 'finished', 'goal': 'g'})]
        for k in range(30):
            supervisor.nudge_idle_managers(q, mem, T0 + 60 * k, running)
        self.assertEqual(self.nudges(), [])
        for k in range(30):
            supervisor.nudge_idle_managers(q, mem, T0 + 1800 + 60 * k, finished)
        self.assertEqual(len(self.nudges()), 1, self.wakes)
        supervisor.nudge_idle_managers(q, mem, T0 + 3600, running)  # the manager started a lane: re-armed
        for k in range(30):
            supervisor.nudge_idle_managers(q, mem, T0 + 3660 + 60 * k, finished)
        self.assertEqual(len(self.nudges()), 2, self.wakes)

    def test_a_lane_waiting_to_start_counts_as_running(self):
        q, mem = {'manager_surface': 'MGR'}, {'A': {'pending': {'goal': 'g'}}}
        for k in range(30):
            supervisor.nudge_idle_managers(q, mem, T0 + 60 * k, [('A', {'status': 'finished', 'goal': 'g'})])
        self.assertEqual(self.nudges(), [])

    def test_a_manager_tab_that_did_not_take_the_prompt_is_tried_again(self):
        with mock.patch.object(supervisor, 'wake_manager', return_value=False):
            self.ticks(T0, 20)
        self.ticks(T0 + 1200, 2)
        self.assertEqual(len(self.nudges()), 1, self.wakes)


class StaysUp(Base):
    def test_a_live_manager_tab_keeps_the_supervisor_up(self):
        with mock.patch.object(supervisor, 'tab_exists', return_value=True):
            self.assertTrue(supervisor.manager_alive())

    def test_a_gone_manager_tab_does_not(self):
        with mock.patch.object(supervisor, 'tab_exists', return_value=False):
            self.assertFalse(supervisor.manager_alive())

    def test_no_manager_does_not(self):
        with open(supervisor.QUEUE, 'w') as f:
            json.dump({}, f)
        self.assertFalse(supervisor.manager_alive())


if __name__ == '__main__':
    unittest.main()
