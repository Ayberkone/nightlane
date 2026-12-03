"""W29: a herdr that dies mid-run is named like a dead cmux/tmux (W25): `self.down` says why, `type` exits 3, the
lane log / status / needs-you say "herdr is not answering (…)" (never "draft/dialog"), and it clears once herdr
answers again. A herdr that answers "no" (an error reply) is not down."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, subprocess, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
from nightlane.backends.herdr import HerdrBackend  # noqa: E402
from _fsutil import _r, _w  # noqa: E402
from test_herdr_backend import FakeHerdr, short_tmp  # noqa: E402

CORE = os.path.join(ROOT, 'nightlane', 'core.py')
MSG = ('herdr is not answering (Connection refused) — the lane waits; restart herdr or move the lane to '
       '--backend headless')


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = short_tmp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sock = os.path.join(self.tmp, 'h.sock')
        self.h = FakeHerdr(self.sock)
        self.addCleanup(lambda: self.h.close())
        p = mock.patch.dict(os.environ, NIGHTLANE_CONFIG=os.devnull)
        p.start(); self.addCleanup(p.stop)

    def kill_herdr(self):
        """The server stops listening; its socket file stays (what a crashed herdr leaves) → Connection refused."""
        self.h.close()

    def revive_herdr(self):
        os.unlink(self.sock)
        self.h = FakeHerdr(self.sock)


class HerdrNamesItsOwnDeath(Base):
    def test_dead_mid_run_is_down_then_answers_again(self):
        b = HerdrBackend(socket=self.sock); b.snap_wait = 0
        self.assertTrue(b.paste('w1:p1', 'go'))
        self.assertIsNone(b.down)
        self.kill_herdr()
        self.assertFalse(b.paste('w1:p1', 'go'))
        self.assertEqual(b.down, 'Connection refused')
        self.assertFalse(b.send_key('w1:p1', 'enter'))
        self.assertEqual(b.down, 'Connection refused')
        self.assertEqual(b.ping(), 'Connection refused')
        self.revive_herdr()
        self.assertTrue(b.paste('w1:p1', 'go'))
        self.assertIsNone(b.down)

    def test_a_refusal_is_not_down(self):
        b = HerdrBackend(socket=self.sock); b.snap_wait = 0
        self.h.panes['w1:p1']['agent_status'] = 'blocked'  # a dialog: herdr answers, nightlane will not type
        self.assertFalse(b.paste('w1:p1', 'go'))
        self.assertIsNone(b.down)
        self.h.errors['pane.send_keys'] = 'pane_not_found'  # an error reply is an answer too
        self.assertFalse(b.send_key('w1:p1', 'enter'))
        self.assertIsNone(b.down)

    def test_socket_gone_is_down(self):
        b = HerdrBackend(socket=os.path.join(self.tmp, 'nope.sock'))
        self.assertFalse(b.send_text('w1:p1', '/clear', submit=True))
        self.assertEqual(b.down, 'its socket is gone')


class TypeSaysHerdrIsDown(Base):
    def setUp(self):
        super().setUp()
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md'); _w(self.goal, '# g\n- [ ] U1 a\n')
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('NIGHTLANE_', 'CMUX_', 'TMUX', 'HERDR_'))}
        self.env.update(HOME=self.tmp, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_DASHBOARD_DIR=self.state,
                        NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_NO_CAFFEINATE='1',
                        NIGHTLANE_SUP_NO_DAEMON='1', NIGHTLANE_DRY_SPAWN='1')
        self.pane = dict(HERDR_ENV='1', HERDR_PANE_ID='w1:p1', HERDR_SOCKET_PATH=self.sock)  # inside the lane's pane

    def run_(self, *a, **extra):
        return subprocess.run([sys.executable, CORE, *a], env=dict(self.env, **extra), capture_output=True,
                              text=True, cwd=self.tmp)

    def lane_log(self):
        p = os.path.join(self.state, 'w1:p1.log')
        return _r(p) if os.path.exists(p) else ''

    def state_(self):
        return json.loads(_r(os.path.join(self.state, 'w1:p1.json')))

    def test_dead_herdr_is_named_in_the_log_status_and_needs_you_then_clears(self):
        r = self.run_('start', self.goal, '--for', '1h', '--backend', 'herdr', **self.pane)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.run_('type', 'herdr', 'w1:p1', 'paste', 'go').returncode, 0)
        self.kill_herdr()
        self.assertEqual(self.run_('type', 'herdr', 'w1:p1', 'clear').returncode, 3)
        self.assertEqual(self.run_('type', 'herdr', 'w1:p1', 'paste', 'go').returncode, 3)
        self.assertEqual(self.lane_log().count(MSG), 1)  # one episode, one line
        att = self.state_()['attention']
        self.assertEqual((att['kind'], att['message']), ('backend', MSG))
        self.assertIn(f'needs you: {MSG}', self.run_('status', **self.pane).stdout)
        self.assertNotIn('draft', self.lane_log())
        self.revive_herdr()
        self.assertEqual(self.run_('type', 'herdr', 'w1:p1', 'paste', 'go').returncode, 0)
        self.assertNotIn('attention', self.state_())
        self.assertIn('herdr answers again', self.lane_log())
        self.assertNotIn('needs you', self.run_('status', **self.pane).stdout)

    def test_a_blocked_dialog_is_still_a_refusal(self):
        r = self.run_('start', self.goal, '--for', '1h', '--backend', 'herdr', **self.pane)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.h.panes['w1:p1']['agent_status'] = 'blocked'
        self.assertEqual(self.run_('type', 'herdr', 'w1:p1', 'paste', 'go').returncode, 1)
        self.assertNotIn('attention', self.state_())


if __name__ == '__main__':
    unittest.main()
