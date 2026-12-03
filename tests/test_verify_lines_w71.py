"""W71a: a planner wrote verify lines that are inline programs, e.g.
`python3 -c "import inspect,humanize.number as n; [(lambda s: (_ for _ in ()).throw(AssertionError(f.__name__)) if …`
(asserts on source text via inspect.getsource) and `grep -q "conjunction (bool" src/…` on docstrings. A verify line is
one test command from the repo's suite: the plan check replaces `python -c` source-text asserts and long inline
programs with the unit's test command, the same way it replaces grep-only lines (W66c)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import unittest  # noqa: E402

from nightlane import goalfile, plancheck  # noqa: E402
from test_realrepo_u4 import Fixture, goal, passes, which  # noqa: E402

HUMANIZE = ('python3 -c "import inspect,humanize.number as n; [(lambda s: (_ for _ in ()).throw(AssertionError('
            'f.__name__)) if \'conjunction\' not in s else None)(inspect.getsource(f)) for f in (n.intcomma,)]"')
READS_PY = 'python3 -c "assert \'conjunction\' in open(\'src/humanize/time.py\').read()"'
LONG = ('python3 -c "from humanize import naturaltime as t; import math; r=[t(x) for x in (1.0, 2.0, 3.0)]; '
        'assert all(isinstance(s, str) for s in r), r; assert t(float(\'inf\')) is not None; print(\'ok\')"')
GREP = 'grep -q "conjunction (bool" src/humanize/time.py'


class BadVerify(unittest.TestCase):
    def test_source_text_asserts_and_inline_programs_are_bad(self):
        for cmd in (HUMANIZE, READS_PY, LONG, GREP, f'python -c "import inspect; inspect.getsource(len)"'):
            self.assertTrue(plancheck.bad_verify(cmd), cmd)

    def test_real_test_commands_are_fine(self):
        for cmd in ('python3 -m pytest tests/test_time.py -k naturaltime', 'python3 -m unittest tests.test_x',
                    'npx jest a.test.ts', 'python3 -c "import humanize"', 'pytest -q'):
            self.assertIsNone(plancheck.bad_verify(cmd), cmd)


class Check(Fixture):
    def plan(self, verify):
        r = self.py_repo()
        text = goal('python3 -m pytest', [('naturaltime handles inf', verify, 'src/t.py, tests/test_time.py', None)])
        c = plancheck.check(text, r, which=which, runner=passes, source='claude')
        return c, goalfile.parse_goal_text(c.text)['units'][0]['verify']

    def test_humanize_inspect_line_is_replaced(self):
        c, v = self.plan(HUMANIZE)
        self.assertIsNone(c.stop)
        self.assertEqual(v, 'python3 -m pytest tests/test_time.py')
        self.assertTrue(any(ln.startswith("fixed: U1's verify") and 'source text' in ln for ln in c.lines), c.lines)

    def test_long_inline_program_is_replaced(self):
        c, v = self.plan(LONG)
        self.assertEqual(v, 'python3 -m pytest tests/test_time.py')
        self.assertTrue(any('inline' in ln for ln in c.lines), c.lines)

    def test_grep_on_docstring_still_replaced(self):
        _, v = self.plan(GREP)
        self.assertEqual(v, 'python3 -m pytest tests/test_time.py')

    def test_normal_pytest_line_left_alone(self):
        c, v = self.plan('python3 -m pytest tests/test_time.py -k naturaltime')
        self.assertEqual(v, 'python3 -m pytest tests/test_time.py -k naturaltime')
        self.assertFalse([ln for ln in c.lines if ln.startswith("fixed: U1's verify")])

    def test_planner_prompt_says_one_test_command(self):
        self.assertIn('one test command from the repo', plancheck.agent_ask(self.py_repo()))


if __name__ == '__main__':
    unittest.main()
