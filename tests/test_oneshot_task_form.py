"""`nightlane "<task>"`, `nightlane do <task>`, `nightlane '#42'` / an issue URL and
`nightlane -f task.md` all mean "plan this and run it"; a single unknown word is never a task."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, subprocess, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import cli, oneshot  # noqa: E402


def run_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


class Parse(unittest.TestCase):
    def test_quoted_multi_word_task(self):
        t = oneshot.parse(['add a greet function'])
        self.assertEqual((t.kind, t.source), ('text', 'add a greet function'))
        self.assertFalse(t.yes)

    def test_do_joins_the_words(self):
        t = oneshot.parse(['do', 'fix', 'the', 'login', 'bug'])
        self.assertEqual((t.kind, t.source), ('text', 'fix the login bug'))

    def test_do_with_a_single_word_is_a_task(self):
        t = oneshot.parse(['do', 'stauts'])
        self.assertEqual((t.kind, t.source), ('text', 'stauts'))

    def test_issue_number(self):
        t = oneshot.parse(['#42'])
        self.assertEqual((t.kind, t.source), ('issue', '#42'))

    def test_issue_url(self):
        url = 'https://github.com/acme/app/issues/42'
        t = oneshot.parse([url])
        self.assertEqual((t.kind, t.source), ('issue', url))

    def test_task_file(self):
        for flag in ('-f', '--file'):
            t = oneshot.parse([flag, 'task.md'])
            self.assertEqual((t.kind, t.source), ('file', 'task.md'))

    def test_options_after_the_task(self):
        t = oneshot.parse(['add a greet function', '--yes', '--dry-run', '--for', '6h'])
        self.assertTrue(t.yes)
        self.assertTrue(t.dry_run)
        self.assertEqual(t.for_, '6h')
        t = oneshot.parse(['do', '--until', '07:00', 'fix', 'it'])
        self.assertEqual((t.source, t.until), ('fix it', '07:00'))

    def test_for_and_until_are_one_or_the_other(self):
        with self.assertRaises(ValueError):
            oneshot.parse(['add a greet function', '--for', '6h', '--until', '07:00'])

    def test_no_task_is_an_error(self):
        for argv in (['do'], ['-f'], ['do', '--yes'], ['a task', '-f', 'x.md']):
            with self.assertRaises(ValueError, msg=argv):
                oneshot.parse(argv)

    def test_plan_argv_for_each_form(self):
        self.assertEqual(oneshot.parse(['add a greet function']).plan_argv(), ['add a greet function'])
        self.assertEqual(oneshot.parse(['#42']).plan_argv(), ['--from-issue', '#42'])
        self.assertEqual(oneshot.parse(['-f', 'task.md']).plan_argv(), ['--from-issue', 'task.md'])


class Route(unittest.TestCase):
    def test_what_is_a_task(self):
        for argv in (['add a greet function'], ['#42'], ['https://github.com/a/b/issues/7'], ['-f', 'x.md'],
                     ['do', 'x'], ['--yes', 'add a greet function']):
            self.assertTrue(oneshot.is_task(argv), argv)
        for argv in (['stauts'], ['42'], ['fix', 'the', 'bug'], ['status'], ['-h'], ['--version'],
                     ['https://example.com/x'], ['#abc']):
            self.assertFalse(oneshot.is_task(argv), argv)

    def test_typo_suggests_the_command_and_the_task_form(self):
        rc, out, err = run_main(['stauts'])
        self.assertEqual(rc, 2)
        self.assertEqual(err.splitlines()[0],
                         "nightlane: unknown command 'stauts', did you mean status? (to run it as a task: nightlane do stauts)")
        self.assertEqual(out, '')

    def test_unknown_word_without_a_close_command(self):
        rc, _, err = run_main(['xyzzy'])
        self.assertEqual(rc, 2)
        self.assertIn("nightlane: unknown command 'xyzzy' (to run it as a task: nightlane do xyzzy)", err)
        self.assertIn('nightlane --help', err)

    def test_unquoted_words_are_not_run_but_the_hint_has_them_all(self):
        rc, _, err = run_main(['fix', 'the', 'login', 'bug'])
        self.assertEqual(rc, 2)
        self.assertIn('nightlane do fix the login bug', err)

    def test_the_task_forms_reach_oneshot(self):
        for argv in (['add a greet function'], ['do', 'stauts'], ['#42'], ['-f', 'task.md'],
                     ['https://github.com/acme/app/issues/42']):
            with mock.patch.object(oneshot, 'cli', return_value=0) as m:
                rc, _, _ = run_main(argv)
            self.assertEqual(rc, 0, argv)
            m.assert_called_once_with(argv)

    def test_every_existing_command_still_dispatches_as_before(self):
        """No command name is ever taken for a task: each still reaches its own module."""
        targets = {'demo': 'nightlane.demo.cli', 'init': 'nightlane.init.cli', 'plan': 'nightlane.plan.cli',
                   'run': 'nightlane.run.cli', 'doctor': 'nightlane.doctor.cli', 'notify': 'nightlane.notify.cli',
                   'accept': 'nightlane.settle.cli', 'reject': 'nightlane.settle.cli', 'land': 'nightlane.land.cli',
                   'verify': 'nightlane.verify.cli', 'mcp': 'nightlane.mcp_server.cli', 'tabs': 'nightlane.tabs.cli',
                   'headless': 'nightlane.headless.cli', 'supervisor': 'nightlane.supervisor.cli'}
        for word in cli.LANE + cli.INTERNAL:
            targets[word] = 'nightlane.core.cli'
        for word, target in targets.items():
            with mock.patch(target, return_value=7) as m, mock.patch.object(oneshot, 'cli') as one:
                rc, _, _ = run_main([word, 'some arg with spaces'])
            self.assertEqual(rc, 7, word)
            self.assertTrue(m.called, word)
            one.assert_not_called()
        for word in (w for w in cli.DISPATCHED if w != 'do'):
            self.assertFalse(oneshot.is_task([word]), word)
            self.assertFalse(oneshot.is_task([word, 'some task words']), word)


class Help(unittest.TestCase):
    def test_short_help_starts_with_the_task_form(self):
        rc, out, _ = run_main(['--help'])
        self.assertEqual(rc, 0)
        self.assertTrue(out.splitlines()[0].startswith('usage: nightlane "<task>"'), out.splitlines()[0])
        self.assertIn('nightlane <command>', out.splitlines()[1])

    def test_help_all_starts_with_the_task_form_and_lists_do(self):
        rc, out, _ = run_main(['help', 'all'])
        self.assertTrue(out.splitlines()[0].startswith('usage: nightlane "<task>"'))
        self.assertIn('do', cli.PUBLIC)
        self.assertRegex(out, r"(?m)^  do <task>")

    def test_do_help(self):
        rc, out, _ = run_main(['do', '--help'])
        self.assertEqual(rc, 0)
        self.assertIn('nightlane do', out)


class EndToEnd(unittest.TestCase):
    def test_python_m_nightlane_task_in_a_temp_repo_plans_it(self):
        tmp = tempfile.mkdtemp()
        env = dict(os.environ, HOME=tmp, NIGHTLANE_STATE_DIR=os.path.join(tmp, 'state'),
                   NIGHTLANE_DASHBOARD_DIR=os.path.join(tmp, 'dash'), NIGHTLANE_NO_NOTIFY='1', PYTHONPATH=ROOT,
                   NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_AGENT_CMD=f'"{sys.executable}" -m nightlane.demo_agent')
        repo = os.path.join(tmp, 'repo')
        os.makedirs(repo)
        subprocess.run(['git', 'init', '-q', repo], check=True)
        subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q',
                        '--allow-empty', '-m', 'init'], check=True)
        # --dry-run: U2's preflight would otherwise wire the hooks (that part is tested in test_oneshot_preflight)
        r = subprocess.run([sys.executable, '-m', 'nightlane', 'add a greet function', '--dry-run'], cwd=repo, env=env,
                           capture_output=True, text=True, timeout=_fsutil.scaled(60))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('add a greet function', r.stdout)
        self.assertIn('## Units', r.stdout)
        self.assertFalse(os.path.exists(os.path.join(repo, '.claude')))  # nothing written


if __name__ == '__main__':
    unittest.main()
