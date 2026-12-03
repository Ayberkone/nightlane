"""W69b: the lane slug came from the title's filler words (`nightlane/proposal-additional-conjunction` for
"Proposal for additional `conjunction` parameter…"). Leading filler ("proposal for", "suggestion:", "feature
request:") and words like "add"/"additional"/articles are dropped, and an issue lane's name starts with its number."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import unittest  # noqa: E402

from nightlane import oneshot, plan  # noqa: E402

PROPOSAL = 'Proposal for additional `conjunction` parameter for natural_list'


class Slug(unittest.TestCase):
    def test_proposal_for_is_dropped(self):
        s = plan.slug(PROPOSAL)
        self.assertTrue(s.startswith('conjunction-parameter'), s)
        self.assertNotIn('proposal', s)

    def test_suggestion_add(self):
        self.assertEqual(plan.slug('Suggestion: add a foo'), 'foo')

    def test_feature_request(self):
        self.assertEqual(plan.slug('Feature request: dark mode toggle'), 'dark-mode-toggle')

    def test_plain_title_unchanged(self):
        self.assertEqual(plan.slug('Add a CLI that greets the user'), 'cli-greets-user')
        self.assertEqual(plan.slug('fix login page bug crash report export now'), 'fix-login-page-bug-crash')

    def test_only_filler_still_names_something(self):
        self.assertEqual(plan.slug('Proposal'), 'proposal')


class IssueName(unittest.TestCase):
    TEXT = "# naturaltime() and precisedelta() raise OverflowError on float('inf')\n"

    def test_issue_number_prefix(self):
        name = oneshot.base_name(self.TEXT, number=524)
        self.assertTrue(name.startswith('524-naturaltime-precisedelta'), name)

    def test_text_task_has_no_prefix(self):
        self.assertEqual(oneshot.base_name('# Add a CLI that greets the user\n'), 'cli-greets-user')

    def test_number_from_task(self):
        self.assertEqual(oneshot.issue_number(oneshot.parse(['#524'])), 524)
        self.assertEqual(oneshot.issue_number(oneshot.parse(['https://github.com/o/r/issues/77'])), 77)
        self.assertIsNone(oneshot.issue_number(oneshot.parse(['add a foo'])))
        t = oneshot.parse(['#524'])
        t.number = 600  # what the issue read said wins
        self.assertEqual(oneshot.issue_number(t), 600)

    def test_lane_name_uses_prefix(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            import subprocess
            subprocess.run(['git', 'init', '-q', d], check=True)
            name, goal, branch = oneshot.lane_name(self.TEXT, d, '.claude/plans/active', number=524)
        self.assertTrue(branch.startswith('nightlane/524-'), branch)


if __name__ == '__main__':
    unittest.main()
