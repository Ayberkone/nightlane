"""W65 (realrepo U3): a tracked `.claude/settings.local.json` is never left modified in the user's checkout.

1 Dec, a real TypeScript repo commits that file. Preflight wrote the hooks into it (a modified tracked file in the
user's checkout), the lane's worktree got the committed copy without hooks, and `run` printed "the lane will stop
after cycle 1" and started anyway. Now: preflight leaves a tracked file alone (and puts back what an earlier
nightlane wrote there), `run` wires the hooks into the lane's own worktree copy marked skip-worktree, and a tab lane
that would stop after cycle 1 is not started."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import io, json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import backends, core, init, preflight, run, supervisor  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

LOCAL = os.path.join('.claude', 'settings.local.json')
MINE = {'permissions': {'allow': ['Bash(npm run lint)']}}
TERM_VARS = ('CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV',
             'NIGHTLANE_LANE', 'NIGHTLANE_BACKEND', 'NIGHTLANE_AGENT_CMD', 'CLAUDE_CONFIG_DIR')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout


def which(name):
    return {'git': shutil.which('git'), 'claude': '/usr/bin/claude', 'nightlane': '/usr/bin/nightlane'}.get(name)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home'); os.makedirs(self.home)
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'app'); os.makedirs(os.path.join(self.repo, '.claude'))
        env = mock.patch.dict(os.environ, HOME=self.home, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_NO_NOTIFY='1',
                              NIGHTLANE_PROTECTED_BRANCHES='none', NIGHTLANE_DRY_SPAWN='1',
                              NIGHTLANE_SUP_NO_DAEMON='1', NIGHTLANE_CONFIG=os.devnull, ANTHROPIC_API_KEY='x')
        env.start(); self.addCleanup(env.stop)
        for k in TERM_VARS:
            os.environ.pop(k, None)
        sup = os.path.join(self.state, 'supervisor'); os.makedirs(sup)
        for p in (mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'MEM', os.path.join(sup, 'mem.json')),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')),
                  mock.patch.object(supervisor, 'HEARTBEAT', os.path.join(sup, 'heartbeat.json')),
                  mock.patch.object(run, 'base_command', return_value='nightlane'),
                  mock.patch.object(init, 'base_command', return_value='nightlane'),
                  mock.patch('nightlane.doctor.c_agent', return_value={'status': 'ok', 'detail': 'claude'}),
                  mock.patch('nightlane.doctor.agent_words', return_value=['claude'])):
            p.start(); self.addCleanup(p.stop)
        self.addCleanup(backends.use, None)
        self.addCleanup(backends._cache.clear)
        git(self.tmp, 'init', '-q', '-b', 'main', self.repo)
        git(self.repo, 'config', 'user.email', 't@t'); git(self.repo, 'config', 'user.name', 't')
        _fsutil._wj(os.path.join(self.repo, LOCAL), MINE)
        _fsutil._w(os.path.join(self.repo, 'a.txt'), 'a\n')
        self.goal = os.path.join(self.repo, '.claude', 'plans', 'active', 'NIGHTLANE-x.md')
        os.makedirs(os.path.dirname(self.goal))
        _fsutil._w(self.goal, '# goal\n\n## Units\n- [ ] U1 a\n')
        git(self.repo, 'add', '-A'); git(self.repo, 'commit', '-q', '-m', 'init')
        with open(os.path.join(self.repo, LOCAL)) as f:
            self.committed = f.read()

    def status(self, repo=None):
        return git(repo or self.repo, 'status', '--porcelain', '--untracked-files=all')

    def settings(self, repo):
        with open(os.path.join(repo, LOCAL)) as f:
            return json.load(f)

    def run_cli(self, *args):
        out = io.StringIO()
        rc = run.cli(list(args), out=out)
        return rc, out.getvalue()


class Preflight(Base):
    def test_a_tracked_file_is_left_alone_and_the_lane_gets_the_hooks(self):
        res = preflight.check(self.repo, which=which, backend='cmux')
        self.assertTrue(res.ok, res.stop)
        self.assertEqual(self.status(), '')
        with open(os.path.join(self.repo, LOCAL)) as f:
            self.assertEqual(f.read(), self.committed)
        text = '\n'.join(res.lines)
        self.assertIn("lane's own copy", text)
        self.assertNotIn('fixed: wired', text)

    def test_dry_run_says_the_same_and_writes_nothing(self):
        res = preflight.check(self.repo, which=which, dry_run=True, backend='cmux')
        self.assertIn("lane's own copy", '\n'.join(res.lines))
        self.assertEqual(self.status(), '')

    def test_what_an_earlier_nightlane_wrote_into_it_is_put_back(self):
        path = os.path.join(self.repo, LOCAL)
        self.assertIsNone(preflight._write_settings(path, 'nightlane', True, ['Bash(nightlane:*)']))  # old behaviour
        import glob
        init.ensure_ignored(self.repo, glob.glob(path + '.nightlane-bak-*'))  # as the old preflight did
        self.assertIn(' M .claude/settings.local.json', self.status())
        res = preflight.check(self.repo, which=which, backend='cmux')
        self.assertTrue(res.ok, res.stop)
        self.assertEqual(self.status(), '')
        self.assertIn('restored', '\n'.join(res.lines))
        self.assertFalse([n for n in os.listdir(os.path.join(self.repo, '.claude')) if 'nightlane-bak' in n])

    def test_a_restore_with_a_backup_git_does_not_ignore_leaves_status_clean(self):
        path = os.path.join(self.repo, LOCAL)
        preflight._write_settings(path, 'nightlane', True, ['Bash(nightlane:*)'])
        res = preflight.check(self.repo, which=which, backend='cmux')
        self.assertEqual(self.status(), '')
        self.assertIn('restored', '\n'.join(res.lines))

    def test_the_users_own_edits_are_never_put_back(self):
        path = os.path.join(self.repo, LOCAL)
        _fsutil._wj(path, {'permissions': {'allow': ['Bash(npm run lint)', 'Bash(make)']}})
        res = preflight.check(self.repo, which=which, backend='cmux')
        self.assertTrue(res.ok, res.stop)
        with open(path) as f:
            self.assertIn('Bash(make)', f.read())
        self.assertNotIn('restored', '\n'.join(res.lines))

    def test_an_untracked_file_is_wired_as_before(self):
        git(self.repo, 'rm', '-q', '--cached', LOCAL); git(self.repo, 'commit', '-q', '-m', 'untrack')
        res = preflight.check(self.repo, which=which, backend='cmux')
        self.assertIn('fixed: wired the nightlane hooks into .claude/settings.local.json', '\n'.join(res.lines))
        self.assertTrue(init.wired(self.settings(self.repo))['hook-stop'])


class WireLane(Base):
    def worktree(self):
        wt = os.path.join(self.tmp, 'wt')
        git(self.repo, 'worktree', 'add', '-q', '-b', 'nightlane/x', wt)
        return wt

    def test_hooks_go_into_the_worktree_copy_marked_skip_worktree(self):
        wt = self.worktree()
        lines, err = preflight.wire_lane(wt, which=which)
        self.assertIsNone(err)
        self.assertTrue(init.wired(self.settings(wt))['hook-stop'])
        self.assertIn('Bash(npm run lint)', self.settings(wt)['permissions']['allow'])  # theirs kept
        self.assertTrue(git(wt, 'ls-files', '-v', LOCAL).startswith('S '))
        self.assertEqual(self.status(wt), '')  # the agent's `git add -A` can't pick it up
        self.assertEqual(self.status(), '')
        self.assertFalse([n for n in os.listdir(os.path.join(wt, '.claude')) if 'nightlane-bak' in n])
        self.assertIn('skip-worktree', '\n'.join(lines))
        self.assertEqual(preflight.wire_lane(wt, which=which), ([], None))  # once


class Run(Base):
    def test_run_worktree_wires_the_lane_copy_and_no_stop_warning(self):
        fake = FakeBackend(); backends.use(fake)
        rc, out = self.run_cli(self.goal, '--worktree', '--backend', 'cmux', '--cwd', self.repo,
                               '--permission-mode', 'auto')
        self.assertEqual(rc, 0, out)
        self.assertNotIn('stop after cycle 1', out)
        wt = [c for c in fake.calls if c[0] == 'new_tab'][0][1]
        self.assertTrue(init.wired(self.settings(wt))['hook-stop'])
        self.assertEqual(self.status(wt), '')
        self.assertEqual(self.status(), '')

    def test_run_worktree_dry_run_says_it_would_wire(self):
        rc, out = self.run_cli(self.goal, '--worktree', '--backend', 'cmux', '--cwd', self.repo, '--dry-run', '--verbose')
        self.assertEqual(rc, 0, out)
        self.assertIn("would wire the nightlane hooks into the lane's own", out)

    def test_headless_worktree_lane_gets_the_hooks_too(self):
        with mock.patch.object(run, 'run_headless', return_value=0) as rh:
            rc, out = self.run_cli(self.goal, '--worktree', '--backend', 'headless', '--cwd', self.repo,
                                   '--permission-mode', 'auto')
        self.assertEqual(rc, 0, out)
        wt = rh.call_args[0][2]
        self.assertTrue(init.wired(self.settings(wt))['hook-stop'])
        self.assertEqual(self.status(), '')

    def test_a_tab_lane_in_the_users_checkout_with_a_tracked_file_is_not_started(self):
        fake = FakeBackend(); backends.use(fake)
        rc, out = self.run_cli(self.goal, '--backend', 'cmux', '--cwd', self.repo, '--permission-mode', 'auto')
        self.assertEqual(rc, 2, out)
        self.assertIn('stops after cycle 1', out)
        self.assertIn('--worktree', out)
        self.assertFalse([c for c in fake.calls if c[0] == 'new_tab'])
        self.assertEqual(self.status(), '')

    def test_a_tab_lane_in_the_users_checkout_with_an_untracked_file_is_wired_then_started(self):
        git(self.repo, 'rm', '-q', '--cached', LOCAL); git(self.repo, 'commit', '-q', '-m', 'untrack')
        fake = FakeBackend(); backends.use(fake)
        rc, out = self.run_cli(self.goal, '--backend', 'cmux', '--cwd', self.repo, '--permission-mode', 'auto')
        self.assertEqual(rc, 0, out)
        self.assertIn('fixed: wired the nightlane hooks', out)
        self.assertTrue(init.wired(self.settings(self.repo))['hook-stop'])
        self.assertEqual(self.status(), '')  # kept out of git


if __name__ == '__main__':
    unittest.main()
