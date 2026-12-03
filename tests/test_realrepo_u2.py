"""W64 (realrepo U2): the user's git-ignored dependency dirs come along into every checkout nightlane makes.

1 Dec, a real TypeScript repo: the lane worktree, the W43 baseline's temp worktree and the per-tick lint check all ran
without node_modules. And on a Python repo a copied `.venv` made by `pip install -e .` still imported the user's
checkout. Now one helper (worktree.bring_deps) clones node_modules / .venv / venv / vendor/bundle copy-on-write,
rewrites a cloned venv's checkout paths, and commands run with the checkout's venv first on PATH."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import json, os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import baseline, oneshot, rules, worktree  # noqa: E402


def git(repo, *args):
    subprocess.run(['git', '-C', repo, *args], check=True, capture_output=True, text=True)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, 'app')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.email', 't@t')
        git(self.repo, 'config', 'user.name', 't')
        write(os.path.join(self.repo, '.gitignore'), 'node_modules/\n.venv/\n')
        write(os.path.join(self.repo, 'package-lock.json'), '{}\n')
        write(os.path.join(self.repo, 'src', 'pkg', '__init__.py'), 'X = 1\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'init')

    def node_modules(self):
        write(os.path.join(self.repo, 'node_modules', 'left-pad', 'index.js'), 'module.exports = 1\n')
        write(os.path.join(self.repo, 'node_modules', '@types', 'node', 'index.d.ts'), '\n')
        write(os.path.join(self.repo, 'node_modules', '@types', 'jest', 'index.d.ts'), '\n')
        os.makedirs(os.path.join(self.repo, 'node_modules', '.bin'))
        os.symlink('../left-pad/index.js', os.path.join(self.repo, 'node_modules', '.bin', 'left-pad'))

    def worktree(self, name='wt'):
        wt = os.path.join(self.tmp, name)
        git(self.repo, 'worktree', 'add', '-q', '--detach', wt, 'HEAD')
        return wt


class BringDeps(Base):
    def test_ignored_node_modules_is_cloned_with_a_package_count(self):
        self.node_modules()
        wt = self.worktree()
        res = worktree.bring_deps(self.repo, wt)
        self.assertTrue(os.path.isfile(os.path.join(wt, 'node_modules', 'left-pad', 'index.js')))
        self.assertTrue(os.path.islink(os.path.join(wt, 'node_modules', '.bin', 'left-pad')))  # kept a link
        self.assertFalse(os.path.islink(os.path.join(wt, 'node_modules')))  # a copy, never a symlink
        self.assertEqual([(d['dir'], d['packages']) for d in res['deps']], [('node_modules', 3)])
        how = res['deps'][0]['how']
        self.assertEqual(worktree.describe_deps(res), f'node_modules {how} (3 packages)')
        self.assertIsNone(res['install'])
        # the clone is the worktree's own: writing in it leaves the user's alone
        write(os.path.join(wt, 'node_modules', 'left-pad', 'index.js'), 'changed\n')
        with open(os.path.join(self.repo, 'node_modules', 'left-pad', 'index.js')) as f:
            self.assertEqual(f.read(), 'module.exports = 1\n')
        self.assertEqual(subprocess.run(['git', '-C', wt, 'status', '--porcelain'], capture_output=True,
                                        text=True).stdout, '')  # ignored there too

    def test_second_call_keeps_what_is_there(self):
        self.node_modules()
        wt = self.worktree()
        worktree.bring_deps(self.repo, wt)
        res = worktree.bring_deps(self.repo, wt)
        self.assertEqual((res['deps'], res['kept']), ([], ['node_modules']))

    def test_a_tracked_or_unignored_dir_is_not_touched(self):
        write(os.path.join(self.repo, '.gitignore'), '.venv/\n')
        git(self.repo, 'commit', '-qam', 'track nm')
        self.node_modules()
        wt = self.worktree()
        res = worktree.bring_deps(self.repo, wt)
        self.assertFalse(os.path.exists(os.path.join(wt, 'node_modules')))
        self.assertEqual(res['deps'], [])

    def test_lockfile_without_deps_says_what_the_lane_will_run(self):
        wt = self.worktree()
        res = worktree.bring_deps(self.repo, wt)
        self.assertEqual(res['install'], 'npm ci')
        self.assertEqual(worktree.describe_deps(res), 'not installed; the lane will run `npm ci`')

    def test_nothing_to_say_without_deps_or_lockfile(self):
        os.remove(os.path.join(self.repo, 'package-lock.json'))
        self.assertIsNone(worktree.describe_deps(worktree.bring_deps(self.repo, self.worktree())))

    def test_clone_falls_back_to_a_plain_copy(self):
        self.node_modules()
        dst = os.path.join(self.tmp, 'copy')

        class R:
            returncode = 1

        def runner(cmd, **kw):
            os.makedirs(cmd[-1])  # a half clone is removed before the copy
            write(os.path.join(cmd[-1], 'junk'), 'x')
            return R()
        how = worktree.clone_tree(os.path.join(self.repo, 'node_modules'), dst, 'darwin', runner)
        self.assertEqual(how, 'copied')
        self.assertTrue(os.path.isfile(os.path.join(dst, 'left-pad', 'index.js')))
        self.assertFalse(os.path.exists(os.path.join(dst, 'junk')))

    def test_clone_commands_per_platform(self):
        seen = []

        class R:
            returncode = 0

        def runner(cmd, **kw):
            seen.append(cmd[:-2])
            return R()
        worktree.clone_tree('/a', '/b', 'darwin', runner)
        worktree.clone_tree('/a', '/b', 'linux', runner)
        self.assertEqual(seen, [['cp', '-c', '-R', '-p'], ['cp', '-R', '-p', '--reflink=auto']])

    def test_install_rule_goes_after_the_work_only_line(self):
        text = '# T\n\n## HARD RULES\n- Work only in `.` on branch `nightlane/t`.\n- Tests first.\n'
        got = oneshot.with_install_rule(text, 'npm ci')
        lines = got.splitlines()
        self.assertEqual(lines[4], worktree.install_rule('npm ci'))
        self.assertIn('run `npm ci` once', lines[4])
        self.assertEqual(oneshot.with_install_rule(got, 'npm ci'), got)  # once


class Venv(Base):
    def make_venv(self):
        venv = os.path.join(self.repo, '.venv')
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', venv], check=True, capture_output=True)
        sp = worktree._site_packages(venv)[0]
        src = os.path.join(self.repo, 'src')
        # what `pip install -e .` leaves behind (both styles), and a bin script
        write(os.path.join(sp, '__editable__.pkg-0.1.pth'), src + '\n')
        write(os.path.join(sp, '__editable___pkg_0_1_finder.py'),
              f"MAPPING = {{'pkg': '{os.path.join(src, 'pkg')}'}}\nOTHER = '{self.repo}-other/x'\n")
        write(os.path.join(sp, 'pkg-0.1.dist-info', 'direct_url.json'),
              json.dumps({'url': 'file://' + self.repo, 'dir_info': {'editable': True}}))
        write(os.path.join(venv, 'bin', 'pytest'), f'#!{venv}/bin/python\nimport sys\n')
        os.chmod(os.path.join(venv, 'bin', 'pytest'), 0o755)
        return venv, sp

    def test_cloned_venv_imports_the_worktree_not_the_users_checkout(self):
        venv, sp = self.make_venv()
        wt = self.worktree()
        res = worktree.bring_deps(self.repo, wt)
        self.assertEqual([d['dir'] for d in res['deps']], ['.venv'])
        self.assertGreaterEqual(res['deps'][0]['fixed'], 4)
        wsp = worktree._site_packages(os.path.join(wt, '.venv'))[0]
        with open(os.path.join(wsp, '__editable__.pkg-0.1.pth')) as f:
            self.assertEqual(f.read(), os.path.join(wt, 'src') + '\n')
        with open(os.path.join(wsp, '__editable___pkg_0_1_finder.py')) as f:
            finder = f.read()
        self.assertIn(os.path.join(wt, 'src', 'pkg'), finder)
        self.assertIn(f"'{self.repo}-other/x'", finder)  # a longer path that only starts the same: left alone
        with open(os.path.join(wsp, 'pkg-0.1.dist-info', 'direct_url.json')) as f:
            self.assertEqual(json.load(f)['url'], 'file://' + wt)
        with open(os.path.join(wt, '.venv', 'bin', 'pytest')) as f:
            self.assertEqual(f.readline(), f'#!{wt}/.venv/bin/python\n')
        with open(os.path.join(sp, '__editable__.pkg-0.1.pth')) as f:  # the user's venv is unchanged
            self.assertEqual(f.read(), os.path.join(self.repo, 'src') + '\n')
        py = os.path.join(wt, '.venv', 'bin', 'python')
        out = subprocess.run([py, '-c', 'import pkg; print(pkg.__file__)'], capture_output=True, text=True,
                             cwd=self.tmp, env=dict(os.environ, PYTHONPATH='')).stdout.strip()
        self.assertEqual(os.path.realpath(out), os.path.join(wt, 'src', 'pkg', '__init__.py'))

    def test_commands_run_with_the_checkouts_venv_first_on_path(self):
        self.make_venv()
        wt = self.worktree()
        worktree.bring_deps(self.repo, wt)
        env = worktree.dep_env(os.path.join(wt, 'src'), {'PATH': '/usr/bin:/bin'})
        self.assertEqual(env['PATH'], os.path.join(wt, '.venv', 'bin') + os.pathsep + '/usr/bin:/bin')
        self.assertEqual(env['VIRTUAL_ENV'], os.path.join(wt, '.venv'))
        self.assertIn(f"PATH={os.path.join(wt, '.venv', 'bin')}:\"$PATH\"", worktree.dep_export(wt))
        self.assertEqual(worktree.dep_export(self.tmp), '')
        self.assertEqual(worktree.dep_env(self.tmp, {'PATH': '/bin'}), {'PATH': '/bin'})


class EveryCheckout(Base):
    """The same helper in the baseline's temp worktree, rules.Checkout and the plan check."""

    def test_baseline_runs_with_node_modules_and_the_venv(self):
        self.node_modules()
        Venv.make_venv(self)
        sha = subprocess.run(['git', '-C', self.repo, 'rev-parse', 'HEAD'], capture_output=True,
                             text=True).stdout.strip()
        out = os.path.join(self.tmp, 'base.json')
        cmd = ('test -f node_modules/left-pad/index.js && python -c "import sys; print(sys.prefix)" '
               '| grep -q nightlane-baseline-')
        res = baseline.run(out, cmd, self.repo, sha, self.repo, 60)
        self.assertEqual((res['status'], res['exit']), ('done', 0), res)
        self.assertIn('node_modules', res['deps'])

    def test_rules_checkout_has_the_deps(self):
        self.node_modules()
        sha = subprocess.run(['git', '-C', self.repo, 'rev-parse', 'HEAD'], capture_output=True,
                             text=True).stdout.strip()
        with rules.Checkout(self.repo, sha) as co:
            self.assertTrue(os.path.isfile(os.path.join(co.path, 'node_modules', 'left-pad', 'index.js')))
            self.assertIn('nightlane-rules-', co.path)
            path = co.path
        self.assertFalse(os.path.exists(path))

    def test_plan_check_runs_in_a_fresh_checkout_with_the_deps(self):
        self.node_modules()
        write(os.path.join(self.repo, 'untracked.txt'), 'only in your working tree\n')
        seen = []

        def runner(cmd, cwd=None, **kw):
            seen.append((cmd, cwd, os.path.isfile(os.path.join(cwd, 'node_modules', 'left-pad', 'index.js')),
                         os.path.exists(os.path.join(cwd, 'untracked.txt'))))

            class P:
                returncode, stdout, stderr = 0, '', ''
            return P()
        from nightlane import plancheck
        real = plancheck.check
        text = ('# T\n\nVerify-all: `npx jest`\n\n## Units\n\n- [ ] U1 add a thing\n  - verify: `npx jest a`\n')
        plancheck.check = lambda t, where, **kw: real(t, where, runner=runner, which=lambda c: '/bin/' + c, **{
            k: v for k, v in kw.items() if k not in ('runner', 'which')})
        try:
            class T:
                until, for_ = None, '1h'
            chk, deps = oneshot.check_in_checkout(text, T(), 'template', cwd=self.repo)
        finally:
            plancheck.check = real
        self.assertTrue(seen)
        for cmd, cwd, has_nm, has_untracked in seen:
            self.assertIn('nightlane-plan-', cwd)
            self.assertTrue(has_nm)
            self.assertFalse(has_untracked)
        self.assertEqual(worktree.describe_deps(deps).split(' (')[0].split()[0], 'node_modules')
        self.assertEqual(worktree.worktrees(self.repo)[1:], [])  # the temp checkout is gone

    def test_lockfile_only_a_command_that_cannot_run_yet_is_a_note_not_a_stop(self):
        from nightlane import plancheck
        text = '# T\n\nVerify-all: `npx jest`\n\n## Units\n\n- [ ] U1 add a thing\n  - verify: `npx jest a`\n'

        def runner(cmd, **kw):
            class P:
                returncode, stdout, stderr = 127, '', 'sh: jest: command not found'
            return P()
        chk = plancheck.check(text, self.repo, which=lambda c: '/bin/' + c, runner=runner)
        self.assertIn('does not run here', chk.stop)
        chk = plancheck.check(text, self.repo, which=lambda c: '/bin/' + c, runner=runner, install='npm ci')
        self.assertIsNone(chk.stop)
        self.assertIn('note: `npx jest` does not run yet (sh: jest: command not found); it should once the lane has '
                      'run `npm ci`', chk.lines)


if __name__ == '__main__':
    unittest.main()
