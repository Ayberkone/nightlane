"""wave6-decide U1 (W54): one decision rule, said the same way everywhere the agent reads it.

Decide yourself (with a `Decided: <choice> (why; to undo: <how>)` line) when the choice stays inside the branch and
is cheap to change; wait for the owner only on one-way choices, and even then give a recommendation. The text lives
in `nightlane/decide.py`; the goal template, the lane's first prompt, the generated plan skeleton and the one-command
plan rules all carry it word for word.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import argparse, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
from nightlane import decide, plan, plancheck, run  # noqa: E402


def flat(text):
    return ' '.join(text.split())


def hard_rules(md, end='## Units'):
    return md.split('## HARD RULES', 1)[1].split(end, 1)[0]


class TheRule(unittest.TestCase):
    def test_says_when_to_decide_and_when_to_wait(self):
        r = decide.RULE
        self.assertIn('Decided: <choice> (why; to undo: <how>)', r)
        for cheap in ('inside this branch', 'cheap to change', 'names', 'internal structure',
                      'what the repo already uses', 'defaults'):
            self.assertIn(cheap, r)
        for one_way in ('public API', 'CLI', 'file formats', 'schema migrations', 'deleting user data',
                        'new services', 'paid APIs', 'licences', 'security settings', 'beyond the task'):
            self.assertIn(one_way, r)
        self.assertIn('BLOCKED(owner)', r)
        self.assertIn('recommend', r, 'a waiting question still carries the agent\'s pick')
        self.assertNotIn('\n', r)

    def test_template_carries_it(self):
        for rel in ('nightlane/templates/goal-template.md', 'examples/goal-template.md'):
            with open(os.path.join(HERE, '..', rel)) as f:
                md = f.read()
            self.assertIn(flat(decide.RULE), flat(hard_rules(md, '## Conventions')), rel)
            self.assertNotIn('do not guess', md, rel)
            self.assertIn('Decided:', md.split('PROGRESS block format', 1)[1], rel)

    def test_plan_skeleton_carries_it(self):
        md = plan.render('add a login page', 'make test', branch='nightlane/x', repo_name='app')
        self.assertIn('- ' + decide.RULE, hard_rules(md).splitlines())
        self.assertNotIn('do not guess', md)
        self.assertIn('Decided:', md.split('PROGRESS block format', 1)[1])
        self.assertEqual(plan.validate(md), [])

    def test_oneshot_plan_rules_carry_it(self):
        self.assertIn(decide.RULE, plancheck.AGENT_ASK)

    def test_first_prompt_carries_it_on_one_line(self):
        ns = argparse.Namespace(for_='1h', until=None, max_cycles=25, max_agents=3, max_tokens=None, max_cost=None,
                                allow_push=False)
        p = run.first_prompt(ns, '/g.md', 'tmux', 'nightlane')
        self.assertIn(decide.RULE, p)
        self.assertNotIn('\n', p)
        self.assertEqual(p.count('`nightlane start'), 1)


if __name__ == '__main__':
    unittest.main()
