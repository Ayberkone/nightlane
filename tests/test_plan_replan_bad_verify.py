"""When the planner's plan has verify lines that are not one test from the suite (a `python -c` assert on
source text, a grep-only line …), nightlane asks the planner again once, saying why, before the plan check fixes
them itself. A clean first plan is asked for once; there is never a third call."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import contextlib, io, unittest  # noqa: E402

from nightlane import oneshot, plan, plancheck  # noqa: E402
from test_plan_documented_check import goal  # noqa: E402

SOURCE = 'python3 -c "import inspect,m; assert \'x\' in inspect.getsource(m.f)"'
GOOD = 'python3 -m pytest tests/test_m.py -k f'


def text(verify):
    return goal('python3 -m pytest', [('f handles inf', verify, 'src/m.py, tests/test_m.py', None)])


class Agent:
    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def __call__(self, agent, idea, template, root, issue):
        self.prompts.append(idea)
        return self.answers.pop(0), None


def run(agent):
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        got, src = oneshot.agent_plan(oneshot.parse(['make f handle inf']), '# t\n', '.', ask_agent=agent)
    return got, src, err.getvalue()


class BadVerifies(unittest.TestCase):
    def test_lists_the_units_with_bad_verify_lines(self):
        self.assertEqual(plan.validate(text(GOOD)), [])
        bad = plancheck.bad_verifies(text(SOURCE))
        self.assertEqual([(u, c) for u, c, _ in bad], [('U1', SOURCE)])
        self.assertIn('source text', bad[0][2])
        self.assertEqual(plancheck.bad_verifies(text(GOOD)), [])


class Replan(unittest.TestCase):
    def test_bad_first_plan_is_asked_again_once_with_the_reason(self):
        agent = Agent(text(SOURCE), text(GOOD))
        got, src, err = run(agent)
        self.assertEqual(len(agent.prompts), 2)
        self.assertIn(SOURCE, agent.prompts[1])
        self.assertIn('source text', agent.prompts[1])
        self.assertIn('one test command', agent.prompts[1])
        self.assertNotIn(SOURCE, agent.prompts[0])
        self.assertEqual(got, text(GOOD))
        self.assertEqual(src, oneshot.AGENT)
        self.assertIn('asking', err)

    def test_never_a_third_call(self):
        agent = Agent(text(SOURCE), text(SOURCE), text(GOOD))
        got, src, _ = run(agent)
        self.assertEqual(len(agent.prompts), 2)
        self.assertEqual(src, oneshot.AGENT)  # the plan check fixes what is left
        self.assertEqual(got, text(SOURCE))

    def test_unusable_second_answer_keeps_the_first_plan(self):
        agent = Agent(text(SOURCE), 'sorry, no plan')
        got, src, _ = run(agent)
        self.assertEqual(len(agent.prompts), 2)
        self.assertEqual((got, src), (text(SOURCE), oneshot.AGENT))

    def test_clean_first_plan_is_asked_once(self):
        agent = Agent(text(GOOD))
        got, src, _ = run(agent)
        self.assertEqual(len(agent.prompts), 1)
        self.assertEqual((got, src), (text(GOOD), oneshot.AGENT))


if __name__ == '__main__':
    unittest.main()
