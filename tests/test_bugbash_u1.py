"""bug-bash U1: every command walked with no state, a fresh toy repo and wrong input.

The walk (Python 3.15 and 3.9.6, ~115 commands) found two tracebacks and three confusing answers in this lane's
files; each has a test here. The full table is in the lane's PROGRESS file.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, io, os, subprocess, tempfile, unittest
from unittest import mock

from nightlane import cli, demo, init, oneshot, verify


def run_cli(argv, cwd=None):
    out, err = io.StringIO(), io.StringIO()
    old = os.getcwd()
    try:
        if cwd:
            os.chdir(cwd)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as e:
                rc = e.code
    finally:
        os.chdir(old)
    return rc, out.getvalue(), err.getvalue()


def git(d, *args):
    subprocess.run(['git', '-C', d, '-c', 'user.email=t@t', '-c', 'user.name=t', *args], check=True,
                   capture_output=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='bugbash-u1-')
        # a regular file: any path under it cannot be created, on every OS and as any user
        self.blocker = os.path.join(self.tmp, 'a-file')
        _fsutil._w(self.blocker, 'x')

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, True)


class PlanOut(Base):
    def test_an_out_path_that_cannot_be_made_is_one_line(self):
        repo = os.path.join(self.tmp, 'toy')
        os.makedirs(repo)
        git(repo, 'init', '-q')
        git(repo, 'commit', '-q', '--allow-empty', '-m', 'init')
        target = os.path.join(self.blocker, 'dir', 'g.md')
        rc, out, err = run_cli(['plan', 'add a thing', '--template', '--out', target], cwd=repo)
        self.assertEqual(rc, 2)
        self.assertNotIn('Traceback', out + err)
        self.assertIn('nightlane plan: cannot write', err)
        self.assertFalse(os.path.exists(target))


class DemoDir(Base):
    def test_a_dir_that_cannot_be_made_is_one_line(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(demo, 'run') as ran:
            rc = demo.cli(['--dir', os.path.join(self.blocker, 'demo'), '--no-open', '--fast'])
        self.assertEqual(rc, 2)
        self.assertIn('nightlane demo: cannot create', err.getvalue())
        ran.assert_not_called()


class DoMissingFile(Base):
    def test_a_missing_task_file_is_named_before_any_agent_check(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch('nightlane.preflight.check') as pre:
            rc = oneshot.cli(['do', '-f', os.path.join(self.tmp, 'missing.md'), '--dry-run'])
        self.assertEqual(rc, 2)
        self.assertIn('cannot read the task file', err.getvalue())
        pre.assert_not_called()

    def test_a_folder_is_not_a_task_file(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch('nightlane.preflight.check') as pre:
            rc = oneshot.cli(['-f', self.tmp, '--dry-run'])
        self.assertEqual(rc, 2)
        pre.assert_not_called()


class VerifyNoUnits(Base):
    def test_a_goal_with_no_units_says_so_instead_of_next_run_it(self):
        goal = os.path.join(self.tmp, 'g.md')
        _fsutil._w(goal, '# a goal\n\nno units here\n')
        repo = os.path.join(self.tmp, 'toy')
        os.makedirs(repo)
        git(repo, 'init', '-q')
        git(repo, 'commit', '-q', '--allow-empty', '-m', 'init')
        res = verify.audit(goal, repo)
        line = verify.headline(res)
        self.assertTrue(line.startswith('✗ no units in'), line)
        self.assertIn('- [ ] U1', line)
        self.assertNotIn('nightlane run', line)

    def test_a_goal_with_open_units_still_says_next_run(self):
        res = {'goal': 'g.md', 'repo': '.', 'summary': {'ticked': 0, 'open': 2, 'verified': 0, 'claimed': 0}}
        with mock.patch.object(verify, '_run_hint', return_value='nightlane run g.md'):
            self.assertEqual(verify.headline(res), '• no unit ticked yet, 2 open — next: nightlane run g.md')


class InitNotGit(Base):
    def init_in(self, d):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = init.cli([d, '--no-goal', '--no-allow', '--command', 'nightlane'])
        return rc, out.getvalue()

    def test_a_folder_that_is_not_git_gets_the_git_init_line(self):
        d = os.path.join(self.tmp, 'plain')
        os.makedirs(d)
        rc, out = self.init_in(d)
        self.assertEqual(rc, 0)
        self.assertIn('is not a git repository yet', out)
        self.assertIn('git init', out)

    def test_a_git_repo_gets_no_such_line(self):
        d = os.path.join(self.tmp, 'repo')
        os.makedirs(d)
        git(d, 'init', '-q')
        rc, out = self.init_in(d)
        self.assertEqual(rc, 0)
        self.assertNotIn('not a git repository', out)


if __name__ == '__main__':
    unittest.main()
