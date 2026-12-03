"""W25 (29 Nov 22:52): cmux refused every connection, and the lane said "/clear refused (draft/dialog?)" then
"STALLED … (tab asleep / draft / dialog)" then GAVE UP. A backend that does not answer is named as such, the lane
waits for it (those tries are no stall retries), and status / the lane log / the needs-you item say what to do."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, stat, subprocess, sys, tempfile, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
from nightlane.backends.cmux import CmuxBackend  # noqa: E402
from nightlane.backends.tmux import TmuxBackend  # noqa: E402
from _fsutil import _r, _w  # noqa: E402

CORE = os.path.join(ROOT, 'nightlane', 'core.py')
MSG = 'cmux is not answering (Connection refused) — the lane waits; restart cmux or move the lane to --backend headless'

# a cmux that is down for the first $DOWN_LEFT send/paste calls (then answers), and logs every call's argv
FAKE = '''#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_DIR"]
open(os.path.join(d, "calls"), "a").write(json.dumps(sys.argv[1:]) + "\\n")
cnt = os.path.join(d, "down_left")
left = int(open(cnt).read()) if os.path.exists(cnt) else 0
if sys.argv[1] in ("send", "paste") and left > 0:
    open(cnt, "w").write(str(left - 1))
    sys.stderr.write("Error: Failed to connect to socket /tmp/cmux.sock: Connection refused\\n")
    sys.exit(1)
if sys.argv[1] == os.environ.get("FAKE_FAIL"):
    sys.stderr.write("Error: input is not empty\\n")
    sys.exit(1)
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.exe = os.path.join(self.tmp, 'cmux'); _w(self.exe, FAKE)
        os.chmod(self.exe, os.stat(self.exe).st_mode | stat.S_IEXEC)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('NIGHTLANE_', 'CMUX_', 'TMUX', 'HERDR_'))}
        self.env.update(HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_DASHBOARD_DIR=self.tmp,
                        NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_NO_CAFFEINATE='1', NIGHTLANE_SUP_NO_DAEMON='1',
                        CMUX_BUNDLED_CLI_PATH=self.exe, CMUX_SURFACE_ID='S1', FAKE_DIR=self.tmp)

    def down_for(self, n):
        _w(os.path.join(self.tmp, 'down_left'), str(n))

    def calls(self):
        p = os.path.join(self.tmp, 'calls')
        return [json.loads(x) for x in _r(p).splitlines()] if os.path.exists(p) else []

    def run_(self, *a, **extra):
        return subprocess.run([sys.executable, CORE, *a], env=dict(self.env, **extra), capture_output=True, text=True)

    def lane_log(self):
        p = os.path.join(self.tmp, 'S1.log')
        return _r(p) if os.path.exists(p) else ''

    def state(self):
        return json.loads(_r(os.path.join(self.tmp, 'S1.json')))


class BackendNamesItsOwnDeath(Base):
    def test_connection_refused_is_down_a_refusal_is_not(self):
        with mock.patch.dict(os.environ, CMUX_BUNDLED_CLI_PATH=self.exe, FAKE_DIR=self.tmp):
            b = CmuxBackend()
            self.down_for(1)
            self.assertFalse(b.paste('S1', 'go'))
            self.assertEqual(b.down, 'Connection refused')
            self.assertTrue(b.paste('S1', 'go'))
            self.assertIsNone(b.down)
            with mock.patch.dict(os.environ, FAKE_FAIL='paste'):  # a draft in the prompt: cmux answers, says no
                self.assertFalse(b.paste('S1', 'go'))
            self.assertIsNone(b.down)

    def test_missing_binary_is_down(self):
        with mock.patch.dict(os.environ, CMUX_BUNDLED_CLI_PATH=os.path.join(self.tmp, 'nope')):
            b = CmuxBackend()
            self.assertFalse(b.send_text('S1', '/clear', submit=True))
            self.assertEqual(b.down, 'not found')

    def test_tmux_without_a_server_is_down(self):
        tm = os.path.join(self.tmp, 'tmux')
        _w(tm, '#!/bin/sh\necho "no server running on /tmp/tmux-501/x" >&2\nexit 1\n')
        os.chmod(tm, 0o755)
        b = TmuxBackend(socket='x')
        with mock.patch.object(b, 'exe', return_value=tm):
            self.assertFalse(b.send_key('%1', 'enter'))
        self.assertEqual(b.down, 'no server running')


class TypeSaysWhatIsWrong(Base):
    def start(self):
        g = os.path.join(self.tmp, 'NIGHTLANE-x.md'); _w(g, '# goal\n- [ ] U1 a\n')
        r = self.run_('start', g, NIGHTLANE_DRY_SPAWN='1'); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_dead_cmux_is_named_in_the_log_status_and_needs_you_then_clears(self):
        self.start()
        self.down_for(2)
        self.assertEqual(self.run_('type', 'cmux', 'S1', 'clear').returncode, 3)
        self.assertEqual(self.run_('type', 'cmux', 'S1', 'paste', 'go').returncode, 3)
        self.assertEqual(self.lane_log().count(MSG), 1)  # one episode, one line (and one Telegram)
        att = self.state()['attention']
        self.assertEqual((att['kind'], att['message']), ('backend', MSG))
        out = self.run_('status').stdout
        self.assertIn(f'needs you: {MSG}', out)
        self.assertNotIn('draft', self.lane_log())
        self.assertEqual(self.run_('type', 'cmux', 'S1', 'paste', 'go').returncode, 0)
        self.assertNotIn('attention', self.state())
        self.assertIn('cmux answers again', self.lane_log())
        self.assertNotIn('needs you', self.run_('status').stdout)

    def test_a_refusal_is_still_a_refusal(self):
        self.start()
        self.assertEqual(self.run_('type', 'cmux', 'S1', 'paste', 'go', FAKE_FAIL='paste').returncode, 1)
        self.assertNotIn('attention', self.state())


class SpawnWaitsForTheBackend(Base):
    def test_down_tries_are_not_stall_retries(self):
        g = os.path.join(self.tmp, 'NIGHTLANE-x.md'); _w(g, '# goal\n- [ ] U1 a\n')
        self.assertEqual(self.run_('start', g, NIGHTLANE_DRY_SPAWN='1').returncode, 0)
        _w(g[:-3] + '-PROGRESS.md', '- did a unit\n')
        self.down_for(5)  # the /clear and 4 pastes hit a dead cmux; then it answers but nobody acks
        fast = dict(NIGHTLANE_ACK_WAIT='0', NIGHTLANE_CLEAR_DELAY='0', NIGHTLANE_PASTE_DELAY='0',
                    NIGHTLANE_STALL_WAIT='0', NIGHTLANE_STALL_RETRIES='1', NIGHTLANE_DOWN_WAIT='0')
        r = subprocess.run([sys.executable, CORE, 'hook-stop'], input=json.dumps({'last_assistant_message': 'x\nNIGHTLANE: CONTINUE'}),
                           env=dict(self.env, **fast), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        for _ in range(600):  # the spawn script runs on its own; wait for its last word
            if 'GAVE UP' in self.lane_log():
                break
            time.sleep(0.05)
        log = self.lane_log()
        self.assertIn('GAVE UP', log)
        self.assertEqual(log.count(MSG), 1)
        self.assertNotIn('draft/dialog', log)
        self.assertIn('cmux answers again', log)
        kinds = [c[0] for c in self.calls() if c[0] in ('send', 'paste')]
        self.assertEqual(kinds.count('send'), 5 + 1)  # the /clear waited through 5 dead tries, then landed once
        self.assertEqual(kinds.count('paste'), 3 + 1)  # the 3 first pastes + 1 stall retry: none spent on the dead cmux


if __name__ == '__main__':
    unittest.main()
