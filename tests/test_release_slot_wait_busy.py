"""A release waiting for a test slot in the manager's own tab counts its repo busy, as the running suite does.

Review round 1 of release-in-slots (R3): before that lane a release's suite started at once and gained CPU, so the
19 Dec manager-command sign held the idle-manager nudge off. Now the suite first waits for a machine-wide test slot
in `python3 -m nightlane.slots`, which sleeps between polls and gains no CPU: a 30-min wait brought the "nothing has
run" nudge back. A process under the manager tab's tool shell that holds a live slot ticket (or a held slot) now
counts as busy, named by its label. Fake cmux tree, fake process table, fake clock, a sandbox slot folder."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, unittest  # noqa: E402,E401
from unittest import mock  # noqa: E402

import test_manager_command_busy as mb  # noqa: E402  module import: its test classes must not run twice
from nightlane import slots, supervisor  # noqa: E402

T0, MIN = mb.T0, mb.MIN
ENTRY = 'python3 -m nightlane.slots --label release 3.7.0 --log /t/nightlane-release-3.7.0.suite.log -- ' \
        'python3 -m unittest discover -s tests'


def ps(entry=0.04, **kw):
    """test_manager_command_busy.ps plus, with `entry` (CPU seconds), the slot entry at pid 410 under the tab's
    `bash scripts/release.sh` (pid 405)."""
    out = mb.ps(**kw)
    if entry is not None:
        out += f'  410   405 ??       {mb.cpu(entry):>10} {ENTRY}\n'
    return out


class Base(mb.Base):
    def setUp(self):
        super().setUp()
        self.slots = os.path.join(self.tmp, 'slotdir')
        os.makedirs(self.slots)
        p = mock.patch.dict(os.environ, {'NIGHTLANE_SUITE_SLOTS_DIR': self.slots})
        p.start(); self.addCleanup(p.stop)
        self.live = {410, 604}  # the fake table's pids that count as alive for a ticket or a held slot
        p = mock.patch.object(slots, '_alive', side_effect=lambda pid: int(pid) in self.live)
        p.start(); self.addCleanup(p.stop)

    def put(self, name, pid=410, label='release 3.7.0'):
        with open(os.path.join(self.slots, name), 'w') as f:
            json.dump({'pid': pid, 'label': label, 'since': int(T0), 'lane': '', 'cwd': '/t/nightlane-release-3.7.0',
                       'kind': 'release'}, f)

    def ticks(self, start, n, step=MIN, **kw):
        for k in range(n):
            self.now = at = start + step * k
            self.ps = ps(**kw)
            supervisor.nudge_idle_managers(self.q, self.mem, at, [])
        return start + step * n


class SlotWaitHoldsTheNudge(Base):
    def test_a_release_waiting_for_a_slot_is_not_nudged(self):
        self.put('wait-0001-410.json')
        self.ticks(T0, 40)  # 40 min of waiting, no CPU gained, no lane anywhere
        self.assertEqual(self.nudged(), [], self.sent)
        self.assertNotIn('MGR', self.mem.get('~nudge', {}))
        self.assertIn('busy: manager command release 3.7.0 (waiting for a test slot)', self.line())

    def test_a_release_holding_a_slot_is_not_nudged(self):
        # the slot is held, its suite (a child) not started yet or between reads: the holder itself counts
        self.put('slot-0.lock')
        self.ticks(T0, 40)
        self.assertEqual(self.nudged(), [], self.sent)
        self.assertIn('busy: manager command release 3.7.0', self.line())

    def test_the_running_suite_still_names_itself(self):
        self.put('slot-0.lock')
        self.ticks(T0, 20, cmd=60.0)  # the suite under the tab: a CPU gain wins over the holder's name
        for k in range(20):
            self.now = at = T0 + 20 * MIN + k * MIN
            self.ps = ps(cmd=60.0 + 30 * k)
            supervisor.nudge_idle_managers(self.q, self.mem, at, [])
        self.assertEqual(self.nudged(), [], self.sent)
        self.assertIn('busy: manager command tests', self.line())


class NotThisTab(Base):
    def test_no_ticket_and_no_cpu_is_still_nudged(self):
        # the entry process with no live ticket or slot (it never queued, or its record is gone): as before
        self.ticks(T0, 30)
        self.assertEqual(len(self.nudged()), 1, self.sent)
        self.assertNotIn('busy', self.line())

    def test_a_dead_ticket_does_not_count(self):
        self.put('wait-0001-410.json')
        self.live = {604}
        self.ticks(T0, 30)
        self.assertEqual(len(self.nudged()), 1, self.sent)

    def test_another_tabs_slot_wait_does_not_make_this_repo_busy(self):
        self.put('wait-0001-604.json', pid=604)  # MGR2's suite (pid 604) waits; MGR's tab has no slot entry
        self.ticks(T0, 30, entry=None, other=1.0)
        self.assertEqual(len(self.nudged('MGR')), 1, self.sent)
        self.assertEqual(self.nudged('MGR2'), [], self.sent)

    def test_an_unreadable_slot_folder_leaves_todays_behaviour(self):
        os.rmdir(self.slots)
        with open(self.slots, 'w') as f:
            f.write('a file, not a folder')
        self.ticks(T0, 30)
        self.assertEqual(len(self.nudged()), 1, self.sent)

    def test_a_wait_past_the_cap_is_nudged(self):
        self.put('wait-0001-410.json')
        self.ticks(T0, 43, step=300)  # 3 h 35 min waiting: a stuck waiter stops holding the nudge off
        times = [at for at, _ in self.nudged()]
        self.assertTrue(times, self.sent)
        self.assertGreaterEqual(min(times), T0 + mb.CAP, self.sent)


class TheRuleSaysSo(unittest.TestCase):
    """Review round 2 (R6): the nudge rule's own list of what counts as work names the slot wait too, so a reader of
    its main sentence does not expect a release queued for a slot to get the manager nudged."""
    def read(self, *path):
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, '..', *path), encoding='utf-8') as f:
            return ' '.join(f.read().split())

    def test_the_cli_reference_lists_the_slot_wait_as_work(self):
        doc = self.read('docs', 'reference', 'cli.md')
        self.assertIn("no command in the manager tab's own tool shell gaining CPU, such as a release's test suite, "
                      "or waiting for or holding a test slot, such as a release queued for one)", doc)

    def test_the_nudge_knob_lists_the_slot_wait_as_work(self):
        doc = self.read('docs', 'reference', 'configuration.md')
        self.assertIn("no command in the manager tab's tool shell gaining CPU or waiting for or holding a test slot",
                      doc)

    def test_the_nudge_docstring_lists_the_slot_wait_as_work(self):
        doc = ' '.join(supervisor.nudge_idle_managers.__doc__.split())
        self.assertIn('see manager_command) or waiting for or holding a test slot (a release queued for one)', doc)

    def test_the_slot_matching_paragraph_says_a_release_is_no_lanes_wait(self):
        """Review round 2 (R7): the paragraph on how a waiter's ticket is matched to its lane says why a queued
        release shows on no lane, and where it does show."""
        doc = self.read('docs', 'reference', 'cli.md')
        self.assertIn("A release's ticket (`scripts/release.sh` runs its suite through `python3 -m nightlane.slots "
                      "--label \"release X.Y.Z\"`) names no tab, lane or branch, and its run folder sits beside the "
                      "repo, never inside a lane's worktree, so a queued `release X.Y.Z` is no lane's wait", doc)
        self.assertIn("on that manager's `nudge` line in `supervisor status` (`busy: manager command release 3.7.0 "
                      "(waiting for a test slot)`", doc)


if __name__ == '__main__':
    unittest.main()
