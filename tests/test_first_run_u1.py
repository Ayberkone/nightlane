"""fix-first-run U1: the guided path works on `main`.

A newcomer on `main` ran `init`, copied its printed next command and got "refusing to start a lane on the protected
branch". The printed command (init, plan, README) now carries --worktree on a protected branch, and plan's goal names
the branch the worktree will use (`nightlane/<slug>`), never the protected branch `run` refuses.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, re, shlex, shutil, subprocess, sys, tempfile, unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import run  # noqa: E402


def git(cwd, *args):
    subprocess.run(['git', '-C', cwd, *args], check=True, capture_output=True, text=True)


class GuidedPathOnMain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.proj = os.path.join(self.tmp, 'toy')
        os.makedirs(self.proj)
        git(self.proj, 'init', '-q', '-b', 'main')
        git(self.proj, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'init')
        home = os.path.join(self.tmp, 'home')
        os.makedirs(home)
        self.env = dict(os.environ, HOME=home, PYTHONPATH=ROOT, NIGHTLANE_NO_NOTIFY='1',
                        NIGHTLANE_STATE_DIR=os.path.join(self.tmp, 'state'),
                        NIGHTLANE_DASHBOARD_DIR=os.path.join(self.tmp, 'dash'))
        for k in ('NIGHTLANE_GOAL_DIR', 'NIGHTLANE_PROTECTED_BRANCHES', 'NIGHTLANE_CONFIG', 'TMUX', 'HERDR_SESSION',
                  'CMUX_WORKSPACE_ID', 'CMUX_SOCKET_PATH'):
            self.env.pop(k, None)

    def nl(self, *args):
        return subprocess.run([sys.executable, '-m', 'nightlane', *args], capture_output=True, text=True,
                              env=self.env, cwd=self.proj, timeout=120)

    def printed_run(self, text):
        line = next((ln.strip() for ln in text.splitlines() if re.match(r'\s*(\d\.\s+)?nightlane run ', ln)), None)
        self.assertIsNotNone(line, text)
        return shlex.split(re.sub(r'^\d\.\s+', '', line))[2:]  # drop "nightlane run"

    def test_init_next_command_dry_runs_on_main(self):
        r = self.nl('init')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        args = self.printed_run(r.stdout)
        self.assertIn('--worktree', args)
        self.fill_in(os.path.join(self.proj, args[0]))  # step 1 init prints (U3 refuses an untouched template)
        d = self.nl('run', *args, '--dry-run', '--backend', 'headless')
        self.assertNotIn('refusing to start a lane on the protected branch', d.stdout + d.stderr)
        self.assertEqual(d.returncode, 0, d.stdout + d.stderr)

    @staticmethod
    def fill_in(goal):
        with open(goal) as f:
            text = f.read()
        text = re.sub(r'(?s)## Units.*?(?=<!--)', '## Units\n\n- [ ] U1 Fix the parser\n  - verify: run Verify-all\n\n',
                      text.replace('# <Goal title>', '# Fix the parser')
                      .replace('<one paragraph — what "done" means and who checks it>', 'the parser test passes'))
        with open(goal, 'w') as f:
            f.write(text)

    def test_plan_next_command_and_branch_on_main(self):
        r = self.nl('plan', 'fix the failing test in parser')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        args = self.printed_run(r.stdout)
        self.assertIn('--worktree', args)
        with open(os.path.join(self.proj, args[0])) as f:
            goal = f.read()
        self.assertNotIn('branch `main`', goal)
        self.assertRegex(goal, r'on branch `nightlane/[a-z0-9._-]+`')
        d = self.nl('run', *args, '--dry-run', '--backend', 'headless')
        self.assertNotIn('refusing to start a lane on the protected branch', d.stdout + d.stderr)

    def test_off_main_no_worktree_needed(self):
        git(self.proj, 'switch', '-q', '-c', 'feature')
        self.assertEqual(run.start_command('g.md', self.proj), 'nightlane run g.md --for 8h --permission-mode auto')
        git(self.proj, 'switch', '-q', 'main')
        self.assertEqual(run.start_command('g.md', self.proj),
                         'nightlane run g.md --worktree --for 8h --permission-mode auto')


class ReadmeByHand(unittest.TestCase):
    def test_readme_run_line_uses_worktree(self):
        with open(os.path.join(ROOT, 'README.md')) as f:
            text = f.read()
        lines = [ln for ln in text.splitlines() if ln.startswith('nightlane run .claude/plans/active/')]
        self.assertTrue(lines)
        for ln in lines:
            self.assertIn('--worktree', ln)


if __name__ == '__main__':
    unittest.main()
