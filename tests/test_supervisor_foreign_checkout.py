"""A lane's checkout of nightlane never replaces the real supervisor. On 30 Nov a headless lane in a nightlane
worktree ran its own checkout's code (`python -m nightlane` puts the current folder first on sys.path) and its
`supervisor ensure` stopped the installed supervisor as "older code", four times in three minutes."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, shlex, subprocess, sys, tempfile, shutil, unittest
from unittest import mock

import nightlane  # noqa: E402
from nightlane import headless, init, supervisor  # noqa: E402
from test_supervisor_version import Base  # noqa: E402


class Ensure(Base):
    def ensure(self, beat_pkg, env_lane=''):
        with mock.patch.object(supervisor, 'code_fingerprint', return_value='old'):
            supervisor.write_heartbeat(self.now - 30, [])
        hb = supervisor.jload(supervisor.HEARTBEAT, {})
        hb['pkg'] = beat_pkg
        hb['pid'] = 4242  # written by the supervisor that holds the lock
        supervisor.jsave(supervisor.HEARTBEAT, hb)
        with mock.patch.object(supervisor, 'code_fingerprint', return_value='new'), \
                mock.patch.object(supervisor, 'running_pid', side_effect=[4242, None, None]), \
                mock.patch.object(supervisor, 'live', return_value=True), \
                mock.patch.object(supervisor.os, 'kill') as kill, \
                mock.patch.object(supervisor.subprocess, 'Popen') as popen, \
                mock.patch.dict(os.environ, NIGHTLANE_SUP_NO_DAEMON='', NIGHTLANE_LANE=env_lane):
            supervisor.ensure()
        return kill, popen

    def test_heartbeat_names_the_package_folder(self):
        supervisor.write_heartbeat(self.now, [])
        self.assertEqual(supervisor.jload(supervisor.HEARTBEAT, {})['pkg'], supervisor.PKG_DIR)

    def test_same_copy_on_new_code_still_replaces_it(self):
        kill, popen = self.ensure(supervisor.PKG_DIR)
        kill.assert_called_once()
        popen.assert_called_once()

    def test_another_checkout_leaves_it_running(self):
        other = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, other, True)
        kill, popen = self.ensure(other)
        kill.assert_not_called()
        popen.assert_not_called()

    def test_a_lane_process_leaves_it_running(self):
        kill, popen = self.ensure(supervisor.PKG_DIR, env_lane='headless-x-1')
        kill.assert_not_called()
        popen.assert_not_called()

    def test_old_code_looks_at_the_supervisors_own_files(self):
        other = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, other, True)
        with open(os.path.join(other, 'a.py'), 'w') as f:
            f.write('x = 1\n')
        supervisor.jsave(supervisor.HEARTBEAT, {'ts': self.now, 'pid': 1, 'code': supervisor.code_fingerprint(other),
                                                'started': self.now, 'pkg': other})
        self.assertIsNone(supervisor.old_code())  # its own copy is unchanged, whatever this checkout looks like
        with open(os.path.join(other, 'b.py'), 'w') as f:
            f.write('')
        self.assertTrue(supervisor.old_code())


class SafePath(unittest.TestCase):
    """The runner and the hooks' fallback command import the installed copy, not the folder they start in."""

    def test_runner_argv(self):
        argv = headless.respawn_argv({'goal': 'g.md', 'cwd': '/x'})
        self.assertEqual(argv[1:1 + len(nightlane.SAFE_PATH) + 2], nightlane.SAFE_PATH + ['-m', 'nightlane'])

    @unittest.skipIf(sys.version_info < (3, 11), '-P needs Python 3.11')
    def test_cwd_checkout_is_not_imported(self):
        fake = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, fake, True)
        os.makedirs(os.path.join(fake, 'nightlane'))
        with open(os.path.join(fake, 'nightlane', '__init__.py'), 'w') as f:
            f.write("raise SystemExit('imported the checkout')\n")
        with mock.patch.object(init.shutil, 'which', return_value=None):
            cmd = init.base_command()
        r = subprocess.run(cmd + ' --version', shell=True, cwd=fake, capture_output=True, text=True,
                           timeout=_fsutil.scaled(60))
        self.assertNotIn('imported the checkout', r.stderr + r.stdout)
        self.assertIn(' -P -m nightlane', cmd)


if __name__ == '__main__':
    unittest.main()
