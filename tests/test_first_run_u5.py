"""fix-first-run U5: `plan` is honest about what wrote the plan.

- With claude installed and logged in, `plan` asks the agent by default (the one-command start's `agent_plan`);
  `--template` (or NIGHTLANE_PLAN_AGENT=off) forces the offline splitter; logged out → the template.
- A template plan says so on the first line it prints (`goal file written: <goal> — template plan (no agent), next:
  edit its units before you run it, …`; W9 keeps that line starting with `goal file written:`).
- A one-line bug fix gets reproduce → fix → final check, never an "Edge cases" or "Docs / changelog" unit.
No real agent is started: `plan.ask_agent` is replaced by a fake.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, io, os, re, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import goalfile, oneshot, plan, preflight  # noqa: E402

NOTE = 'template plan (no agent), next: edit its units before you run it'


def agent_text(verify='true'):
    return '\n'.join(['# Agent plan', '', 'Goal: g.', '', f'Verify-all: `{verify}`', '', '## Units', '',
                      '- [ ] U1 Write the thing, with tests.', f'  - verify: `{verify}`',
                      '- [ ] U2 Review the whole diff. after:U1', f'  - verify: `{verify}`', ''])


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home'); os.makedirs(self.home)
        self.repo = os.path.join(self.tmp, 'toy'); os.makedirs(self.repo)
        subprocess.run(['git', 'init', '-q', '-b', 'main', self.repo], check=True)
        subprocess.run(['git', '-C', self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q',
                        '--allow-empty', '-m', 'init'], check=True)
        envp = mock.patch.dict(os.environ, HOME=self.home, NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_LANG='en',
                               NIGHTLANE_PLAN_AGENT='auto')
        envp.start(); self.addCleanup(envp.stop)
        for k in preflight.LOGIN_ENV:
            os.environ.pop(k, None)
        self.calls = []

    def fake_agent(self, answer=None, err=None):
        def ask(name, prompt, skeleton, root, issue=None, *rest):
            self.calls.append(name)
            return (None, err) if err else (answer or agent_text(), None)
        return mock.patch.object(plan, 'ask_agent', ask)

    def login(self, yes=True):
        return mock.patch.object(preflight, 'logged_in', lambda env=None: yes)

    def which(self, found=True):
        return mock.patch.object(plan.shutil, 'which', lambda n: '/usr/bin/' + n if found else None)

    def plan(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = plan.cli(['--repo', self.repo, *args], out=out)
        return rc, out.getvalue(), err.getvalue()


class DefaultAgent(Base):
    def test_logged_in_claude_writes_the_plan_by_default(self):
        with self.login(), self.which(), self.fake_agent():
            rc, out, err = self.plan('add a --json flag to export')
        self.assertEqual(rc, 0, err)
        self.assertTrue(self.calls and set(self.calls) == {'claude'}, self.calls)  # (asked again: verify 'true')
        self.assertIn('claude', out.splitlines()[1])  # "+ <goal> (2 units, claude; …)"
        self.assertNotIn('template plan', out)
        self.assertIn('planned by claude', err)

    def test_template_flag_forces_the_splitter(self):
        with self.login(), self.which(), self.fake_agent():
            rc, out, err = self.plan('add a --json flag to export', '--template')
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.calls, [])
        self.assertIn(NOTE, out.splitlines()[0])

    def test_logged_out_or_missing_claude_uses_the_template(self):
        for login, found in ((False, True), (True, False)):
            with self.subTest(login=login, found=found), self.login(login), self.which(found), self.fake_agent():
                rc, out, err = self.plan('add a --json flag to export', '--force')
                self.assertEqual(rc, 0, err)
                self.assertIn(NOTE, out.splitlines()[0])
        self.assertEqual(self.calls, [])

    def test_agent_failure_falls_back_to_the_template_and_says_why(self):
        with self.login(), self.which(), self.fake_agent(err='the agent took longer than 600 s'):
            rc, out, err = self.plan('add a --json flag to export')
        self.assertEqual(rc, 0, err)
        self.assertIn('planned without the agent: the agent took longer than 600 s; using the template', err)
        self.assertIn(NOTE, out.splitlines()[0])
        self.assertIn('template', out.splitlines()[1])

    def test_template_and_agent_are_one_or_the_other(self):
        rc, out, err = self.plan('x y', '--template', '--agent', 'claude')
        self.assertEqual(rc, 2)

    def test_env_off_means_template(self):
        with mock.patch.dict(os.environ, NIGHTLANE_PLAN_AGENT='off'), self.login(), self.which():
            self.assertIsNone(plan.default_agent())
        with self.login(), self.which():
            self.assertEqual(plan.default_agent(), 'claude')

    def test_one_command_start_asks_for_the_template_only(self):
        """oneshot plans with the agent itself; its plan.cli call must not ask a second time."""
        seen = []
        ok = mock.Mock(ok=True, lines=[], stop=None)
        with mock.patch.object(plan, 'cli', side_effect=lambda argv, out=None: seen.append(argv) or 1), \
                mock.patch.object(preflight, 'check', return_value=ok), \
                mock.patch('nightlane.run.pick_backend', return_value='headless'):
            oneshot.cli(['add a --json flag to export', '--yes'], tty=False)
        self.assertTrue(seen and '--template' in seen[0], seen)


class BugFix(Base):
    def units(self, idea):
        return [re.sub(r'^U\d+ (\[P\] )?', '', u['title']) for u in goalfile.parse_goal_text(plan.render(idea, 'make test'))['units']]

    def test_one_line_bug_fix_is_reproduce_fix_review(self):
        for idea in ('fix the failing test in parser', 'the export crashes on empty input',
                     'bug: totals are wrong after a refund'):
            with self.subTest(idea=idea):
                titles = self.units(idea)
                self.assertEqual(len(titles), 3, titles)
                self.assertTrue(titles[0].startswith('Reproduce:'), titles[0])
                self.assertTrue(titles[1].startswith('Fix it:'), titles[1])
                self.assertTrue(titles[2].startswith('Final check:'), titles[2])
                self.assertFalse(any('Edge cases' in t or 'Docs' in t for t in titles), titles)

    def test_bug_fix_plan_validates_and_orders(self):
        text = plan.render('fix the failing test in parser', 'make test')
        self.assertEqual(plan.validate(text), [])
        units = goalfile.parse_goal_text(text)['units']
        self.assertEqual([u['after'] for u in units], [[], ['U1'], ['U2']])

    def test_a_feature_keeps_its_shape(self):
        titles = self.units('add a --json flag to export')
        self.assertTrue(any('Edge cases' in t for t in titles))
        self.assertTrue(any('Docs' in t for t in titles))
        self.assertEqual(self.units('add a prefix option to the failover setting')[1][:10], 'Edge cases')

    def test_cli_template_bug_fix_has_no_docs_unit(self):
        rc, out, err = self.plan('fix the failing test in parser', '--template', '--stdout')
        self.assertEqual(rc, 0, err)
        units = out.split('## Units')[1].split('<!--')[0]
        self.assertNotIn('Docs', units)
        self.assertNotIn('Edge cases', units)


if __name__ == '__main__':
    unittest.main()
