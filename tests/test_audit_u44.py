"""v3 U44: fix from the Wave-5 newcomer walk-through.

After `nightlane run … --backend headless` (or from a shell outside the lane's tab), a plain `nightlane status` or
`nightlane stop` said only "nightlane not running in this tab". It now names the live/held lanes it can see, each
with the `NIGHTLANE_LANE=<id> nightlane <cmd>` line that reaches it, and never stops a lane it wasn't pointed at."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, io, json, os, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core  # noqa: E402


def lane(d, sid, status, goal='/x/NIGHTLANE-a.md'):
    with open(os.path.join(d, sid + '.json'), 'w') as f:
        json.dump({'status': status, 'goal': goal, 'cycle': 2, 'max_cycles': 9}, f)


class Hint(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__('shutil').rmtree(self.d, ignore_errors=True))
        env = {k: v for k, v in os.environ.items()
               if k not in ('NIGHTLANE_LANE', 'CMUX_SURFACE_ID', 'TMUX_PANE', 'HERDR_PANE_ID')}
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
        lane(self.d, 'pane-7', 'blocked', '/x/NIGHTLANE-b.md')
        lane(self.d, 'old', 'finished')
        with open(os.path.join(self.d, 'supervisor.json'), 'w') as f:
            json.dump({'queue': []}, f)
        rc, out = self.run_cli('status')
        self.assertEqual(rc, 0)
        self.assertIn('nothing running: no lane runs in this tab', out)
        self.assertIn('NIGHTLANE_LANE=headless-a-1 nightlane status', out)
        self.assertIn('NIGHTLANE_LANE=pane-7 nightlane status', out)
        self.assertIn('NIGHTLANE-a.md', out)
        self.assertNotIn('old', out)
        self.assertIn('status --all', out)

    def test_stop_hint_does_not_stop_others(self):
        lane(self.d, 'headless-a-1', 'running')
        rc, out = self.run_cli('stop')
        self.assertEqual(rc, 0)
        self.assertIn('NIGHTLANE_LANE=headless-a-1 nightlane stop', out)
        with open(os.path.join(self.d, 'headless-a-1.json')) as f:
            self.assertEqual(json.load(f)['status'], 'running')

    def test_no_lanes_no_hint(self):
        rc, out = self.run_cli('status')
        self.assertEqual(out.strip(), 'nothing running: no lane runs in this tab')

    def test_broken_file_ignored(self):
        with open(os.path.join(self.d, 'bad.json'), 'w') as f:
            f.write('{nope')
        lane(self.d, 'headless-a-1', 'paused')
        rc, out = self.run_cli('status')
        self.assertIn('NIGHTLANE_LANE=headless-a-1', out)


if __name__ == '__main__':
    unittest.main()
