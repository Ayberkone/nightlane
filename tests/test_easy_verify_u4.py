"""Easy-verify U4: `nightlane init --action` writes .github/workflows/nightlane-verify.yml (goal set to the plan
`nightlane verify` would find, fetch-depth 0, run-verify off with a comment), refuses to overwrite it (rc 1), touches
nothing else, and prints the 2 git commands to commit it. The Action takes an empty `goal:` and finds the plan."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, re, shlex, subprocess, sys, unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
from test_verify import Repo, write  # noqa: E402
from nightlane import gha, init  # noqa: E402

WF = os.path.join('.github', 'workflows', 'nightlane-verify.yml')


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def tree(root):
    """Every file under root except .git, relative."""
    out = set()
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x != '.git']
        out |= {os.path.relpath(os.path.join(d, f), root) for f in files}
    return out


class InitAction(Repo):
    def setUp(self):
        super().setUp()
        os.remove(self.goal)  # the base fixture's docs/GOAL.md is not a name `verify` looks for
        self.commit('drop the fixture goal')

    def add(self, rel, text='# plan\n- [ ] a thing\n'):
        write(os.path.join(self.repo, rel), text)
        self.commit(f'add {rel}')

    def run_init(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = init.cli(['--action', self.repo] + list(args))
        return rc, out.getvalue() + err.getvalue()

    def test_writes_the_workflow_with_the_found_plan(self):
        self.add('PLAN.md')
        rc, out = self.run_init()
        self.assertEqual(rc, 0, out)
        t = read(os.path.join(self.repo, WF))
        self.assertIn("goal: 'PLAN.md'", t)
        self.assertIn('fetch-depth: 0', t)
        self.assertIn('uses: actions/checkout@v4', t)
        self.assertRegex(t, r'uses: \S+/nightlane@v3')
        self.assertIn('on: [push, pull_request]', t)
        # run-verify is off: present only as a commented line, with how to turn it on
        self.assertNotRegex(t, r'(?m)^\s+run-verify:')
        self.assertRegex(t, r'(?m)^\s+# run-verify:')
        self.assertRegex(t, r'(?mi)^\s+#.*uncomment')
        for line in t.splitlines():
            self.assertNotIn('\t', line)

    def test_first_line_says_what_it_wrote_and_the_two_git_commands_follow(self):
        self.add('docs/ROADMAP.md')
        rc, out = self.run_init()
        self.assertEqual(rc, 0, out)
        lines = out.splitlines()
        self.assertEqual(lines[0], f'wrote {WF} (it checks docs/ROADMAP.md on every push and pull request)')
        gits = [ln.strip() for ln in lines if ln.strip().startswith('git ')]
        self.assertEqual(gits, [f'git add {WF}', 'git commit -m "Add the nightlane verify workflow"'])
        self.assertIn("goal: 'docs/ROADMAP.md'", read(os.path.join(self.repo, WF)))

    def test_the_printed_git_commands_work(self):
        self.add('PLAN.md')
        rc, out = self.run_init()
        for cmd in [ln.strip() for ln in out.splitlines() if ln.strip().startswith('git ')]:
            r = subprocess.run(shlex.split(cmd), cwd=self.repo, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run(['git', 'log', '-1', '--format=%s', '--name-only'], cwd=self.repo,
                           capture_output=True, text=True)
        self.assertIn(WF, r.stdout)

    def test_touches_nothing_else(self):
        self.add('PLAN.md')
        before = tree(self.repo)
        exclude = os.path.join(self.repo, '.git', 'info', 'exclude')
        ex_before = read(exclude) if os.path.exists(exclude) else None
        rc, out = self.run_init()
        self.assertEqual(rc, 0, out)
        self.assertEqual(tree(self.repo) - before, {WF})
        self.assertEqual(before - tree(self.repo), set())
        self.assertFalse(os.path.exists(os.path.join(self.repo, '.claude')), 'no hooks, no goal file')
        self.assertEqual(read(exclude) if os.path.exists(exclude) else None, ex_before)

    def test_refuses_to_overwrite(self):
        self.add('PLAN.md')
        write(os.path.join(self.repo, WF), 'mine\n')
        rc, out = self.run_init()
        self.assertEqual(rc, 1)
        self.assertEqual(read(os.path.join(self.repo, WF)), 'mine\n')
        self.assertIn(f'{WF} already exists', out.splitlines()[0])
        self.assertIn('nothing changed', out.splitlines()[0])

    def test_no_plan_yet_leaves_goal_empty_for_the_action_to_find(self):
        rc, out = self.run_init()
        self.assertEqual(rc, 0, out)
        t = read(os.path.join(self.repo, WF))
        self.assertIn("goal: ''", t)
        self.assertIn('no plan found yet', out.splitlines()[0])

    def test_dry_run_writes_nothing_and_shows_the_file(self):
        self.add('PLAN.md')
        rc, out = self.run_init('--dry-run')
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(os.path.join(self.repo, WF)))
        self.assertIn("goal: 'PLAN.md'", out)
        self.assertTrue(out.splitlines()[0].startswith('dry run, nothing written'))

    def test_odd_plan_path_is_quoted_safely(self):
        self.add("docs/it's plan.md", "- [ ] x\n")
        rc, out = self.run_init()
        self.assertEqual(rc, 0, out)
        self.assertIn("goal: 'docs/it''s plan.md'", read(os.path.join(self.repo, WF)))

    def test_turkish(self):
        self.add('PLAN.md')
        with unittest.mock.patch.dict(os.environ, {'NIGHTLANE_LANG': 'tr'}):
            rc, out = self.run_init()
        self.assertEqual(rc, 0, out)
        self.assertIn('yazıldı', out.splitlines()[0])


class ActionEmptyGoal(Repo):
    def setUp(self):
        super().setUp()
        self.runner = os.path.join(self.tmp, 'runner')
        os.makedirs(self.runner)

    def run_main(self, **kw):
        e = {'AP_GOAL': '', 'GITHUB_WORKSPACE': self.repo, 'RUNNER_TEMP': self.runner,
             'GITHUB_OUTPUT': os.path.join(self.runner, 'o'), 'GITHUB_STEP_SUMMARY': os.path.join(self.runner, 's')}
        e.update(kw)
        buf = io.StringIO()
        rc = gha.main(e, out=buf)
        return rc, buf.getvalue()

    def test_empty_goal_finds_plan_md(self):
        os.remove(self.goal)
        a = self.commit('plan', {'PLAN.md': '- [ ] Add a --json flag\n'})
        b = self.commit('Add a --json flag', {'x.py': 'x\n'})
        write(os.path.join(self.repo, 'PLAN.md'), '- [x] Add a --json flag\n')
        self.commit('tick')
        rc, log = self.run_main()
        self.assertEqual(rc, 0, log)
        self.assertEqual(log.splitlines()[0], 'checking PLAN.md (found it; set `goal:` in the workflow to choose another)')
        self.assertIn('VERIFIED', log)
        self.assertTrue(a and b)

    def test_empty_goal_and_no_plan_is_an_input_error(self):
        os.remove(self.goal)
        self.commit('drop goal')
        rc, log = self.run_main()
        self.assertEqual(rc, 2)
        self.assertIn('::error title=nightlane verify::', log)
        self.assertIn('no plan found', log)
        self.assertIn('PLAN.md', log)

    def test_several_goal_files_ask_for_one(self):
        os.remove(self.goal)
        for n in ('a', 'b'):
            write(os.path.join(self.repo, '.claude', 'plans', 'active', f'NIGHTLANE-{n}.md'), '- [ ] x\n')
        self.commit('two goals')
        rc, log = self.run_main()
        self.assertEqual(rc, 2)
        self.assertIn('::error title=nightlane verify::', log)
        self.assertIn('set `goal:` to one of them', log)

    def test_given_goal_still_wins(self):
        rc, log = self.run_main(AP_GOAL='docs/GOAL.md')
        self.assertNotIn('found it', log)

    def test_action_yml_goal_is_optional_and_defaults_empty(self):
        t = read(os.path.join(ROOT, 'action.yml'))
        self.assertRegex(t, r"\n  goal:\n(    .*\n)*?    required: false\n")
        self.assertRegex(t, r"\n  goal:\n(    .*\n)*?    default: ''\n")


class Docs(unittest.TestCase):
    def test_quick_start_leads_with_init_action(self):
        t = read(os.path.join(ROOT, 'docs', 'reference', 'github-action.md'))
        qs = t.split('## Quick start', 1)[1]
        first_block = qs.split('```', 2)[1]  # the first code block of the quick start
        self.assertIn('nightlane init --action', first_block)
        self.assertIn('nightlane init --action', read(os.path.join(ROOT, 'docs', 'reference', 'cli.md')))


if __name__ == '__main__':
    unittest.main()
