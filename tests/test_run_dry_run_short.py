"""`run --dry-run` reads in 5 lines.

A newcomer's dry run printed the full typed shell line (a screen of quoted prompt), a worktree line, a hooks line and
"This tab would become the manager…" on a first run with nothing else going on. Now, after the "dry run: nothing
started" line and any warnings, it prints five lines: lane, branch, deadline, mode, backend (+ what it would do). The
full command (and the worktree/hooks detail lines) come back with --verbose. The manager line is printed only when
another lane of this repo is live or a manager tab is registered.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, stat, subprocess, sys, tempfile, unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
GOAL = """# Fix the parser

Goal: the parser test passes.

Verify-all: `true`

## Units

- [ ] U1 Reproduce the bug with a failing test
  - verify: `true`
"""
LABELS = ('lane:', 'branch:', 'deadline:', 'mode:', 'backend:')
# the fake cmux's `tree` lists only this tab (HERE): a registered manager tab GONE is gone
FAKE_CMUX = ('#!/bin/sh\nif [ "$1" = tree ]; then echo \'{"windows": [{"workspaces": [{"surfaces": [{"id": "HERE"}]}]}]}\'; '
             'fi\nexit 0\n')


def git(cwd, *args):
    subprocess.run(['git', '-C', cwd, '-c', 'user.name=t', '-c', 'user.email=t@t', *args], check=True,
                   capture_output=True, text=True)


class DryRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.proj = os.path.join(self.tmp, 'toy')
        os.makedirs(self.proj)
        git(self.proj, 'init', '-q', '-b', 'main')
        self.goal_rel = 'NIGHTLANE-fix.md'
        with open(os.path.join(self.proj, self.goal_rel), 'w') as f:
            f.write(GOAL)
        git(self.proj, 'add', '.')
        git(self.proj, 'commit', '-q', '-m', 'goal')
        home = os.path.join(self.tmp, 'home')
        os.makedirs(home)
        self.state = os.path.join(self.tmp, 'state')
        fake = os.path.join(self.tmp, 'cmux')
        with open(fake, 'w') as f:
            f.write(FAKE_CMUX)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        self.env = dict(os.environ, HOME=home, PYTHONPATH=ROOT, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_LANG='en',
                        NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_DASHBOARD_DIR=os.path.join(self.tmp, 'dash'),
                        NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_SUP_NO_DAEMON='1', CMUX_BUNDLED_CLI_PATH=fake)
        for k in ('NIGHTLANE_GOAL_DIR', 'NIGHTLANE_PROTECTED_BRANCHES', 'TMUX', 'TMUX_PANE', 'HERDR_ENV',
                  'HERDR_PANE_ID', 'CMUX_WORKSPACE_ID', 'CMUX_SURFACE_ID', 'CMUX_SOCKET_PATH', 'NIGHTLANE_BACKEND',
                  'NIGHTLANE_LANE', 'NIGHTLANE_AGENT_CMD'):
            self.env.pop(k, None)

    def nl(self, *args, env=None):
        r = subprocess.run([sys.executable, '-m', 'nightlane', 'run', self.goal_rel, '--dry-run', *args],
                           capture_output=True, text=True, env=env or self.env, cwd=self.proj,
                           timeout=_fsutil.scaled(120))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def summary(self, out):
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith('dry run: nothing started'), out)
        i = next(n for n, line in enumerate(lines) if line.startswith('lane:'))
        return lines[i:i + 5]

    def test_headless_reads_in_five_lines(self):
        out = self.nl('--worktree', '--backend', 'headless', '--for', '8h', '--permission-mode', 'auto')
        five = self.summary(out)
        self.assertEqual(tuple(line.split()[0] for line in five), LABELS, out)
        self.assertIn('nightlane/fix', five[1])
        self.assertIn('new worktree', five[1])
        self.assertIn('8h', five[2])
        self.assertIn('auto', five[3])
        self.assertIn('headless', five[4])
        self.assertIn('start a detached runner', five[4])
        lines = out.splitlines()
        self.assertEqual(len(lines), 6, out)  # the first line + five, nothing else on a quiet first run
        self.assertNotIn('command:', out)
        self.assertNotIn('worktree:', out)

    def test_verbose_brings_the_full_command_back(self):
        out = self.nl('--worktree', '--backend', 'headless', '--permission-mode', 'auto', '--verbose')
        self.assertEqual(tuple(line.split()[0] for line in self.summary(out)), LABELS)
        self.assertIn('command: ', out)
        self.assertIn('worktree: ', out)

    def test_tab_backend_names_the_tab_and_hides_the_typed_line(self):
        out = self.nl('--allow-protected', '--backend', 'cmux', '--until', '07:30', '--permission-mode', 'auto')
        five = self.summary(out)
        self.assertEqual(tuple(line.split()[0] for line in five), LABELS, out)
        self.assertIn('main', five[1])
        self.assertIn('07:30', five[2])
        self.assertIn('cmux', five[4])
        self.assertIn('tab', five[4])
        self.assertNotIn('typed:', out)
        self.assertNotIn('command:', out)
        out = self.nl('--allow-protected', '--backend', 'cmux', '--permission-mode', 'auto', '--verbose')
        self.assertIn('typed:', out)
        self.assertIn('command: cd ', out)

    def test_no_mode_says_none_under_its_warning(self):
        out = self.nl('--worktree', '--backend', 'headless')
        self.assertIn('warning: no --permission-mode', out)
        five = self.summary(out)
        self.assertIn('none', five[3])
        self.assertIn('08:00', five[2])  # the default deadline

    def test_no_manager_line_on_a_quiet_first_run(self):
        env = dict(self.env, CMUX_SURFACE_ID='HERE')
        out = self.nl('--worktree', '--backend', 'headless', '--permission-mode', 'auto', env=env)
        self.assertNotIn('manager', out)

    def test_manager_line_when_another_lane_of_this_repo_is_live(self):
        other = os.path.join(self.tmp, 'toy-other')
        git(self.proj, 'worktree', 'add', '-q', '-b', 'nightlane/other', other)
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, 'OTHER.json'), 'w') as f:
            json.dump({'status': 'running', 'cycle': 2, 'cwd': other,
                       'goal': os.path.join(other, 'NIGHTLANE-other.md')}, f)
        env = dict(self.env, CMUX_SURFACE_ID='HERE')
        out = self.nl('--worktree', '--backend', 'headless', '--permission-mode', 'auto', env=env)
        self.assertIn('This tab would become the manager', out)

    def test_manager_line_when_a_manager_is_registered(self):
        os.makedirs(os.path.join(self.state, 'supervisor'), exist_ok=True)
        with open(os.path.join(self.state, 'supervisor', 'queue.json'), 'w') as f:
            json.dump({'manager_surface': 'GONE'}, f)  # the fake cmux lists no tabs: that manager is gone
        env = dict(self.env, CMUX_SURFACE_ID='HERE')
        out = self.nl('--worktree', '--backend', 'headless', '--permission-mode', 'auto', env=env)
        self.assertIn('This tab would become the manager', out)


if __name__ == '__main__':
    unittest.main()
