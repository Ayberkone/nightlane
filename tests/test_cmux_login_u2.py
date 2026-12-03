"""W126 U2: under cmux, `install-launchd` writes nothing by default (cmux refuses programs started outside its tabs)
and points to `install-shell`; `--force` writes it anyway. Doctor: under cmux the `recovery:` fix is `install-shell`,
the rc block counts as ready, and a supervisor cmux refuses names a launchd plist as the cause with the bootout line.
Every test uses a temp HOME and temp LaunchAgents folder; nothing runs launchctl."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, shutil, sys, tempfile, unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from _fsutil import _wj  # noqa: E402

from nightlane import doctor, i18n  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402

PLIST = 'dev.nightlane.supervisor.plist'


class Base(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix='nl-home-')
        self.addCleanup(shutil.rmtree, self.home, True)
        self.agents = os.path.join(self.home, 'LaunchAgents')
        env = {'HOME': self.home, 'SHELL': '/bin/zsh', 'NIGHTLANE_LANG': 'en'}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        for k in ('ZDOTDIR', 'XDG_CONFIG_HOME', 'NIGHTLANE_BACKEND', 'NIGHTLANE_LAUNCHD_DIR', 'NIGHTLANE_SUP_AUTO_RECOVER',
                  'CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'CMUX_PANEL_ID', 'CMUX_TAB_ID', 'CMUX_SOCKET_PATH'):
            os.environ.pop(k, None)
        hb_dir = os.path.join(self.home, 'sup')
        os.makedirs(hb_dir)
        self.hb = os.path.join(hb_dir, 'heartbeat.json')
        p = mock.patch.object(sup, 'HEARTBEAT', self.hb)
        p.start()
        self.addCleanup(p.stop)

    def sup(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = sup.cli(list(argv))
        return rc, out.getvalue()

    def plist(self):
        os.makedirs(self.agents, exist_ok=True)
        path = os.path.join(self.agents, PLIST)
        with open(path, 'w') as f:
            f.write('<plist/>')
        return path

    def refused(self):
        _wj(self.hb, {'backends': {'cmux:': {'state': 'refused', 'name': 'cmux'}}})


class UnderCmux(Base):
    def test_tab_vars(self):
        self.assertFalse(sup.under_cmux({}))
        for k in ('CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'CMUX_SOCKET_PATH'):
            self.assertTrue(sup.under_cmux({k: 'x'}), k)

    def test_only_a_cli_path_is_not_a_tab(self):
        self.assertFalse(sup.under_cmux({'CMUX_BUNDLED_CLI_PATH': '/fake/cmux'}))

    def test_configured_backend(self):
        self.assertTrue(sup.under_cmux({'NIGHTLANE_BACKEND': 'cmux'}))
        self.assertFalse(sup.under_cmux({'NIGHTLANE_BACKEND': 'tmux'}))
        with mock.patch.dict(os.environ, {'NIGHTLANE_BACKEND': 'cmux'}):
            self.assertTrue(sup.under_cmux())


class InstallLaunchd(Base):
    def test_refuses_under_cmux_and_points_to_install_shell(self):
        with mock.patch.dict(os.environ, {'CMUX_SURFACE_ID': 'surf-1'}):
            rc, out = self.sup('install-launchd', '--dir', self.agents)
        self.assertEqual(rc, 1)
        self.assertFalse(os.path.exists(os.path.join(self.agents, PLIST)))
        self.assertIn('cmux', out)
        self.assertIn('only talks to programs started inside one of its tabs', out)
        self.assertIn('nightlane supervisor install-shell', out)
        self.assertIn('--force', out)

    def test_refuses_with_cmux_backend_configured(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_BACKEND': 'cmux'}):
            rc, _ = self.sup('install-launchd', '--dir', self.agents)
        self.assertEqual(rc, 1)
        self.assertFalse(os.path.exists(self.agents))

    def test_an_old_plist_gets_the_bootout_line(self):
        path = self.plist()
        with mock.patch.dict(os.environ, {'CMUX_SURFACE_ID': 'surf-1'}):
            rc, out = self.sup('install-launchd', '--dir', self.agents)
        self.assertEqual(rc, 1)
        self.assertIn(f'launchctl bootout gui/{os.getuid()}/dev.nightlane.supervisor', out)
        self.assertIn(path, out)

    def test_force_writes_it_anyway(self):
        with mock.patch.dict(os.environ, {'CMUX_SURFACE_ID': 'surf-1'}):
            rc, out = self.sup('install-launchd', '--dir', self.agents, '--force')
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(os.path.join(self.agents, PLIST)))
        self.assertIn('install-shell', out)  # still says it will be refused

    def test_outside_cmux_unchanged(self):
        rc, out = self.sup('install-launchd', '--dir', self.agents)
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(os.path.join(self.agents, PLIST)))
        self.assertIn('launchctl bootstrap', out)

    def test_turkish(self):
        with mock.patch.dict(os.environ, {'CMUX_SURFACE_ID': 'surf-1', 'NIGHTLANE_LANG': 'tr'}):
            _, out = self.sup('install-launchd', '--dir', self.agents)
        self.assertIn('install-shell', out)
        self.assertNotIn('only talks to programs', out)

    def test_strings_in_both_languages(self):
        for key in ('sup.launchd_cmux', 'sup.launchd_cmux_old', 'sup.launchd_cmux_forced'):
            self.assertIn(key, i18n.STRINGS['en'])
            self.assertIn(key, i18n.STRINGS['tr'])


class Recovery(Base):
    def check(self, env, platform='darwin'):
        return doctor.c_recovery(platform, dict(env, NIGHTLANE_LAUNCHD_DIR=self.agents, SHELL='/bin/zsh'))

    def test_cmux_without_block_says_install_shell(self):
        r = self.check({'CMUX_SURFACE_ID': 's'})
        self.assertEqual(r['status'], doctor.WARN)
        self.assertIn('cmux tab', r['detail'])
        self.assertIn('nightlane supervisor install-shell', r['fix'])
        self.assertNotIn('install-launchd', r['fix'])

    def test_cmux_with_block_is_ready(self):
        self.assertEqual(self.sup('install-shell')[0], 0)
        r = self.check({'CMUX_SURFACE_ID': 's'})
        self.assertEqual(r['status'], doctor.OK, r)
        self.assertTrue(r['detail'].startswith('ready'))

    def test_cmux_plist_does_not_count_and_is_named(self):
        self.assertEqual(self.sup('install-shell')[0], 0)
        path = self.plist()
        r = self.check({'CMUX_SURFACE_ID': 's'})
        self.assertEqual(r['status'], doctor.WARN)
        self.assertIn(path, r['detail'])
        self.assertIn(f'launchctl bootout gui/{os.getuid()}/dev.nightlane.supervisor', r['fix'])

    def test_cmux_plist_alone_is_not_ready(self):
        self.plist()
        r = self.check({'CMUX_SURFACE_ID': 's'})
        self.assertEqual(r['status'], doctor.WARN)
        self.assertIn('install-shell', r['fix'])

    def test_launchd_still_counts_elsewhere(self):
        self.plist()
        self.assertEqual(self.check({})['status'], doctor.OK)
        self.assertIn('install-launchd', doctor.c_recovery('darwin', {'NIGHTLANE_LAUNCHD_DIR': self.home})['fix'])

    def test_refused_names_the_launchd_job(self):
        path = self.plist()
        self.refused()
        r = self.check({})
        self.assertEqual(r['status'], doctor.WARN)
        self.assertIn('cannot reach cmux', r['detail'])
        self.assertIn(path, r['detail'])
        self.assertIn('launchctl bootout', r['fix'])

    def test_refused_without_plist_has_no_bootout(self):
        self.assertEqual(self.sup('install-shell')[0], 0)
        self.refused()
        r = self.check({'CMUX_SURFACE_ID': 's'})
        self.assertIn('cannot reach cmux', r['detail'])
        self.assertNotIn('launchctl', r['fix'])

    def test_cause_named_once(self):
        self.assertEqual(self.sup('install-shell')[0], 0)
        path = self.plist()
        self.refused()
        r = self.check({'CMUX_SURFACE_ID': 's'})
        self.assertEqual(r['detail'].count(path), 1, r['detail'])
        self.assertEqual(r['fix'].count('launchctl bootout'), 1, r['fix'])


class SupervisorLine(Base):
    def test_refused_names_the_launchd_job(self):
        path = self.plist()
        self.refused()
        with mock.patch.dict(os.environ, {'NIGHTLANE_LAUNCHD_DIR': self.agents}), \
                mock.patch.object(doctor, '_pid_running', return_value=4242), \
                mock.patch.object(sup, 'old_code', return_value=None), \
                mock.patch.object(sup, 'failing', return_value=[]), \
                mock.patch.object(sys, 'platform', 'darwin'):
            _wj(self.hb, {'ts': 1000, 'backends': {'cmux:': {'state': 'refused', 'name': 'cmux'}}})
            r = doctor.c_supervisor(now=1010)
        self.assertEqual(r['status'], doctor.WARN)
        self.assertIn('refuses the supervisor', r['detail'])
        self.assertIn(path, r['detail'])
        self.assertIn(f'launchctl bootout gui/{os.getuid()}/dev.nightlane.supervisor', r['fix'])

    def test_refused_without_plist_unchanged(self):
        self.refused()
        with mock.patch.dict(os.environ, {'NIGHTLANE_LAUNCHD_DIR': self.agents}), \
                mock.patch.object(doctor, '_pid_running', return_value=4242), \
                mock.patch.object(sup, 'old_code', return_value=None), \
                mock.patch.object(sup, 'failing', return_value=[]), \
                mock.patch.object(sys, 'platform', 'darwin'):
            _wj(self.hb, {'ts': 1000, 'backends': {'cmux:': {'state': 'refused', 'name': 'cmux'}}})
            r = doctor.c_supervisor(now=1010)
        self.assertNotIn('launchctl', r['fix'])


if __name__ == '__main__':
    unittest.main()
