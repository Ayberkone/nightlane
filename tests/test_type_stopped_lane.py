"""A cmux tab kept getting prompts after its lane had stopped. `nightlane type` (the spawn
script's one way into a tab, also run by hand) types nothing into a finished, stopped or quarantined lane, says why
in one line and exits 1. The lane's own final summary (spawned after it finished) still gets typed (the stopped-lane rule)."""
import json, os, stat, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _w  # noqa: E402

CORE = os.path.join(ROOT, 'nightlane', 'core.py')
FAKE = '''#!/usr/bin/env python3
import json, os, sys
open(os.path.join(os.environ["FAKE_DIR"], "calls"), "a").write(json.dumps(sys.argv[1:]) + "\\n")
'''


class TypeRespectsAStoppedLane(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        exe = os.path.join(self.tmp, 'cmux'); _w(exe, FAKE)
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('NIGHTLANE_', 'CMUX_', 'TMUX', 'HERDR_'))}
        self.env.update(HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_DASHBOARD_DIR=self.tmp,
                        NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_NO_CAFFEINATE='1', NIGHTLANE_SUP_NO_DAEMON='1',
                        CMUX_BUNDLED_CLI_PATH=exe, CMUX_SURFACE_ID='S1', FAKE_DIR=self.tmp)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md'); _w(self.goal, '# goal\n- [ ] U1 a\n')
        r = self.run_('start', self.goal, NIGHTLANE_DRY_SPAWN='1')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def run_(self, *a, **extra):
        return subprocess.run([sys.executable, CORE, *a], env=dict(self.env, **extra), capture_output=True, text=True)

    def sends(self):
        p = os.path.join(self.tmp, 'calls')
        calls = [json.loads(x) for x in _r(p).splitlines()] if os.path.exists(p) else []
        return [c for c in calls if c[0] in ('send', 'paste')]

    def state(self):
        return json.loads(_r(os.path.join(self.tmp, 'S1.json')))

    def set_state(self, **kw):
        st = self.state(); st.update(kw)
        _w(os.path.join(self.tmp, 'S1.json'), json.dumps(st))

    def test_running_lane_is_typed_into(self):
        self.assertEqual(self.run_('type', 'cmux', 'S1', 'clear').returncode, 0)
        self.assertEqual(self.run_('type', 'cmux', 'S1', 'paste', 'go on').returncode, 0)
        self.assertEqual(len(self.sends()), 2)

    def test_stopped_lane_gets_nothing(self):
        self.assertEqual(self.run_('stop').returncode, 0)
        for what in (('clear',), ('paste', 'go on')):
            r = self.run_('type', 'cmux', 'S1', *what)
            self.assertEqual(r.returncode, 1)
            lines = (r.stdout + r.stderr).strip().splitlines()
            self.assertEqual(len(lines), 1, lines)
            self.assertIn('has finished (stopped by command)', lines[0])
            self.assertIn('nothing typed', lines[0])
        self.assertEqual(self.sends(), [])

    def test_the_console_script_forwards_type(self):
        r = subprocess.run([sys.executable, '-m', 'nightlane', 'type', 'cmux', 'S1', 'paste', 'go on'], cwd=ROOT,
                           env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.sends()), 1)

    def test_quarantined_lane_gets_nothing(self):
        self.set_state(status='quarantined', quarantined={'reason': '5 restarts in 2 h'})
        r = self.run_('type', 'cmux', 'S1', 'paste', 'go on')
        self.assertEqual(r.returncode, 1)
        self.assertIn('is quarantined (5 restarts in 2 h)', r.stderr)
        self.assertIn('nightlane resume', r.stderr)
        self.assertEqual(self.sends(), [])

    def test_an_old_spawn_cannot_type_after_the_stop(self):
        tok = self.state().get('spawn') or 'S1:1:running:1'
        self.set_state(spawn=tok)
        self.assertEqual(self.run_('stop').returncode, 0)
        r = self.run_('type', 'cmux', 'S1', 'paste', 'go on', NIGHTLANE_SPAWN=tok)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.sends(), [])

    def test_the_final_summary_is_still_typed(self):
        _w(self.goal, '# goal\n- [x] U1 a\n')  # a DONE with units open is refused; U1 counts as ticked before the
        self.set_state(ticked_before=['U1'],       # cycle, so the finish is not held behind this cycle's tick checks
                       no_review=True)             # (or a review round: this test is about the summary)
        _w(self.goal[:-3] + '-PROGRESS.md', '- did a unit\n')
        fast = dict(NIGHTLANE_ACK_WAIT='0', NIGHTLANE_CLEAR_DELAY='0', NIGHTLANE_PASTE_DELAY='0',
                    NIGHTLANE_STALL_WAIT='0', NIGHTLANE_STALL_RETRIES='0', NIGHTLANE_DOWN_WAIT='0')
        r = subprocess.run([sys.executable, CORE, 'hook-stop'],
                           input=json.dumps({'last_assistant_message': 'all done\nNIGHTLANE: DONE'}),
                           env=dict(self.env, **fast), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()['status'], 'finished')
        tok = self.state()['spawn']
        self.assertEqual(tok.split(':')[2], 'finished')
        log = os.path.join(self.tmp, 'S1.log')
        for _ in range(600):  # the spawn script runs on its own; wait until it gave up waiting for an ack
            if os.path.exists(log) and 'GAVE UP' in _r(log):
                break
            time.sleep(0.05)
        kinds = [c[0] for c in self.sends()]
        self.assertIn('send', kinds)  # the /clear
        self.assertIn('paste', kinds)  # the summary prompt
        # by hand (no spawn token) the finished lane still refuses
        n = len(self.sends())
        self.assertEqual(self.run_('type', 'cmux', 'S1', 'paste', 'more').returncode, 1)
        self.assertEqual(len(self.sends()), n)


if __name__ == '__main__':
    unittest.main()
