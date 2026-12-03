"""Env overrides added when nightlane was extracted into a standalone repo (27 Nov 2026)."""
import json, os, subprocess, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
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

    def test_overnight_nudge_names_goal_dir_and_the_start_command(self):
        r = subprocess.run([sys.executable, HOOK, 'hook-prompt'], input=json.dumps({'prompt': 'work overnight please'}),
                           capture_output=True, text=True, env=dict(self.env, NIGHTLANE_GOAL_DIR='plans/x'))
        ctx = json.loads(r.stdout)['hookSpecificOutput']['additionalContext']
        self.assertIn('`plans/x/NIGHTLANE-<slug>.md`', ctx)
        # the nudge names the installed command, not this script's path (an agent runs `nightlane start`)
        self.assertIn('`nightlane start <that file>', ctx)


if __name__ == '__main__':
    unittest.main()
