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

    def manager(self):
        os.makedirs(os.path.join(self.tmp, 'supervisor'), exist_ok=True)
        with open(os.path.join(self.tmp, 'supervisor', 'queue.json'), 'w') as f:
            json.dump({'manager_surface': 'SURF-P'}, f)
        self.wt = os.path.join(self.tmp, 'worktrees', 'nightlane-move-one-agent')
        os.makedirs(self.wt)

    def send_to(self, to):
        return self.hook('hook-message', {'tool_name': 'SendMessage', 'tool_input': {'to': to, 'message': 'x'}})

    def test_the_manager_may_not_message_a_lane_session(self):
        self.manager()
        for to in ('nightlane-move-one-agent-35', 'nightlane-move-one-agent-35 [477e5c]'):
            out = self.send_to(to)
            self.assertTrue(self.denied(out), to)
            self.assertIn('goal file', out['hookSpecificOutput']['permissionDecisionReason'])

    def test_the_manager_may_not_message_a_lane_run_in_a_checkout(self):
        self.manager()
        repo = os.path.join(self.tmp, 'Carpistir')
        os.makedirs(repo)
        with open(os.path.join(self.tmp, 'LANE2.json'), 'w') as f:
            json.dump({'status': 'running', 'goal': os.path.join(repo, 'G.md'), 'repo': repo}, f)
        self.assertTrue(self.denied(self.send_to('carpistir-1c')))

    def test_the_manager_may_answer_a_session_that_is_no_lane(self):
        # 21 Dec: the owner's home session asked what nightlane runs; every reply was denied
        self.manager()
        for to in ('home-2b', 'client-21 [de2fb7]', 'main', 'researcher'):
            self.assertIsNone(self.send_to(to), to)

    def test_a_socket_address_is_judged_by_its_process_folder(self):
        self.manager()
        home = os.path.join(self.tmp, 'home')
        os.makedirs(home)
        for cwd, lane in ((self.wt, True), (home, False)):
            p = subprocess.Popen(['sleep', '30'], cwd=cwd)
            self.addCleanup(p.wait)
            self.addCleanup(p.kill)
            self.assertEqual(self.denied(self.send_to(f'uds:/tmp/cc-socks/{p.pid}.sock')), lane, cwd)

    def test_an_unreadable_socket_process_counts_as_a_lane(self):
        self.manager()
        self.assertTrue(self.denied(self.send_to('uds:/tmp/cc-socks/999999999.sock')))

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


class ManagerInAFinishedLanesTab(Base):
    """22 Dec: another project's manager tab had hosted a lane that finished. nightlane's manager asked it a question;
    the prompt hook told it "do nothing, no reply to the sender", and its own SendMessage was denied as a lane's.
    A registered manager tab whose lane record is finished is the manager's: both guards stay out of it."""

    def register(self, per_repo=False):
        os.makedirs(os.path.join(self.tmp, 'supervisor'), exist_ok=True)
        q = ({'managers': {os.path.join(self.tmp, 'repo'): {'surface': 'SURF-P', 'session': 'S1'}}} if per_repo
             else {'manager_surface': 'SURF-P'})
        with open(os.path.join(self.tmp, 'supervisor', 'queue.json'), 'w') as f:
            json.dump(q, f)

    def test_a_peer_question_reaches_the_manager(self):
        for per_repo in (False, True):
            self.lane()
            self.register(per_repo)
            out = self.hook('hook-prompt', {'prompt': PEER})
            ctx = (out or {}).get('hookSpecificOutput', {}).get('additionalContext', '')
            self.assertNotIn('Do nothing', ctx, per_repo)

    def test_the_manager_may_answer_a_session_that_is_no_lane(self):
        self.lane()
        self.register(per_repo=True)
        self.assertIsNone(self.hook('hook-message', {'tool_name': 'SendMessage',
                                                     'tool_input': {'to': 'nightlane-51', 'message': 'safe'}}))

    def test_the_manager_still_may_not_message_a_lane(self):
        self.lane()
        self.register()
        os.makedirs(os.path.join(self.tmp, 'worktrees', 'nightlane-move-one-agent'))
        out = self.hook('hook-message', {'tool_name': 'SendMessage',
                                         'tool_input': {'to': 'nightlane-move-one-agent-35', 'message': 'x'}})
        self.assertTrue(self.denied(out))
        self.assertIn('goal file', out['hookSpecificOutput']['permissionDecisionReason'])

    def test_a_lane_still_running_in_a_manager_tab_keeps_the_guards(self):
        self.lane(status='running')
        self.register()
        self.assertTrue(self.denied(self.send()))

    def test_an_unregistered_finished_tab_keeps_the_guards(self):
        self.lane()
        out = self.hook('hook-prompt', {'prompt': PEER})
        self.assertIn('Do nothing', out['hookSpecificOutput']['additionalContext'])
        self.assertTrue(self.denied(self.send()))


if __name__ == '__main__':
    unittest.main()
