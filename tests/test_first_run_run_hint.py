"""What the newcomer walk-through found.

- `verify`'s and `reject`'s "next: nightlane run <goal>" hint carries --worktree on a protected branch (main), so the
  copied line starts instead of being refused ("refusing to start a lane on the protected branch 'main'");
- the demo never prints a dashboard path inside the temp folder it removes on exit;
- `run --worktree --dry-run` warns about an uncommitted goal like a real run does (the worktree does not exist yet);
- `plan` reads "add a pytest fixture" as a feature, not a bug fix."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, re, shutil, subprocess, sys, tempfile, unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import demo, plan, run, settle, verify  # noqa: E402
from test_goal_placeholder_refused import FILLED  # noqa: E402

GOAL = """# Toy

Goal: toy.

## Units
- [ ] U1 First
  - verify: true
- [x] U2 Second done: 0000000
  - verify: true
"""


def git(cwd, *args):
    subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True)


class RepoCase(unittest.TestCase):
    def repo(self, branch):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        git(d, 'init', '-q', '-b', branch)
        git(d, '-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '--allow-empty', '-m', 'init')
        g = os.path.join(d, 'GOAL.md')
        with open(g, 'w', encoding='utf-8') as f:
            f.write(GOAL)
        return d, g


class RunHint(RepoCase):
    def test_on_main_the_hint_carries_worktree(self):
        d, _g = self.repo('main')
        self.assertEqual(run.run_hint('GOAL.md', d), 'nightlane run GOAL.md --worktree')

    def test_on_a_work_branch_no_worktree(self):
        d, _g = self.repo('feature')
        self.assertEqual(run.run_hint('GOAL.md', d), 'nightlane run GOAL.md')

    def test_verify_headline_on_main(self):
        d, g = self.repo('main')
        res = {'goal': g, 'repo': d, 'units': [], 'summary': {'ticked': 0, 'open': 2, 'verified': 0, 'claimed': 0}}
        self.assertIn('--worktree', verify.headline(res))
        res['summary'] = {'ticked': 1, 'open': 1, 'verified': 1, 'claimed': 0}
        self.assertIn('--worktree', verify.headline(res))

    def test_verify_headline_without_repo_keeps_the_plain_hint(self):
        res = {'goal': 'GOAL.md', 'units': [], 'summary': {'ticked': 0, 'open': 2, 'verified': 0, 'claimed': 0}}
        self.assertTrue(verify.headline(res).endswith('next: nightlane run GOAL.md'))

    def test_reject_hint_on_main(self):
        d, g = self.repo('main')
        buf = io.StringIO()
        with redirect_stdout(buf):
            settle.reject(g, 'U2', note='redo')
        self.assertIn('--worktree', buf.getvalue())


class DemoDashboardLine(unittest.TestCase):
    def test_removed_demo_prints_no_dead_dashboard_path(self):
        root = tempfile.mkdtemp(prefix='nightlane-demo-')
        self.addCleanup(shutil.rmtree, root, True)
        buf = io.StringIO()
        demo.run(root, out=buf, pace=0, open_dash=False, keep=False)
        line = next(l for l in buf.getvalue().splitlines() if 'Dashboard (offline HTML)' in l)
        self.assertNotIn('index.html', line)
        self.assertIn('nightlane demo --keep', line)

    def test_kept_demo_names_the_page(self):
        root = tempfile.mkdtemp(prefix='nightlane-demo-')
        self.addCleanup(shutil.rmtree, root, True)
        buf = io.StringIO()
        demo.run(root, out=buf, pace=0, open_dash=False, keep=True)
        line = next(l for l in buf.getvalue().splitlines() if 'Dashboard (offline HTML)' in l)
        self.assertTrue(re.search(r'index\.html', line), line)


class WorktreeDryRunWarns(RepoCase):
    def test_untracked_goal_is_said_in_a_worktree_dry_run(self):
        d, _g = self.repo('main')
        with open(os.path.join(d, 'goal.md'), 'w', encoding='utf-8') as f:
            f.write(FILLED)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        env = dict(os.environ, HOME=tmp, PYTHONPATH=ROOT, NIGHTLANE_NO_NOTIFY='1',
                   NIGHTLANE_STATE_DIR=os.path.join(tmp, 'state'), NIGHTLANE_DASHBOARD_DIR=os.path.join(tmp, 'dash'))
        for k in ('NIGHTLANE_PROTECTED_BRANCHES', 'NIGHTLANE_CONFIG', 'NIGHTLANE_BACKEND', 'TMUX', 'CMUX_SURFACE_ID'):
            env.pop(k, None)
        r = subprocess.run([sys.executable, '-m', 'nightlane', 'run', 'goal.md', '--worktree', '--backend', 'headless',
                            '--permission-mode', 'auto', '--dry-run', '--no-baseline'],
                           capture_output=True, text=True, env=env, cwd=d, timeout=_fsutil.scaled(120))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('the goal file is not committed yet', r.stdout)


class BugIdeas(unittest.TestCase):
    def test_fixture_is_not_a_bug_fix(self):
        self.assertIsNone(plan.BUG_RE.search('add a pytest fixture for the db'))

    def test_fix_words_still_are(self):
        for idea in ('fix the parser', 'fixes the crash', 'fixing login', 'the build is broken'):
            self.assertIsNotNone(plan.BUG_RE.search(idea), idea)


if __name__ == '__main__':
    unittest.main()
