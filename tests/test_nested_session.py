"""A Claude Code session with no person at it, started inside a lane's tab, is never the tab.

The evidence, 19 Dec 18:17:54: a lane building a daily reconciler ran its own `print -r -- "$PROMPT" | claude -p …`
in the lane tab's tool shell. The nested session inherited the tab's CMUX_SURFACE_ID, so its UserPromptSubmit hook
found the lane, and its prompt (the reconciler's brief: a plain paragraph, no nightlane marker) read as the owner
typing: the lane was paused until its manager unpaused it 6 min later. Claude Code gives a print / SDK session's
hooks CLAUDE_CODE_SESSION_ATTENDED=0 and CLAUDE_CODE_ENTRYPOINT=sdk-cli (checked with a real nested `claude -p` that
day); the tab's own interactive session has 1 and cli. Subprocess hooks, temp state dir, dry spawn."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import json, os, shutil, subprocess, sys, tempfile, time, unittest  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import core  # noqa: E402

CORE = os.path.join(ROOT, 'nightlane', 'core.py')

# the 19 Dec turn's shape, as the nested session's hook got it (its transcript: entrypoint sdk-cli, no origin)
NESTED_PROMPT = ('Daily reconciler (lane OL, plan `.claude/plans/active/RECONCILE-PLAN.md`). Rebuild the board '
                 '`.claude/plans/active/BOARD.md` (every row = one thing waiting on a human), close the cards whose '
                 'reason is PROVEN gone\n')
NESTED = {'CLAUDE_CODE_SESSION_ATTENDED': '0', 'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli'}
TAB = {'CLAUDE_CODE_SESSION_ATTENDED': '1', 'CLAUDE_CODE_ENTRYPOINT': 'cli'}


class Unattended(unittest.TestCase):
    def test_what_claude_code_says(self):
        self.assertTrue(core.unattended_session(NESTED))
        self.assertTrue(core.unattended_session({'CLAUDE_CODE_SESSION_ATTENDED': '0'}))
        self.assertTrue(core.unattended_session({'CLAUDE_CODE_ENTRYPOINT': 'sdk-ts'}))  # an older Claude Code
        self.assertFalse(core.unattended_session(TAB))
        self.assertFalse(core.unattended_session({}))  # nothing said: as before, the tab
        self.assertFalse(core.unattended_session({'CLAUDE_CODE_ENTRYPOINT': 'cli'}))
        # the flag wins over an entrypoint handed down from an SDK parent
        self.assertFalse(core.unattended_session({'CLAUDE_CODE_SESSION_ATTENDED': '1', 'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli'}))

    def test_a_headless_lanes_own_agent_is_the_lane(self):
        self.assertTrue(core.nested_session(NESTED))
        self.assertFalse(core.nested_session(dict(NESTED, NIGHTLANE_HEADLESS='1')))
        self.assertFalse(core.nested_session(TAB))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp, CMUX_SURFACE_ID='SURF-N', NIGHTLANE_DRY_SPAWN='1',
                        NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_NO_CAFFEINATE='1', NIGHTLANE_SUP_NO_DAEMON='1',
                        NIGHTLANE_CONFIG=os.devnull, **TAB)
        for k in ('NIGHTLANE_LANE', 'NIGHTLANE_HEADLESS', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV',
                  'NIGHTLANE_BACKEND', 'NIGHTLANE_RUN', 'NIGHTLANE_PERMISSION_MODE'):
            self.env.pop(k, None)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-g.md')
        with open(self.goal, 'w') as f:
            f.write('# goal\n- [ ] U1 a\n')
        r = self.run_({}, 'start', self.goal)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.hook(TAB, 'hook-tool', {'tool_name': 'Bash', 'session_id': 'tab-sess', 'transcript_path': '/t/tab.jsonl'})

    def run_(self, env, *args, stdin=''):
        return subprocess.run([sys.executable, CORE, *args], input=stdin, capture_output=True, text=True,
                              env=dict(self.env, **env))

    def hook(self, env, name, payload):
        r = self.run_(env, name, stdin=json.dumps(payload))
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout) if r.stdout.strip() else None

    def state(self):
        with open(os.path.join(self.tmp, 'SURF-N.json')) as f:
            return json.load(f)

    def log_(self):
        with open(os.path.join(self.tmp, 'SURF-N.log')) as f:
            return f.read()

    def tab_session(self):
        try:
            with open(os.path.join(self.tmp, 'suggestions', 'SURF-N.session.json')) as f:
                return json.load(f)
        except OSError:
            return {}


class NestedInALaneTab(Base):
    def test_its_prompt_is_not_the_owner_typing(self):
        out = self.hook(NESTED, 'hook-prompt', {'prompt': NESTED_PROMPT, 'session_id': 'nested-sess',
                                                'transcript_path': '/t/nested.jsonl'})
        self.assertIsNone(out)  # no "the owner took the tab" context for the nested session either
        st = self.state()
        self.assertEqual(st['status'], 'running')
        self.assertNotIn('owner_took', st)
        self.assertNotIn('PAUSED', self.log_())

    def test_the_same_words_typed_in_the_tab_still_pause(self):
        out = self.hook(TAB, 'hook-prompt', {'prompt': NESTED_PROMPT, 'session_id': 'tab-sess'})
        self.assertEqual(self.state()['status'], 'paused')
        self.assertIn('PAUSED', out['hookSpecificOutput']['additionalContext'])

    def test_its_ending_is_not_the_lanes_cycle_end(self):
        st = self.state()
        cycle = st['cycle']
        time.sleep(0.01)
        with open(st['progress'], 'a') as f:
            f.write('- the reconciler run\n')
        self.hook(NESTED, 'hook-stop', {'last_assistant_message': 'board rebuilt\nNIGHTLANE: DONE',
                                        'session_id': 'nested-sess'})
        st = self.state()
        self.assertEqual((st['status'], st['cycle']), ('running', cycle))
        self.assertNotIn('ended', self.log_())

    def test_its_api_error_does_not_block_the_lane(self):
        self.hook(NESTED, 'hook-stopfail', {'error': 'authentication_failed', 'last_assistant_message': 'bad key',
                                            'session_id': 'nested-sess'})
        st = self.state()
        self.assertEqual(st['status'], 'running')
        self.assertNotIn('blocked', st)
        self.assertNotIn('stopfail', st)

    def test_it_never_becomes_the_tabs_or_the_lanes_session(self):
        before = self.state()['heartbeat']
        time.sleep(1.1)
        self.hook(NESTED, 'hook-tool', {'tool_name': 'Bash', 'session_id': 'nested-sess',
                                        'transcript_path': '/t/nested.jsonl'})
        st = self.state()
        self.assertEqual((st['agent_session'], st['transcript_path']), ('tab-sess', '/t/tab.jsonl'))
        self.assertGreater(st['heartbeat'], before)  # the lane's work is running
        self.assertEqual(self.tab_session().get('session'), 'tab-sess')

    def test_the_push_guard_still_holds(self):
        out = self.hook(NESTED, 'hook-bash', {'tool_name': 'Bash', 'tool_input': {'command': 'git push origin HEAD'},
                                              'session_id': 'nested-sess'})
        self.assertEqual(out['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertIn('PUSH BLOCKED', self.log_())

    def test_a_headless_lanes_own_agent_still_counts(self):
        self.hook(dict(NESTED, NIGHTLANE_HEADLESS='1'), 'hook-tool',
                  {'tool_name': 'Bash', 'session_id': 'agent-sess', 'transcript_path': '/t/agent.jsonl'})
        self.assertEqual(self.state()['agent_session'], 'agent-sess')


if __name__ == '__main__':
    unittest.main()
