"""fix-long-turn U3: agents are told never to wait on a deploy / CI run inside a cycle (the reply never ends, the Stop
hook never fires — 1 Dec, 2 h+ of `Waiting for background work`). The rule is in every cycle's rules (start and
resume), both goal templates and `plan.render`'s HARD RULES; plancheck notes a unit that says to wait for / poll a
deploy or CI and leaves "check the deploy once" alone. No real claude, no commands run (run=False)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import core, plan, plancheck  # noqa: E402

PY = sys.executable


def goal(*unit_texts):
    lines = ['# Mail tester', '', 'Goal: ship it.', '', f'Verify-all: `{PY} -c "pass"`', '', '## HARD RULES',
             '- Work only in `repo`. Never push.', '', '## Units', '']
    for i, t in enumerate(unit_texts, 1):
        lines += [f'- [ ] U{i} {t}', f'  - verify: `{PY} -c "pass"`', '  - files: app.py', '  - AC: works']
    return '\n'.join(lines + [''])


def state(cycle=3):
    return {'max_agents': 3, 'deadline': '2026-12-01T19:56:00', 'cycle': cycle, 'max_cycles': 12,
            'goal': '/g/NIGHTLANE-x.md', 'progress': '/g/NIGHTLANE-x-PROGRESS.md'}


class RuleIsSaid(unittest.TestCase):
    def test_every_cycle_prompt_carries_the_rule(self):
        self.assertIn(plan.OUTSIDE_WAIT, core.RULES)  # the hook adds RULES to the start AND every resume prompt
        text = core.RULES.format(max_agents=3, max_agents_plus=4, deadline='19:56', cycle=1, max_cycles=12)
        self.assertIn('Never wait on a deploy, CI run', text)
        self.assertIn('`pending: <what> <id>`', text)
        self.assertIn('check it ONCE next cycle', text)

    def test_both_goal_templates_have_it_in_the_hard_rules(self):
        want = ' '.join(plan.OUTSIDE_WAIT.split())
        for rel in ('nightlane/templates/goal-template.md', 'examples/goal-template.md'):
            with open(os.path.join(ROOT, rel)) as f:
                text = f.read()
            hard = text.split('## HARD RULES', 1)[1].split('\n## ', 1)[0]
            self.assertIn(want, ' '.join(hard.split()), rel)

    def test_a_planned_goal_and_the_agent_planner_get_it(self):
        text = plan.render('ship the mail tester', f'{PY} -c "pass"', branch='nightlane/x')
        hard = text.split('## HARD RULES', 1)[1].split('\n## ', 1)[0]
        self.assertIn('- ' + plan.OUTSIDE_WAIT, hard)
        self.assertIn(plan.OUTSIDE_WAIT, plancheck.AGENT_ASK)


class PlancheckNotes(unittest.TestCase):
    def notes(self, *units):
        c = plancheck.check(goal(*units), '.', source='claude', run=False)
        self.assertIsNone(c.stop)
        return [ln for ln in c.lines if 'must not wait on a deploy or CI run' in ln]

    def test_waiting_for_the_deploy_is_flagged(self):
        got = self.notes('Deploy to Render and wait until the deploy is live, then send a test mail.')
        self.assertEqual(len(got), 1, got)
        self.assertIn('U1 says "wait until the deploy', got[0])
        self.assertIn('pending: <what> <id>', got[0])

    def test_other_wordings_of_the_same_wait_are_flagged(self):
        for t in ('Push, then poll CI until it is green.', 'Watch the GitHub Actions run to the end.',
                  'Rerun render-deploy-check.sh with sleep 60 between deploy checks.',
                  'Merge once the checks on the PR pass; keep checking the pipeline.'):
            self.assertEqual(len(self.notes(t)), 1, t)
        # the wait may sit in the unit's AC line, not only the title
        text = goal('Ship it').replace('  - AC: works', '  - AC: wait for CI to pass before ticking')
        c = plancheck.check(text, '.', source='claude', run=False)
        self.assertTrue(any('U1 says "wait for CI' in ln for ln in c.lines), c.lines)

    def test_checking_once_and_local_waits_are_not_flagged(self):
        self.assertEqual(self.notes('Deploy, then check the deploy once next cycle.',
                                    'Run the build and wait for it.', 'Wait for the user to answer the mail.',
                                    'Write the deploy script (deploy.sh) and its test.'), [])

    def test_a_ticked_unit_is_not_flagged(self):
        text = goal('Wait until the deploy is live.').replace('- [ ] U1', '- [x] U1') + '\n'
        self.assertEqual(plancheck.outside_waits(text), [])
        self.assertEqual(plancheck.outside_waits(goal('Wait until the deploy is live.', 'Check CI once.')),
                         [('U1', 'Wait until the deploy')])


if __name__ == '__main__':
    unittest.main()
