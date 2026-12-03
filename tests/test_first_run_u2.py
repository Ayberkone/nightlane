"""fix-first-run U2: doctor tells the truth on a first run.

(a) doctor runs the same login check the one-command start stops on (`doctor.c_login`, built on
`preflight.logged_in`; preflight calls it too), so a logged-out claude is a ✗, never "a lane can run".
(b) Before any lane exists, the supervisor/manager/headless/safety/goals/worktrees lines collapse into one
`no lanes yet` line; they come back once a lane's state file exists.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import core, doctor, preflight, supervisor  # noqa: E402

LOGIN_ENV = ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_USE_BEDROCK',
             'CLAUDE_CODE_USE_VERTEX', 'CLAUDE_CONFIG_DIR')
LANE_ONLY = {'supervisor', 'manager', 'headless', 'safety', 'goals', 'worktrees'}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home'); os.makedirs(self.home)
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'repo'); os.makedirs(self.repo)
        subprocess.run(['git', 'init', '-q', '-b', 'main', self.repo], check=True)
        subprocess.run(['git', '-C', self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q',
                        '--allow-empty', '-m', 'init'], check=True)
        envp = mock.patch.dict(os.environ, HOME=self.home, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_NO_NOTIFY='1',
                               NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_AGENT_CMD='claude', NIGHTLANE_LANG='en')
        envp.start(); self.addCleanup(envp.stop)
        for k in set(preflight.LOGIN_ENV) | set(LOGIN_ENV):
            os.environ.pop(k, None)
        sup = os.path.join(self.state, 'supervisor')
        for p in (mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'PID', os.path.join(sup, 'pid')),
                  mock.patch.object(supervisor, 'HEARTBEAT', os.path.join(sup, 'heartbeat.json'))):
            p.start(); self.addCleanup(p.stop)

    @staticmethod
    def which(*have):
        return lambda exe: f'/fake/bin/{exe}' if exe in have else None

    def login(self):
        with open(os.path.join(self.home, '.claude.json'), 'w') as f:
            json.dump({'oauthAccount': {'emailAddress': 'a@b'}}, f)

    def lane(self, name='toy-main'):
        with open(os.path.join(self.state, f'{name}.json'), 'w') as f:
            json.dump({'status': 'running', 'goal': os.path.join(self.repo, 'g.md'), 'deadline': '2099-01-01T00:00:00'},
                      f)


class LoginLine(Base):
    def test_logged_out_claude_is_a_fail_with_the_promised_line(self):
        rs = doctor.diagnose(self.repo, which=self.which('git', 'claude'))
        [r] = [r for r in rs if r['name'] == 'login']
        self.assertEqual(r['status'], doctor.FAIL)
        text = doctor.render(rs)
        self.assertIn('✗ login      claude is installed but not logged in — run: claude', text)
        self.assertNotIn('a lane can run', text)
        self.assertNotIn('all good', text)

    def test_logged_in_is_ok(self):
        self.login()
        r = doctor.c_login(which=self.which('claude'))
        self.assertEqual(r['status'], doctor.OK)

    def test_api_key_counts(self):
        r = doctor.c_login(env=dict(os.environ, ANTHROPIC_API_KEY='x'), which=self.which('claude'))
        self.assertEqual(r['status'], doctor.OK)

    def test_no_line_when_claude_missing_or_other_agent(self):
        self.assertEqual(doctor.c_login(which=self.which()), [])
        with mock.patch.object(doctor, 'agent_words', return_value=['codex']):
            self.assertEqual(doctor.c_login(which=self.which('codex')), [])

    def test_preflight_uses_the_same_check(self):
        with mock.patch.object(doctor, 'c_login', wraps=doctor.c_login) as m:
            r = preflight.check(self.repo, which=self.which('git', 'claude'))
        m.assert_called_once()
        self.assertIn('claude is installed but not logged in — run: claude', r.stop)
        self.assertIn('/login', r.stop)

    def test_no_second_implementation(self):
        with open(os.path.join(ROOT, 'nightlane', 'preflight.py'), encoding='utf-8') as f:
            src = f.read()
        self.assertEqual(src.count('logged_in('), 1, 'only the definition: preflight.check goes through doctor.c_login')


class NoLanesYet(Base):
    def test_first_run_hides_lane_only_lines(self):
        self.login()
        rs = doctor.diagnose(self.repo, which=self.which('git', 'claude'))
        names = [r['name'] for r in rs]
        self.assertFalse(LANE_ONLY & set(names), names)
        [r] = [r for r in rs if r['name'] == 'lanes']
        self.assertIn('no lanes yet', r['detail'])
        self.assertEqual(names[-1], 'lanes')

    def test_lines_come_back_once_a_lane_exists(self):
        self.login()
        self.lane()
        names = {r['name'] for r in doctor.diagnose(self.repo, which=self.which('git', 'claude'))}
        self.assertTrue({'supervisor', 'manager', 'headless', 'safety', 'goals', 'worktrees'} <= names, names)
        self.assertNotIn('lanes', names)


class Verdict(unittest.TestCase):
    def test_lane_can_run_only_without_fails(self):
        warn = doctor.check('notifier', doctor.WARN, 'none')
        fail = doctor.check('login', doctor.FAIL, 'claude is installed but not logged in — run: claude')
        self.assertIn('a lane can run', doctor.render([warn]))
        self.assertNotIn('a lane can run', doctor.render([warn, fail]))


class NewcomerCli(unittest.TestCase):
    """The real CLI in a temp HOME + toy repo on main, with a fake (never started) claude on PATH."""

    def test_doctor_output(self):
        tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, tmp, True)
        home, repo, bindir = (os.path.join(tmp, d) for d in ('home', 'toy', 'bin'))
        for d in (home, repo, bindir):
            os.makedirs(d)
        subprocess.run(['git', 'init', '-q', '-b', 'main', repo], check=True)
        fake = os.path.join(bindir, 'claude')
        with open(fake, 'w') as f:
            f.write('#!/bin/sh\nexit 1\n')
        os.chmod(fake, 0o755)
        env = dict(os.environ, HOME=home, PYTHONPATH=ROOT, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_CONFIG=os.devnull,
                   NIGHTLANE_STATE_DIR=os.path.join(tmp, 'state'), NIGHTLANE_DASHBOARD_DIR=os.path.join(tmp, 'dash'),
                   PATH=bindir + os.pathsep + os.environ.get('PATH', ''), NIGHTLANE_LANG='en')
        for k in set(preflight.LOGIN_ENV) | set(LOGIN_ENV) | {'NIGHTLANE_AGENT_CMD', 'TMUX', 'CMUX_WORKSPACE_ID',
                                                               'HERDR_SESSION', 'NIGHTLANE_LANE'}:
            env.pop(k, None)
        r = subprocess.run([sys.executable, '-m', 'nightlane', 'doctor', repo], capture_output=True, text=True,
                           env=env, cwd=repo, timeout=120)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('✗ login      claude is installed but not logged in — run: claude', r.stdout)
        self.assertIn('no lanes yet', r.stdout)
        self.assertNotIn('supervisor ', r.stdout.replace('(supervisor, ', ''))
        self.assertNotIn('a lane can run', r.stdout)


if __name__ == '__main__':
    unittest.main()
