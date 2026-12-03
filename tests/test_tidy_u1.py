"""W125 (fix-tidy U1): the supervisor never wakes the manager for a lane that has already landed, and never sends the
same lane + event wake twice.

The evidence, 2 Dec: fix-tile-lanes ended 00:27 and fix-gate-sharper 00:51; the manager was busy, so both end wakes
waited, and at 01:23 the supervisor woke the manager for both — after the manager had landed them. A pending wake is
now re-checked when it is about to go: a lane whose state says landed (or whose branch is in its base, or whose
worktree is gone) is dropped with one log line. Fake clock passed in; no wall clock."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, unittest
from unittest import mock

import test_handoff2_u1 as h1  # noqa: E402  module import: its test classes must not run twice
from nightlane import supervisor  # noqa: E402

T0 = h1.T0


class Busy(h1.Base):
    """A manager that is busy until `self.busy` turns False."""
    def setUp(self):
        super().setUp()
        self.busy = True

        def wake(mgr, text, q):
            if self.busy:
                return False
            self.wakes.append(text)
            return True
        p = mock.patch.object(supervisor, 'wake_manager', side_effect=wake)
        p.start(); self.addCleanup(p.stop)

    def save(self, s, st):
        with open(os.path.join(self.state, f'{s}.json'), 'w') as f:
            json.dump(st, f)

    def pending(self, s):
        return (supervisor.jload(supervisor.MEM, {}).get(s) or {}).get('wake')


class LandedWhileWaiting(Busy):
    def test_2_dec_a_wake_waiting_for_a_busy_manager_is_dropped_once_the_lane_landed(self):
        st = self.lane('A', T0 + 10)
        supervisor.tick(at=T0)
        supervisor.tick(at=T0 + 300)  # the end wake is set; the manager is busy
        self.assertTrue(self.pending('A'))
        st['landed'] = {'into': 'wave6', 'sha': 'abc1234def', 'at': h1.iso(T0 + 600)}
        self.save('A', st)
        self.busy = False
        for k in range(5):
            supervisor.tick(at=T0 + 660 + 60 * k)
        self.assertEqual(self.wakes, [])
        self.assertIsNone(self.pending('A'))
        self.assertEqual(self.log().count('wake dropped — NIGHTLANE-A.md: landed into wave6 at abc1234'), 1, self.log())

    def test_a_landed_lane_beside_a_live_one_leaves_only_the_live_one_in_the_wake(self):
        a = self.lane('A', T0 + 10)
        self.lane('B', T0 + 10)
        supervisor.tick(at=T0)
        supervisor.tick(at=T0 + 300)
        a['landed'] = {'into': 'wave6', 'sha': 'abc1234', 'at': h1.iso(T0 + 600)}
        self.save('A', a)
        self.busy = False
        supervisor.tick(at=T0 + 660)
        self.assertEqual(len(self.wakes), 1, self.wakes)
        self.assertIn('NIGHTLANE-B.md finished', self.wakes[0])
        self.assertNotIn('NIGHTLANE-A.md', self.wakes[0])
        self.assertNotIn('2 lanes', self.wakes[0])

    def test_a_branch_merged_into_its_base_while_the_wake_waited_drops_it_too(self):
        g = self.repo('m', merged=False)
        self.lane('M', T0 + 10, **g)
        supervisor.tick(at=T0)
        supervisor.tick(at=T0 + 300)
        self.assertTrue(self.pending('M'))
        h1.git(g['repo'], 'checkout', '-q', 'wave6')
        h1.git(g['repo'], 'merge', '-q', '--no-ff', '-m', 'merge', g['branch'])
        self.busy = False
        supervisor.tick(at=T0 + 660)
        self.assertEqual(self.wakes, [])
        self.assertIn('wake dropped — NIGHTLANE-M.md: branch merged into wave6', self.log())

    def test_a_worktree_removed_while_the_wake_waited_drops_it(self):
        g = self.repo('w', merged=False)
        self.lane('W', T0 + 10, **g)
        supervisor.tick(at=T0)
        supervisor.tick(at=T0 + 300)
        shutil.rmtree(g['repo'])
        self.busy = False
        supervisor.tick(at=T0 + 660)
        self.assertEqual(self.wakes, [])
        self.assertIn('wake dropped — NIGHTLANE-W.md: worktree removed', self.log())

    def test_a_lane_not_landed_still_wakes_the_manager_once_free(self):
        self.lane('A', T0 + 10)
        supervisor.tick(at=T0)
        supervisor.tick(at=T0 + 300)
        self.busy = False
        supervisor.tick(at=T0 + 360)
        supervisor.tick(at=T0 + 420)
        self.assertEqual(len(self.wakes), 1, self.wakes)
        self.assertNotIn('wake dropped', self.log())


class SingleDelivery(h1.Base):
    """handle()/headless_finish deliver one lane's wake on their own path (deliver=True): the same check holds."""
    def test_deliver_wake_drops_a_landed_lanes_wake(self):
        m = {'wake': 'X finished'}
        st = {'goal': '/x/NIGHTLANE-X.md', 'landed': {'into': 'wave6', 'sha': 'f00ba47'}}
        supervisor.deliver_wake('LANE', m, {'manager_surface': 'MGR'}, st)
        self.assertEqual(self.wakes, [])
        self.assertNotIn('wake', m)

    def test_a_running_lane_whose_branch_was_merged_still_gets_its_wake(self):
        """Its partial work in the base is not "landed": a dialog it is stuck on is still news."""
        g = self.repo('r', merged=True)
        st = dict(g, status='running', goal='/x/NIGHTLANE-R.md')
        m = {'wake': 'R is blocked on a dialog'}
        supervisor.deliver_wake('LANE', m, {'manager_surface': 'MGR'}, st)
        self.assertEqual(self.wakes, ['R is blocked on a dialog'])

    def test_deliver_wake_without_state_still_delivers(self):
        m = {'wake': 'X finished'}
        supervisor.deliver_wake('LANE', m, {'manager_surface': 'MGR'})
        self.assertEqual(self.wakes, ['X finished'])


class NoRepeat(h1.Base):
    def test_a_wake_already_sent_for_the_same_lane_and_event_is_not_sent_again(self):
        """`alerts` keeps the last 20 keys; a busy lane pushes old ones out. The delivered event is remembered on its
        own, so the same `end:` key raised again (a second supervisor, a trimmed list) wakes nobody."""
        m = {}
        supervisor.alert(m, 'end:NIGHTLANE-A.md:2026-12-02T00:27:25', 'm', 'A finished', tg=False)
        supervisor.deliver_wakes({'S': m}, {'manager_surface': 'MGR'})
        self.assertEqual(self.wakes, ['A finished'])
        m['alerts'] = [f'input:x:{i}' for i in range(20)]  # the end key pushed out of the 20-key list
        supervisor.alert(m, 'end:NIGHTLANE-A.md:2026-12-02T00:27:25', 'm', 'A finished', tg=False)
        self.assertNotIn('wake', m)
        supervisor.deliver_wakes({'S': m}, {'manager_surface': 'MGR'})
        self.assertEqual(self.wakes, ['A finished'])

    def test_a_new_event_for_the_same_lane_still_wakes(self):
        m = {}
        supervisor.alert(m, 'end:NIGHTLANE-A.md:2026-12-02T00:27:25', 'm', 'A finished', tg=False)
        supervisor.deliver_wakes({'S': m}, {'manager_surface': 'MGR'})
        supervisor.alert(m, 'end:NIGHTLANE-A.md:2026-12-02T03:00:00', 'm', 'A finished again', tg=False)
        supervisor.deliver_wakes({'S': m}, {'manager_surface': 'MGR'})
        self.assertEqual(self.wakes, ['A finished', 'A finished again'])

    def test_the_same_event_on_the_full_tick_path_wakes_once_across_supervisor_restarts(self):
        self.lane('A', T0 - 300)
        supervisor.tick(at=T0)
        self.assertEqual(len(self.wakes), 1)
        mem = supervisor.jload(supervisor.MEM, {})
        mem['A']['alerts'] = []  # a lost alert list must not replay the end
        mem['A'].pop('handled', None)
        supervisor.jsave(supervisor.MEM, mem)
        for k in range(1, 4):
            supervisor.tick(at=T0 + 60 * k)
        self.assertEqual(len(self.wakes), 1, self.wakes)


if __name__ == '__main__':
    unittest.main()
