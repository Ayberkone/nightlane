"""W62 U1: a supervisor is never started from a lane's worktree. On 30 Nov `supervisor ensure` ran from the code in
~/nightlane-wave6-rules (a lane's git worktree) and started `…/nightlane-wave6-rules/nightlane/supervisor.py run`;
after the manager removed that worktree, the supervisor's self-restart had no file to run and nothing watched the
lanes for eight minutes. `ensure` from a lane's copy now starts the installed nightlane, or nothing (and says why)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, shutil, subprocess, sys, tempfile, unittest  # noqa: E402
from contextlib import redirect_stderr  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import supervisor  # noqa: E402
from test_supervisor_version_u1 import Base  # noqa: E402


def git(cwd, *args):
    subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True)


class LaneCopy(unittest.TestCase):
    """lane_copy(): the package folder sits in a linked git worktree (a lane), not in a main checkout or a venv."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.main = os.path.join(self.tmp, 'repo')
        os.makedirs(os.path.join(self.main, 'nightlane'))
        with open(os.path.join(self.main, 'nightlane', 'supervisor.py'), 'w') as f:
            f.write('')
        git(self.main, 'init', '-q')
        git(self.main, '-c', 'user.name=t', '-c', 'user.email=t@t', 'add', '.')
        git(self.main, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'x')
        self.lane = os.path.join(self.tmp, 'repo-lane')
        git(self.main, 'worktree', 'add', '-q', '-b', 'nightlane/x', self.lane)

    def test_main_checkout_is_not_a_lane_copy(self):
        self.assertFalse(supervisor.lane_copy(os.path.join(self.main, 'nightlane')))

    def test_linked_worktree_is_a_lane_copy(self):
        self.assertTrue(supervisor.lane_copy(os.path.join(self.lane, 'nightlane')))

    def test_a_venv_folder_is_not_a_lane_copy(self):
        self.assertFalse(supervisor.lane_copy(os.path.join(self.tmp, 'venv', 'lib', 'site-packages', 'nightlane')))


class Installed(unittest.TestCase):
    """installed_runner(): the argv of the installed copy's `supervisor.py run`, found next to the `nightlane`
    command on PATH or in a pipx venv; None when there is none, or when it is a lane's copy itself."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.venv = os.path.join(self.tmp, 'venv')
        self.pkg = os.path.join(self.venv, 'lib', 'site-packages', 'nightlane')
        os.makedirs(self.pkg)
        os.makedirs(os.path.join(self.venv, 'bin'))
        with open(os.path.join(self.pkg, 'supervisor.py'), 'w') as f:
            f.write('')
        for name in ('nightlane', 'python'):
            p = os.path.join(self.venv, 'bin', name)
            with open(p, 'w') as f:
                f.write('#!/bin/sh\n')
            os.chmod(p, 0o755)
        env = mock.patch.dict(os.environ, HOME=self.tmp, PATH=os.path.join(self.venv, 'bin'), PIPX_HOME='')
        env.start(); self.addCleanup(env.stop)

    def ask(self, pkg):
        return mock.patch.object(supervisor, '_package_of', side_effect=lambda py: pkg)

    def test_finds_the_copy_behind_the_command_on_path(self):
        with self.ask(self.pkg):
            argv = supervisor.installed_runner()
        self.assertEqual(argv, [os.path.join(self.venv, 'bin', 'python'), os.path.join(self.pkg, 'supervisor.py'),
                                'run'])

    def test_finds_a_pipx_venv_when_path_has_none(self):
        pipx = os.path.join(self.tmp, 'pipx')
        os.makedirs(os.path.join(pipx, 'venvs'))
        shutil.move(self.venv, os.path.join(pipx, 'venvs', 'nightlane'))
        pkg = os.path.join(pipx, 'venvs', 'nightlane', 'lib', 'site-packages', 'nightlane')
        with mock.patch.dict(os.environ, PATH=os.path.join(self.tmp, 'empty'), PIPX_HOME=pipx), self.ask(pkg):
            argv = supervisor.installed_runner()
        self.assertEqual(argv[1], os.path.join(pkg, 'supervisor.py'))

    def test_none_when_nothing_is_installed(self):
        shutil.rmtree(self.venv)
        with self.ask(None):
            self.assertIsNone(supervisor.installed_runner())

    def test_none_when_the_installed_command_runs_a_lane_copy(self):
        with self.ask(self.pkg), mock.patch.object(supervisor, 'lane_copy', side_effect=lambda p: p == self.pkg):
            self.assertIsNone(supervisor.installed_runner())


class EnsureFromLane(Base):
    INSTALLED = ['/venv/bin/python', '/venv/lib/site-packages/nightlane/supervisor.py', 'run']

    def ensure(self, lane, installed):
        err = io.StringIO()
        with mock.patch.object(supervisor, 'running_pid', return_value=None), \
                mock.patch.object(supervisor, 'live', return_value=True), \
                mock.patch.object(supervisor, 'lane_copy', return_value=lane), \
                mock.patch.object(supervisor, 'installed_runner', return_value=installed), \
                mock.patch.object(supervisor.subprocess, 'Popen') as popen, \
                mock.patch.dict(os.environ, NIGHTLANE_SUP_NO_DAEMON=''), redirect_stderr(err):
            rc = supervisor.ensure()
        self.assertEqual(rc, 0)
        return popen, err.getvalue()

    def test_from_a_lane_with_an_installed_copy_starts_the_installed_one(self):
        popen, err = self.ensure(True, self.INSTALLED)
        popen.assert_called_once()
        self.assertEqual(popen.call_args[0][0], self.INSTALLED)
        self.assertIn(self.INSTALLED[1], err)
        with open(supervisor.LOG) as f:
            self.assertIn(self.INSTALLED[1], f.read())

    def test_from_a_lane_without_an_installed_copy_starts_nothing_and_says_why(self):
        popen, err = self.ensure(True, None)
        popen.assert_not_called()
        self.assertIn(supervisor.PKG_DIR, err)
        self.assertIn('pipx install', err)

    def test_from_a_main_checkout_it_starts_its_own_copy(self):
        popen, err = self.ensure(False, self.INSTALLED)
        popen.assert_called_once()
        self.assertEqual(popen.call_args[0][0][1:], [os.path.join(supervisor.PKG_DIR, 'supervisor.py'), 'run'])
        self.assertEqual(err, '')


class PackageOf(unittest.TestCase):
    def test_asks_the_python_in_isolated_mode(self):
        """-I: neither PYTHONPATH nor the current folder may make the installed python import a lane's copy."""
        with mock.patch.object(supervisor.subprocess, 'run',
                               return_value=subprocess.CompletedProcess([], 0, '/x/nightlane\n', '')) as run:
            self.assertEqual(supervisor._package_of('/v/bin/python'), '/x/nightlane')
        self.assertEqual(run.call_args[0][0][:2], ['/v/bin/python', '-I'])

    def test_real_python_answers_none_without_nightlane(self):
        self.assertIsNone(supervisor._package_of(os.path.join(tempfile.gettempdir(), 'no-such-python')))


if __name__ == '__main__':
    unittest.main()
