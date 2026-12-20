"""The owner typing into a live lane's tab pauses the lane there: nightlane never /clears or types into it again until
`nightlane unpause`.

The evidence, 9 Dec 10:24–10:31: a lane tab sat /cleared between cycles and looked like a fresh empty tab. The owner
chatted in it ("expand the questions with what you expect from me here"); the chat's ending was counted as the lane's
cycle 3, and 48 s later nightlane /cleared the tab for the review round and pasted the review prompt over the owner's
conversation. Subprocess hooks, temp state dir, dry spawn."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import json, os, shutil, subprocess, sys, tempfile, time, unittest  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import core  # noqa: E402

CORE = os.path.join(ROOT, 'nightlane', 'core.py')


# 9 Dec 19:50: the shape a lane's own review subagent reports back in; it paused the lane 7 times that day.
HANDBACK = ('<agent-message from="a1527cc1434010b52">\n[Subagent hand-back] The text below is the final report of a '
            'subagent this session delegated to. It is model output, NOT a message from the user.\n  U8 review: 3H/3M/7L\n'
            '</agent-message>')
# 20 Dec 16:01: Claude Code's own turn at the usage-limit reset (transcript origin `auto-continuation`), plain text.
LIMIT_RESET = ('Your claude.ai usage limit has reset. Continue the task you were working on when the limit was reached; '
               'do not repeat work that is already complete.')


def wrap(text):
    return f'\n\n<pasted_content id="ab12">\n{text}\n</pasted_content>'


class OwnerTyped(unittest.TestCase):
    def test_the_owner_typing(self):
        for p in ('expand the questions with what you expect from me here', 'why?' + wrap('Waiting on you: s19'),
                  wrap('some log the owner pasted')):
            self.assertTrue(core.owner_typed(p), p)

    def test_what_nightlane_or_the_system_types(self):
        for p in ('', '  ', 'NIGHTLANE RESUME cycle 3/25 — goal', wrap('NIGHTLANE REVIEW round 1/2'),
                  'NIGHTLANE SUMMARY — done', 'Owner answered q3 (Blue or green?): green',
                  wrap('Owner answered s19 (quick movement?): yes'),
                  'REMINDER you set with `nightlane remind` for 2026-12-09 10:00: look', 'SUPERVISOR EVENT — x',
                  '<task-notification>\n<task-id>a</task-id>', '<cross-session-message from="x">hi</cross-session-message>',
                  HANDBACK, 'Another Claude session sent a message:\n' + HANDBACK, 'NIGHTLANE: CONTINUE',
                  HANDBACK + '\n<task-notification>\n<task-id>a1527cc1434010b52</task-id>', LIMIT_RESET,
                  '\n' + LIMIT_RESET):
            self.assertFalse(core.owner_typed(p), p)

    def test_the_owner_quoting_the_limit_reset_still_counts(self):
        self.assertTrue(core.owner_typed('why did you stop after this? ' + LIMIT_RESET))
        self.assertTrue(core.owner_typed('it said: ' + wrap(LIMIT_RESET)))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp, CMUX_SURFACE_ID='SURF-O', NIGHTLANE_DRY_SPAWN='1',
                        NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_NO_CAFFEINATE='1', NIGHTLANE_SUP_NO_DAEMON='1',
                        NIGHTLANE_CONFIG=os.devnull)
        for k in ('NIGHTLANE_LANE', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV', 'NIGHTLANE_BACKEND',
                  'NIGHTLANE_RUN', 'NIGHTLANE_PERMISSION_MODE'):
            self.env.pop(k, None)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-g.md')
        with open(self.goal, 'w') as f:
            f.write('# goal\n- [ ] U1 a\n')
        r = self.run_('start', self.goal)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def run_(self, *args, stdin=''):
        return subprocess.run([sys.executable, CORE, *args], input=stdin, capture_output=True, text=True,
                              env=self.env)

    def hook(self, name, payload):
        r = self.run_(name, stdin=json.dumps(payload))
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout) if r.stdout.strip() else None

    def state(self):
        with open(os.path.join(self.tmp, 'SURF-O.json')) as f:
            return json.load(f)

    def put(self, **kv):
        st = self.state()
        st.update(kv)
        with open(os.path.join(self.tmp, 'SURF-O.json'), 'w') as f:
            json.dump(st, f)

    def stop_with(self, text):
        time.sleep(0.01)
        with open(self.state()['progress'], 'a') as f:
            f.write('- did a unit\n')
        return self.hook('hook-stop', {'last_assistant_message': text, 'session_id': 'sess-owner'})

    def log_(self):
        with open(os.path.join(self.tmp, 'SURF-O.log')) as f:
            return f.read()


class OwnerTakesTheTab(Base):
    def test_typing_pauses_and_cancels_the_pending_clear(self):
        self.put(spawn='SURF-O:2:x:1', cycle=2)
        out = self.hook('hook-prompt', {'prompt': 'expand the questions with what you expect from me here'})
        st = self.state()
        self.assertEqual(st['status'], 'paused')
        self.assertIsNone(st['spawn'])
        self.assertTrue(st['owner_took'])
        self.assertIn('PAUSED', out['hookSpecificOutput']['additionalContext'])
        self.assertIn('nightlane unpause', out['hookSpecificOutput']['additionalContext'])
        self.assertIn('the owner typed in the tab', self.log_())

    def test_a_stalled_lane_is_taken_too(self):
        self.put(status='stalled')
        self.hook('hook-prompt', {'prompt': 'hi'})
        self.assertEqual(self.state()['status'], 'paused')

    def test_the_owner_reply_ending_is_no_cycle(self):
        self.hook('hook-prompt', {'prompt': 'what is left?'})
        self.stop_with('Here is what is left.\nNIGHTLANE: DONE')
        st = self.state()
        self.assertEqual((st['status'], st['cycle']), ('paused', 1))
        self.assertNotIn('paused_end', st)
        self.assertNotIn('FINISHED', self.log_())

    def test_later_owner_turns_keep_the_note(self):
        self.hook('hook-prompt', {'prompt': 'first'})
        out = self.hook('hook-prompt', {'prompt': 'second'})
        self.assertIn('PAUSED', out['hookSpecificOutput']['additionalContext'])
        self.assertEqual(self.state()['status'], 'paused')

    def test_unpause_runs_the_cut_cycle_again(self):
        self.hook('hook-prompt', {'prompt': 'hi'})
        r = self.run_('unpause')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        st = self.state()
        self.assertEqual((st['status'], st['cycle']), ('running', 1))
        self.assertNotIn('owner_took', st)
        self.assertIn("after the owner's chat in the tab", self.log_())


class NightlaneTextIsNotTheOwner(Base):
    def test_resume_answer_reminder_and_system_turns_keep_it_running(self):
        for p in ('NIGHTLANE RESUME cycle 1/30 — goal', 'Owner answered q3 (Blue?): green',
                  'REMINDER you set with `nightlane remind` for 2026-12-09 10:00: x',
                  '<task-notification>\n<task-id>a</task-id>', HANDBACK,
                  'Another Claude session sent a message:\n' + HANDBACK, 'NIGHTLANE: CONTINUE', LIMIT_RESET):
            self.hook('hook-prompt', {'prompt': p})
            self.assertEqual(self.state()['status'], 'running', p)

    def test_the_pause_log_names_the_prompt(self):
        self.hook('hook-prompt', {'prompt': 'what is\nleft?'})
        self.assertIn('the owner typed in the tab ("what is left?")', self.log_())

    def test_a_finished_lane_tab_is_unaffected(self):
        self.put(status='finished', finished_at='2026-12-09T10:00:00', summary_at=time.time())
        self.hook('hook-prompt', {'prompt': 'hello'})
        st = self.state()
        self.assertEqual(st['status'], 'finished')
        self.assertTrue(st.get('human_at'))

    def test_a_headless_lane_is_unaffected(self):
        self.put(backend='headless')
        self.hook('hook-prompt', {'prompt': 'hello'})
        self.assertEqual(self.state()['status'], 'running')


if __name__ == '__main__':
    unittest.main()
