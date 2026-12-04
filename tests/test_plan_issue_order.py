"""`plan --from-issue`: task-list items are chained only when the issue orders them ("then …", "once …", a numbered
list), like the idea steps of `nightlane plan`; other items get [P] and no `after:`. The final check still comes after all."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import goalfile, plan  # noqa: E402


def units(body):
    text = plan.render('t', 'make test', issue={'number': 1, 'title': 't', 'url': None, 'body': body})
    assert plan.validate(text) == [], plan.validate(text)
    return goalfile.parse_goal_text(text)['units'], text


class IssueOrder(unittest.TestCase):
    def test_plain_bullets_are_parallel(self):
        us, text = units('- [ ] add the flag\n- [ ] show a progress bar\n- [ ] add a CSV export\n')
        self.assertEqual([u['after'] for u in us[:3]], [[], [], []])
        self.assertIn('- [ ] U1 [P] add the flag.', text)
        self.assertEqual(us[3]['after'], ['U1', 'U2', 'U3'])

    def test_an_item_that_says_then_is_chained_and_loses_the_word(self):
        us, text = units('- [ ] add the export command\n- [ ] add a CSV flag\n- [ ] then document both\n')
        self.assertEqual([u['after'] for u in us[:3]], [[], [], ['U1', 'U2']])
        self.assertIn('- [ ] U3 Document both. after:U1,U2', text)

    def test_once_clause(self):
        us, text = units('- [ ] add the API\n- [ ] once the API is merged, update the client\n')
        self.assertEqual(us[1]['after'], ['U1'])
        self.assertIn('U2 Update the client.', text)

    def test_numbered_task_list_is_a_chain(self):
        us, _ = units('1. [ ] add the command\n2. [ ] add a flag to it\n3. [x] done already\n4. [ ] document it\n')
        self.assertEqual([u['after'] for u in us[:3]], [[], ['U1'], ['U2']])
        self.assertEqual(len(us), 4)

    def test_one_task_is_not_marked_parallel(self):
        _, text = units('- [ ] add the flag\n')
        self.assertIn('- [ ] U1 add the flag.', text)


if __name__ == '__main__':
    unittest.main()
