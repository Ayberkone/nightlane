"""A lane never ends with its Review unit open because the reviewer answered off-format. An answer with
neither a FINDING line nor `REVIEW: CLEAN` gets the review prompt once more with a one-line format reminder (that
counts as a round); still off-format at MAX_ROUNDS, the plan's own "Review: …" unit stays open and the lane works it
as a normal unit. The lane only finishes DONE with every unit ticked."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shutil, sys, tempfile, time, unittest  # noqa: E401
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core, headless, review, rules  # noqa: E402
import test_review_fresh_round as u4  # noqa: E402  (the module, not its TestCases: they would run here too)

OFF = 'Looks good to me, nothing to add.'

# The u4 fake agent, plus: when a work prompt finds only the plan's Review unit open, it reviews and ticks it
# (FAKE_WORKS_REVIEW=1) or says DONE without ticking it (unset).
FAKE = u4.FAKE.replace(
    'units = re.findall(r"^- \\[ \\] ([UR]\\d+)\\b(?! Review:)", text, re.M)',
    'units = re.findall(r"^- \\[ \\] ([UR]\\d+)\\b(?! Review:)", text, re.M)\n'
    'rev = re.findall(r"^- \\[ \\] (U\\d+) Review:", text, re.M)\n'
    'if not units and rev and os.environ.get("FAKE_WORKS_REVIEW"):\n'
    '    text = re.sub(r"^- \\[ \\] (U\\d+ Review:[^\\n]*?)\\s*$", lambda m: "- [x] " + m.group(1) + " done: "'
    ' + subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], capture_output=True, text=True).stdout.strip(),'
    ' text, count=1, flags=re.M)\n'
    '    open(goal, "w").write(text)\n'
    '    open(goal[:-3] + "-PROGRESS.md", "a").write("\\n### cycle - review\\nResult: reviewed\\n**Next:** none\\n")\n'
    '    out("reviewed the diff myself, " + rev[0] + " ticked\\nNIGHTLANE: DONE")')
assert FAKE != u4.FAKE


class Pieces(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp(prefix='nl-w144-u1-')
        self.addCleanup(shutil.rmtree, d, True)
        self.goal = os.path.join(d, 'G.md')
        u4.write(self.goal, '# g\n\n## Units\n\n- [x] U1 a done: abc1234\n'
                            '- [ ] U2 Review: self-review the whole diff after:U1\n  - verify: `true`\n')

    def test_the_second_prompt_reminds_the_reviewer_of_the_format(self):
        st = {'goal': self.goal, 'review': {'rounds': [{'round': 1, 'readable': False}], 'done': False}}
        p = review.prompt(st)
        self.assertTrue(p.startswith('NIGHTLANE REVIEW round 2/2'), p[:80])
        self.assertIn('Your last answer had no `FINDING:` line and no `REVIEW: CLEAN` line', p)
        self.assertNotIn('Your last answer', review.prompt({'goal': self.goal}))

    def test_open_review_units(self):
        self.assertEqual(review.open_review_units(self.goal), ['U2'])
        u4.write(self.goal, u4.read(self.goal).replace('- [ ] U2', '- [x] U2'))
        self.assertEqual(review.open_review_units(self.goal), [])


class Headless(unittest.TestCase):
    """A headless lane whose reviewer never answers in the format (u4.Lane's harness, not its tests)."""
    run_lane, kinds, review_events = u4.Lane.run_lane, u4.Lane.kinds, u4.Lane.review_events

    def setUp(self):
        u4.Lane.setUp(self)
        u4.write(self.agent, FAKE)
        os.environ.pop('FAKE_WORKS_REVIEW', None)

    def rounds(self):
        return [(r['round'], r['readable']) for r in self.st['review']['rounds']]

    def test_off_format_twice_then_the_lane_works_the_review_unit_and_finishes_with_all_ticked(self):
        os.environ['FAKE_WORKS_REVIEW'] = '1'
        st = self.run_lane([OFF, 'NIGHTLANE: DONE'])
        self.assertEqual(st['finished_reason'], 'model reported DONE', self.text)
        # two work cycles, two review rounds back to back, the Review unit as a normal cycle, the summary
        self.assertEqual(self.kinds(), ['work', 'work', 'review', 'review', 'work', 'work'])
        self.assertIn('Your last answer had no `FINDING:` line', self.calls[3]['prompt'])
        self.assertNotIn('Your last answer', self.calls[2]['prompt'])
        self.assertEqual(self.rounds(), [(1, False), (2, False)])
        ev = self.review_events()
        self.assertIn('round 1: the reviewer\'s answer had no FINDING line and no REVIEW: CLEAN — asking once more',
                      '\n'.join(ev))
        self.assertIn('round 2: the reviewer\'s answer had no FINDING line and no REVIEW: CLEAN after 2 rounds — '
                      'U3 stays open, the lane works it as a normal unit', '\n'.join(ev))
        self.assertRegex(u4.read(self.goal), r'(?m)^- \[x\] U3 Review: .* done: [0-9a-f]{7}$')
        self.assertEqual(core.units_count(self.goal), (3, 3))

    def test_off_format_then_clean_ticks_the_review_unit(self):
        st = self.run_lane(['NIGHTLANE: DONE', 'REVIEW: CLEAN'])
        self.assertEqual(st['finished_reason'], 'model reported DONE', self.text)
        self.assertEqual(self.rounds(), [(1, False), (2, True)])
        self.assertRegex(u4.read(self.goal), r'(?m)^- \[x\] U3 Review: .* done: [0-9a-f]{7}$')

    def test_an_agent_that_says_done_with_the_review_unit_open_does_not_finish_done(self):
        st = self.run_lane([OFF])  # the agent never ticks U3
        self.assertNotEqual(st['finished_reason'], 'model reported DONE', self.text)
        self.assertEqual(core.units_count(self.goal), (2, 3))
        self.assertIn('said DONE with U3 open', '\n'.join(self.review_events()))


class Tab(unittest.TestCase):
    """A tab lane (/clear + the review prompt) whose reviewer answers off-format (u4.Tab's harness)."""
    stop = u4.Tab.stop

    def setUp(self):
        u4.Tab.setUp(self)
        u4.write(self.goal, '# g\n\n- [ ] U1 first\n- [ ] U2 Review: self-review the whole diff after:U1\n')

    def tick_u1(self):
        u4.write(os.path.join(self.repo, 'app.py'), 'x = 9\n')
        u4.git(self.repo, 'commit', '-qam', 'feat: U1 change')
        sha = u4.git(self.repo, 'rev-parse', '--short=7', 'HEAD')
        u4.write(self.goal, u4.read(self.goal).replace('- [ ] U1 first', f'- [x] U1 first done: {sha}'))
        with open(self.progress, 'a') as f:
            f.write('\n### cycle 1 — U1\nResult: x\n**Next:** none\n')

    def test_off_format_review_asks_again_then_the_review_unit_is_worked_not_skipped(self):
        self.tick_u1()
        with mock.patch.object(rules, 'check_cycle', return_value=[]):
            spawn, fin = self.stop('U1 done\nNIGHTLANE: DONE', 'sess-1')
            self.assertTrue(spawn.call_args[0][2].startswith('NIGHTLANE REVIEW round 1/2'))
            spawn, fin = self.stop('NIGHTLANE: DONE', 'sess-2')  # round 1: off-format
            fin.assert_not_called()
            p = spawn.call_args[0][2]
            self.assertTrue(p.startswith('NIGHTLANE REVIEW round 2/2'), p[:80])
            self.assertIn('Your last answer had no `FINDING:` line', p)
            spawn, fin = self.stop(OFF + '\nNIGHTLANE: DONE', 'sess-3')  # round 2: still off-format
            fin.assert_not_called()
            spawn.assert_called_once()
            self.assertEqual(len(spawn.call_args[0]), 2)  # the normal resume prompt: work U2 as a unit
            st = core.load(self.s)
            self.assertTrue(st['review']['done'])
            self.assertEqual(st['review']['fallback'], ['U2'])
            # the agent says DONE without ticking U2 → not finished DONE, the lane goes on
            with open(self.progress, 'a') as f:
                f.write('\n### cycle 4\nResult: nothing\n**Next:** U2\n')
            spawn, fin = self.stop('all done\nNIGHTLANE: DONE', 'sess-4')
            fin.assert_not_called()
            spawn.assert_called_once()
            # it reviews and ticks U2 → DONE with every unit ticked
            sha = u4.git(self.repo, 'rev-parse', '--short=7', 'HEAD')
            u4.write(self.goal, u4.read(self.goal).replace('- [ ] U2 Review:', '- [x] U2 Review:')
                     .replace('after:U1', f'after:U1 done: {sha}'))
            with open(self.progress, 'a') as f:
                f.write('\n### cycle 5 — U2\nResult: reviewed\n**Next:** none\n')
            spawn, fin = self.stop('U2 reviewed\nNIGHTLANE: DONE', 'sess-5')
            fin.assert_called_once()
            self.assertEqual(fin.call_args[0][2], 'model reported DONE')
        details = [json.loads(line)['detail'] for line in
                   u4.read(os.path.join(self.state, f'{self.s}.events.jsonl')).splitlines()
                   if json.loads(line)['kind'] == 'review']
        self.assertIn('U2 stays open, the lane works it as a normal unit', '\n'.join(details))


if __name__ == '__main__':
    unittest.main()
