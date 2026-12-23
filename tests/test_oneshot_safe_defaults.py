"""`nightlane "<task>"` starts with safe defaults. Its own worktree on branch nightlane/<slug> off the
current branch, --permission-mode auto, never pushes, until done but at most 10h (--for / --until override), the
backend of the terminal you are in else headless, the supervisor ensured. It shows ~10 lines and starts on Enter;
--yes skips the question; no terminal and no --yes → refuse with the line to use; --dry-run prints the plan and the
exact `run`. Temp repos, a fake HOME and state dir, the fake agent; never a real claude."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, shutil, subprocess, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import oneshot, preflight  # noqa: E402

FAKE_AGENT = f'"{sys.executable}" -m nightlane.demo_agent'
TASK = 'add a greet function'


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', *args], check=True,
                          capture_output=True, text=True).stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home')
        os.makedirs(self.home)
        self.state = os.path.join(self.tmp, 'state')
        self.env = {'HOME': self.home, 'NIGHTLANE_STATE_DIR': self.state,
                    'NIGHTLANE_DASHBOARD_DIR': os.path.join(self.tmp, 'dash'), 'NIGHTLANE_CONFIG': os.devnull,
                    'NIGHTLANE_AGENT_CMD': FAKE_AGENT, 'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_SUP_NO_DAEMON': '1',
                    'NIGHTLANE_NO_CAFFEINATE': '1', 'NIGHTLANE_DEMO_PACE': '0', 'NIGHTLANE_BACKEND': 'headless',
                    'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
                    'GIT_COMMITTER_EMAIL': 't@t',
                    # the fake agent runs `python -m nightlane.demo_agent` in the temp repo: it must import this
                    # checkout, not depend on a lane's PYTHONPATH (30 Nov: green in the lane, red from a plain shell)
                    'PYTHONPATH': os.pathsep.join(p for p in (os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                                             os.environ.get('PYTHONPATH')) if p)}
        p = mock.patch.dict(os.environ, self.env)
        p.start()
        self.addCleanup(p.stop)
        for k in preflight.LOGIN_ENV + ('CLAUDE_CONFIG_DIR', 'CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_ENV'):
            os.environ.pop(k, None)
        p2 = mock.patch('nightlane.core.STATE_DIR', self.state)
        p2.start()
        self.addCleanup(p2.stop)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(os.path.join(self.repo, 'tests'))
        with open(os.path.join(self.repo, 'app.py'), 'w') as f:
            f.write('x = 1\n')
        with open(os.path.join(self.repo, 'tests', 'test_app.py'), 'w') as f:
            f.write('import unittest\n')
        git(self.repo, 'init', '-q', '-b', 'work')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'init')

    def run_cli(self, argv, tty=False, answer=''):
        asked = []

        def ask(prompt):
            asked.append(prompt)
            if isinstance(answer, BaseException):
                raise answer
            return answer

        out, err = io.StringIO(), io.StringIO()
        old = os.getcwd()
        os.chdir(self.repo)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                rc = oneshot.cli(argv, ask=ask, tty=tty)
        finally:
            os.chdir(old)
        return rc, out.getvalue(), err.getvalue(), asked

    def branches(self):
        return git(self.repo, 'branch', '--format=%(refname:short)').split()


class Defaults(Base):
    def test_run_argv_has_the_safe_defaults(self):
        with mock.patch('nightlane.run.cli', return_value=0) as run, \
                mock.patch('nightlane.supervisor.ensure', return_value=0) as sup:
            rc, out, err, asked = self.run_cli([TASK, '--yes'])
        self.assertEqual(rc, 0, err)
        self.assertEqual(asked, [])  # --yes: no question
        argv = run.call_args[0][0]
        goal = argv[0]
        self.assertTrue(goal.endswith('NIGHTLANE-greet-function.md'), goal)
        for pair in (['--worktree'], ['--branch', 'nightlane/greet-function'], ['--for', '10h'],
                     ['--permission-mode', 'auto'], ['--cwd', self.repo]):
            self.assertTrue(any(argv[i:i + len(pair)] == pair for i in range(len(argv))), (pair, argv))
        # headless comes from config here: run picks it itself (a `--backend` it is given reads as typed)
        self.assertNotIn('--backend', argv)
        self.assertIn('how:        headless', out)
        self.assertNotIn('--allow-push', argv)
        sup.assert_called_once()

    def test_the_goal_is_written_and_committed_on_the_lane_branch_off_the_current_branch(self):
        with mock.patch('nightlane.run.cli', return_value=0) as run, mock.patch('nightlane.supervisor.ensure'):
            rc, out, err, _ = self.run_cli([TASK, '--yes'])
        self.assertEqual(rc, 0, err)
        goal = run.call_args[0][0][0]
        wt = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(goal))))
        self.assertTrue(os.path.isfile(goal))
        self.assertTrue(os.path.isfile(goal[:-3] + '-PROGRESS.md'))
        self.assertEqual(git(wt, 'rev-parse', '--abbrev-ref', 'HEAD'), 'nightlane/greet-function')
        # This temp repo is not nightlane's own, so the goal files stay out of git: no `goal:` commit, the
        # lane's start is refs/nightlane/start/<branch> at the current branch
        self.assertEqual(git(wt, 'rev-parse', 'HEAD'), git(self.repo, 'rev-parse', 'work'))
        self.assertEqual(git(wt, 'rev-parse', 'refs/nightlane/start/nightlane/greet-function'),
                         git(self.repo, 'rev-parse', 'work'))
        # the hooks preflight wired are copied in (like `run --worktree` always did) as the local settings file,
        # which preflight keeps out of git (.git/info/exclude), so the lane's checkout is clean
        self.assertTrue(os.path.isfile(os.path.join(wt, '.claude', 'settings.local.json')))
        self.assertEqual(git(wt, 'status', '--porcelain'), '')
        # the user's own checkout is untouched
        self.assertFalse(os.path.exists(os.path.join(self.repo, '.claude', 'plans')))
        self.assertEqual(git(self.repo, 'rev-parse', '--abbrev-ref', 'HEAD'), 'work')

    def test_for_and_until_override_the_cap(self):
        with mock.patch('nightlane.run.cli', return_value=0) as run, mock.patch('nightlane.supervisor.ensure'):
            self.run_cli([TASK, '--yes', '--for', '6h'])
            argv = run.call_args[0][0]
            self.assertIn('6h', argv)
            self.assertNotIn('10h', argv)
        with mock.patch('nightlane.run.cli', return_value=0) as run, mock.patch('nightlane.supervisor.ensure'):
            self.run_cli(['fix the login bug', '--yes', '--until', '07:30'])
            argv = run.call_args[0][0]
            self.assertEqual(argv[argv.index('--until') + 1], '07:30')
            self.assertNotIn('--for', argv)

    def test_a_bad_duration_stops_before_anything_is_written(self):
        with mock.patch('nightlane.run.cli') as run:
            rc, out, err, _ = self.run_cli([TASK, '--yes', '--for', 'soon'])
        self.assertEqual(rc, 2)
        run.assert_not_called()
        self.assertIn('--for', err)
        self.assertEqual(self.branches(), ['work'])

    def test_an_existing_lane_branch_gets_a_new_name(self):
        git(self.repo, 'branch', 'nightlane/greet-function')
        with mock.patch('nightlane.run.cli', return_value=0) as run, mock.patch('nightlane.supervisor.ensure'):
            rc, out, err, _ = self.run_cli([TASK, '--yes'])
        self.assertEqual(rc, 0, err)
        argv = run.call_args[0][0]
        self.assertEqual(argv[argv.index('--branch') + 1], 'nightlane/greet-function-2')

    def test_the_backend_is_the_terminal_you_are_in(self):
        os.environ.pop('NIGHTLANE_BACKEND')
        os.environ.update({'TMUX': '/tmp/x,1,0', 'TMUX_PANE': '%1'})
        with mock.patch('nightlane.run.cli', return_value=0) as run, mock.patch('nightlane.supervisor.ensure'):
            rc, out, err, asked = self.run_cli([TASK, '--yes'])
        argv = run.call_args[0][0]
        self.assertNotIn('--backend', argv)  # run picks the terminal's backend itself
        self.assertIn('how:        tmux', out)


class Confirm(Base):
    def test_shows_about_ten_lines_and_starts_on_enter(self):
        with mock.patch('nightlane.run.cli', return_value=0) as run, mock.patch('nightlane.supervisor.ensure'):
            rc, out, err, asked = self.run_cli([TASK], tty=True, answer='')
        self.assertEqual(rc, 0, err)
        run.assert_called_once()
        self.assertEqual(len(asked), 1)
        self.assertIn('Enter', asked[0])
        lines = out.strip().splitlines()
        self.assertLessEqual(len(lines), 14, out)
        self.assertIn(TASK, out)
        self.assertIn('U1', out)
        self.assertIn('verify:', out)
        self.assertIn('Verify-all', out)
        self.assertIn('10h', out)
        self.assertIn('nightlane report', out)
        self.assertIn('nightlane/greet-function', out)

    def test_ctrl_c_or_end_of_input_starts_nothing(self):
        for ans in (KeyboardInterrupt(), EOFError(), 'n'):
            with mock.patch('nightlane.run.cli') as run:
                rc, out, err, _ = self.run_cli([TASK], tty=True, answer=ans)
            self.assertEqual(rc, 1, ans)
            run.assert_not_called()
            self.assertIn('not started', err)
        self.assertEqual(self.branches(), ['work'])

    def test_no_terminal_and_no_yes_refuses_with_the_line_to_use(self):
        with mock.patch('nightlane.run.cli') as run:
            rc, out, err, asked = self.run_cli([TASK], tty=False)
        self.assertEqual(rc, 2)
        run.assert_not_called()
        self.assertEqual(asked, [])
        self.assertIn('nightlane: not started: no terminal', err)
        self.assertIn(f"nightlane '{TASK}' --yes", err)
        self.assertEqual(self.branches(), ['work'])


class DryRun(Base):
    def test_prints_the_plan_and_the_exact_run_and_writes_nothing(self):
        with mock.patch('nightlane.run.cli') as run, mock.patch('nightlane.supervisor.ensure') as sup:
            rc, out, err, asked = self.run_cli([TASK, '--dry-run'])
        self.assertEqual(rc, 0, err)
        run.assert_not_called()
        sup.assert_not_called()
        self.assertEqual(asked, [])
        self.assertIn('## Units', out)
        self.assertIn('would run: nightlane run ', out)
        self.assertIn('--worktree --branch nightlane/greet-function', out)
        self.assertIn('--for 10h --permission-mode auto --cwd ', out)  # a config pick is not typed
        self.assertEqual(self.branches(), ['work'])
        self.assertFalse(os.path.exists(self.state) and os.listdir(self.state))


class EndToEnd(Base):
    def test_one_command_writes_the_lane_and_starts_the_runner(self):
        """Real `run` + the detached headless runner with the fake agent: zero prompts after --yes."""
        rc, out, err, asked = self.run_cli([TASK, '--yes', '--for', '15m'])
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(asked, [])
        self.assertIn('headless lane', out + err)
        from nightlane import core, headless
        import signal, time
        st, lane = None, None
        for _ in range(300):  # the detached runner writes its lane file right after it starts (bounded wait)
            lanes = [f[:-5] for f in os.listdir(self.state) if f.startswith(headless.PREFIX) and f.endswith('.json')
                     and '.' not in f[:-5]]  # the lane's state, not its .checks.json / .baseline.json
            st = core.load(lanes[0]) if lanes else None
            if st and st.get('runner_pid'):
                lane = lanes[0]
                break
            time.sleep(0.1)
        self.assertTrue(lane, os.listdir(self.state))
        try:
            os.killpg(st['runner_pid'], signal.SIGKILL)  # the lane itself is not under test here
        except OSError:
            pass
        self.assertTrue(st['goal'].endswith('NIGHTLANE-greet-function.md'), st['goal'])
        self.assertIn(os.path.join('worktrees', 'repo-greet-function'), st['goal'])
        with open(st['goal']) as f:
            self.assertIn('on branch `nightlane/greet-function`', f.read())

if __name__ == '__main__':
    unittest.main()
