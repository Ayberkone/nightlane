"""v3 U28: `nightlane run --worktree --worktree-copy GLOB…` brings untracked build inputs into the lane worktree:
files are copied, directories (node_modules) symlinked, existing paths kept; off by default."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_worktree import Base, git, read, write  # noqa: E402  (Base has no tests of its own)
from nightlane import worktree  # noqa: E402


class CopyBase(Base):
    def setUp(self):
        super().setUp()
        write(os.path.join(self.repo, '.gitignore'), '.env\nnode_modules\nsecrets/\n')
        git(self.repo, 'add', '.gitignore')
        git(self.repo, 'commit', '-qm', 'ignore')
        write(os.path.join(self.repo, '.env'), 'KEY=1\n')
        write(os.path.join(self.repo, 'node_modules', 'left-pad', 'index.js'), 'x\n')
        write(os.path.join(self.repo, 'config', 'local.json'), '{}\n')
        write(os.path.join(self.repo, 'config', 'dev.json'), '{}\n')

    def lane(self, *extra):
        return self.run_cli(self.goal, '--worktree', '--backend', 'headless', '--permission-mode', 'acceptEdits',
                            '--cwd', self.repo, '--foreground', *extra)


class CopyInputs(CopyBase):
    def make(self):
        wt = worktree.ensure(self.goal, self.repo)
        self.assertNotIn('error', wt)
        return wt

    def test_files_copied_dirs_symlinked_and_ignore_checked(self):
        wt = self.make()
        res = worktree.copy_inputs(wt['repo'], wt['path'], ['.env', 'node_modules', 'config/*.json'])
        self.assertEqual(res['copied'], ['.env', 'config/dev.json', 'config/local.json'])
        self.assertEqual(res['linked'], ['node_modules'])
        nm = os.path.join(self.wt, 'node_modules')
        self.assertTrue(os.path.islink(nm))
        self.assertEqual(os.readlink(nm), os.path.join(self.repo, 'node_modules'))
        self.assertEqual(read(os.path.join(nm, 'left-pad', 'index.js')), 'x\n')
        env = os.path.join(self.wt, '.env')
        self.assertFalse(os.path.islink(env))
        self.assertEqual(read(env), 'KEY=1\n')
        self.assertEqual(res['unignored'], ['config/dev.json', 'config/local.json'])  # .env and node_modules ignored
        self.assertNotIn('node_modules', git(self.wt, 'status', '--porcelain'))
        # the main checkout is untouched
        self.assertEqual(read(os.path.join(self.repo, '.env')), 'KEY=1\n')
        self.assertFalse(os.path.islink(os.path.join(self.repo, 'node_modules')))

    def test_rerun_is_idempotent_and_keeps_lane_edits(self):
        wt = self.make()
        worktree.copy_inputs(wt['repo'], wt['path'], ['.env'])
        write(os.path.join(self.wt, '.env'), 'KEY=lane\n')
        res = worktree.copy_inputs(wt['repo'], wt['path'], ['.env', 'node_modules'])
        self.assertEqual(res['skipped'], ['.env'])
        self.assertEqual(res['linked'], ['node_modules'])
        self.assertEqual(read(os.path.join(self.wt, '.env')), 'KEY=lane\n')
        res = worktree.copy_inputs(wt['repo'], wt['path'], ['node_modules'])
        self.assertEqual(res['skipped'], ['node_modules'])

    def test_tracked_files_are_left_alone_and_unmatched_reported(self):
        wt = self.make()
        res = worktree.copy_inputs(wt['repo'], wt['path'], ['README', 'nope/*', '.env'])
        self.assertEqual(res['skipped'], ['README'])
        self.assertEqual(res['unmatched'], ['nope/*'])
        self.assertEqual(res['copied'], ['.env'])

    def test_no_double_bring_inside_a_linked_dir_and_no_git(self):
        wt = self.make()
        res = worktree.copy_inputs(wt['repo'], wt['path'], ['node_modules', '**/*.js'])
        self.assertEqual(res['linked'], ['node_modules'])
        self.assertEqual(res['copied'], [])
        self.assertEqual(res['skipped'], [])
        res = worktree.copy_inputs(wt['repo'], wt['path'], ['*'])
        self.assertNotIn('.git', res['copied'] + res['linked'] + res['skipped'])

    def test_unignored_symlinked_dir_is_warned(self):
        write(os.path.join(self.repo, 'vendor', 'a.txt'), 'a\n')
        write(os.path.join(self.repo, '.gitignore'), '.env\nnode_modules\nvendor/\n')
        git(self.repo, 'commit', '-qam', 'vendor/')
        wt = self.make()
        res = worktree.copy_inputs(wt['repo'], wt['path'], ['vendor'])
        self.assertEqual(res['unignored'], ['vendor'])  # `vendor/` does not match a symlink
        lines = worktree.describe_copy(res)
        self.assertIn('symlinked vendor', lines[0])
        self.assertTrue(any(l.startswith('warning: git does not ignore vendor') for l in lines))

    def test_bad_globs_are_refused(self):
        wt = self.make()
        for g in ('../x', '/etc/passwd', 'a/../../b', '.git/config', ''):
            self.assertIn('error', worktree.copy_inputs(wt['repo'], wt['path'], [g]), g)
        self.assertEqual(os.listdir(self.state + '/worktrees'), ['repo-demo'])

    def test_dry_touches_nothing(self):
        wt = worktree.plan(self.goal, self.repo)
        res = worktree.copy_inputs(wt['repo'], wt['path'], ['.env', 'node_modules'], dry=True)
        self.assertEqual((res['copied'], res['linked'], res['unignored']), (['.env'], ['node_modules'], []))
        self.assertFalse(os.path.exists(self.wt))


class RunFlag(CopyBase):
    def test_needs_worktree(self):
        rc, out = self.run_cli(self.goal, '--worktree-copy', '.env', '--dry-run')
        self.assertEqual(rc, 2)
        self.assertIn('need --worktree', out)

    def test_dry_run_reports_without_creating(self):
        rc, out = self.run_cli(self.goal, '--worktree', '--worktree-copy', '.env', 'node_modules', '--backend',
                               'headless', '--permission-mode', 'acceptEdits', '--cwd', self.repo, '--dry-run', '--verbose')
        self.assertEqual(rc, 0, out)
        self.assertIn('worktree-copy (dry run, would be): copied .env; symlinked node_modules', out)
        self.assertFalse(os.path.exists(self.wt))

    def test_bad_glob_exits_2(self):
        rc, out = self.run_cli(self.goal, '--worktree', '--worktree-copy', '../x', '--backend', 'headless',
                               '--cwd', self.repo, '--dry-run')
        self.assertEqual(rc, 2)
        self.assertIn('--worktree-copy wants globs relative to the repo', out)

    def test_default_off_brings_nothing(self):
        rc, out = self.run_cli(self.goal, '--worktree', '--backend', 'headless', '--permission-mode', 'acceptEdits',
                               '--cwd', self.repo, '--dry-run')
        self.assertEqual(rc, 0, out)
        self.assertNotIn('worktree-copy', out)

    def test_flag_repeats_and_real_run_brings_inputs_before_the_lane(self):
        from test_worktree import FAKE
        fake = os.path.join(self.tmp, 'claude'); write(fake, FAKE); os.chmod(fake, 0o755)
        rc, out = self.lane('--worktree-copy', '.env', '--worktree-copy', 'node_modules', '--agent-cmd', fake,
                            '--max-cycles', '1')
        self.assertEqual(rc, 0, out)
        self.assertIn('worktree-copy: copied .env; symlinked node_modules', out)
        self.assertTrue(os.path.islink(os.path.join(self.wt, 'node_modules')))
        self.assertEqual(read(os.path.join(self.wt, '.env')), 'KEY=1\n')
        # the lane committed only its work, not the brought-in inputs
        files = git(self.wt, 'show', '--name-only', '--format=', 'HEAD').split()
        self.assertEqual(files, ['work.txt'])


if __name__ == '__main__':
    unittest.main()
