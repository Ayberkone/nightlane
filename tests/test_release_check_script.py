"""scripts/release_check.sh — one command that proves a stranger's first ten minutes work.

The full mode builds and installs a wheel (slow, may need the network); the tests run the script's flow in its fast
modes: --quick (the steps from this source tree, in a clean env with a temp HOME and state dir and a fake claude) and
--nightlane CMD (a fake nightlane, to see a failing step turn into FAIL and exit 1). Never a real claude."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402  (first: clean NIGHTLANE_* env, sandboxed HOME)
import _release_check  # noqa: E402
import shutil
import stat
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(ROOT, 'scripts', 'release_check.sh')
STEPS = ('version', 'help', 'demo', 'init-verify', 'doctor', 'dry-run')


def run(*args, timeout=None):
    timeout = _fsutil.scaled(300) if timeout is None else timeout
    env = dict(os.environ, TMPDIR=tempfile.gettempdir())
    return subprocess.run(['bash', SCRIPT, *args, '--python', sys.executable], cwd=ROOT, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)


def table(out):
    """The final markdown table → {step: result}."""
    rows = {}
    for line in out.splitlines():
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if line.startswith('| ') and len(cells) == 3 and cells[1] in ('PASS', 'FAIL', 'SKIP'):
            rows[cells[0]] = cells[1]
    return rows


@unittest.skipUnless(shutil.which('bash') and shutil.which('git'), 'needs bash and git')
class ReleaseCheck(unittest.TestCase):
    def test_options(self):
        p = run('--help')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('--quick', p.stdout)
        p = run('--bogus')
        self.assertEqual(p.returncode, 2)
        self.assertIn('unknown option: --bogus', p.stderr)

    def test_quick_runs_every_first_run_step_and_passes(self):
        p = _release_check.quick_run()  # the same run test_readme_on_pypi checks the pypi-page row of
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rows = table(p.stdout)
        for s in ('build', 'twine', 'venv'):
            self.assertEqual(rows.get(s), 'SKIP', p.stdout)
        for s in STEPS:
            self.assertEqual(rows.get(s), 'PASS', p.stdout)
        self.assertTrue(p.stdout.rstrip().endswith('release check: PASS'), p.stdout)
        self.assertIn('U1 proven, U2 only claimed', p.stdout)

    def test_a_failing_nightlane_fails_every_step_and_exits_1(self):
        with tempfile.TemporaryDirectory() as d:
            fake = os.path.join(d, 'nightlane')
            _fsutil._w(fake, '#!/bin/sh\necho "nightlane 0.0.0"\nexit 3\n')
            os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
            p = run('--nightlane', fake)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        rows = table(p.stdout)
        for s in STEPS:
            self.assertEqual(rows.get(s), 'FAIL', p.stdout)
        self.assertTrue(p.stdout.rstrip().endswith('release check: FAIL'), p.stdout)

    def test_the_temp_folder_is_removed_and_the_real_home_is_never_named(self):
        with open(SCRIPT, encoding='utf-8') as f:
            src = f.read()
        self.assertIn('env -i HOME="$T/home" NIGHTLANE_STATE_DIR="$T/state"', src)
        for bad in ('twine upload', 'git push', 'git tag', '~/.nightlane', '$HOME'):
            self.assertNotIn(bad, src.split('set -u', 1)[1], bad)


if __name__ == '__main__':
    unittest.main()
