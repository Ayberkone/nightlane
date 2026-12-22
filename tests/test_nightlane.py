"""Unit tests for nightlane/core.py — run: python3 -m unittest tests/test_nightlane.py"""
import datetime as dt, io, json, os, subprocess, sys, tempfile, time, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _rj, _w, _wj  # noqa: E402

HOOK = os.environ.get('NIGHTLANE_HOOK_UNDER_TEST') or os.path.join(os.path.dirname(__file__), '..', 'nightlane', 'core.py')


class Nightlane(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp, CMUX_SURFACE_ID='SURF-TEST',
                        NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_NO_NOTIFY='1')
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md'); _w(self.goal, '# goal\n')

    def run_(self, *args, stdin='', env=None):
        return subprocess.run([sys.executable, HOOK, *args], input=stdin, capture_output=True, text=True,
                              env=env or self.env)

    def state(self):
        return _rj(os.path.join(self.tmp, 'SURF-TEST.json'))

    def start(self, *extra):
        r = self.run_('start', self.goal, *extra); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def stop_with(self, text, write_progress=True, **extra):
        if write_progress:
            time.sleep(0.01); _w(self.goal[:-3] + '-PROGRESS.md', '- did a unit\n', 'a')
        return self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': text, **extra}))

    def test_continue_schedules_next_cycle_once(self):
        self.start()
        self.stop_with('work...\nNIGHTLANE: CONTINUE')
        self.assertEqual(self.state()['cycle'], 2)
        self.stop_with('work...\nNIGHTLANE: CONTINUE')  # same reply re-fired by another Stop hook
        self.assertEqual(self.state()['cycle'], 2)
        self.assertIn('DRY spawn: NIGHTLANE RESUME cycle 2/25', _r(os.path.join(self.tmp, 'SURF-TEST.log')))

    def test_reworded_second_ending_in_one_cycle_is_not_a_new_cycle(self):
        self.start()
        self.stop_with('v1\nNIGHTLANE: CONTINUE')
        self.stop_with('v2 after a guard block\nNIGHTLANE: CONTINUE')
        self.stop_with('v3 after a peer notice\nNIGHTLANE: CONTINUE')
        self.assertEqual(self.state()['cycle'], 2)
        self.assertEqual(self.log_().count('DRY spawn'), 1)
        # the resume prompt opens the next cycle → its ending counts again
        self.run_('hook-prompt', stdin=json.dumps({'prompt': 'NIGHTLANE RESUME cycle 2/25 — goal'}))
        self.stop_with('v4\nNIGHTLANE: CONTINUE')
        self.assertEqual(self.state()['cycle'], 3)

    def log_(self):
        return _r(os.path.join(self.tmp, 'SURF-TEST.log'))

    def test_done_finishes_then_clears_and_summarizes(self):
        self.start(); self.stop_with('NIGHTLANE: DONE')
        self.assertEqual(self.state()['status'], 'finished')
        self.assertIn('DRY spawn: NIGHTLANE SUMMARY — nightlane finished (model reported DONE, 1 cycles)', self.log_())
        self.stop_with('Summary: did X, Y.')  # the summary reply itself must not schedule anything more
        self.assertEqual(self.log_().count('DRY spawn'), 1)

    def test_budget_end_also_summarizes_but_stop_command_does_not(self):
        self.start('--max-cycles', '1'); self.stop_with('NIGHTLANE: CONTINUE')
        self.assertIn('NIGHTLANE SUMMARY — nightlane finished (max cycles reached (1)', self.log_())
        os.remove(os.path.join(self.tmp, 'SURF-TEST.log')); self.start(); self.run_('stop')
        self.assertNotIn('SUMMARY', self.log_())

    def test_no_marker_does_nothing(self):
        self.start(); self.stop_with('mid reply, a guard blocked'); self.assertEqual(self.state()['cycle'], 1)

    def test_max_cycles_stops(self):
        self.start('--max-cycles', '2')
        self.stop_with('a NIGHTLANE: CONTINUE')
        self.run_('hook-prompt', stdin=json.dumps({'prompt': 'NIGHTLANE RESUME cycle 2/2 — goal'}))
        self.stop_with('b NIGHTLANE: CONTINUE')
        st = self.state(); self.assertEqual(st['status'], 'finished'); self.assertIn('max cycles', st['finished_reason'])

    def test_deadline_stops(self):
        self.start(); st = self.state(); st['deadline'] = (dt.datetime.now() - dt.timedelta(minutes=1)).isoformat()
        _wj(os.path.join(self.tmp, 'SURF-TEST.json'), st)
        self.stop_with('NIGHTLANE: CONTINUE'); self.assertIn('deadline', self.state()['finished_reason'])

    def test_agent_cap_and_workflow_block(self):
        self.start('--max-agents', '2')
        outs = [self.run_('hook-agent', stdin=json.dumps({'tool_name': 'Agent'})).stdout for _ in range(3)]
        self.assertEqual(outs[0], ''); self.assertEqual(outs[1], ''); self.assertIn('"deny"', outs[2])
        self.assertIn('"deny"', self.run_('hook-agent', stdin=json.dumps({'tool_name': 'Workflow'})).stdout)
        self.stop_with('NIGHTLANE: CONTINUE')  # new cycle resets the counter
        self.assertEqual(self.run_('hook-agent', stdin=json.dumps({'tool_name': 'Agent'})).stdout, '')

    def test_overnight_prompt_gets_redirect_only_when_idle(self):
        out = self.run_('hook-prompt', stdin=json.dumps({'prompt': 'you have time till morning, go recursive'})).stdout
        self.assertIn(' start <that file>', out)
        self.assertEqual(self.run_('hook-prompt', stdin=json.dumps({'prompt': 'fix the cart bug'})).stdout, '')
        self.start()
        out = self.run_('hook-prompt', stdin=json.dumps({'prompt': 'NIGHTLANE RESUME cycle 2/12 — goal'})).stdout
        self.assertIn('NIGHTLANE RULES', out)
        self.assertIn('never end the cycle just to check it again', out)  # a lane once polled a chain 3 cycles in 3 min

    def test_progress_not_written_blocks_stop_once(self):
        self.start()
        out = self.stop_with('NIGHTLANE: CONTINUE', write_progress=False).stdout
        self.assertIn('"block"', out); self.assertEqual(self.state()['cycle'], 1)
        self.stop_with('NIGHTLANE: CONTINUE', write_progress=False, stop_hook_active=True)  # never loops
        self.assertEqual(self.state()['cycle'], 2)

    def test_ack_then_stalled_then_resume(self):
        self.start(); self.stop_with('NIGHTLANE: CONTINUE')
        key = 'SURF-TEST:2:running'
        self.assertEqual(self.run_('acked', key).returncode, 1)  # prompt not delivered yet
        self.run_('hook-prompt', stdin=json.dumps({'prompt': 'NIGHTLANE RESUME cycle 2/25 — goal'}))
        self.assertEqual(self.run_('acked', key).returncode, 0)
        self.run_('stalled', key)
        self.assertEqual(self.state()['status'], 'stalled')
        self.assertIn('STALLED', self.log_())
        self.assertIn('stalled', self.run_('status', '--all').stdout)
        self.assertEqual(self.run_('resume').returncode, 0)
        self.assertEqual(self.state()['status'], 'running')
        self.assertIn('RESUME by command at cycle 2', self.log_())

    def test_outside_cmux_hooks_are_noops(self):
        env = dict(self.env); env.pop('CMUX_SURFACE_ID', None); env.pop('TMUX_PANE', None); env.pop('TMUX', None); env.pop('HERDR_PANE_ID', None)
        self.assertEqual(self.run_('hook-agent', stdin='{"tool_name":"Agent"}', env=env).returncode, 0)
        self.assertEqual(self.run_('hook-stop', stdin='{}', env=env).stdout, '')

    def test_garbage_stdin_never_breaks_session(self):
        self.start(); self.assertEqual(self.run_('hook-stop', stdin='not json').returncode, 0)

    # ---- 26 Nov night stalls (lane B 01:57, lane A 03:40): reproduced from the transcripts
    def test_guard_blocked_ending_after_queued_resume_is_not_a_second_cycle(self):
        # 01:57:16 the cycle ends (CONTINUE) and is scheduled, but ANOTHER Stop hook (failure ledger) blocks the same
        # stop → the old session keeps going; the spawn's resume prompt is QUEUED meanwhile and the prompt hook fires at
        # enqueue (resets cycle_started); 01:57:27 the old session re-ends → used to schedule cycle 3 (lane B: 4+5).
        self.start()
        self.stop_with('v1\nNIGHTLANE: CONTINUE', session_id='OLD')
        self.run_('hook-prompt', stdin=json.dumps({'prompt': 'NIGHTLANE RESUME cycle 2/25 — goal', 'session_id': 'OLD'}))
        self.stop_with('v2 after the ledger block\nNIGHTLANE: CONTINUE', session_id='OLD', stop_hook_active=True)
        self.assertEqual(self.state()['cycle'], 2)
        self.assertEqual(self.log_().count('DRY spawn'), 1)
        # the cleared session (new id) that runs cycle 2 still ends it normally
        self.stop_with('cycle 2 done\nNIGHTLANE: CONTINUE', session_id='NEW')
        self.assertEqual(self.state()['cycle'], 3)

    def test_same_session_may_end_again_when_clear_was_refused(self):
        self.start()
        self.stop_with('v1\nNIGHTLANE: CONTINUE', session_id='S')
        tok = self.state()['spawn']
        self.run_('clear-refused', tok)  # /clear refused → the next cycle runs in the SAME session
        self.run_('hook-prompt', stdin=json.dumps({'prompt': 'NIGHTLANE RESUME cycle 2/25 — goal', 'session_id': 'S'}))
        self.stop_with('cycle 2\nNIGHTLANE: CONTINUE', session_id='S')
        self.assertEqual(self.state()['cycle'], 3)

    def test_superseded_spawn_never_marks_the_run_stalled(self):
        # lane A 03:42:26: the cycle-14 spawn's key could never match after cycles 15/16 → STALLED a working run
        self.start()
        self.stop_with('a\nNIGHTLANE: CONTINUE', session_id='A'); old = self.state()['spawn']
        self.run_('hook-prompt', stdin=json.dumps({'prompt': 'NIGHTLANE RESUME cycle 2/25 — goal', 'session_id': 'B'}))
        self.stop_with('b\nNIGHTLANE: CONTINUE', session_id='B'); new = self.state()['spawn']
        self.assertNotEqual(old, new)
        self.assertEqual(self.run_('current', old).returncode, 1)
        self.assertEqual(self.run_('current', new).returncode, 0)
        self.assertEqual(self.run_('acked', old).returncode, 0)  # superseded → stop retrying, no re-paste
        self.run_('stalled', old); self.run_('gaveup', old)
        self.assertEqual(self.state()['status'], 'running')
        self.assertNotIn('STALLED', self.log_())

    def test_stalled_run_whose_session_ends_a_cycle_recovers(self):
        # lane A: marked stalled 03:42:26, session worked on and ended CONTINUE at 03:53 → nothing scheduled for 6 h
        self.start(); self.stop_with('a\nNIGHTLANE: CONTINUE', session_id='A')
        tok = self.state()['spawn']
        self.run_('hook-prompt', stdin=json.dumps({'prompt': 'NIGHTLANE RESUME cycle 2/25 — goal', 'session_id': 'B'}))
        st = self.state(); st['status'] = 'stalled'; _wj(os.path.join(self.tmp, 'SURF-TEST.json'), st)
        self.stop_with('b\nNIGHTLANE: CONTINUE', session_id='B')
        st = self.state(); self.assertEqual(st['status'], 'running'); self.assertEqual(st['cycle'], 3)
        self.assertIn('RECOVERED', self.log_())
        self.assertNotEqual(st['spawn'], tok)

    def test_stalled_run_whose_session_ends_done_finishes_with_summary(self):
        self.start(); st = self.state(); st['status'] = 'stalled'
        _wj(os.path.join(self.tmp, 'SURF-TEST.json'), st)
        self.stop_with('NIGHTLANE: DONE', session_id='X')
        self.assertEqual(self.state()['status'], 'finished'); self.assertIn('NIGHTLANE SUMMARY', self.log_())

    def test_resume_prompt_reaching_a_stalled_run_recovers_it(self):
        self.start(); self.stop_with('a\nNIGHTLANE: CONTINUE', session_id='A'); tok = self.state()['spawn']
        self.run_('stalled', tok); self.assertEqual(self.state()['status'], 'stalled')
        out = self.run_('hook-prompt', stdin=json.dumps({'prompt': 'NIGHTLANE RESUME cycle 2/25 — goal'})).stdout
        self.assertIn('NIGHTLANE RULES', out)
        self.assertEqual(self.state()['status'], 'running')
        self.assertEqual(self.run_('acked', tok).returncode, 0)

    def test_finished_run_ignores_markers(self):
        self.start(); self.run_('stop')
        self.stop_with('NIGHTLANE: CONTINUE', session_id='Z')
        self.assertEqual(self.state()['status'], 'finished'); self.assertEqual(self.state()['cycle'], 1)


    # ---- v2 U1: audit fixes
    def test_system_turns_never_get_the_overnight_nudge(self):
        for p in ('<task-notification>agent done: ran the overnight batch</task-notification>',
                  'x <system-reminder>work till morning</system-reminder>',
                  '[SYSTEM NOTIFICATION] the overnight job finished'):
            self.assertEqual(self.run_('hook-prompt', stdin=json.dumps({'prompt': p})).stdout, '', p)
        self.assertIn(' start <that file>', self.run_('hook-prompt', stdin=json.dumps({'prompt': 'work overnight'})).stdout)

    def test_status_all_survives_malformed_and_partial_json(self):
        self.start()
        _w(os.path.join(self.tmp, 'BROKEN.json'), '{not json')
        _wj(os.path.join(self.tmp, 'PARTIAL.json'), {'status': 'running'})
        _wj(os.path.join(self.tmp, 'LIST.json'), [1, 2])
        r = self.run_('status', '--all')
        self.assertEqual(r.returncode, 0, r.stderr); self.assertEqual(r.stderr, '')
        self.assertIn('NIGHTLANE-x.md', r.stdout); self.assertIn('BROKEN.json', r.stdout)

    def test_start_for_duration(self):
        t0 = dt.datetime.now()
        self.start('--for', '90m')
        d = dt.datetime.fromisoformat(self.state()['deadline'])
        self.assertAlmostEqual((d - t0).total_seconds(), 5400, delta=60)
        self.run_('stop'); self.start('--for', '6h')
        d = dt.datetime.fromisoformat(self.state()['deadline'])
        self.assertAlmostEqual((d - t0).total_seconds(), 6 * 3600, delta=60)
        self.run_('stop'); self.start('--for', '1h30m')
        d = dt.datetime.fromisoformat(self.state()['deadline'])
        self.assertAlmostEqual((d - t0).total_seconds(), 5400, delta=60)

    def test_start_for_rejects_garbage_and_until_together(self):
        self.assertNotEqual(self.run_('start', self.goal, '--for', 'soon').returncode, 0)
        self.assertNotEqual(self.run_('start', self.goal, '--for', '2h', '--until', '08:00').returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'SURF-TEST.json')))

    def test_pause_blocks_the_cycle_end_and_unpause_continues_it(self):
        self.start()
        self.assertEqual(self.run_('pause').returncode, 0)
        self.assertEqual(self.state()['status'], 'paused')
        self.assertIn('paused', self.run_('status', '--all').stdout)
        self.stop_with('work\nNIGHTLANE: CONTINUE', session_id='A')
        self.assertEqual(self.state()['cycle'], 1); self.assertNotIn('DRY spawn', self.log_())
        self.assertEqual(self.run_('hook-agent', stdin=json.dumps({'tool_name': 'Agent'})).stdout, '')
        self.assertEqual(self.run_('unpause').returncode, 0)
        st = self.state(); self.assertEqual(st['status'], 'running'); self.assertEqual(st['cycle'], 2)
        self.assertEqual(self.log_().count('DRY spawn: NIGHTLANE RESUME cycle 2/'), 1)

    def test_unpause_mid_cycle_just_runs_again(self):
        self.start(); self.run_('pause'); self.run_('unpause')
        self.assertEqual(self.state()['status'], 'running'); self.assertNotIn('DRY spawn', self.log_())
        self.stop_with('w\nNIGHTLANE: CONTINUE', session_id='A')
        self.assertEqual(self.state()['cycle'], 2)

    def test_done_while_paused_finishes_on_unpause(self):
        self.start(); self.run_('pause'); self.stop_with('w\nNIGHTLANE: DONE', session_id='A')
        self.assertEqual(self.state()['status'], 'paused')
        self.run_('unpause')
        self.assertEqual(self.state()['status'], 'finished')
        self.assertIn('DRY spawn: NIGHTLANE SUMMARY', self.log_())

    def test_pause_needs_a_live_run_and_stop_works_while_paused(self):
        self.assertNotEqual(self.run_('pause').returncode, 0)
        self.start(); self.run_('pause')
        self.assertNotEqual(self.run_('pause').returncode, 0)
        self.assertNotEqual(self.run_('resume').returncode, 0)  # resume does not silently unpause
        self.run_('stop'); self.assertEqual(self.state()['status'], 'finished')


class SpawnScript(unittest.TestCase):
    """Real processes: the detached spawn script against a fake cmux (no DRY spawn)."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cmux_log = os.path.join(self.tmp, 'cmux.calls')
        self.cmux = os.path.join(self.tmp, 'fake-cmux')
        # paste → optionally fire the prompt hook, like Claude Code does when the prompt lands
        _w(self.cmux, '#!/bin/sh\necho "$1 $5" >> "$FAKE_CMUX_LOG"\n'
                                   'if [ "$1" = paste ] && [ -f "$FAKE_CMUX_LANDS" ]; then\n'
                                   '  printf \'{"prompt": "%s"}\' "$5" | "$FAKE_PY" "$FAKE_HOOK" hook-prompt >/dev/null\nfi\n')
        os.chmod(self.cmux, 0o755)
        self.lands = os.path.join(self.tmp, 'lands')
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp, CMUX_SURFACE_ID='SURF-TEST', NIGHTLANE_NO_NOTIFY='1',
                        NIGHTLANE_NO_CAFFEINATE='1', NIGHTLANE_SUP_NO_DAEMON='1', CMUX_BUNDLED_CLI_PATH=self.cmux, FAKE_CMUX_LOG=self.cmux_log,
                        FAKE_CMUX_LANDS=self.lands, FAKE_PY=sys.executable, FAKE_HOOK=HOOK,
                        NIGHTLANE_CLEAR_DELAY='0', NIGHTLANE_PASTE_DELAY='0', NIGHTLANE_ACK_WAIT='0.3',
                        NIGHTLANE_STALL_WAIT='0.3', NIGHTLANE_STALL_RETRIES='2')
        self.env.pop('NIGHTLANE_DRY_SPAWN', None)  # these tests need the real spawn even when CI sets it globally
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md'); _w(self.goal, '# goal\n')
        subprocess.run([sys.executable, HOOK, 'start', self.goal], env=self.env, capture_output=True)

    def run_(self, *args, stdin=''):
        return subprocess.run([sys.executable, HOOK, *args], input=stdin, capture_output=True, text=True, env=self.env)

    def end_cycle(self, text, sid):
        time.sleep(0.01); _w(self.goal[:-3] + '-PROGRESS.md', '- unit\n', 'a')
        self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': text, 'session_id': sid}))

    def state(self):
        return _rj(os.path.join(self.tmp, 'SURF-TEST.json'))

    def log_(self):
        return _r(os.path.join(self.tmp, 'SURF-TEST.log'))

    def calls(self):
        return _r(self.cmux_log) if os.path.exists(self.cmux_log) else ''

    def wait_for(self, pred, secs=30):  # returns early; the ceiling only matters on a loaded machine
        end = time.time() + secs
        while time.time() < end:
            if pred(): return True
            time.sleep(0.05)
        return False

    def spawns_done(self, secs=30):
        """U40: wait until every detached spawn script of this lane has exited (its argv names the goal in self.tmp),
        instead of a fixed sleep: the observation window ends when nothing can type any more."""
        def none_left():
            ps = subprocess.run(['ps', '-ww', '-A', '-o', 'command='], capture_output=True, text=True).stdout  # -ww: COLUMNS
            return not any(self.tmp in line and line.lstrip().startswith(('sh ', '/bin/sh ')) for line in ps.splitlines())
        return self.wait_for(none_left, secs)

    def test_two_endings_one_spawn_one_clear(self):
        open(self.lands, 'w').close()
        self.end_cycle('v1\nNIGHTLANE: CONTINUE', 'OLD')
        self.end_cycle('v2 after a guard block\nNIGHTLANE: CONTINUE', 'OLD')
        self.assertTrue(self.wait_for(lambda: self.state().get('ack')))
        self.assertTrue(self.spawns_done())
        self.assertEqual(self.calls().count('send'), 1, self.calls())
        self.assertEqual(self.calls().count('paste'), 1, self.calls())
        self.assertEqual(self.state()['cycle'], 2); self.assertEqual(self.state()['status'], 'running')

    def test_superseded_spawn_exits_quietly(self):
        # a fast cycle ends before the older spawn's ack check: the old spawn used to see ack≠its key → re-paste the
        # stale cycle prompt ×3 → STALLED a working run
        self.env['NIGHTLANE_ACK_WAIT'] = '1.5'
        open(self.lands, 'w').close()
        self.end_cycle('a\nNIGHTLANE: CONTINUE', 'A')      # spawn 1 lands cycle 2
        self.assertTrue(self.wait_for(lambda: self.state().get('ack')))
        self.end_cycle('b\nNIGHTLANE: CONTINUE', 'B')      # cycle 2 ends fast → spawn 2 supersedes spawn 1
        self.assertTrue(self.spawns_done())
        self.assertNotIn('STALLED', self.log_()); self.assertNotIn('GAVE UP', self.log_())
        self.assertEqual(self.calls().count('paste'), 2, self.calls())
        self.assertEqual(self.state()['status'], 'running'); self.assertEqual(self.state()['cycle'], 3)

    def test_stall_then_longer_retries_recover(self):
        self.end_cycle('a\nNIGHTLANE: CONTINUE', 'A')
        self.assertTrue(self.wait_for(lambda: 'STALLED' in self.log_()))
        self.assertEqual(self.state()['status'], 'stalled')
        open(self.lands, 'w').close()                       # tab wakes up → the next retry lands
        self.assertTrue(self.wait_for(lambda: self.state()['status'] == 'running'))
        self.assertTrue(self.spawns_done())
        self.assertNotIn('GAVE UP', self.log_())
        self.assertIn('RECOVERED', self.log_())

    def test_stall_retries_exhausted_gives_up_once(self):
        self.end_cycle('a\nNIGHTLANE: CONTINUE', 'A')
        self.assertTrue(self.wait_for(lambda: 'GAVE UP' in self.log_(), secs=60))
        self.assertEqual(self.state()['status'], 'stalled')
        self.assertEqual(self.calls().count('send'), 1, 'never re-/clear on retry')
        self.assertEqual(self.calls().count('paste'), 3 + 2)


if __name__ == '__main__':
    unittest.main()
