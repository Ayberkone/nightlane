"""Env overrides added when nightlane was extracted into a standalone repo (27 Nov 2026)."""
import json, os, subprocess, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(HERE, '..', 'nightlane', 'chain_status_page.py')
HOOK = os.path.join(HERE, '..', 'nightlane', 'core.py')


class Overrides(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=os.path.join(self.tmp, 'state'), NIGHTLANE_NO_NOTIFY='1',
                        CMUX_SURFACE_ID='SURF-OV', NIGHTLANE_DRY_SPAWN='1')
        self.env.pop('NIGHTLANE_CHAINS_ROOT', None)

    def test_dashboard_writes_to_override_dir_without_chains_root(self):
        out = os.path.join(self.tmp, 'dash')
        r = subprocess.run([sys.executable, PAGE, '--all'], capture_output=True, text=True,
                           env=dict(self.env, NIGHTLANE_DASHBOARD_DIR=out))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), os.path.join(out, 'index.html'))
        self.assertIn('<html', _r(os.path.join(out, 'index.html')))

    def nudge(self, path):
        r = subprocess.run([sys.executable, HOOK, 'hook-prompt'], input=json.dumps({'prompt': 'work overnight please'}),
                           capture_output=True, text=True, env=dict(self.env, NIGHTLANE_GOAL_DIR='plans/x', PATH=path))
        return json.loads(r.stdout)['hookSpecificOutput']['additionalContext']

    def path_without_nightlane(self):
        """This PATH minus every directory holding a `nightlane` (CI has none installed; a developer usually does)."""
        dirs = os.environ.get('PATH', '').split(os.pathsep)
        return os.pathsep.join(d for d in dirs if d and not os.access(os.path.join(d, 'nightlane'), os.X_OK))

    def test_overnight_nudge_names_goal_dir_and_the_start_command(self):
        bin_ = os.path.join(self.tmp, 'bin')
        os.makedirs(bin_)
        with open(os.path.join(bin_, 'nightlane'), 'w') as f:
            f.write('#!/bin/sh\nexit 0\n')
        os.chmod(os.path.join(bin_, 'nightlane'), 0o755)
        ctx = self.nudge(bin_ + os.pathsep + self.path_without_nightlane())
        self.assertIn('`plans/x/NIGHTLANE-<slug>.md`', ctx)
        # the nudge names the installed command, not this script's path (an agent runs `nightlane start`)
        self.assertIn('`nightlane start <that file>', ctx)

    def test_without_nightlane_on_path_the_nudge_names_this_script(self):
        ctx = self.nudge(self.path_without_nightlane())  # a checkout run without installing: the command still works
        self.assertIn(f"`python3 {os.path.abspath(HOOK)} start <that file>", ctx)

if __name__ == '__main__':
    unittest.main()
