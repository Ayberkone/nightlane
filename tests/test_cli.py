"""v3 U4: the `autopilot` console entry point, `python -m autopilot`, and the hooks/ + scripts/ back-compat shims."""
import json, os, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from autopilot import __version__, cli  # noqa: E402


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = dict(os.environ, AUTOPILOT_STATE_DIR=os.path.join(self.tmp, 'state'), AUTOPILOT_NO_NOTIFY='1',
                        AUTOPILOT_DRY_SPAWN='1', AUTOPILOT_SUP_NO_DAEMON='1', PYTHONPATH=ROOT)
        self.env.pop('CMUX_SURFACE_ID', None); self.env.pop('TMUX_PANE', None); self.env.pop('TMUX', None); self.env.pop('HERDR_PANE_ID', None)
        os.makedirs(self.env['AUTOPILOT_STATE_DIR'])

    def run_(self, *argv, stdin=None, cwd=None):
        return subprocess.run(list(argv), input=stdin, capture_output=True, text=True, env=self.env, timeout=60,
                              cwd=cwd or self.tmp)

    def test_help_lists_every_command_group(self):
        r = self.run_(sys.executable, '-m', 'autopilot', '--help')
        self.assertEqual(r.returncode, 0, r.stderr)
        for word in ('start', 'status', 'report', 'supervisor', 'dashboard', 'statusline', 'hook-stop'):
            self.assertIn(word, r.stdout)

    def test_no_args_prints_help(self):
        self.assertEqual(self.run_(sys.executable, '-m', 'autopilot').returncode, 0)

    def test_version(self):
        r = self.run_(sys.executable, '-m', 'autopilot', '--version')
        self.assertEqual(r.stdout.strip(), f'autopilot {__version__}')

    def test_unknown_command_exits_2(self):
        r = self.run_(sys.executable, '-m', 'autopilot', 'nope')
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown command 'nope'", r.stderr)

    def test_status_all_forwards_to_the_lane_module(self):
        st = {'status': 'running', 'goal': '/x/AUTOPILOT-demo.md', 'cycle': 2, 'max_cycles': 9}
        with open(os.path.join(self.env['AUTOPILOT_STATE_DIR'], 'S1.json'), 'w') as f:
            json.dump(st, f)
        r = self.run_(sys.executable, '-m', 'autopilot', 'status', '--all')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('AUTOPILOT-demo.md', r.stdout)

    def test_hook_outside_a_terminal_tab_is_silent_and_exits_0(self):
        r = self.run_(sys.executable, '-m', 'autopilot', 'hook-stop', stdin='{}')
        self.assertEqual((r.returncode, r.stdout), (0, ''))

    def test_hook_errors_never_break_the_session(self):
        import autopilot.core as core
        saved = core.cli
        core.cli = lambda argv: 1 / 0
        try:
            self.assertEqual(cli.main(['hook-stop']), 0)
        finally:
            core.cli = saved

    def test_supervisor_status(self):
        r = self.run_(sys.executable, '-m', 'autopilot', 'supervisor', 'status')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('supervisor: NOT running', r.stdout)

    def test_dashboard_defaults_to_all(self):
        out = os.path.join(self.tmp, 'dash')
        self.env['AUTOPILOT_DASHBOARD_DIR'] = out
        self.env.pop('AUTOPILOT_CHAINS_ROOT', None)
        r = self.run_(sys.executable, '-m', 'autopilot', 'dashboard')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), os.path.join(out, 'index.html'))

    def test_statusline_survives_garbage(self):
        r = self.run_(sys.executable, '-m', 'autopilot', 'statusline', stdin='not json')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.strip())


class Shims(unittest.TestCase):
    """Old `python3 ~/autopilot/hooks/autopilot.py …` commands (settings.json, launch scripts) must keep working."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = dict(os.environ, AUTOPILOT_STATE_DIR=self.tmp, AUTOPILOT_NO_NOTIFY='1', AUTOPILOT_SUP_NO_DAEMON='1')
        self.env.pop('CMUX_SURFACE_ID', None); self.env.pop('TMUX_PANE', None); self.env.pop('TMUX', None); self.env.pop('HERDR_PANE_ID', None)
        self.env.pop('PYTHONPATH', None)

    def script(self, rel, *args, stdin=None):
        # -I: no PYTHONPATH, no cwd on sys.path — the shim must find the package on its own
        return subprocess.run([sys.executable, '-I', os.path.join(ROOT, rel), *args], input=stdin, capture_output=True,
                              text=True, env=self.env, timeout=60, cwd=self.tmp)

    def test_hook_shim_runs_the_package_hook(self):
        r = self.script('hooks/autopilot.py', 'hook-prompt', stdin=json.dumps({'prompt': 'hello'}))
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.script('hooks/autopilot.py', 'status', '--all')
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_supervisor_shim(self):
        r = self.script('hooks/autopilot_supervisor.py', 'status')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('supervisor:', r.stdout)

    def test_script_shims(self):
        r = self.script('scripts/statusline-tee.py', stdin='{}')
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.script('scripts/dashboard_data.py')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('"schema"', r.stdout)

    def test_importing_a_shim_hands_out_the_real_module(self):
        code = ('import sys; sys.path.insert(0, sys.argv[1]); import goalfile, autopilot_supervisor as s; '
                'import autopilot.goalfile as g; print(goalfile is g, s.__name__)')
        r = subprocess.run([sys.executable, '-I', '-c', code, os.path.join(ROOT, 'hooks')], capture_output=True,
                           text=True, env=self.env, timeout=60)
        self.assertEqual(r.stdout.split(), ['True', 'autopilot.supervisor'], r.stderr)


if __name__ == '__main__':
    unittest.main()
