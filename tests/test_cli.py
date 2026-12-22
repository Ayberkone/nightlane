"""The `nightlane` console entry point, `python -m nightlane`, and the hooks/ + scripts/ back-compat shims."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, io, json, os, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import __version__, cli  # noqa: E402


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=os.path.join(self.tmp, 'state'), NIGHTLANE_NO_NOTIFY='1',
                        NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_SUP_NO_DAEMON='1', PYTHONPATH=ROOT)
        self.env.pop('CMUX_SURFACE_ID', None); self.env.pop('TMUX_PANE', None); self.env.pop('TMUX', None); self.env.pop('HERDR_PANE_ID', None)
        os.makedirs(self.env['NIGHTLANE_STATE_DIR'])

    def run_(self, *argv, stdin=None, cwd=None):
        return subprocess.run(list(argv), input=stdin, capture_output=True, text=True, env=self.env,
                              timeout=_fsutil.scaled(60), cwd=cwd or self.tmp)

    def test_help_is_short_and_lists_the_everyday_commands(self):
        """A first-time user sees ~6 commands with one line each, and where the rest live."""
        r = self.run_(sys.executable, '-m', 'nightlane', '--help')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertLess(len(r.stdout.splitlines()), 25)
        self.assertEqual(cli.EVERYDAY, ('demo', 'init', 'plan', 'run', 'status', 'report', 'verify'))
        listed = [ln.split()[0] for ln in r.stdout.splitlines() if ln.startswith('  ') and not ln.startswith('   ')
                  and not ln.strip().startswith('-')]
        self.assertEqual(listed, list(cli.EVERYDAY))
        self.assertIn('nightlane help all', r.stdout)
        for word in ('supervisor', 'statusline', 'headless', 'hook-', 'plugin-hook'):
            self.assertNotIn(word, r.stdout)

    def test_help_all_lists_every_public_command_and_no_internal_one(self):
        r = self.run_(sys.executable, '-m', 'nightlane', 'help', 'all')
        self.assertEqual(r.returncode, 0, r.stderr)
        for word in cli.PUBLIC:
            self.assertRegex(r.stdout, rf'(?m)^  (\S+ \| )*{word}\b', word)
        self.assertNotIn('hook-', r.stdout)
        for word in cli.INTERNAL:
            self.assertNotRegex(r.stdout, rf'(?m)^  (\S+ \| )*{word}\b', word)

    def test_every_public_command_is_dispatched(self):
        """PUBLIC must not drift from what main() accepts: no public name falls through to 'unknown command'."""
        for word in cli.PUBLIC:
            self.assertIn(word, cli.DISPATCHED, word)

    def test_hidden_commands_still_work(self):
        r = self.run_(sys.executable, '-m', 'nightlane', 'hook-stop', stdin='{}')
        self.assertEqual(r.returncode, 0)

    def test_sub_help_is_unchanged_for_commands_without_their_own(self):
        r = self.run_(sys.executable, '-m', 'nightlane', 'supervisor', '--help')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('usage: nightlane supervisor', r.stdout)
        self.assertIn('zero-token watchdog', r.stdout)

    def test_no_args_prints_help(self):
        self.assertEqual(self.run_(sys.executable, '-m', 'nightlane').returncode, 0)

    def test_version(self):
        r = self.run_(sys.executable, '-m', 'nightlane', '--version')
        self.assertEqual(r.stdout.strip(), f'nightlane {__version__}')

    def test_unknown_command_exits_2(self):
        r = self.run_(sys.executable, '-m', 'nightlane', 'nope')
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown command 'nope'", r.stderr)

    def test_status_all_forwards_to_the_lane_module(self):
        st = {'status': 'running', 'goal': '/x/NIGHTLANE-demo.md', 'cycle': 2, 'max_cycles': 9}
        with open(os.path.join(self.env['NIGHTLANE_STATE_DIR'], 'S1.json'), 'w') as f:
            json.dump(st, f)
        r = self.run_(sys.executable, '-m', 'nightlane', 'status', '--all')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('NIGHTLANE-demo.md', r.stdout)

    def test_hook_outside_a_terminal_tab_is_silent_and_exits_0(self):
        r = self.run_(sys.executable, '-m', 'nightlane', 'hook-stop', stdin='{}')
        self.assertEqual((r.returncode, r.stdout), (0, ''))

    def test_hook_errors_never_break_the_session(self):
        import nightlane.core as core
        saved = core.cli
        core.cli = lambda argv: 1 / 0
        err = io.StringIO()  # the error is on purpose: keep its line out of every Verify-all's output
        try:
            with contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(['hook-stop']), 0)
        finally:
            core.cli = saved
        self.assertEqual(err.getvalue(), 'nightlane hook error: division by zero\n')

    def test_supervisor_status(self):
        r = self.run_(sys.executable, '-m', 'nightlane', 'supervisor', 'status')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('supervisor: NOT running', r.stdout)

    def test_dashboard_defaults_to_all(self):
        out = os.path.join(self.tmp, 'dash')
        self.env['NIGHTLANE_DASHBOARD_DIR'] = out
        self.env.pop('NIGHTLANE_CHAINS_ROOT', None)
        r = self.run_(sys.executable, '-m', 'nightlane', 'dashboard')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), os.path.join(out, 'index.html'))

    def test_statusline_survives_garbage(self):
        r = self.run_(sys.executable, '-m', 'nightlane', 'statusline', stdin='not json')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.strip())


class Shims(unittest.TestCase):
    """Old `python3 ~/nightlane/hooks/nightlane.py …` commands (settings.json, launch scripts) must keep working."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_SUP_NO_DAEMON='1')
        self.env.pop('CMUX_SURFACE_ID', None); self.env.pop('TMUX_PANE', None); self.env.pop('TMUX', None); self.env.pop('HERDR_PANE_ID', None)
        self.env.pop('PYTHONPATH', None)

    def script(self, rel, *args, stdin=None):
        # -I: no PYTHONPATH, no cwd on sys.path — the shim must find the package on its own
        return subprocess.run([sys.executable, '-I', os.path.join(ROOT, rel), *args], input=stdin, capture_output=True,
                              text=True, env=self.env, timeout=_fsutil.scaled(60), cwd=self.tmp)

    def test_hook_shim_runs_the_package_hook(self):
        r = self.script('hooks/nightlane.py', 'hook-prompt', stdin=json.dumps({'prompt': 'hello'}))
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.script('hooks/nightlane.py', 'status', '--all')
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_supervisor_shim(self):
        r = self.script('hooks/nightlane_supervisor.py', 'status')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('supervisor:', r.stdout)

    def test_script_shims(self):
        r = self.script('scripts/statusline-tee.py', stdin='{}')
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.script('scripts/dashboard_data.py')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('"schema"', r.stdout)

    def test_importing_a_shim_hands_out_the_real_module(self):
        code = ('import sys; sys.path.insert(0, sys.argv[1]); import goalfile, nightlane_supervisor as s; '
                'import nightlane.goalfile as g; print(goalfile is g, s.__name__)')
        r = subprocess.run([sys.executable, '-I', '-c', code, os.path.join(ROOT, 'hooks')], capture_output=True,
                           text=True, env=self.env, timeout=_fsutil.scaled(60))
        self.assertEqual(r.stdout.split(), ['True', 'nightlane.supervisor'], r.stderr)


if __name__ == '__main__':
    unittest.main()
