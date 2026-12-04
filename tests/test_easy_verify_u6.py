"""Easy-verify U6 (check): a stranger's first minute, run the way a newcomer runs it: a new process, an empty temp
HOME, `NIGHTLANE_CONFIG=/dev/null`, a fresh repo with a plain PLAN.md (no `U<n>` ids, no `done:`). It pins the
Goal's repro (no argument finds PLAN.md, 1 tick proven by its commit subject, 1 claimed, a next step without `U<n>`),
`nightlane init --action` and the Action with an empty `goal:`, and that `verify --session` is gone (owner, 4 Dec).
Every first line is one sentence a newcomer can act on. By default the package runs from this checkout; set
NIGHTLANE_TEST_U6_PYTHON to a fresh venv's python with the built wheel installed to run the same walk from the wheel."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(HERE, '..'))
WHEEL_PY = os.environ.get('NIGHTLANE_TEST_U6_PYTHON', '')

PLAN = '# Plan\n\n- [x] Add a --json flag\n- [x] Write the docs page\n'
NEXT = ('next: check "Write the docs page", then nightlane accept PLAN.md "Write the docs page" --sha <sha>, '
        'or nightlane reject PLAN.md "Write the docs page"')


class StrangerWalk(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='nl-u6-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home')
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.home)
        os.makedirs(self.repo)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(('NIGHTLANE_', 'GIT_', 'AP_', 'GITHUB_', 'PYTHON'))}
        self.env.update(HOME=self.home, NIGHTLANE_CONFIG='/dev/null', LANG='C', LC_ALL='C',
                        GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
        if WHEEL_PY:
            self.py = [WHEEL_PY, '-I']
        else:
            self.py = [sys.executable]
            self.env['PYTHONPATH'] = SRC
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.email', 'someone@example.com')
        self.git('config', 'user.name', 'Someone')
        with open(os.path.join(self.repo, 'PLAN.md'), 'w', encoding='utf-8') as f:
            f.write(PLAN)
        self.git('add', 'PLAN.md')
        self.git('commit', '-qm', 'Add the plan')
        with open(os.path.join(self.repo, 'cli.py'), 'w', encoding='utf-8') as f:
            f.write('# --json\n')
        self.git('add', 'cli.py')
        self.git('commit', '-qm', 'Add a --json flag')
        self.sha = self.git('rev-parse', '--short=7', 'HEAD').strip()

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.repo, env=self.env, check=True,
                              capture_output=True, text=True).stdout

    def run_nl(self, *args, cwd=None, env=None, module='nightlane'):
        p = subprocess.run([*self.py, '-m', module, *args], cwd=cwd or self.repo, env=env or self.env,
                           capture_output=True, text=True, timeout=120)
        return p.returncode, p.stdout, p.stderr

    def assert_first_line(self, line):
        """One sentence a newcomer understands: one line, no unit-id jargon, no traceback, not a wall of text."""
        self.assertTrue(line.strip(), 'the first line is empty')
        self.assertNotIn('U<n>', line)
        self.assertNotIn('Traceback', line)
        self.assertLessEqual(len(line), 200, line)

    def tearDown(self):
        # nothing of the walk lands in the stranger's home: no ~/.nightlane*, no ~/.claude* (Apple's python3 may
        # leave its own ~/Library cache; that is not nightlane's)
        self.assertEqual([n for n in os.listdir(self.home) if n.startswith(('.nightlane', '.claude'))], [])

    def test_verify_with_no_argument_finds_the_plan_and_proves_one_tick_by_its_subject(self):
        rc, out, err = self.run_nl('verify')
        lines = out.splitlines()
        self.assertEqual(rc, 1, out + err)  # one tick is only claimed
        self.assertEqual(lines[0], 'checking PLAN.md (found it; pass a file to choose another)')
        self.assertEqual(lines[1], '✗ 1/2 ticks proven by git, 1 only claimed — ' + NEXT)
        self.assert_first_line(lines[0])
        self.assertNotIn('U<n>', out)
        self.assertIn(f'✓ VERIFIED Add a --json flag  {self.sha} Add a --json flag  (matched by commit subject)', out)
        self.assertIn('✗ CLAIMED  Write the docs page', out)
        self.assertIn('To prove a tick: put its commit on the line (done: <sha>) or commit with the item\'s text '
                      'as the subject.', out)
        self.assertEqual(lines[-1], '1/2 ticks proven by git, 1 only claimed; 0 units still open')
        self.assertEqual(err, '')

    def test_json_says_how_each_tick_was_matched(self):
        rc, out, err = self.run_nl('verify', '--json')
        self.assertEqual(rc, 1)
        self.assertEqual(err.splitlines()[0], 'checking PLAN.md (found it; pass a file to choose another)')
        rows = {u['title'] if 'title' in u else u.get('text'): u for u in json.loads(out)['units']}
        matches = sorted(str(u.get('match')) for u in rows.values())
        self.assertEqual(matches, ['None', 'text'])

    def test_no_plan_is_one_line_naming_what_it_looked_for(self):
        empty = os.path.join(self.tmp, 'empty')
        os.makedirs(empty)
        rc, out, err = self.run_nl('verify', cwd=empty)
        self.assertEqual(rc, 2)
        self.assertEqual(out, '')
        self.assertEqual(len(err.splitlines()), 1, err)
        self.assertIn('no plan found', err)
        self.assertIn('PLAN.md', err)
        self.assertTrue(err.rstrip().endswith('run nightlane verify <file.md>'), err)

    def test_init_action_then_the_action_with_an_empty_goal(self):
        rc, out, err = self.run_nl('init', '--action')
        self.assertEqual(rc, 0, out + err)
        lines = out.splitlines()
        self.assertEqual(lines[0], 'wrote .github/workflows/nightlane-verify.yml (it checks PLAN.md on every push '
                                   'and pull request)')
        self.assert_first_line(lines[0])
        self.assertIn('  git add .github/workflows/nightlane-verify.yml', lines)
        self.assertIn('  git commit -m "Add the nightlane verify workflow"', lines)
        wf_path = os.path.join(self.repo, '.github', 'workflows', 'nightlane-verify.yml')
        with open(wf_path, encoding='utf-8') as f:
            wf = f.read()
        self.assertIn("goal: 'PLAN.md'", wf)
        self.assertIn('fetch-depth: 0', wf)
        self.assertIn('# run-verify:', wf)  # off, with a line to uncomment
        self.assertEqual(sorted(os.listdir(self.repo)), ['.git', '.github', 'PLAN.md', 'cli.py'])  # nothing else
        rc2, out2, _ = self.run_nl('init', '--action')
        self.assertEqual(rc2, 1)
        self.assertIn('already exists; nothing changed', out2)

        env = dict(self.env, GITHUB_WORKSPACE=self.repo, AP_GOAL='')
        rc3, out3, err3 = self.run_nl(env=env, module='nightlane.gha')
        lines3 = out3.splitlines()
        self.assertEqual(rc3, 1, out3 + err3)  # fail-on-claimed is on by default
        self.assertEqual(lines3[0], 'checking PLAN.md (found it; set `goal:` in the workflow to choose another)')
        self.assert_first_line(lines3[0])
        self.assertEqual(lines3[1], '✗ 1/2 ticks proven by git, 1 only claimed — ' + NEXT)
        self.assertIn('::warning file=PLAN.md,title=CLAIMED Write the docs page::', out3)

    def test_session_is_gone(self):
        # Removed before 3.2.0: no Claude Code transcript on a real machine carried the todo list it read (s8).
        rc, out, err = self.run_nl('verify', '--session')
        self.assertEqual(rc, 2, out + err)
        self.assertIn("unknown option '--session'", err)


if __name__ == '__main__':
    unittest.main()
