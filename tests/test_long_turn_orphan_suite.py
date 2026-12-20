"""A lane's suite that left the tab's process tree still counts as the reply running its tests.

The evidence, 20 Dec 16:50: a lane started Verify-all from a tool call as
`(nightlane verify <goal> --suite > va.log 2>&1; echo $? > va.rc) > /dev/null 2>&1 &` and waited on va.rc in a loop.
The subshell outlived the tool call and went under launchd (ppid 1, no tty), out of the tab's tree, so busy_command
saw only `sleep 30` and the 30-min long-reply alert woke the manager 28 min into a healthy run (it passed, 4869 OK).
The suite held a machine-wide test slot named for the lane all along. Fake process tables, fake slot folder."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, tempfile, unittest  # noqa: E402
from unittest import mock  # noqa: E402

import test_long_turn_running_tests as rt  # noqa: E402  module import: its test classes must not run twice
from nightlane import proctree, slots, supervisor as sup  # noqa: E402

HOLDER, TESTS = 700, 701


def ps_text(test_cpu, holder_ppid=1):
    """The lane's tab: claude → zsh -c → `sleep 30` (the wait loop); its suite orphaned under launchd."""
    rows = [
        (1, 0, '??', '9:00.00', '/sbin/launchd'),
        (500, 1, 'ttys004', '0:00.10', '-zsh'),
        (501, 500, 'ttys004', '12:30.50', 'claude --dangerously-skip-permissions'),
        (502, 501, '??', '0:00.02', '/bin/zsh -c for i in $(seq 1 19); do [ -f va.rc ] && break; sleep 30; done'),
        (503, 502, '??', '0:00.00', 'sleep 30'),
        (699, 1, '??', '0:00.01', '/bin/zsh -c (nightlane verify g.md --suite > va.log 2>&1; echo $? > va.rc) &'),
        (HOLDER, holder_ppid, '??', '0:01.00', 'python3 /usr/local/bin/nightlane verify g.md --suite'),
        (TESTS, HOLDER, '??', test_cpu, "python3 -m unittest discover -s tests -p test_*.py"),
        (900, 1, 'ttys009', '55:00.00', 'python3 -m unittest other-lane'),  # another tab: never counted
    ]
    return ''.join(f'{p:>5} {pp:>5} {t:<8} {c:>10} {cmd}\n' for p, pp, t, c, cmd in rows)


class OrphanSuite(unittest.TestCase):
    setUp_tabs = rt.LongTurnTests.setUp
    tick = rt.LongTurnTests.tick

    def setUp(self):
        self.setUp_tabs()
        self.slots = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.slots, True)
        p = mock.patch.dict(os.environ, {'NIGHTLANE_SUITE_SLOTS_DIR': self.slots})
        p.start()
        self.addCleanup(p.stop)
        self.alive = {HOLDER}
        p = mock.patch.object(slots, '_alive', lambda pid: pid in self.alive)
        p.start()
        self.addCleanup(p.stop)

    def hold(self, **rec):
        with open(os.path.join(self.slots, 'slot-0.lock'), 'w') as f:
            json.dump(dict({'pid': HOLDER, 'label': 'NIGHTLANE-a.md: Verify-all', 'since': int(rt.T0), 'lane': 'LANE',
                            'cwd': '/wt/a'}, **rec), f)

    def run_suite(self, cpus=('2:00.00', '2:40.00', '7:00.00', '20:00.00'), mins=(31, 32, 40, 60)):
        for m, cpu in zip(mins, cpus):
            mark = self.tick(m, ps_text(cpu))
        return mark

    def test_the_20_dec_orphaned_suite_is_running_tests(self):
        self.hold()
        mark = self.run_suite()
        self.assertEqual((mark['kind'], mark['cmd']), ('tests', 'tests'))
        self.assertEqual(self.notified, [])
        self.assertEqual(self.resumed, [])

    def test_without_its_slot_it_is_the_old_alert(self):  # what 16:50 saw
        self.tick(31, ps_text('2:00.00'))
        self.tick(33, ps_text('2:40.00'))
        self.assertEqual(len(self.notified), 1)

    def test_another_lanes_slot_is_not_this_reply(self):
        self.hold(lane='OTHER')
        self.tick(31, ps_text('2:00.00'))
        self.tick(33, ps_text('2:40.00'))
        self.assertEqual(len(self.notified), 1)

    def test_the_detached_baseline_and_a_land_check_are_not_this_reply(self):
        for rec in ({'kind': 'baseline'}, {'branch': 'nightlane/a'}):
            self.m.clear()
            self.notified.clear()
            self.hold(**rec)
            self.tick(31, ps_text('2:00.00'))
            self.tick(33, ps_text('2:40.00'))
            self.assertEqual(len(self.notified), 1, rec)

    def test_a_dead_holder_or_an_idle_suite_alerts(self):
        self.hold()
        self.tick(31, ps_text('2:00.00'))
        self.tick(33, ps_text('2:00.10'))  # 0.1 s in two minutes: idle
        self.assertEqual(self.notified, [])  # busy 2 min ago: inside LONG_TURN_TAIL
        self.tick(36.5, ps_text('2:00.20'))  # idle past the tail: hung
        self.assertEqual(len(self.notified), 1)
        self.m.clear()
        self.notified.clear()
        self.alive.clear()  # the slot file outlives its holder; the pid is gone
        self.tick(31, ps_text('2:00.00'))
        self.tick(33, ps_text('2:40.00'))
        self.assertEqual(len(self.notified), 1)

    def test_the_hard_cap_still_alerts(self):
        self.hold()
        cap = int(sup.long_turn_cap_secs(self.st) // 60)
        for m in range(31, cap + 2, 10):
            self.tick(m, ps_text(f'{m * 2}:00.00'))
        self.tick(cap + 2, ps_text(f'{cap * 3}:00.00'))
        self.assertEqual(len(self.notified), 1)

    def test_a_slot_held_from_a_plain_shell_in_the_lane_worktree_counts(self):
        self.st['worktree'] = '/wt/a'
        self.hold(lane='', cwd='/wt/a/tests')
        mark = self.run_suite()
        self.assertEqual(mark['cmd'], 'tests')


class Helpers(unittest.TestCase):
    def test_below_takes_the_pid_and_its_children_not_shells(self):
        rows = proctree.parse(ps_text('3:00.00'))
        self.assertEqual([r['pid'] for r in proctree.below(rows, [HOLDER])], [HOLDER, TESTS])
        rows = proctree.parse(ps_text('3:00.00', holder_ppid=699))  # the subshell still alive above it
        self.assertEqual([r['pid'] for r in proctree.below(rows, [699])], [HOLDER, TESTS])
        self.assertEqual(proctree.below(rows, [4242]), [])

    def test_busy_counts_extra_once(self):
        rows0 = proctree.parse(ps_text('1:00.00'))
        _, prev = proctree.busy(rows0, [500], None, [HOLDER])
        row, _ = proctree.busy(proctree.parse(ps_text('3:00.00')), [500], prev, [HOLDER])
        self.assertEqual(row['pid'], TESTS)
        row, _ = proctree.busy(proctree.parse(ps_text('3:00.00')), [500], prev)
        self.assertIsNone(row)  # the tab's tree alone: only `sleep 30`

    def test_lane_holders(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        st = {'status': 'running', 'worktree': '/wt/a'}
        recs = {0: {'pid': 11, 'lane': 'A'}, 1: {'pid': 12, 'lane': 'B'}, 2: {'pid': 13, 'lane': 'A', 'kind': 'baseline'},
                3: {'pid': 14, 'lane': 'A', 'branch': 'nightlane/a'}, 4: {'pid': 15, 'lane': 'A'},
                5: {'pid': 16, 'lane': '', 'cwd': '/wt/a'}, 6: {'pid': True, 'lane': 'A'}}
        for i, rec in recs.items():
            with open(os.path.join(d, f'slot-{i}.lock'), 'w') as f:
                json.dump(rec, f)
        with open(os.path.join(d, 'slot-7.lock'), 'w') as f:
            f.write('{half')
        with mock.patch.object(slots, '_alive', lambda pid: pid != 15):
            self.assertEqual(slots.lane_holders('A', st, d), [11, 16])
            self.assertEqual(slots.lane_holders('A', dict(st, status='finished'), d), [])
        self.assertEqual(slots.lane_holders('A', st, os.path.join(d, 'gone')), [])


if __name__ == '__main__':
    unittest.main()
