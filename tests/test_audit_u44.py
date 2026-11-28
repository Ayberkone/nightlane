"""v3 U44: fix from the Wave-5 newcomer walk-through.

After `autopilot run … --backend headless` (or from a shell outside the lane's tab), a plain `autopilot status` or
`autopilot stop` said only "autopilot not running in this tab". It now names the live/held lanes it can see, each
with the `AUTOPILOT_LANE=<id> autopilot <cmd>` line that reaches it, and never stops a lane it wasn't pointed at."""
import contextlib, io, json, os, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from autopilot import core  # noqa: E402


def lane(d, sid, status, goal='/x/AUTOPILOT-a.md'):
    with open(os.path.join(d, sid + '.json'), 'w') as f:
        json.dump({'status': status, 'goal': goal, 'cycle': 2, 'max_cycles': 9}, f)


class Hint(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__('shutil').rmtree(self.d, ignore_errors=True))
        env = {k: v for k, v in os.environ.items()
               if k not in ('AUTOPILOT_LANE', 'CMUX_SURFACE_ID', 'TMUX_PANE', 'HERDR_PANE_ID')}
        p = [mock.patch.dict(os.environ, env, clear=True), mock.patch.object(core, 'STATE_DIR', self.d),
             mock.patch.object(core, 'surface', lambda: 'no-such-tab')]
        for x in p:
            x.start()
            self.addCleanup(x.stop)

    def run_cli(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = core.cli(list(argv))
        return rc, buf.getvalue()

    def test_status_names_live_lanes(self):
        lane(self.d, 'headless-a-1', 'running')
        lane(self.d, 'pane-7', 'blocked', '/x/AUTOPILOT-b.md')
        lane(self.d, 'old', 'finished')
        with open(os.path.join(self.d, 'supervisor.json'), 'w') as f:
            json.dump({'queue': []}, f)
        rc, out = self.run_cli('status')
        self.assertEqual(rc, 0)
        self.assertIn('not running in this tab', out)
        self.assertIn('AUTOPILOT_LANE=headless-a-1 autopilot status', out)
        self.assertIn('AUTOPILOT_LANE=pane-7 autopilot status', out)
        self.assertIn('AUTOPILOT-a.md', out)
        self.assertNotIn('old', out)
        self.assertIn('status --all', out)

    def test_stop_hint_does_not_stop_others(self):
        lane(self.d, 'headless-a-1', 'running')
        rc, out = self.run_cli('stop')
        self.assertEqual(rc, 0)
        self.assertIn('AUTOPILOT_LANE=headless-a-1 autopilot stop', out)
        with open(os.path.join(self.d, 'headless-a-1.json')) as f:
            self.assertEqual(json.load(f)['status'], 'running')

    def test_no_lanes_no_hint(self):
        rc, out = self.run_cli('status')
        self.assertEqual(out.strip(), 'autopilot not running in this tab')

    def test_broken_file_ignored(self):
        with open(os.path.join(self.d, 'bad.json'), 'w') as f:
            f.write('{nope')
        lane(self.d, 'headless-a-1', 'paused')
        rc, out = self.run_cli('status')
        self.assertIn('AUTOPILOT_LANE=headless-a-1', out)


if __name__ == '__main__':
    unittest.main()
