"""W83 (W56 round 2, 1 Dec ~06:00): `nightlane '#524'` on python-humanize stopped with
"Verify-all `.venv/bin/python -m pytest` does not run here ('.venv/bin/python' is not an executable file)".
The repo's .gitignore does not list .venv; Python 3.13's `python -m venv` writes `.venv/.gitignore` = `*`, so the venv
ignores itself. `git check-ignore .venv` (no slash) says "not ignored" for that, only `.venv/` matches, and
find_deps left the venv out of the lane's checkout."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import worktree  # noqa: E402


def git(repo, *args):
    subprocess.run(['git', '-C', repo, *args], check=True, capture_output=True, text=True)


class SelfIgnoredDepDirs(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix='nl-w83-')
        self.addCleanup(shutil.rmtree, self.repo, ignore_errors=True)
        git(self.repo, 'init', '-q')
        with open(os.path.join(self.repo, 'README'), 'w') as f:
            f.write('x\n')
        git(self.repo, 'add', 'README')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'init')

    def mkdir(self, rel, gitignore=None):
        d = os.path.join(self.repo, rel)
        os.makedirs(os.path.join(d, 'bin'))
        open(os.path.join(d, 'pyvenv.cfg'), 'w').close()
        if gitignore is not None:
            with open(os.path.join(d, '.gitignore'), 'w') as f:
                f.write(gitignore)

    def test_venv_that_ignores_itself_is_found(self):
        self.mkdir('.venv', '# Created by venv; see https://docs.python.org/3/library/venv.html\n*\n')
        self.assertEqual(worktree.find_deps(self.repo), ['.venv'])

    def test_venv_ignored_by_the_repo_still_found(self):
        with open(os.path.join(self.repo, '.gitignore'), 'w') as f:
            f.write('venv\n')
        self.mkdir('venv')
        self.assertEqual(worktree.find_deps(self.repo), ['venv'])

    def test_unignored_dir_is_left_out(self):
        self.mkdir('.venv')
        self.assertEqual(worktree.find_deps(self.repo), [])

    def test_self_ignored_venv_reaches_the_checkout(self):
        self.mkdir('.venv', '*\n')
        with worktree.Checkout(self.repo, 'HEAD') as co:
            self.assertTrue(co.path)
            self.assertTrue(os.path.isfile(os.path.join(co.path, '.venv', 'pyvenv.cfg')))
            self.assertEqual([d['dir'] for d in co.deps['deps']], ['.venv'])


if __name__ == '__main__':
    unittest.main()
