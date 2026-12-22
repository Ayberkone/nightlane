"""A lane was stopped with `nightlane stop` while cmux was down; when cmux came back its old tab still
got the resume prompt. The real path: `stop` → finish() kept the spawn token, so the spawn script (waiting on the
dead cmux) still saw itself as current and pasted once cmux answered. After stop, nothing types into that tab."""
import json, os, stat, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _w  # noqa: E402

CORE = os.path.join(ROOT, 'nightlane', 'core.py')

# a cmux that refuses to connect while the file `down` exists, and logs every call that got through
FAKE = '''#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_DIR"]
if sys.argv[1] in ("send", "paste"):
    open(os.path.join(d, "tries"), "a").write("x")
    if os.path.exists(os.path.join(d, "down")):
        sys.stderr.write("Error: Failed to connect to socket /tmp/cmux.sock: Connection refused\\n")
        sys.exit(1)
open(os.path.join(d, "calls"), "a").write(json.dumps(sys.argv[1:]) + "\\n")
'''


class StoppedLaneGetsNoPrompts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        exe = os.path.join(self.tmp, 'cmux'); _w(exe, FAKE)
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('NIGHTLANE_', 'CMUX_', 'TMUX', 'HERDR_'))}
        self.env.update(HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_DASHBOARD_DIR=self.tmp,
                        NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_NO_CAFFEINATE='1', NIGHTLANE_SUP_NO_DAEMON='1',
                        CMUX_BUNDLED_CLI_PATH=exe, CMUX_SURFACE_ID='S1', FAKE_DIR=self.tmp)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md'); _w(self.goal, '# goal\n- [ ] U1 a\n- [ ] U2 b\n')

    def run_(self, *a, inp=None, **extra):
        # cwd: the temp dir, so the lane never takes this checkout as its repo (checks ticks in the lane's repo)
        return subprocess.run([sys.executable, CORE, *a], env=dict(self.env, **extra), input=inp,
                              capture_output=True, text=True, cwd=self.tmp)

    def state(self):
        return json.loads(_r(os.path.join(self.tmp, 'S1.json')))

    def tries(self):
        p = os.path.join(self.tmp, 'tries')
        return len(_r(p)) if os.path.exists(p) else 0

    def calls(self):
        p = os.path.join(self.tmp, 'calls')
        return [json.loads(x)[0] for x in _r(p).splitlines()] if os.path.exists(p) else []

    def script_alive(self, tok):
        ps = subprocess.run(['ps', '-axww', '-o', 'args='], capture_output=True, text=True).stdout
        return tok in ps

    def wait_for(self, cond, what):
        for _ in range(600):
            if cond():
                return
            time.sleep(0.05)
        self.fail(f'timed out waiting for {what}')

    def test_stop_while_cmux_is_down_then_cmux_comes_back(self):
        self.assertEqual(self.run_('start', self.goal, NIGHTLANE_DRY_SPAWN='1').returncode, 0)
        _w(self.goal[:-3] + '-PROGRESS.md', '- did a unit\n')
        _w(os.path.join(self.tmp, 'down'), '')
        fast = dict(NIGHTLANE_ACK_WAIT='0', NIGHTLANE_CLEAR_DELAY='0', NIGHTLANE_PASTE_DELAY='0',
                    NIGHTLANE_STALL_WAIT='0', NIGHTLANE_STALL_RETRIES='1', NIGHTLANE_DOWN_WAIT='0.2')
        r = self.run_('hook-stop', inp=json.dumps({'last_assistant_message': 'x\nNIGHTLANE: CONTINUE'}), **fast)
        self.assertEqual(r.returncode, 0, r.stderr)
        tok = self.state()['spawn']
        self.wait_for(lambda: self.tries() >= 2, 'the spawn script to hit the dead cmux')  # it waits on cmux
        self.assertTrue(self.script_alive(tok))
        out = self.run_('stop').stdout
        self.assertIn('stopped', out)
        os.remove(os.path.join(self.tmp, 'down'))  # cmux answers again
        self.wait_for(lambda: not self.script_alive(tok), 'the spawn script to give up on the stopped lane')
        self.assertEqual([c for c in self.calls() if c != 'tree'], [])  # (`tree` = the read-only shell check) not a /clear, not a paste: the stopped tab got nothing
        st = self.state()
        self.assertEqual((st['status'], st['finished_reason']), ('finished', 'stopped by command'))
        self.assertNotIn('STALLED', _r(os.path.join(self.tmp, 'S1.log')))

    def test_an_old_token_is_not_current_after_stop(self):
        self.assertEqual(self.run_('start', self.goal, NIGHTLANE_DRY_SPAWN='1').returncode, 0)
        _w(self.goal[:-3] + '-PROGRESS.md', '- did a unit\n')
        self.run_('hook-stop', inp=json.dumps({'last_assistant_message': 'x\nNIGHTLANE: CONTINUE'}), NIGHTLANE_DRY_SPAWN='1')
        tok = self.state()['spawn']
        self.assertEqual(self.run_('current', tok).returncode, 0)
        self.run_('stop')
        self.assertIsNone(self.state()['spawn'])
        self.assertEqual(self.run_('current', tok).returncode, 1)
        self.assertEqual(self.run_('acked', tok).returncode, 0)  # the script ends quietly, no STALLED
        self.assertEqual(self.run_('current', tok.rsplit(':', 1)[0]).returncode, 1)  # a pre-26-Nov 3-part key too
        self.run_('stalled', tok)
        self.assertEqual(self.state()['status'], 'finished')

    def test_the_final_summary_still_types_after_done(self):
        self.assertEqual(self.run_('start', self.goal, NIGHTLANE_DRY_SPAWN='1').returncode, 0)
        _w(self.goal, '# goal\n- [x] U1 a done: abc1234\n- [x] U2 b done: abc1234\n')
        _w(self.goal[:-3] + '-PROGRESS.md', '- did both units\n')
        self.run_('hook-stop', inp=json.dumps({'last_assistant_message': 'x\nNIGHTLANE: DONE'}), NIGHTLANE_DRY_SPAWN='1')
        st = self.state()
        self.assertEqual(st['status'], 'finished')
        self.assertTrue(st['spawn'])
        self.assertEqual(self.run_('current', st['spawn']).returncode, 0)


if __name__ == '__main__':
    unittest.main()
