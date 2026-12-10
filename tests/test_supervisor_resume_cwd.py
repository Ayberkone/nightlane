"""Issue #1: every supervisor RESUME printed `shell-init: getcwd: cannot access parent directories` — the
`resume` child inherited the supervisor's cwd, which had been removed. run_resume now starts it in a directory
that exists: the lane's repo, its launch cwd, then $HOME."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import core, supervisor as sup  # noqa: E402


class ResumeCwd(unittest.TestCase):
    def setUp(self):
        self.old = os.getcwd()
        self.addCleanup(os.chdir, self.old)
        self.gone = tempfile.mkdtemp()
        os.chdir(self.gone)
        os.rmdir(self.gone)  # the supervisor's own cwd no longer exists
        self.repo = os.path.realpath(tempfile.mkdtemp())
        self.launch = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.repo, True)
        self.addCleanup(shutil.rmtree, self.launch, True)
        self.calls = []

    def resume(self, st):
        def fake_run(argv, **kw):
            self.calls.append((argv, kw))
            return subprocess.CompletedProcess(argv, 0, 'ok', '')
        with mock.patch.object(sup.ap, 'load', lambda s=None: st), \
                mock.patch.object(sup.subprocess, 'run', fake_run), mock.patch.object(sup, 'slog', lambda m: None):
            sup.run_resume('SURF-CWD', 'lane-x', 'test')
        self.assertEqual(len(self.calls), 1)
        argv, kw = self.calls[0]
        self.assertEqual(argv[-1], 'resume')
        self.assertTrue(os.path.isdir(kw.get('cwd') or ''), kw)
        return kw['cwd']

    def tab_state(self):
        """The shape a tab lane really has: the launch folder sits in `launch.cwd` (core.launch_record)."""
        return {'repo': self.repo, 'launch': core.launch_record(cwd=self.launch, env={})}

    def headless_state(self):
        """A headless lane keeps its launch folder at top-level `cwd` (headless.start)."""
        return {'repo': self.repo, 'cwd': self.launch, 'backend': 'headless'}

    def test_repo_first(self):
        self.assertEqual(self.resume(self.tab_state()), self.repo)
        self.calls.clear()
        self.assertEqual(self.resume(self.headless_state()), self.repo)

    def test_launch_cwd_when_repo_gone(self):
        """Tab lane: the launch folder lives at launch.cwd (core.launch_record)."""
        st = self.tab_state()
        self.assertNotIn('cwd', st)  # a tab lane has no top-level cwd: the fallback must read launch.cwd
        shutil.rmtree(self.repo)
        self.assertEqual(self.resume(st), self.launch)

    def test_launch_cwd_when_repo_gone_tab_lane(self):
        """Tab lane with a stale top-level `cwd` (a folder that is gone): launch.cwd is still found."""
        st = dict(self.tab_state(), cwd=self.gone)
        shutil.rmtree(self.repo)
        self.assertEqual(self.resume(st), self.launch)

    def test_launch_cwd_when_repo_gone_headless_lane(self):
        shutil.rmtree(self.repo)
        self.assertEqual(self.resume(self.headless_state()), self.launch)

    def test_home_when_repo_and_cwd_gone(self):
        shutil.rmtree(self.repo); shutil.rmtree(self.launch)
        self.assertEqual(self.resume(self.tab_state()), os.path.expanduser('~'))
        self.calls.clear()
        self.assertEqual(self.resume(self.headless_state()), os.path.expanduser('~'))

    def test_home_when_repo_gone_and_no_launch_cwd(self):
        shutil.rmtree(self.repo)
        self.assertEqual(self.resume({'repo': self.repo, 'launch': 'not-a-dict'}), os.path.expanduser('~'))

    def test_home_without_a_state(self):
        self.assertEqual(self.resume(None), os.path.expanduser('~'))

if __name__ == '__main__':
    unittest.main()
