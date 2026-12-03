"""realrepo U7 (final walk-through, 1 Dec, the TS repo with `--for 20m`): the budget cut kept only the review and
moved every work unit to `## Later` ("about 1 cycles fit in 0.333333h"). Now the cut keeps at least one work unit,
the review waits for every unit that stays, and the question reads like a person wrote it."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import goalfile, plan, plancheck  # noqa: E402

PY = sys.executable
V = f'{PY} -c "pass"'
# the template's shape: U1 the work, U2/U3 after U1, the review after U2,U3
TEMPLATE = '\n'.join([
    '# Fix generateSlug circumflex letters', '', 'Goal: fix it.', '', f'Verify-all: `{V}`', '', '## HARD RULES',
    '- Work only in `repo`. Never push.', '', '## Units', '',
    '- [ ] U1 Fix generateSlug circumflex letters: the smallest working version, with a test that pins it.',
    f'  - verify: `{V}`', '- [ ] U2 [P] Edge cases and error handling, each with a test. after:U1', f'  - verify: `{V}`',
    '- [ ] U3 [P] Docs: README / usage / changelog for the change. after:U1', f'  - verify: `{V}`',
    f'- [ ] U4 {plancheck.REVIEW_TITLE} after:U2,U3', f'  - verify: `{V}`', '', '<!-- PROGRESS block format -->', ''])


class Cut(unittest.TestCase):
    def test_one_cycle_keeps_the_first_work_unit_not_only_the_review(self):
        c = plancheck.check(TEMPLATE, '.', hours=20 / 60, source='template')
        question, cut = c.cut
        self.assertIn('too big for the budget: 4 units, about 1 cycle fits in 20m (~20 min each)', question)
        self.assertIn('Cut U2, U3 to `## Later`', question)
        units = goalfile.parse_goal_text(cut)['units']
        self.assertEqual([u['id'] for u in units], ['U1', 'U4'])
        self.assertEqual(units[-1]['after'], ['U1'])
        self.assertEqual(plan.validate(cut), [])

    def test_the_review_waits_for_every_unit_that_stays(self):
        c = plancheck.check(TEMPLATE, '.', hours=0.75, source='template')  # 2 cycles: still U1 + the review
        units = goalfile.parse_goal_text(c.cut[1])['units']
        self.assertEqual([u['id'] for u in units], ['U1', 'U4'])
        self.assertEqual(units[-1]['after'], ['U1'])
        self.assertIn('about 2 cycles fit in 45m', c.cut[0])

    def test_hours_read_as_hours(self):
        self.assertEqual(plancheck.budget_words(1), '1h')
        self.assertEqual(plancheck.budget_words(1.5), '1h30m')
        self.assertEqual(plancheck.budget_words(20 / 60), '20m')


if __name__ == '__main__':
    unittest.main()
