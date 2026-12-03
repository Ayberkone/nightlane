"""wave6-oneshot U2: the preflight of `nightlane "<task>"` stops early on what it can't fix (no git repo, no agent,
claude not logged in) with one fix line, fixes the rest on the way (hooks, allow rules, ~/.local/bin not on PATH)
and says that uncommitted changes are not in the lane. Temp repos, a fake HOME, never the real settings."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shutil, subprocess, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import init, oneshot, preflight  # noqa: E402

FAKE_AGENT = f'"{sys.executable}" -m nightlane.demo_agent'


def git(repo, *args):
    subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', *args], check=True,
                   capture_output=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home')
        os.makedirs(self.home)
        self.env = {'HOME': self.home, 'NIGHTLANE_STATE_DIR': os.path.join(self.tmp, 'state'),
                    'NIGHTLANE_DASHBOARD_DIR': os.path.join(self.tmp, 'dash'), 'NIGHTLANE_CONFIG': os.devnull,
                    'NIGHTLANE_AGENT_CMD': FAKE_AGENT, 'NIGHTLANE_NO_NOTIFY': '1'}
        for k in preflight.LOGIN_ENV + ('CLAUDE_CONFIG_DIR', 'NIGHTLANE_BACKEND'):
            self.env[k] = ''
        p = mock.patch.dict(os.environ, self.env)
        p.start()
        self.addCleanup(p.stop)
        for k in preflight.LOGIN_ENV + ('CLAUDE_CONFIG_DIR', 'NIGHTLANE_BACKEND'):
            os.environ.pop(k, None)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q')
        with open(os.path.join(self.repo, 'app.py'), 'w') as f:
            f.write('x = 1\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'init')
        self.which = lambda name: shutil.which(name) if name in ('git', sys.executable) else None

    def settings(self):
        with open(os.path.join(self.repo, '.claude', 'settings.local.json')) as f:  # W59
            return json.load(f)


class Stops(Base):
    def test_not_a_git_repo(self):
        plain = os.path.join(self.tmp, 'plain')
        os.makedirs(plain)
        r = preflight.check(plain, which=self.which)
        self.assertFalse(r.ok)
        self.assertIn('not a git repository', r.stop)
        self.assertIn('fix:', r.stop)
        self.assertFalse(os.path.exists(os.path.join(plain, '.claude')))

    def test_repo_without_a_commit(self):
        empty = os.path.join(self.tmp, 'empty')
        os.makedirs(empty)
        git(empty, 'init', '-q')
        r = preflight.check(empty, which=self.which)
        self.assertIn('no commit yet', r.stop)

    def test_no_agent_cli(self):
        os.environ['NIGHTLANE_AGENT_CMD'] = 'claude'
        r = preflight.check(self.repo, which=self.which)  # no claude on this fake PATH
        self.assertFalse(r.ok)
        self.assertIn('claude not found', r.stop)
        self.assertIn('fix: install Claude Code', r.stop)
        self.assertFalse(os.path.exists(os.path.join(self.repo, '.claude')))

    def test_claude_not_logged_in(self):
        os.environ['NIGHTLANE_AGENT_CMD'] = 'claude'
        which = lambda n: '/usr/bin/claude' if n == 'claude' else self.which(n)  # noqa: E731
        r = preflight.check(self.repo, which=which)
        self.assertIn('claude is installed but not logged in', r.stop)  # fix-first-run U2: doctor's line
        self.assertIn('/login', r.stop)
        self.assertFalse(os.path.exists(os.path.join(self.repo, '.claude')))

    def test_bad_settings_json_stops_and_is_kept(self):
        os.makedirs(os.path.join(self.repo, '.claude'))
        path = os.path.join(self.repo, '.claude', 'settings.json')
        with open(path, 'w') as f:
            f.write('{"hooks": ')
        r = preflight.check(self.repo, which=self.which)
        self.assertIn('unreadable settings', r.stop)
        with open(path) as f:
            self.assertEqual(f.read(), '{"hooks": ')


class LoggedIn(Base):
    def test_env_key(self):
        self.assertFalse(preflight.logged_in(os.environ))
        self.assertTrue(preflight.logged_in(dict(os.environ, ANTHROPIC_API_KEY='x')))

    def test_oauth_account_in_claude_json(self):
        with open(os.path.join(self.home, '.claude.json'), 'w') as f:
            json.dump({'oauthAccount': {'emailAddress': 'a@b'}}, f)
        self.assertTrue(preflight.logged_in(os.environ))

    def test_credentials_file(self):
        os.makedirs(os.path.join(self.home, '.claude'))
        open(os.path.join(self.home, '.claude', '.credentials.json'), 'w').close()
        self.assertTrue(preflight.logged_in(os.environ))

    def test_other_agent_needs_no_claude_login(self):
        r = preflight.check(self.repo, which=self.which)
        self.assertTrue(r.ok, r.stop)


class Fixes(Base):
    def test_wires_hooks_and_allow_rules_once(self):
        r = preflight.check(self.repo, which=self.which)
        self.assertTrue(r.ok, r.stop)
        self.assertTrue(any(l.startswith('fixed: wired the nightlane hooks') for l in r.lines), r.lines)
        self.assertTrue(any(l.startswith('fixed: allowed nightlane, local git (never push)') for l in r.lines), r.lines)
        s = self.settings()
        self.assertTrue(all(init.wired(s).values()))
        self.assertIn('Bash(git commit *)', s['permissions']['allow'])
        self.assertNotIn('statusLine', s)  # the one-command path never changes how the user's terminal looks
        again = preflight.check(self.repo, which=self.which)
        self.assertEqual([l for l in again.lines if l.startswith('fixed')], [])
        self.assertEqual(self.settings(), s)

    def test_keeps_the_users_settings_and_backs_them_up(self):
        os.makedirs(os.path.join(self.repo, '.claude'))
        path = os.path.join(self.repo, '.claude', 'settings.local.json')
        mine = {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'say done'}]}]},
                'permissions': {'allow': ['Bash(make *)']}}
        with open(path, 'w') as f:
            json.dump(mine, f)
        preflight.check(self.repo, which=self.which)
        s = self.settings()
        self.assertEqual(s['hooks']['Stop'][0], mine['hooks']['Stop'][0])
        self.assertEqual(s['permissions']['allow'][0], 'Bash(make *)')
        baks = [n for n in os.listdir(os.path.dirname(path)) if n.startswith('settings.local.json.nightlane-bak-')]
        self.assertEqual(len(baks), 1)

    def test_committed_settings_json_is_never_written_and_nothing_shows_in_git(self):
        """W59: the hooks hold the home path; they go in the local file, kept out of git, never the shared one."""
        os.makedirs(os.path.join(self.repo, '.claude'))
        shared = os.path.join(self.repo, '.claude', 'settings.json')
        with open(shared, 'w') as f:
            f.write('{"env": {"A": "1"}}\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'shared settings')
        r = preflight.check(self.repo, which=self.which)
        self.assertTrue(any(l.startswith('fixed: wired the nightlane hooks into .claude/settings.local.json')
                            for l in r.lines), r.lines)
        with open(shared) as f:
            self.assertEqual(f.read(), '{"env": {"A": "1"}}\n')
        st = subprocess.run(['git', '-C', self.repo, 'status', '--porcelain'], capture_output=True, text=True)
        self.assertEqual(st.stdout, '')
        with open(os.path.join(self.repo, '.git', 'info', 'exclude')) as f:
            self.assertIn('/.claude/settings.local.json', f.read().splitlines())
        self.assertFalse(os.path.exists(os.path.join(self.repo, '.gitignore')))

    def test_hooks_wired_globally_are_not_added_again(self):
        user = os.path.join(self.home, '.claude', 'settings.json')
        os.makedirs(os.path.dirname(user))
        s, _ = init.merge({}, 'nightlane')
        with open(user, 'w') as f:
            json.dump(s, f)
        r = preflight.check(self.repo, which=self.which)
        self.assertFalse(any('wired the nightlane hooks' in l for l in r.lines), r.lines)
        self.assertNotIn('hooks', self.settings())  # only the allow rules went into the project
        self.assertIn('Bash(git add *)', self.settings()['permissions']['allow'])

    def test_local_bin_not_on_path(self):
        b = os.path.join(self.home, '.local', 'bin', 'nightlane')
        os.makedirs(os.path.dirname(b))
        open(b, 'w').close()
        r = preflight.check(self.repo, which=self.which)
        self.assertTrue(any(l.startswith('fixed: ~/.local/bin is not on PATH') for l in r.lines), r.lines)
        stop = self.settings()['hooks']['Stop'][-1]['hooks'][0]['command']
        self.assertEqual(stop, f'{b} hook-stop')

    def test_dry_run_writes_nothing(self):
        r = preflight.check(self.repo, which=self.which, dry_run=True)
        self.assertTrue(r.ok)
        self.assertTrue(any(l.startswith('would fix: wired the nightlane hooks') for l in r.lines), r.lines)
        self.assertFalse(os.path.exists(os.path.join(self.repo, '.claude')))


class Notes(Base):
    def test_uncommitted_changes_are_named(self):
        with open(os.path.join(self.repo, 'app.py'), 'a') as f:
            f.write('y = 2\n')
        open(os.path.join(self.repo, 'new.txt'), 'w').close()
        r = preflight.check(self.repo, which=self.which)
        self.assertIn('note: your 2 uncommitted change(s) are not included (the lane works on its own copy of HEAD)'
                      '; commit them first if the task needs them', r.lines)

    def test_settings_written_by_the_preflight_are_not_uncommitted_work(self):
        preflight.check(self.repo, which=self.which)
        r = preflight.check(self.repo, which=self.which)
        self.assertFalse(any('uncommitted' in l for l in r.lines), r.lines)

    def test_untrusted_folder_for_a_tab_lane_is_left_alone(self):
        os.environ['NIGHTLANE_AGENT_CMD'] = 'claude'
        os.environ['ANTHROPIC_API_KEY'] = 'x'
        cfg = os.path.join(self.home, '.claude.json')
        with open(cfg, 'w') as f:
            json.dump({'projects': {}}, f)
        which = lambda n: '/usr/bin/claude' if n == 'claude' else self.which(n)  # noqa: E731
        r = preflight.check(self.repo, which=which, backend='tmux')
        self.assertTrue(r.ok, r.stop)
        self.assertTrue(any("the lane's own copy is trusted when it starts" in l for l in r.lines), r.lines)
        with open(cfg) as f:
            self.assertEqual(json.load(f), {'projects': {}})
        headless = preflight.check(self.repo, which=which, backend='headless')
        self.assertFalse(any('trusted' in l for l in headless.lines))


class Cli(Base):
    def run_cli(self, argv, cwd):
        out, err = io.StringIO(), io.StringIO()
        old = os.getcwd()
        os.chdir(cwd)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                rc = oneshot.cli(argv, ask=self.cancel, tty=True)  # U3: a terminal; the plan is then cancelled
        finally:
            os.chdir(old)
        return rc, out.getvalue(), err.getvalue()

    @staticmethod
    def cancel(prompt):
        raise EOFError

    def test_stop_before_planning(self):
        plain = os.path.join(self.tmp, 'plain')
        os.makedirs(plain)
        with mock.patch('nightlane.plan.cli') as plan:
            rc, out, err = self.run_cli(['add a greet function'], plain)
        self.assertEqual(rc, 1)
        plan.assert_not_called()
        self.assertTrue(err.startswith('nightlane: not started: not a git repository'), err)

    def test_fixed_lines_come_before_the_plan(self):
        with mock.patch('nightlane.plan.cli', return_value=0) as plan:
            rc, out, err = self.run_cli(['add a greet function'], self.repo)
        self.assertEqual(rc, 1, err)  # cancelled at the question (U3)
        plan.assert_called_once()
        self.assertIn('fixed: wired the nightlane hooks', err)


if __name__ == '__main__':
    unittest.main()
