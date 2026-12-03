"""W21: `doctor` says when `nightlane` is installed but not on PATH (pipx without `pipx ensurepath`)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, shutil, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from nightlane import doctor  # noqa: E402


class Cli(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)

    def test_on_path(self):
        r = doctor.c_cli(lambda exe: '/usr/local/bin/nightlane', self.home)
        self.assertEqual(r['status'], doctor.OK)

    def test_pipx_bin_off_path(self):
        os.makedirs(os.path.join(self.home, '.local', 'bin'))
        open(os.path.join(self.home, '.local', 'bin', 'nightlane'), 'w').close()
        r = doctor.c_cli(lambda exe: None, self.home)
        self.assertEqual(r['status'], doctor.WARN)
        self.assertIn('pipx ensurepath', r['fix'])

    def test_checkout_is_fine(self):
        with mock.patch.object(doctor.sys, 'prefix', '/usr'):
            r = doctor.c_cli(lambda exe: None, self.home)
        self.assertEqual(r['status'], doctor.OK)
        self.assertIn('running from', r['detail'])

    def test_stale_bare_hook_says_ensurepath(self):
        import json
        path = os.path.join(self.home, 'settings.json')
        with open(path, 'w') as f:
            json.dump({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'nightlane hook-stop'}]}]}}, f)
        with mock.patch.object(doctor, 'settings_files', return_value=[('project', path)]):
            rs = doctor.c_hooks(self.home, which=lambda exe: None)
        [r] = [x for x in rs if 'not found' in x['detail']]
        self.assertIn('pipx ensurepath', r['fix'])

if __name__ == '__main__':
    unittest.main()
