"""v3 U23: `nightlane plan` — idea/issue → goal file, the deterministic template, --agent with validation."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shlex, stat, subprocess, sys, tempfile, textwrap, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from nightlane import cli, goalfile, plan  # noqa: E402

GOOD = textwrap.dedent("""\
    # Export as JSON

    Goal: add --json to export.

    Verify-all: `make test`

    ## Units
    - [ ] U1 Add the flag
      - verify: `make test`
    - [ ] U2 [P] Docs after:U1
      - verify: `grep -q -- --json README.md`
    """)


def write(path, text):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def read(path):
    with open(path) as f:
        return f.read()


class Template(unittest.TestCase):
    def test_idea_template_is_a_valid_goal(self):
        text = plan.render('add a --json flag to export', 'make test', branch='main', repo_name='`r`')
        self.assertEqual(plan.validate(text), [])
        g = goalfile.parse_goal_text(text)
        self.assertEqual([u['id'] for u in g['units']], ['U1', 'U2', 'U3', 'U4'])
        self.assertEqual(g['ready'], ['U1'])
        self.assertEqual(g['units'][3]['after'], ['U2', 'U3'])
        self.assertTrue(g['units'][1]['parallel'] and g['units'][2]['parallel'])
        self.assertTrue(all(u['verify'] == 'make test' for u in g['units']))
        self.assertIn('on branch `main`', text)
        self.assertIn('Verify-all: `make test`', text)

    def test_deterministic(self):
        self.assertEqual(plan.render('x y', 'make test'), plan.render('x y', 'make test'))

    def test_issue_tasks_become_units_and_body_is_quoted(self):
        issue = {'number': 42, 'title': 'Export as JSON', 'url': 'https://example.invalid/i/42',
                 'body': 'We need JSON.\n\n- [ ] add the flag\n- [x] already done\n- [ ] document it\n# heading'}
        text = plan.render('Export as JSON', 'npm test', issue=issue)
        self.assertEqual(plan.validate(text), [])
        g = goalfile.parse_goal_text(text)
        titles = [u['title'] for u in g['units']]
        self.assertEqual(len(titles), 3)  # 2 open tasks + final check; the ticked task and the quoted body are not units
        self.assertIn('add the flag', titles[0])
        # W20: unrelated task-list items are not chained; both may run in parallel, the final check waits for both
        self.assertEqual(g['units'][1]['after'], [])
        self.assertIn('- [ ] U1 [P] add the flag', text)
        self.assertEqual(g['units'][2]['after'], ['U1', 'U2'])
        ordered = dict(issue, body='- [ ] add the flag\n- [ ] then document it\n')
        g2 = goalfile.parse_goal_text(plan.render('Export as JSON', 'npm test', issue=ordered))
        self.assertEqual(g2['units'][1]['after'], ['U1'])  # "then …" orders it
        self.assertIn('issue #42, https://example.invalid/i/42', text)
        self.assertIn('> We need JSON.', text)
        self.assertNotIn('\n# heading', text)

    def test_guess_verify(self):
        cases = [({'package.json': json.dumps({'scripts': {'test': 'jest'}})}, 'npm test'),
                 ({'package.json': '{}', 'Makefile': 'test:\n\ttrue\n'}, 'make test'),
                 ({'Cargo.toml': ''}, 'cargo test'),
                 ({'go.mod': ''}, 'go test ./...'),
                 ({'pyproject.toml': '[tool.pytest.ini_options]\n'}, 'python3 -m pytest'),
                 ({'pyproject.toml': '', 'tests/test_a.py': ''}, 'python3 -m unittest discover -s tests'),
                 ({'setup.py': ''}, 'python3 -m unittest'),
                 ({'README.md': ''}, plan.UNKNOWN_VERIFY)]
        for files, want in cases:
            with self.subTest(want=want), tempfile.TemporaryDirectory() as d:
                for name, text in files.items():
                    write(os.path.join(d, name), text)
                self.assertEqual(plan.guess_verify(d), want)
        self.assertNotEqual(subprocess.run(['sh', '-c', plan.UNKNOWN_VERIFY], capture_output=True).returncode, 0)


class Validate(unittest.TestCase):
    def test_good(self):
        self.assertEqual(plan.validate(GOOD), [])

    def test_rejections(self):
        cases = {
            'no units': '# x\n\njust prose\n',
            'without an id': '- [ ] Add the flag\n  - verify: `true`\n',
            'duplicate ids': '- [ ] U1 a\n  - verify: `true`\n- [ ] U1 b\n  - verify: `true`\n',
            'does not exist': '- [ ] U1 a after:U9\n  - verify: `true`\n',
            'dependency cycle': '- [ ] U1 a after:U2\n  - verify: `true`\n- [ ] U2 b after:U1\n  - verify: `true`\n',
            'no `verify:` line on U2': '- [ ] U1 a\n  - verify: `true`\n- [ ] U2 b\n',
        }
        for want, text in cases.items():
            with self.subTest(want=want):
                errs = plan.validate(text)
                self.assertTrue(any(want in e for e in errs), errs)

    def test_extract_markdown(self):
        self.assertEqual(plan.extract_markdown('Here you go:\n\n```markdown\n' + GOOD + '```\nDone.'), GOOD)
        self.assertEqual(plan.extract_markdown('Sure!\n\n' + GOOD), GOOD)
        self.assertEqual(plan.extract_markdown('```md\n' + GOOD), GOOD)  # an unclosed fence
        # a fenced example that is not the goal (no checkbox) is skipped
        self.assertEqual(plan.extract_markdown('```sh\nmake\n```\n\n' + GOOD), GOOD)


class Issue(unittest.TestCase):
    def test_markdown_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'issue.md')
            write(p, '# Export as JSON\n\n- [ ] add the flag\n')
            i = plan.read_issue(p)
        self.assertEqual(i['title'], 'Export as JSON')
        self.assertEqual(plan.issue_tasks(i['body']), ['add the flag'])

    def test_gh_json_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'issue.json')
            write(p, json.dumps({'number': 7, 'title': 'T', 'body': 'B', 'url': 'u'}))
            self.assertEqual(plan.read_issue(p), {'number': 7, 'title': 'T', 'body': 'B', 'url': 'u'})

    def test_number_uses_gh(self):
        calls = []

        def runner(argv, **kw):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps({'number': 12, 'title': 'T', 'body': '', 'url': 'u'}), '')

        with mock.patch.object(plan.shutil, 'which', return_value='/x/gh'):
            i = plan.read_issue('#12', runner=runner)
        self.assertEqual(calls, [['gh', 'issue', 'view', '12', '--json', 'number,title,body,url']])
        self.assertEqual(i['number'], 12)

    def test_errors(self):
        with mock.patch.object(plan.shutil, 'which', return_value=None):
            with self.assertRaisesRegex(ValueError, 'GitHub CLI'):
                plan.read_issue('12')
        with self.assertRaisesRegex(ValueError, 'wants a file'):
            plan.read_issue('not an issue')
        fail = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, '', 'not found')
        with mock.patch.object(plan.shutil, 'which', return_value='/x/gh'):
            with self.assertRaisesRegex(ValueError, 'not found'):
                plan.read_issue('https://github.com/o/r/issues/1', runner=fail)


FAKE_AGENT = textwrap.dedent("""\
    import json, os, sys
    with open(os.environ['FAKE_ARGV'], 'w') as f:
        json.dump(sys.argv[1:], f)
    with open(os.environ['FAKE_REPLY']) as f:
        reply = f.read()
    print(json.dumps({'type': 'result', 'result': reply, 'is_error': os.environ.get('FAKE_ERR') == '1'}))
    """)


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.repo = os.path.join(self.d, 'repo')
        os.makedirs(os.path.join(self.repo, 'tests'))
        subprocess.run(['git', 'init', '-q', '-b', 'main', self.repo], check=True)
        self.env = mock.patch.dict(os.environ, {'NIGHTLANE_CONFIG': os.devnull}, clear=False)
        self.env.start()
        os.environ.pop('NIGHTLANE_GOAL_DIR', None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, 'stderr', err):
            rc = plan.cli(['--repo', self.repo, *args], out=out)
        return rc, out.getvalue(), err.getvalue()

    def test_writes_goal_and_progress_and_refuses_overwrite(self):
        rc, out, _ = self.run_cli('Add a --json flag to export!')
        self.assertEqual(rc, 0)
        goal = os.path.join(self.repo, '.claude/plans/active/NIGHTLANE-json-flag-export.md')
        self.assertEqual(plan.validate(read(goal)), [])
        self.assertIn('on branch `nightlane/json-flag-export`', read(goal))  # fix-first-run U1: main is protected
        self.assertIn('python3 -m unittest discover -s tests', read(goal))
        self.assertTrue(os.path.exists(goal[:-3] + '-PROGRESS.md'))
        self.assertIn('4 units, template; ready now: U1', out)
        self.assertIn('nightlane run ', out)
        rc, _, err = self.run_cli('Add a --json flag to export!')
        self.assertEqual(rc, 1)
        self.assertIn('--force', err)
        write(goal[:-3] + '-PROGRESS.md', 'kept\n')
        rc, out, _ = self.run_cli('Add a --json flag to export!', '--force', '--verify', 'make check')
        self.assertEqual(rc, 0)
        self.assertIn('`make check`', read(goal))
        self.assertEqual(read(goal[:-3] + '-PROGRESS.md'), 'kept\n')
        self.assertIn('exists, kept', out)

    def test_stdout_out_name_and_usage(self):
        rc, out, _ = self.run_cli('x', '--stdout')
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith('# x\n'))
        self.assertFalse(os.path.exists(os.path.join(self.repo, '.claude')))
        target = os.path.join(self.d, 'goal.md')
        self.assertEqual(self.run_cli('x', '--out', target)[0], 0)
        self.assertTrue(os.path.exists(os.path.join(self.d, 'goal-PROGRESS.md')))
        self.assertEqual(self.run_cli('x', '--name', 'night1')[0], 0)
        self.assertTrue(os.path.exists(os.path.join(self.repo, '.claude/plans/active/NIGHTLANE-night1.md')))
        self.assertEqual(self.run_cli()[0], 2)
        self.assertEqual(self.run_cli('x', '--name', 'a/b')[0], 2)

    def test_unknown_test_command_is_flagged(self):
        os.rmdir(os.path.join(self.repo, 'tests'))
        rc, out, _ = self.run_cli('x')
        self.assertEqual(rc, 0)
        self.assertIn('no test command found', out)

    def test_from_issue_file(self):
        p = os.path.join(self.d, 'issue.json')
        write(p, json.dumps({'number': 9, 'title': 'Export as JSON', 'body': '- [ ] a\n- [ ] b\n', 'url': 'u'}))
        rc, out, _ = self.run_cli('--from-issue', p)
        self.assertEqual(rc, 0)
        goal = os.path.join(self.repo, '.claude/plans/active/NIGHTLANE-issue-9.md')
        g = goalfile.parse_goal(goal)
        self.assertEqual(g['total'], 3)
        self.assertIn('# Export as JSON', read(goal))
        self.assertEqual(self.run_cli('--from-issue', 'nope nope')[0], 2)

    def _agent(self, reply, err=False):
        fake = os.path.join(self.d, 'fake_agent.py')
        write(fake, FAKE_AGENT)
        write(os.path.join(self.d, 'reply'), reply)
        os.environ.update(FAKE_ARGV=os.path.join(self.d, 'argv.json'), FAKE_REPLY=os.path.join(self.d, 'reply'),
                          FAKE_ERR='1' if err else '0')
        return ['--agent', 'claude', '--agent-cmd', f'{shlex.quote(sys.executable)} {shlex.quote(fake)}']

    def test_agent_valid_answer_is_written(self):
        args = self._agent('Here is the plan:\n\n```markdown\n' + GOOD + '```\n')
        rc, out, err = self.run_cli('add --json to export', *args, '--model', 'm1', '--out',
                                    os.path.join(self.d, 'g.md'))
        self.assertEqual(rc, 0, err)
        self.assertEqual(read(os.path.join(self.d, 'g.md')), GOOD)
        self.assertIn('2 units, claude', out)
        argv = json.loads(read(os.path.join(self.d, 'argv.json')))
        self.assertEqual(argv[:4], ['-p', '--output-format', 'json', '--model'])
        self.assertIn('plan', argv)  # read-only permission mode
        self.assertIn('--append-system-prompt', argv)
        self.assertIn('add --json to export', argv[-1])
        self.assertIn('## Units', argv[-1])  # the template is the skeleton the agent follows

    def test_agent_invalid_answer_writes_nothing(self):
        args = self._agent('# Plan\n\n- [ ] Add the flag\n- [ ] Write docs\n')
        target = os.path.join(self.d, 'g.md')
        rc, _, err = self.run_cli('x', *args, '--out', target)
        self.assertEqual(rc, 1)
        self.assertIn('not a usable goal file', err)
        self.assertIn('without an id', err)
        self.assertFalse(os.path.exists(target))

    def test_agent_error_and_missing_binary(self):
        target = os.path.join(self.d, 'g.md')
        rc, _, err = self.run_cli('x', *self._agent(GOOD, err=True), '--out', target)
        self.assertEqual(rc, 1)
        self.assertIn('reported an error', err)
        rc, _, err = self.run_cli('x', '--agent', 'claude', '--agent-cmd', os.path.join(self.d, 'no-such-agent'),
                                  '--out', target)
        self.assertEqual(rc, 1)
        self.assertIn('not found', err)
        self.assertFalse(os.path.exists(target))

    def test_cli_dispatch_and_help(self):
        with mock.patch.object(plan, 'cli', return_value=0) as m:
            self.assertEqual(cli.main(['plan', 'x']), 0)
        m.assert_called_once_with(['x'])
        buf = io.StringIO()
        with mock.patch.object(sys, 'stdout', buf):
            cli.main(['help', 'all'])
        self.assertIn('plan "<idea>"', buf.getvalue())


class Docs(unittest.TestCase):
    def test_documented(self):
        self.assertIn('nightlane plan', read(os.path.join(ROOT, 'docs/reference/cli.md')))
        self.assertIn('nightlane plan', read(os.path.join(ROOT, 'README.md')))


if __name__ == '__main__':
    unittest.main()
