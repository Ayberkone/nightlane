"""U2d (finished-but-wanted): a lane the clock cut short wakes the manager with "ended with work left: restart?".

Real cases (7 + 12 Dec): four lanes without a chain finished "deadline … reached" with 1–5 units open while still
moving; the manager's wake said only "finished (deadline reached)", and the owner had to type "continue" himself.
Now the end alert of such a lane names the work left and asks for a restart. Fake clock passed in; no wall clock."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import unittest

import test_supervisor_wake_once as w  # noqa: E402  module import: its test classes must not run twice
from nightlane import supervisor  # noqa: E402

T0 = w.T0
OPEN = '# g\n\n## Units\n\n- [x] U1 a\n- [ ] U2 b\n- [ ] U3 c\n'


class WorkLeftWakesTheManager(w.Base):
    def end(self, reason, body=OPEN, **kv):
        st = self.lane('A', T0 + 10, finished_reason=reason, **kv)
        with open(st['goal'], 'w') as f:
            f.write(body)
        self.ticks(T0, 10)
        return self.ends('A') and self.ends('A')[0] or ''

    def ends(self, name):  # the plain wake says "… finished", the new one "… ended with work left"
        return [x for x in self.wakes if f'NIGHTLANE-{name}.md' in x]

    def test_a_deadline_end_with_units_open_while_moving_asks_for_a_restart_once(self):
        text = self.end('deadline 12:44 reached', no_progress=0)
        self.assertIn('ended with work left (2 units open): restart?', text)
        self.assertIn('nightlane headless', text)
        self.assertEqual(len(self.ends('A')), 1, self.wakes)
        self.assertEqual(self.log().count('ALERT end:NIGHTLANE-A.md'), 1, self.log())

    def test_a_max_cycles_end_with_units_open_asks_for_a_restart(self):
        self.assertIn('ended with work left (2 units open)', self.end('max cycles reached (25)', no_progress=1))

    def test_every_unit_closed_is_a_plain_finish(self):
        text = self.end('deadline 12:44 reached', body='# g\n\n## Units\n\n- [x] U1 a\n')
        self.assertIn('finished (deadline 12:44 reached)', text)
        self.assertNotIn('work left', text)

    def test_a_stuck_lane_is_a_plain_finish(self):
        text = self.end('deadline 12:44 reached', no_progress=3)
        self.assertNotIn('work left', text)

    def test_a_done_end_is_not_called_cut_short(self):
        self.assertNotIn('work left', self.end('model reported DONE'))

    def test_work_left_counts_only_workable_units(self):
        st = self.lane('B', T0, finished_reason='deadline 12:44 reached')
        with open(st['goal'], 'w') as f:
            f.write(OPEN.replace('- [ ] U3 c', '- [ ] U3 c\n  - BLOCKED(owner): which one? — since 2026-12-13'))
        self.assertEqual(supervisor.work_left(st), 1)


if __name__ == '__main__':
    unittest.main()
