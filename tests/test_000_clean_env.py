"""The suite must pass inside a running lane too (proof lane Ask, 29 Nov): with NIGHTLANE_LANE or NIGHTLANE_HEADLESS
set, commands under test acted on the real lane and 142 tests failed. tests/_fsutil clears every NIGHTLANE_* variable
except NIGHTLANE_TEST_* when imported; this module sorts first, so discovery imports it before any other test module."""
import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401


class CleanEnv(unittest.TestCase):
    def test_lane_vars_are_cleared(self):
        self.assertEqual([k for k in os.environ if k.startswith('NIGHTLANE_') and not k.startswith('NIGHTLANE_TEST_')
                          and k not in _fsutil.SUITE_VARS], [])

    def test_the_suite_never_touches_the_real_home(self):
        real = os.path.expanduser('~/.nightlane')
        for k in _fsutil.SANDBOX_VARS:
            self.assertTrue(os.environ[k].startswith(_fsutil.SANDBOX), k)
            self.assertFalse(os.environ[k].startswith(real), k)

    def test_the_sandbox_is_made_once_under_either_name(self):
        """19 Dec: a module imported it as `tests._fsutil`; the file ran a second time, the env moved to a second
        sandbox and the modules holding the first copy failed their sandbox checks."""
        code = ('import os, sys; sys.path[:0] = [%r, %r]; import _fsutil; first = os.environ["NIGHTLANE_STATE_DIR"]; '
                'import tests._fsutil as again; print(again is _fsutil, os.environ["NIGHTLANE_STATE_DIR"] == first)'
                % (HERE, os.path.dirname(HERE)))
        out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=_fsutil.scaled(60))
        self.assertEqual(out.stdout.split(), ['True', 'True'], out.stderr)

    def test_import_clears_all_but_the_suites_own_settings(self):
        env = dict(os.environ, NIGHTLANE_LANE='L1', NIGHTLANE_HEADLESS='1', NIGHTLANE_STATE_DIR='/nope',
                   NIGHTLANE_TEST_TIME_LIMIT='90')
        code = ('import os, sys; sys.path.insert(0, %r); import _fsutil; '
                'print(sorted(k for k in os.environ if k.startswith("NIGHTLANE_") and k not in _fsutil.SUITE_VARS), '
                'os.environ["NIGHTLANE_STATE_DIR"].startswith(_fsutil.SANDBOX))' % HERE)
        out = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.strip(), "['NIGHTLANE_TEST_TIME_LIMIT'] True")

    def test_every_test_module_loads_the_sandbox_before_nightlane(self):
        """30 Nov: a lane ran `-p 'test_*cmux_notify*.py'` alone; that module never imported _fsutil, so its
        supervisor.alert() test wrote `ALERT owner:x:1` to the real ~/.nightlane supervisor log 5 times (and the
        alert path sends Telegram). A lane often runs one module on its own, so each must load the sandbox itself,
        before anything from nightlane (supervisor.py fixes its paths at import)."""
        bad = []
        for name in sorted(os.listdir(HERE)):
            if not (name.startswith('test_') and name.endswith('.py')):
                continue
            with open(os.path.join(HERE, name)) as f:
                src = f.read()
            sandbox = src.find('import _fsutil') if 'import _fsutil' in src else src.find('from _fsutil import')
            first = min([i for i in (src.find('from nightlane'), src.find('import nightlane')) if i >= 0] or [len(src)])
            if sandbox < 0 or sandbox > first:
                bad.append(name)
        self.assertEqual(bad, [], 'import _fsutil before nightlane in these test modules')

    def test_every_test_module_loads_on_its_own_by_its_dotted_name(self):
        """22 Dec: `python3 -m unittest tests.test_pyproject_license` (how a lane runs one module) failed with
        "No module named '_fsutil'" in 5 modules. discover puts tests/ on sys.path; a dotted name does not, and
        those modules either added nothing or added the repo root. Each module adds tests/ itself, with the one
        standard line, before it imports the sandbox."""
        std = 'import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))'
        bad = []
        for name in sorted(os.listdir(HERE)):
            if not (name.startswith('test_') and name.endswith('.py')):
                continue
            with open(os.path.join(HERE, name)) as f:
                lines = f.read().splitlines()
            sandbox = next((i for i, ln in enumerate(lines)
                            if ln.startswith(('import _fsutil', 'from _fsutil import'))), None)
            if sandbox is None or not any(ln.startswith(std) for ln in lines[:sandbox]):
                bad.append(name)
        self.assertEqual(bad, [], f'put `{std}  # tests/` before `import _fsutil` in these test modules')

    def test_the_real_cmux_app_is_never_called(self):
        """22 Dec: run from a cmux tab (CMUX_BUNDLED_CLI_PATH set, the app's CLI on PATH), three test modules made 511
        calls to the owner's real cmux app. Inside the suite, and in a module run on its own from such a tab, `cmux`
        is the sandbox's stand-in: it answers "not available" and the real app is never asked."""
        from nightlane.backends.cmux import CmuxBackend
        b = CmuxBackend()
        self.assertEqual(b.exe(), 'cmux')
        self.assertEqual(shutil.which('cmux'), os.path.join(_fsutil.NO_CMUX_DIR, 'cmux'))
        r = b.run('tree', '--all', '--json')
        self.assertEqual((r.returncode, r.stdout), (1, ''))
        self.assertIsNone(b.down)  # it answered (with "no"): no test reads the terminal as down because of it
        fake_tab = dict(os.environ, CMUX_BUNDLED_CLI_PATH='/Applications/cmux.app/Contents/Resources/bin/cmux',
                        PATH='/Applications/cmux.app/Contents/Resources/bin' + os.pathsep + os.environ['PATH'])
        fake_tab = {k: v for k, v in fake_tab.items() if not k.startswith('NIGHTLANE_')}
        code = ('import os, shutil, sys; sys.path.insert(0, %r); import _fsutil; '
                'print(os.environ.get("CMUX_BUNDLED_CLI_PATH"), shutil.which("cmux") == '
                'os.path.join(_fsutil.NO_CMUX_DIR, "cmux"))' % HERE)
        out = subprocess.run([sys.executable, '-c', code], env=fake_tab, capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.split(), ['None', 'True'], out.stderr)

    def test_a_module_run_on_its_own_stays_in_the_sandbox(self):
        real_log = os.path.expanduser('~/.nightlane/state/supervisor/log')
        before = os.path.getsize(real_log) if os.path.exists(real_log) else None
        env = {k: v for k, v in os.environ.items() if not k.startswith('NIGHTLANE_')}
        subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', HERE, '-p', 'test_cmux_notify.py'],
                       env=env, capture_output=True, text=True, cwd=os.path.dirname(HERE))
        after = os.path.getsize(real_log) if os.path.exists(real_log) else None
        self.assertEqual(before, after, 'a single test module wrote to the real supervisor log')


if __name__ == '__main__':
    unittest.main()
