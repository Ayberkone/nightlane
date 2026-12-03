"""wave6 W20: `nightlane plan` (no agent) chains a step only when the idea orders it ("then", "after that",
"once …", a numbered list). Independent steps get `[P]` and no `after:`; docs and the final check come after all."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from nightlane import goalfile, plan  # noqa: E402


def units(idea):
    text = plan.render(idea, 'make test')
    assert plan.validate(text) == [], plan.validate(text)
    return goalfile.parse_goal_text(text)



def line_of(text, uid):
    return next(l for l in text.splitlines() if l.startswith(f'- [ ] {uid} '))


class Parallel(unittest.TestCase):
    def test_a_b_and_c_are_all_parallel(self):
        idea = 'add a --csv flag to export, show a progress bar and fix the exit code'
        text = plan.render(idea, 'make test')
        g = goalfile.parse_goal_text(text)
        self.assertEqual([u['after'] for u in g['units'][:3]], [[], [], []])
        for uid in ('U1', 'U2', 'U3'):
            self.assertIn(' [P] ', line_of(text, uid))
        self.assertEqual(g['ready'], ['U1', 'U2', 'U3'])
        self.assertIn('Docs', g['units'][3]['title'])
        self.assertEqual(g['units'][3]['after'], ['U1', 'U2', 'U3'])
        self.assertEqual(g['units'][4]['after'], ['U1', 'U2', 'U3', 'U4'])

    def test_semicolons_and_sentences_do_not_order(self):
        g = units('Fix the login crash; add a retry to the sync job. Remove the old flag.')
        self.assertEqual([u['after'] for u in g['units'][:3]], [[], [], []])

    def test_a_then_b_is_chained(self):
        text = plan.render('add a --csv flag to export, then document it in the README', 'make test')
        g = goalfile.parse_goal_text(text)
        self.assertEqual([u['after'] for u in g['units']], [[], ['U1'], ['U1', 'U2']])
        self.assertNotIn('[P]', line_of(text, 'U1'))
        self.assertNotIn('[P]', line_of(text, 'U2'))

    def test_then_after_a_group_waits_for_the_whole_group(self):
        g = units('fix the login crash; add a retry to the sync job, then document both in the README')
        self.assertEqual([u['after'] for u in g['units']], [[], [], ['U1', 'U2'], ['U1', 'U2', 'U3']])
        self.assertEqual(g['ready'], ['U1', 'U2'])

    def test_after_that_and_once_order(self):
        self.assertEqual([u['after'] for u in units('add a cache; after that, add a metric for it')['units'][:2]],
                         [[], ['U1']])
        g = units('Add a cache to the reader. Once it works, add a metric for hits')
        self.assertEqual([u['after'] for u in g['units'][:2]], [[], ['U1']])
        self.assertIn('Add a metric for hits', g['units'][1]['title'])
        self.assertEqual(plan.split_idea('add a cache; Then add a metric'), ['add a cache', 'add a metric'])

    def test_numbered_list_is_chained(self):
        idea = '1. add the export command\n2. add a --csv flag to it\n3. document both in the README'
        self.assertEqual(plan.split_idea(idea),
                         ['add the export command', 'add a --csv flag to it', 'document both in the README'])
        g = units(idea)
        self.assertEqual([u['after'] for u in g['units']], [[], ['U1'], ['U2'], ['U1', 'U2', 'U3']])
        self.assertEqual(plan.split_idea('1) add a flag 2) fix the crash'), ['add a flag', 'fix the crash'])

    def test_a_number_inside_a_step_is_not_a_list(self):
        self.assertEqual(plan.split_idea('bump the version to 2. add a flag'), ['bump the version to 2. add a flag'])


if __name__ == '__main__':
    unittest.main()
