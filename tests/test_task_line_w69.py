"""W69a: an issue task's `task:` line read `task: #524`. It now carries the issue's title, read once while planning
(`agent_plan` already reads the issue), cut to the line width with `…`. A text task's line is unchanged."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import unittest  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import oneshot  # noqa: E402

TITLE = "naturaltime() and precisedelta() raise OverflowError on float('inf')"
G = {'units': [{'id': 'U1', 'title': 'x', 'verify': 'make test'}]}


def task_line(task, width=200):
    lines = oneshot.summary(task, G, 'make test', 'nightlane/x', 'headless', 'cap', width=width)
    return lines[0]


class TaskLine(unittest.TestCase):
    def planned(self, source='#524'):
        task = oneshot.parse([source])
        issue = {'number': 524, 'title': TITLE, 'body': 'b', 'url': None}
        calls = []

        def fake_agent(agent, idea, template, root, iss):
            calls.append(idea)
            return '', 'no agent here'
        with mock.patch('nightlane.plan.read_issue', return_value=issue) as read:
            oneshot.agent_plan(task, '# t\n', '.', ask_agent=fake_agent)
        self.assertEqual(read.call_count, 1)
        self.assertTrue(calls[0].startswith(TITLE))
        return task

    def test_issue_task_shows_number_and_title(self):
        self.assertEqual(task_line(self.planned()), f'task:       #524 {TITLE}')

    def test_issue_url_shows_number_and_title(self):
        task = self.planned('https://github.com/o/r/issues/524')
        self.assertEqual(task_line(task), f'task:       #524 {TITLE}')

    def test_long_title_is_cut_to_the_width(self):
        line = task_line(self.planned(), width=40)
        self.assertEqual(len(line), 40)
        self.assertTrue(line.endswith('…'))
        self.assertTrue(line.startswith('task:       #524 naturaltime()'))

    def test_text_task_line_unchanged(self):
        task = oneshot.parse(['add a cart'])
        self.assertEqual(task_line(task, width=20), 'task:       add a cart')

    def test_unread_issue_still_shows_its_source(self):
        task = oneshot.parse(['#524'])
        self.assertEqual(task_line(task), 'task:       #524')


if __name__ == '__main__':
    unittest.main()
