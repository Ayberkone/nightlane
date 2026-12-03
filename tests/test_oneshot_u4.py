"""wave6-oneshot U4 (W51): the plan is checked before the start. The agent plans by default (the template is the
named fallback); each verify command's program must exist and run on the base (a new test may fail, a broken command
may not); a vague task gets at most 3 questions with defaults; too big for the budget proposes the cut; the last
unit is the review. A fake agent (ask_agent patched) and fake runners; never a real claude."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, subprocess, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import goalfile, oneshot, plan, plancheck  # noqa: E402
from test_oneshot_u3 import Base, TASK, git  # noqa: E402

PY = sys.executable


def goal(units, verify_all=f'{PY} -c "pass"', title='Greet function'):
    lines = [f'# {title}', '', 'Goal: add greet().', '', f'Verify-all: `{verify_all}`', '', '## HARD RULES',
             '- Work only in `repo`. Never push.', '', '## Units', '']
    for i, (t, v) in enumerate(units, 1):
        lines += [f'- [ ] U{i} {t}' + (f' after:U{i - 1}' if i > 1 else ''), f'  - verify: `{v}`',
                  '  - files: greet.py', '  - AC: works']
    return '\n'.join(lines + ['', '<!-- PROGRESS block format -->', ''])


GOOD = goal([('Add greet()', f'{PY} -c "pass"'), ('Docs', f'{PY} -c "pass"'),
             (plancheck.REVIEW_TITLE, f'{PY} -c "pass"')])


def fake_run(rc, out='', err=''):
    def runner(cmd, **kw):
        return subprocess.CompletedProcess(cmd, rc, out, err)
    return runner


class Commands(unittest.TestCase):
    def which(self, prog):
        return '/bin/' + prog if prog in ('python3', 'npm', 'make', 'pytest', 'tail') else None

    def test_a_missing_program_is_found_without_running_it(self):
        self.assertEqual(plancheck.static_problem('nosuchtool --run', '.', self.which),
                         "program 'nosuchtool' not found")
        self.assertIn('nosuchtool', plancheck.static_problem('python3 -m x && nosuchtool', '.', self.which))
        self.assertIsNone(plancheck.static_problem('FOO=1 python3 -m unittest | tail -3', '.', self.which))
        self.assertIsNone(plancheck.static_problem("echo hi && exit 1", '.', self.which))
        self.assertIsNone(plancheck.static_problem('env A=1 timeout 30 pytest -q', '.', self.which))
        self.assertIn('does not exist', plancheck.static_problem('cd nowhere && make test', '.', self.which))

    def test_a_new_test_may_fail_on_the_base_a_broken_command_may_not(self):
        cmd = 'python3 -m unittest tests.test_new'
        why, how = plancheck.run_problem(cmd, '.', runner=fake_run(1, err="ModuleNotFoundError: No module named "
                                                                            "'tests.test_new'"))
        self.assertIsNone(why)
        self.assertIn('fails for now', how)
        why, _ = plancheck.run_problem('python3 -m pytest -q', '.', runner=fake_run(1, err='/usr/bin/python3: No '
                                                                                        'module named pytest'))
        self.assertIn('No module named pytest', why)
        self.assertIsNotNone(plancheck.run_problem('x', '.', runner=fake_run(127, err='sh: x: not found'))[0])
        self.assertIsNotNone(plancheck.run_problem('npm test', '.', runner=fake_run(1, err='Missing script: "test"'))[0])
        self.assertIsNone(plancheck.run_problem('pytest', '.', runner=fake_run(1, out='AssertionError'))[0])
        self.assertEqual(plancheck.run_problem('pytest', '.', runner=fake_run(0))[1], 'passes')

        def slow(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, kw.get('timeout'))
        self.assertEqual(plancheck.run_problem('pytest', '.', runner=slow)[0], None)


class Check(unittest.TestCase):
    def test_a_good_plan_starts_as_it_is(self):
        c = plancheck.check(GOOD, '.', source='claude')
        self.assertIsNone(c.stop)
        self.assertIsNone(c.cut)
        self.assertEqual(c.text, GOOD)
        self.assertEqual(c.lines, [])

    def test_a_unit_verify_with_a_missing_program_falls_back_to_verify_all(self):
        text = goal([('Add greet()', 'nosuchtool-xyz greet'), (plancheck.REVIEW_TITLE, f'{PY} -c "pass"')])
        c = plancheck.check(text, '.', source='claude')
        self.assertIsNone(c.stop)
        self.assertIn("fixed: U1's verify `nosuchtool-xyz greet` does not run here (program 'nosuchtool-xyz' not found)",
                      c.lines[0])
        self.assertEqual(goalfile.parse_goal_text(c.text)['units'][0]['verify'], f'{PY} -c "pass"')
        self.assertEqual(plan.validate(c.text), [])

    def test_a_verify_all_that_cannot_run_stops_the_start(self):
        c = plancheck.check(goal([('Add greet()', 'nosuchtool-xyz')], verify_all='nosuchtool-xyz'), '.')
        self.assertIn("Verify-all `nosuchtool-xyz` does not run here (program 'nosuchtool-xyz' not found)", c.stop)

    def test_a_plan_that_does_not_validate_stops(self):
        self.assertIn('no units', plancheck.check('# x\n\nnothing\n', '.').stop)

    def test_a_template_final_check_becomes_the_review(self):
        text = plan.render('add a greet function', f'{PY} -c "pass"', repo_name='`repo`')
        c = plancheck.check(text, '.')
        units = goalfile.parse_goal_text(c.text)['units']
        self.assertEqual(plancheck.title(units[-1]), plancheck.REVIEW_TITLE)
        self.assertEqual(units[-1]['after'], ['U2', 'U3'])
        self.assertEqual(len(units), 4)
        self.assertTrue(any(ln.startswith('fixed: U4 is the review') for ln in c.lines), c.lines)

    def test_a_plan_without_a_review_gets_one_last(self):
        c = plancheck.check(goal([('Add greet()', f'{PY} -c "pass"')]), '.', source='claude')
        units = goalfile.parse_goal_text(c.text)['units']
        self.assertEqual([u['id'] for u in units], ['U1', 'U2'])
        self.assertEqual(plancheck.title(units[-1]), plancheck.REVIEW_TITLE)
        self.assertEqual(units[-1]['after'], ['U1'])
        self.assertEqual(plan.validate(c.text), [])

    def test_units_without_files_or_ac_get_a_note(self):
        text = GOOD.replace('  - files: greet.py\n  - AC: works\n', '', 1)
        c = plancheck.check(text, '.', source='claude')
        self.assertIn('note: U1 name no files or AC; the lane works from the title', c.lines)

    def test_too_big_for_the_budget_proposes_the_cut(self):
        units = [(f'Step {i}', f'{PY} -c "pass"') for i in range(1, 8)] + [(plancheck.REVIEW_TITLE, f'{PY} -c "pass"')]
        c = plancheck.check(goal(units), '.', hours=1, source='claude')  # 1h: 3 cycles
        question, cut = c.cut
        self.assertIn('too big for the budget: 8 units, about 3 cycles fit in 1h', question)
        self.assertIn('Cut U3, U4, U5, U6, U7 to `## Later`', question)
        g = goalfile.parse_goal_text(cut)
        self.assertEqual([u['id'] for u in g['units']], ['U1', 'U2', 'U8'])
        self.assertEqual(g['units'][-1]['after'], ['U1', 'U2'])  # the review waits for the units that stay
        self.assertIn('## Later', cut)
        self.assertIn('- U7 Step 7 after:U6', cut)
        self.assertEqual(plan.validate(cut), [])

    def test_the_budget_follows_the_cap(self):
        self.assertEqual(plancheck.budget_cycles(10), 25)
        self.assertEqual(plancheck.budget_cycles(2), 6)
        self.assertEqual(plancheck.budget_cycles(0.1), 1)


class AgentPlan(unittest.TestCase):
    def setUp(self):
        self.task = oneshot.parse([TASK])
        self.template = plan.render(TASK, 'true')

    def call(self, answers, ask=None):
        calls = []

        def ask_agent(name, idea, skeleton, repo, issue=None):
            calls.append(idea)
            a = answers[len(calls) - 1]
            return (None, a[1]) if isinstance(a, tuple) else (a, None)
        with mock.patch('sys.stderr') as err:
            text, source = oneshot.agent_plan(self.task, self.template, '.', ask, ask_agent)
        said = ''.join(str(c.args[0]) for c in err.write.call_args_list)
        return text, source, calls, said

    def test_the_agent_plans_by_default_with_the_rules(self):
        text, source, calls, said = self.call([GOOD])
        self.assertEqual((text, source), (GOOD, 'claude'))
        self.assertIn('planned by claude', said)
        self.assertTrue(calls[0].startswith(TASK))
        for rule in ('- files:', '- AC:', 'one cycle', 'Review:', 'QUESTION:'):
            self.assertIn(rule, calls[0])

    def test_no_agent_falls_back_to_the_template_and_says_why(self):
        text, source, _, said = self.call([('x', "'claude' not found; install the claude CLI")])
        self.assertEqual((text, source), (self.template, 'template'))
        self.assertIn("planned without the agent: 'claude' not found", said)

    def test_an_unusable_answer_falls_back_to_the_template(self):
        text, source, _, said = self.call(['Sure! I would add a function.'])
        self.assertEqual(source, 'template')
        self.assertIn('its plan is not usable (no units', said)

    def test_a_vague_task_gets_at_most_three_questions_with_defaults(self):
        vague = '\n'.join(f'QUESTION: q{i}? [default: d{i}]' for i in range(1, 6))
        asked = []

        def ask(prompt):
            asked.append(prompt)
            return 'mine' if len(asked) == 2 else ''
        text, source, calls, _ = self.call([vague, GOOD], ask)
        self.assertEqual(asked, ['q1? [Enter: d1] ', 'q2? [Enter: d2] ', 'q3? [Enter: d3] '])
        self.assertEqual(source, 'claude')
        self.assertIn('- q1? d1\n- q2? mine\n- q3? d3', calls[1])

    def test_without_a_terminal_the_defaults_are_taken_and_said(self):
        _, source, calls, said = self.call(['QUESTION: which file? [default: greet.py]', GOOD])
        self.assertEqual(source, 'claude')
        self.assertIn('question: which file? → greet.py (the default)', said)
        self.assertIn('- which file? greet.py', calls[1])

    def test_still_vague_after_the_answers_uses_the_template(self):
        q = 'QUESTION: which? [default: a]'
        _, source, _, said = self.call([q, q])
        self.assertEqual(source, 'template')
        self.assertIn('it still had questions', said)


class EndToEnd(Base):
    """`nightlane "<task>"` with a fake agent plan: rejected or fixed before anything starts."""

    def agent(self, *answers):
        it = iter(answers)
        return mock.patch('nightlane.plan.ask_agent', side_effect=lambda *a, **k: (next(it), None))

    def test_a_good_agent_plan_is_shown_and_started(self):
        with self.agent(GOOD), mock.patch('nightlane.run.cli', return_value=0) as run, \
                mock.patch('nightlane.supervisor.ensure'):
            rc, out, err, _ = self.run_cli([TASK, '--yes'])
        self.assertEqual(rc, 0, err)
        self.assertIn('planned by claude', err)
        self.assertIn('Add greet()  — verify:', out)
        self.assertIn('nightlane/greet-function', run.call_args[0][0])

    def test_a_verify_all_with_a_missing_program_starts_nothing(self):
        bad = goal([('Add greet()', 'nosuchtool-xyz'), (plancheck.REVIEW_TITLE, 'nosuchtool-xyz')],
                   verify_all='nosuchtool-xyz')
        with self.agent(bad), mock.patch('nightlane.run.cli') as run:
            rc, out, err, _ = self.run_cli([TASK, '--yes'])
        self.assertEqual(rc, 1)
        self.assertIn("nightlane: not started: Verify-all `nosuchtool-xyz` does not run here", err)
        run.assert_not_called()
        self.assertEqual(self.branches(), ['work'])

    def test_a_vague_task_asks_then_plans(self):
        asked = []

        def ask(prompt):
            asked.append(prompt)
            return ''
        with self.agent('QUESTION: greet whom? [default: the world]', GOOD), \
                mock.patch('nightlane.run.cli', return_value=0), mock.patch('nightlane.supervisor.ensure'):
            old = os.getcwd()
            os.chdir(self.repo)
            try:
                with mock.patch('sys.stdout'), mock.patch('sys.stderr'):
                    rc = oneshot.cli([TASK], ask=ask, tty=True)
            finally:
                os.chdir(old)
        self.assertEqual(rc, 0)
        self.assertEqual(asked[0], 'greet whom? [Enter: the world] ')
        self.assertEqual(asked[-1], 'Press Enter to start (Ctrl-C to cancel): ')

    def test_too_big_cuts_by_default_with_yes(self):
        units = [(f'Step {i}', f'{PY} -c "pass"') for i in range(1, 6)] + [(plancheck.REVIEW_TITLE, f'{PY} -c "pass"')]
        with self.agent(goal(units)):
            rc, out, err, _ = self.run_cli([TASK, '--dry-run', '--for', '1h'])
        self.assertEqual(rc, 0, err)
        self.assertIn('question: too big for the budget: 6 units', err)
        self.assertIn('## Later', out)
        self.assertNotIn('- [ ] U5 Step 5', out)

    def test_the_fake_agent_cli_falls_back_to_the_template_by_name(self):
        rc, out, err, _ = self.run_cli([TASK, '--dry-run'])
        self.assertEqual(rc, 0, err)
        self.assertIn('planned without the agent: its plan is not usable (no units', err)
        self.assertIn(plancheck.REVIEW_TITLE, out)


if __name__ == '__main__':
    unittest.main()
