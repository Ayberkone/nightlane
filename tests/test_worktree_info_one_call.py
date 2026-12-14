"""worktree.info answers branch + linked-worktree with one git call (it runs per lane on every board build and
report), and gives the same answers as before on a branch, a detached HEAD, a linked worktree, an unborn branch
and a folder that is no repo."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from nightlane import worktree  # noqa: E402


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


class Calls:
    """Counts the git calls worktree.info makes."""

    def __enter__(self):
        self.n, self.real = 0, worktree._git

        def counting(*a, **kw):
            self.n += 1
            return self.real(*a, **kw)
        worktree._git = counting
        return self

    def __exit__(self, *exc):
        worktree._git = self.real


class Info(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.email', 't@t')
        git(self.repo, 'config', 'user.name', 't')

    def commit(self):
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'x')

    def test_a_branch_is_read_with_one_git_call(self):
        self.commit()
        with Calls() as c:
            got = worktree.info(self.repo)
        self.assertEqual(got, {'branch': 'main', 'worktree': False})
        self.assertEqual(c.n, 1)

    def test_a_linked_worktree_and_a_detached_head(self):
        self.commit()
        wt = os.path.join(self.tmp, 'wt')
        git(self.repo, 'worktree', 'add', '-q', wt, '-b', 'nightlane/x')
        with Calls() as c:
            self.assertEqual(worktree.info(wt), {'branch': 'nightlane/x', 'worktree': True})
        self.assertEqual(c.n, 1)
        git(wt, 'checkout', '-q', '--detach')
        self.assertEqual(worktree.info(wt), {'branch': None, 'worktree': True})

    def test_an_unborn_branch_and_a_folder_that_is_no_repo(self):
        self.assertEqual(worktree.info(self.repo), {'branch': None, 'worktree': False})
        plain = os.path.join(self.tmp, 'plain')
        os.makedirs(plain)
        with Calls() as c:
            self.assertEqual(worktree.info(plain), {'branch': None, 'worktree': False})
        self.assertEqual(c.n, 1)


if __name__ == '__main__':
    unittest.main()
