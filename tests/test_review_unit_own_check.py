"""A "Review: …" unit with a check of its own (a verify line that is not the goal's Verify-all and not a
no-op like `true`) is real work — a walk-through, a test module to write. The review round does not stand in for it:
the lane works and ticks it like any other unit, and a `REVIEW: CLEAN` never ticks it in its place."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, shutil, sys, tempfile, unittest  # noqa: E401
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core, review  # noqa: E402
import test_review_fresh_round as u4  # noqa: E402  (the module, not its TestCases: they would run here too)
import test_review_off_format as w1  # noqa: E402

TODAY = '2026-12-03'
OWN = '- [ ] U2 Review: walk-through with the demo agent after:U1\n  - verify: `python3 -m unittest tests.test_walk`\n'


class Pieces(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp(prefix='nl-w144-r1-')
        self.addCleanup(shutil.rmtree, d, True)
        self.goal = os.path.join(d, 'G.md')
        p = mock.patch.dict(os.environ)  # restored after the test
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop('NIGHTLANE_LANE_REVIEW', None)  # the sandbox turns the review off for older tests

    def test_own_check(self):
        va = 'python3 -m unittest discover -s tests'
        self.assertTrue(review.own_check({'verify': 'python3 -m unittest tests.test_walk'}, va))
        for v in (None, '', 'true', 'echo ok', va, 'Verify-all', 'run the Verify-all'):
            self.assertFalse(review.own_check({'verify': v}, va), v)

    def test_a_review_unit_with_its_own_check_is_worked_not_stood_in_for(self):
        u4.write(self.goal, f'# g\n\n## Units\n\n- [x] U1 a done: abc1234\n{OWN}')
        st = {'goal': self.goal, 'repo': '/r'}
        self.assertEqual(review.open_review_units(self.goal), [])
        self.assertFalse(review.due(st))  # U2 is work: the review waits for it
        self.assertEqual(review.tick_review_units(self.goal, 'deadbeef00', 1, TODAY), [])
        self.assertIn('- [ ] U2 Review: walk-through', u4.read(self.goal))
        u4.write(self.goal, u4.read(self.goal).replace('- [ ] U2', '- [x] U2'))
        self.assertTrue(review.due(st))  # ticked by the agent: now the review runs

    def test_the_oneshot_review_unit_is_still_stood_in_for(self):
        u4.write(self.goal, 'Verify-all: `python3 -m unittest discover -s tests`\n\n## Units\n\n'
                            '- [x] U1 a done: abc1234\n- [ ] U2 Review: self-review the whole diff after:U1\n'
                            '  - verify: Verify-all\n- [ ] U3 Review: self-review again\n'
                            '  - verify: `python3 -m unittest discover -s tests`\n')
        self.assertEqual(review.open_review_units(self.goal), ['U2', 'U3'])
        self.assertTrue(review.due({'goal': self.goal, 'repo': '/r'}))
        self.assertEqual(sorted(review.tick_review_units(self.goal, 'deadbeef00', 1, TODAY)), ['U2', 'U3'])

    def test_only_stood_in_units_get_the_open_findings_note(self):
        u4.write(self.goal, f'# g\n\n## Units\n\n- [x] U1 a done: abc1234\n{OWN}'
                            '- [ ] U3 Review: self-review the whole diff\n')
        review.note_open(self.goal, [{'kind': 'must-fix'}], TODAY)
        text = u4.read(self.goal)
        self.assertEqual(text.count('still open after'), 1)
        self.assertIn('- [ ] U3 Review: self-review the whole diff\n  - review: 1 finding still open', text)


class Headless(unittest.TestCase):
    """A headless lane whose Review unit has its own check: the agent works it, then the review round runs and its
    CLEAN ticks nothing in the agent's place."""
    run_lane, kinds, review_events = u4.Lane.run_lane, u4.Lane.kinds, u4.Lane.review_events

    def setUp(self):
        u4.Lane.setUp(self)
        u4.write(self.agent, w1.FAKE)
        u4.write(self.goal, '# goal\n\n## Units\n\n- [ ] U1 first\n- [ ] U2 second\n'
                            '- [ ] U3 Review: walk-through with the demo agent after:U1,U2\n'
                            f'  - verify: `{sys.executable} -c "import sys"`\n')
        u4.git(self.repo, 'commit', '-qam', 'goal: U3 has its own check')
        os.environ['FAKE_WORKS_REVIEW'] = '1'
        self.addCleanup(os.environ.pop, 'FAKE_WORKS_REVIEW', None)

    def test_the_lane_works_the_review_unit_before_the_review_and_a_clean_answer_does_not_tick_it(self):
        st = self.run_lane(['REVIEW: CLEAN'])
        self.assertEqual(st['finished_reason'], 'model reported DONE', self.text)
        self.assertEqual(self.kinds()[:4], ['work', 'work', 'work', 'review'])  # U3 worked, then the review
        text = u4.read(self.goal)
        self.assertRegex(text, r'(?m)^- \[x\] U3 Review: .* done: [0-9a-f]{7}$')
        self.assertNotIn('reviewed by nightlane', text)
        self.assertEqual(core.units_count(self.goal), (3, 3))
        self.assertIn('round 1: clean', '\n'.join(self.review_events()))
        self.assertNotIn('U3 done', '\n'.join(self.review_events()))


if __name__ == '__main__':
    unittest.main()
