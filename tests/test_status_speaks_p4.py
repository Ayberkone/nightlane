"""wave6-polish U4: `nightlane status` speaks like stop/pause. With no lane in this tab: "nothing running: no lane
runs in this tab" (plus the hint about lanes elsewhere). With a lane: the first line says its state and the next
command. `status --json` is unchanged (the raw state)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, io, json, os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core  # noqa: E402


class StatusSpeaks(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        env = {k: v for k, v in os.environ.items()
               if k not in ('NIGHTLANE_LANE', 'CMUX_SURFACE_ID', 'TMUX_PANE', 'HERDR_PANE_ID')}
        for p in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(core, 'STATE_DIR', self.d),
                  mock.patch.object(core, 'surface', lambda: 'TAB')):
            p.start()
            self.addCleanup(p.stop)

    def lane(self, status, sid='TAB', **kw):
        st = dict({'status': status, 'goal': '/x/NIGHTLANE-a.md', 'cycle': 2, 'max_cycles': 9}, **kw)
        with open(os.path.join(self.d, sid + '.json'), 'w') as f:
            json.dump(st, f)
        return st

    def first(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = core.cli(['status', *argv])
        self.assertEqual(rc, 0)
        return buf.getvalue().splitlines()[0], buf.getvalue()

    def test_no_lane(self):
        line, out = self.first()
        self.assertEqual(out.strip(), 'nothing running: no lane runs in this tab')

    def test_no_lane_keeps_the_hint_about_lanes_elsewhere(self):
        self.lane('running', sid='headless-a-1')
        line, out = self.first()
        self.assertEqual(line, 'nothing running: no lane runs in this tab')
        self.assertIn('NIGHTLANE_LANE=headless-a-1 nightlane status', out)

    def test_running(self):
        self.lane('running')
        line, _ = self.first()
        self.assertTrue(line.startswith('nightlane running at cycle 2/9'), line)
        self.assertIn('nightlane pause holds it, nightlane stop ends it', line)

    def test_paused(self):
        self.lane('paused')
        line, _ = self.first()
        self.assertTrue(line.startswith('nightlane paused at cycle 2/9'), line)
        self.assertIn('nightlane unpause continues, nightlane stop ends it', line)

    def test_stalled_and_held_say_resume(self):
        for status in ('stalled', 'blocked', 'quarantined'):
            self.lane(status)
            line, _ = self.first()
            self.assertTrue(line.startswith(f'nightlane {status} at cycle 2/9'), line)
            self.assertIn('nightlane resume continues, nightlane stop ends it', line)

    def test_ended(self):
        self.lane('finished', finished_reason='model reported DONE')
        line, _ = self.first()
        self.assertTrue(line.startswith('nightlane ended at cycle 2/9 (model reported DONE)'), line)
        self.assertIn('nightlane report shows what it did', line)

    def test_goal_under_home_keeps_the_tilde_bare(self):
        # a quoted '~/…' is not expanded by the shell, so a pasted command would miss the file
        from nightlane import verify
        home = os.path.expanduser('~')
        with mock.patch('os.getcwd', lambda: '/'):
            self.assertEqual(verify.short_arg(os.path.join(home, 'r', 'G.md')), '~/r/G.md')
            self.assertEqual(verify.short_arg(os.path.join(home, 'my r', 'G.md')), "~/'my r/G.md'")
            self.assertEqual(verify.short_arg('/no where/G.md'), "'/no where/G.md'")
        self.lane('running', goal=os.path.join(home, 'r', 'NIGHTLANE-a.md'))
        _, out = self.first()
        self.assertIn('goal: ~/r/NIGHTLANE-a.md', out.splitlines())

    def test_json_is_the_raw_state(self):
        st = self.lane('running')
        _, out = self.first('--json')
        self.assertEqual(json.loads(out), st)


if __name__ == '__main__':
    unittest.main()
