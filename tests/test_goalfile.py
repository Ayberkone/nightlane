"""U9: goal-file conventions — nightlane/goalfile.py parser, its use by nightlane.py counts and by the supervisor's
restart / chain decision (BLOCKED units are not 'open work')."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
from nightlane import goalfile as gf  # noqa: E402
from nightlane import core as ap  # noqa: E402
import test_nightlane_supervisor as base  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
from _fsutil import _w  # noqa: E402

GOAL = """# G
Verify-all: `x`

## Units
- [x] U1 First. done: a43ee02
  - detail
- [x] U2 Second (no sha)
- [ ] U3 [P] Third after:U1
  - verify: `python3 -m unittest t`
- [ ] U4 Fourth after:U2,U3
- [ ] U5 Fifth
  - BLOCKED(owner): which API key? — since 2026-11-27
- [ ] U6 Sixth after:U5
- [ ] U7 Seventh
  - BLOCKED(dep:U4)

## Notes
- [ ] not a unit? still a checkbox, counted like v1
"""

PROGRESS = """# P
### 2026-11-27 cycle 1 — U1
Result: did one.
**Next:** U2

### 2026-11-27 cycle 2 — U2
Result: did two.
**Ask:** may I delete the old table?
**Next:** U3 — next thing

### 2026-11-27 cycle 3 — U3
Result: retried.
**Ask:** which region?
**Next:** U3 — next thing
"""


class Goal(unittest.TestCase):
    def setUp(self):
        self.g = gf.parse_goal_text(GOAL)
        self.u = {u['id']: u for u in self.g['units'] if u['id']}

    def test_ids_counts_and_flags(self):
        g = self.g
        self.assertTrue(g['uses_ids'])
        self.assertEqual((g['done'], g['total'], g['open']), (2, 8, 6))
        self.assertEqual(self.u['U1']['sha'], 'a43ee02')
        self.assertEqual(self.u['U3']['after'], ['U1'])
        self.assertTrue(self.u['U3']['parallel'])
        self.assertFalse(self.u['U4']['parallel'])
        self.assertEqual(self.u['U3']['verify'], 'python3 -m unittest t')
        self.assertEqual(self.u['U4']['after'], ['U2', 'U3'])

    def test_cheat_check_flags_tick_without_sha(self):
        self.assertEqual(self.g['unverified'], ['U2'])

    def test_blocked_owner_and_dep_and_transitive(self):
        self.assertEqual(self.u['U5']['blocked'], {'kind': 'owner', 'question': 'which API key?', 'since': '2026-11-27'})
        self.assertEqual(self.u['U7']['blocked'], {'kind': 'dep', 'on': 'U4'})
        self.assertTrue(self.u['U6']['stuck'])          # after a BLOCKED(owner) unit
        self.assertFalse(self.u['U7']['stuck'])         # U4 is open and not blocked → U7 just waits
        self.assertEqual(self.g['blocked'], 2)          # U5, U6
        self.assertEqual(self.g['actionable'], 4)       # U3, U4, U7, the notes checkbox
        self.assertEqual(self.g['owner_questions'], [{'id': 'U5', 'question': 'which API key?', 'since': '2026-11-27'}])

    def test_ready_set(self):
        self.assertEqual(self.g['ready'][:1], ['U3'])
        self.assertNotIn('U4', self.g['ready'])  # waits on U3
        self.assertNotIn('U5', self.g['ready'])
        self.assertNotIn('U7', self.g['ready'])

    def test_dep_on_blocked_unit_is_stuck(self):
        g = gf.parse_goal_text('- [ ] U1 a\n  - BLOCKED(owner): q\n- [ ] U2 b\n  - BLOCKED(dep:U1)\n')
        self.assertEqual((g['blocked'], g['actionable']), (2, 0))

    def test_ticked_unit_with_leftover_blocked_note_is_closed(self):
        g = gf.parse_goal_text('- [x] U1 a done: abcdef1\n  - BLOCKED(owner): old\n')
        self.assertIsNone(g['units'][0]['blocked'])
        self.assertEqual(g['owner_questions'], [])

    def test_old_style_goal_still_parses(self):
        g = gf.parse_goal_text('# old\n- [x] a\n* [X] b\n- [ ] c\n  - sub note\n')
        self.assertFalse(g['uses_ids'])
        self.assertEqual((g['done'], g['total'], g['actionable']), (2, 3, 1))
        self.assertEqual(g['unverified'], [])  # no ids → no cheat check
        self.assertEqual(g['ready'], ['c'])

    def test_prose_mentioning_blocked_does_not_block(self):
        g = gf.parse_goal_text('- [ ] U1 Parse `BLOCKED(owner): <question>` / `BLOCKED(dep:U2)` lines.\n'
                               '  - Owners write BLOCKED(owner) when stuck; see `BLOCKED(owner): x`.\n- [ ] U2 b\n')
        self.assertEqual((g['blocked'], g['actionable']), (0, 2))
        self.assertIsNone(g['units'][0]['blocked'])

    def test_real_world_goal_prose_is_not_falsely_blocked(self):
        g = gf.parse_goal(os.path.join(HERE, 'fixtures', 'goal-prose-blocked.md'))
        self.assertEqual((g['blocked'], g['total'], g['ready']), (0, 3, ['U2']))

    def test_dependency_cycle_does_not_recurse_forever(self):
        g = gf.parse_goal_text('- [ ] U1 a after:U2\n- [ ] U2 b after:U1\n')
        self.assertEqual(g['actionable'], 2)
        self.assertEqual(g['ready'], [])

    def test_split_unit_ids_letter_suffix(self):
        g = gf.parse_goal_text('- [x] U5a part one. done: abc1234\n- [ ] U5b part two after:U5a\n'
                                     '- [ ] U6 next\n  - BLOCKED(dep:U5b)\n')
        self.assertEqual([u['id'] for u in g['units']], ['U5a', 'U5b', 'U6'])
        self.assertEqual(g['units'][1]['after'], ['U5a'])
        self.assertEqual(g['units'][2]['after'], ['U5b'])
        self.assertEqual(g['ready'], ['U5b'])
        self.assertEqual(gf.parse_progress_text('### d cycle 2 — U7h\nResult: x\n')['entries'][0]['unit'], 'U7h')

    def test_unreadable_files(self):
        self.assertIsNone(gf.parse_goal('/nonexistent/x.md'))
        self.assertIsNone(gf.parse_progress(None))

    def test_template_parses(self):
        g = gf.parse_goal(os.path.join(HERE, '..', 'examples', 'goal-template.md'))
        self.assertTrue(g['uses_ids'])
        self.assertGreaterEqual(g['total'], 4)
        self.assertEqual(g['unverified'], [])
        self.assertEqual(len(g['owner_questions']), 1)


class Progress(unittest.TestCase):
    def test_entries_next_asks_repeats(self):
        p = gf.parse_progress_text(PROGRESS)
        self.assertEqual(len(p['entries']), 3)
        e = p['entries'][1]
        self.assertEqual((e['cycle'], e['unit'], e['result']), (2, 'U2', 'did two.'))
        self.assertEqual(e['asks'], ['may I delete the old table?'])
        self.assertEqual(p['next'], 'U3 — next thing')
        self.assertEqual(p['asks'], ['which region?'])  # only the last block's asks are open
        self.assertEqual(p['next_repeats'], 2)

    def test_empty_progress(self):
        p = gf.parse_progress_text('# nothing yet\n')
        self.assertEqual((p['entries'], p['next'], p['asks'], p['next_repeats']), ([], '', [], 0))


class HookCounts(unittest.TestCase):
    def test_nightlane_counts_go_through_goalfile(self):
        d = tempfile.mkdtemp()
        g = os.path.join(d, 'g.md'); _w(g, GOAL)
        p = os.path.join(d, 'p.md'); _w(p, PROGRESS)
        self.assertIsNotNone(ap.goalfile)
        self.assertEqual(ap.units_count(g), (2, 8))
        self.assertEqual(ap.units_done(g), 2)
        self.assertEqual(ap.progress_next(p), 'U3 — next thing')


class SupervisorBlocked(unittest.TestCase):
    def setUp(self):
        base.Supervisor.setUp(self)

    for _n in ('mkgoal', 'screen', 'sup', 'ap', 'st', 'patch', 'calls', 'lane_log', 'suplog', 'mem', 'start', 'finish'):
        locals()[_n] = getattr(base.Supervisor, _n)
    del _n

    def test_budget_end_with_only_owner_blocked_units_is_not_restarted(self):
        goal = self.mkgoal('NIGHTLANE-blk.md', '- [x] U1 a done: abcdef1\n- [ ] U2 b\n  - BLOCKED(owner): which key?\n')
        self.sup('queue', 'LANE', self.mkgoal('NIGHTLANE-two.md', '- [ ] z\n'))
        self.start(goal, '--max-cycles', '1'); self.sup('tick')
        self.finish('NIGHTLANE: CONTINUE'); self.sup('tick')
        c = self.calls()
        self.assertNotIn('NIGHTLANE-blk.md --until', c)   # no budget restart
        self.assertNotIn('NIGHTLANE-two.md', c)           # chain held
        self.assertIn('BLOCKED units waiting on the owner', self.suplog())
        self.assertIn('U2: which key?', self.suplog())

    def test_done_with_only_blocked_units_asks_the_owner_not_open_units(self):
        goal = self.mkgoal('NIGHTLANE-blk.md', '- [ ] U1 a\n  - BLOCKED(owner): pick a name\n')
        self.start(goal); self.finish(); self.sup('tick')
        log = self.suplog()
        self.assertIn('U1: pick a name', log)
        self.assertNotIn('open units', log)

    def test_dep_blocked_on_open_unit_still_counts_as_open(self):
        self.assertEqual(sup.open_units(self.mkgoal('NIGHTLANE-d.md', '- [ ] U1 a\n- [ ] U2 b\n  - BLOCKED(dep:U1)\n')), 2)


if __name__ == '__main__':
    unittest.main()
