"""Lanes and managers never message each other's tabs, and a finished lane ignores a peer's message.

The evidence, 8 Dec: the manager sent a finished lane tab "keep working" (SendMessage). The lane woke outside
nightlane, was taken for the owner typing (so its tab was never closed), tried to ship, messaged the manager back
(the owner got an accept dialog and declined it), and ended asking the owner for a yes — while the run the manager
had also started finished the same work. Subprocess hooks, temp state dir."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import json, os, shutil, subprocess, sys, tempfile, time, unittest  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
CORE = os.path.join(ROOT, 'nightlane', 'core.py')
PEER = ('Another Claude session sent a message:\n<cross-session-message from="uds:/tmp/x.sock" from-name="m">\n'
        'Manager: keep working on your next unit.\n</cross-session-message>')


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp, CMUX_SURFACE_ID='SURF-P', NIGHTLANE_DRY_SPAWN='1',
                        NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_CONFIG=os.devnull)
        for k in ('NIGHTLANE_LANE', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV', 'NIGHTLANE_BACKEND',
                  'NIGHTLANE_RUN', 'NIGHTLANE_PERMISSION_MODE'):
            self.env.pop(k, None)

    def hook(self, name, payload):
        r = subprocess.run([sys.executable, CORE, name], input=json.dumps(payload), capture_output=True, text=True,
                           env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout) if r.stdout.strip() else None

    def lane(self, **kv):
        st = {'status': 'finished', 'goal': os.path.join(self.tmp, 'NIGHTLANE-g.md'), 'deadline': '2099-01-01T00:00:00',
              'finished_at': '2026-12-08T21:39:42', 'finished_reason': 'blocked: needs --allow-push', 'cycle': 4,
              'summary_at': time.time() - 60, **kv}
        with open(os.path.join(self.tmp, 'SURF-P.json'), 'w') as f:
            json.dump(st, f)

    def state(self):
        with open(os.path.join(self.tmp, 'SURF-P.json')) as f:
            return json.load(f)

    def send(self):
        return self.hook('hook-message', {'tool_name': 'SendMessage', 'tool_input': {'to': 'manager', 'message': 'x'}})

    def denied(self, out):
        return bool(out) and out['hookSpecificOutput']['permissionDecision'] == 'deny'


class Send(Base):
    def test_a_live_lane_may_not_message(self):
        self.lane(status='running')
        out = self.send()
        self.assertTrue(self.denied(out))
        self.assertIn('Ask(manager)', out['hookSpecificOutput']['permissionDecisionReason'])

    def test_a_finished_lane_may_not_message(self):
        self.lane()
        self.assertTrue(self.denied(self.send()))

    def test_the_manager_may_not_message(self):
        os.makedirs(os.path.join(self.tmp, 'supervisor'))
        with open(os.path.join(self.tmp, 'supervisor', 'queue.json'), 'w') as f:
            json.dump({'manager_surface': 'SURF-P'}, f)
        out = self.send()
        self.assertTrue(self.denied(out))
        self.assertIn('goal file', out['hookSpecificOutput']['permissionDecisionReason'])

    def test_any_other_tab_may(self):
        self.assertIsNone(self.send())

    def test_other_tools_pass(self):
        self.lane(status='running')
        self.assertIsNone(self.hook('hook-message', {'tool_name': 'Bash', 'tool_input': {'command': 'ls'}}))


class FinishedLaneGetsAPeerMessage(Base):
    def test_it_is_told_to_do_nothing_and_is_not_marked_as_typed_in(self):
        self.lane()
        out = self.hook('hook-prompt', {'prompt': PEER})
        ctx = out['hookSpecificOutput']['additionalContext']
        self.assertIn('finished', ctx)
        self.assertIn('Do nothing', ctx)
        self.assertNotIn('human_at', self.state())

    def test_a_delivery_notice_is_not_the_owner_either(self):
        self.lane()
        self.hook('hook-prompt', {'prompt': '[Cross-session delivery notice] Your message was denied.'})
        self.assertNotIn('human_at', self.state())

    def test_the_owner_typing_still_counts(self):
        self.lane()
        self.hook('hook-prompt', {'prompt': 'what about U3?'})
        self.assertIn('human_at', self.state())


if __name__ == '__main__':
    unittest.main()
