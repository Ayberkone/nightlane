"""Unit tests for nightlane/supervisor.py (real nightlane.py + a fake cmux binary).
Run: python3 -m unittest tests/test_nightlane_supervisor.py"""
import datetime as dt, json, os, stat, subprocess, sys, tempfile, time, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402
from _fsutil import _r, _rj, _w, _wj  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SUP = os.path.join(HERE, '..', 'nightlane', 'supervisor.py')
HOOK = os.path.join(HERE, '..', 'nightlane', 'core.py')
FAKE_CMUX = '''#!/bin/sh
echo "$@" >> "$FAKE_DIR/calls"
if [ "$1" = read-screen ]; then
  [ -f "$FAKE_DIR/gone-$3" ] && exit 1
  n=$(cat "$FAKE_DIR/reads" 2>/dev/null || echo 0); echo $((n+1)) > "$FAKE_DIR/reads"
  [ -f "$FAKE_DIR/ticking-$3" ] && echo "frame $n"
  cat "$FAKE_DIR/screen-$3" 2>/dev/null; exit 0
fi
[ -f "$FAKE_DIR/refuse" ] && exit 1
exit 0
'''
IDLE = '⏺ done\n❯ \n  ⏵⏵ bypass permissions on\n'
BUSY = '⏺ Running 1 shell command…\n✢ Manifesting… (3m 24s · ↓ 18.8k tokens)\n❯ \n'


class Supervisor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.fake = os.path.join(self.tmp, 'fake'); os.makedirs(self.fake)
        exe = os.path.join(self.fake, 'cmux'); _w(exe, FAKE_CMUX); os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, CMUX_BUNDLED_CLI_PATH=exe, FAKE_DIR=self.fake,
                        NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_SUP_NO_DAEMON='1', NIGHTLANE_SUP_SNAP_WAIT='0',
                        NIGHTLANE_SUP_CLEAR_WAIT='0', NIGHTLANE_SUP_SETTLE='0', NIGHTLANE_SUP_STALL_GRACE='0',
                        NIGHTLANE_SUP_BACKOFF='0', NIGHTLANE_SUP_SILENT='3000', NIGHTLANE_SUP_START_WAIT='0',
                        NIGHTLANE_CONFIG=os.devnull)  # never the user's real ~/.nightlane/config.toml
        self.env.pop('CMUX_SURFACE_ID', None); self.env.pop('TMUX_PANE', None); self.env.pop('TMUX', None); self.env.pop('HERDR_PANE_ID', None)
        self.goal = self.mkgoal('NIGHTLANE-one.md', '- [x] a\n- [ ] b\n')
        self.screen('LANE', IDLE); self.screen('MGR', IDLE)

    # ---- helpers
    def mkgoal(self, name, body):
        p = os.path.join(self.tmp, name); _w(p, body); return p

    def screen(self, s, text):
        _w(os.path.join(self.fake, f'screen-{s}'), text)

    def sup(self, *args):
        r = subprocess.run([sys.executable, SUP, *args], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr); return r.stdout

    def ap(self, *args, s='LANE', stdin='', cwd=None):
        return subprocess.run([sys.executable, HOOK, *args], input=stdin, capture_output=True, text=True,
                              env=dict(self.env, CMUX_SURFACE_ID=s), cwd=cwd)

    def st(self, s='LANE'):
        return _rj(os.path.join(self.state, f'{s}.json'))

    def patch(self, s='LANE', **kv):
        d = self.st(s); d.update(kv); _wj(os.path.join(self.state, f'{s}.json'), d)

    def calls(self):
        p = os.path.join(self.fake, 'calls'); return _r(p) if os.path.exists(p) else ''

    def lane_log(self, s='LANE'):
        return _r(os.path.join(self.state, f'{s}.log'))

    def suplog(self):
        p = os.path.join(self.state, 'supervisor', 'log'); return _r(p) if os.path.exists(p) else ''

    def mem(self, s='LANE'):
        return _rj(os.path.join(self.state, 'supervisor', 'mem.json')).get(s, {})

    def start(self, goal=None, *extra):
        r = self.ap('start', goal or self.goal, *extra); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def finish(self, text='NIGHTLANE: DONE'):
        time.sleep(0.01); _w(self.st()['progress'], '- unit\n', 'a')
        self.ap('hook-stop', stdin=json.dumps({'last_assistant_message': text}))
        self.assertEqual(self.st()['status'], 'finished')

    # ---- resume
    def test_stalled_idle_tab_is_resumed(self):
        self.start(); self.patch(status='stalled')
        self.sup('tick')
        self.assertEqual(self.st()['status'], 'running')
        self.assertIn('RESUME by command', self.lane_log())

    def test_stalled_but_working_tab_is_never_touched(self):
        self.start(); self.patch(status='stalled'); self.screen('LANE', BUSY)
        self.sup('tick')
        self.assertEqual(self.st()['status'], 'stalled')
        self.assertNotIn('RESUME', self.lane_log())

    def test_screen_that_changes_between_two_reads_counts_as_working(self):
        self.start(); self.patch(status='stalled'); open(os.path.join(self.fake, 'ticking-LANE'), 'w').close()
        self.sup('tick')
        self.assertEqual(self.st()['status'], 'stalled')

    def test_running_lane_within_the_quiet_window_is_left_alone(self):
        self.start()
        self.sup('tick')
        self.assertNotIn('read-screen', self.calls())
        self.assertNotIn('RESUME', self.lane_log())

    def test_running_lane_silent_too_long_and_idle_is_resumed(self):
        self.start(); self.env['NIGHTLANE_SUP_SILENT'] = '0'; self.patch(cycle_started=0)
        self.sup('tick')
        self.assertIn('RESUME by command', self.lane_log())

    def test_an_end_held_past_the_cap_by_a_background_task_is_resumed_without_the_long_silence(self):
        self.start(); self.env['NIGHTLANE_SUP_STALL_GRACE'] = '0'
        started = time.time() - 1500
        self.patch(cycle_started=started, deferred_end='CONTINUE', deferred_cycle_started=started,
                   deferred_since=time.time() - 1300, heartbeat=0)
        self.sup('tick')
        self.assertIn('RESUME by command', self.lane_log())

    def test_a_deferral_from_an_older_nightlane_without_its_start_time_is_still_capped(self):
        self.start(); self.env['NIGHTLANE_SUP_STALL_GRACE'] = '0'
        started = time.time() - 1500
        self.patch(cycle_started=started, deferred_end='CONTINUE', deferred_cycle_started=started,
                   heartbeat=time.time() - 1300)
        self.sup('tick')
        self.assertIn('RESUME by command', self.lane_log())

    def test_a_fresh_deferral_from_an_older_nightlane_still_waits(self):
        self.start(); self.env['NIGHTLANE_SUP_STALL_GRACE'] = '0'
        started = time.time() - 1500
        self.patch(cycle_started=started, deferred_end='CONTINUE', deferred_cycle_started=started,
                   heartbeat=time.time() - 60)
        self.sup('tick')
        self.assertNotIn('RESUME', self.lane_log())

    def test_a_fresh_background_deferral_still_waits(self):
        self.start()
        started = time.time() - 1500
        self.patch(cycle_started=started, deferred_end='CONTINUE', deferred_cycle_started=started,
                   deferred_since=time.time() - 60, heartbeat=0)
        self.sup('tick')
        self.assertNotIn('RESUME', self.lane_log())

    def test_resume_gives_up_after_five_tries_and_wakes_the_manager_once(self):
        self.start(); self.sup('manager', 'MGR', self.goal)
        for _ in range(8):
            self.patch(status='stalled'); self.sup('tick')
        self.assertEqual(self.lane_log().count('RESUME by command'), 5)
        self.assertEqual(self.calls().count('paste --surface MGR --submit SUPERVISOR EVENT'), 1)
        self.assertNotIn('wake', self.mem())

    def test_wake_clears_the_manager_first_only_when_its_last_verdict_is_safe(self):
        self.start(); self.sup('manager', 'MGR', self.goal)
        self.screen('MGR', '⏺ ok\nNOT safe to /clear — W10 running\n' + IDLE)
        for _ in range(7):
            self.patch(status='stalled'); self.sup('tick')
        self.assertNotIn('send --surface MGR /clear', self.calls())
        self.assertIn('paste --surface MGR', self.calls())

    def test_wake_into_a_safe_manager_clears_it_before_typing(self):
        self.start(); self.sup('manager', 'MGR', self.goal)
        self.screen('MGR', '⏺ old\nNOT safe to /clear — x\n⏺ new\nSafe to /clear — next: y\n' + IDLE)
        for _ in range(7):
            self.patch(status='stalled'); self.sup('tick')
        c = self.calls()
        self.assertLess(c.index('send --surface MGR /clear'), c.index('paste --surface MGR'))

    def test_idle_safe_manager_is_cleared_once_after_the_quiet_window(self):
        self.env['NIGHTLANE_SUP_MGR_IDLE'] = '0'
        self.start(); self.sup('manager', 'MGR')
        self.screen('MGR', '⏺ done\nSafe to /clear — next: y\n' + IDLE)
        self.sup('tick'); self.assertNotIn('send --surface MGR', self.calls())  # first sight only records the screen
        self.sup('tick'); self.assertEqual(self.calls().count('send --surface MGR /clear'), 1)
        self.screen('MGR', '⏺ owner typing a question\nNOT safe to /clear — z\n' + IDLE)
        self.sup('tick'); self.sup('tick')
        self.assertEqual(self.calls().count('send --surface MGR /clear'), 1)

    def test_manager_wake_waits_until_the_manager_tab_is_idle(self):
        self.start(); self.sup('manager', 'MGR'); self.screen('MGR', BUSY)
        for _ in range(7):
            self.patch(status='stalled'); self.sup('tick')
        self.assertNotIn('paste --surface MGR', self.calls())
        self.screen('MGR', IDLE); self.sup('tick')
        self.assertEqual(self.calls().count('paste --surface MGR'), 1)

    def test_unreadable_tab_alerts_and_does_not_resume(self):
        self.start(); self.patch(status='stalled'); open(os.path.join(self.fake, 'gone-LANE'), 'w').close()
        self.sup('tick')
        self.assertIn('ALERT unreadable', self.suplog())
        self.assertNotIn('RESUME', self.lane_log())

    def test_lane_past_its_deadline_is_not_resumed(self):
        self.start(); self.patch(status='stalled', deadline=(dt.datetime.now() - dt.timedelta(hours=1)).isoformat(timespec='seconds'))
        self.sup('tick')
        self.assertNotIn('RESUME', self.lane_log())

    # ---- chain
    def test_finished_lane_without_a_chain_never_starts_anything(self):
        self.start(self.mkgoal('NIGHTLANE-full.md', '- [x] a\n')); self.finish()
        self.sup('tick')
        self.assertEqual(self.calls(), '')

    def test_finished_lane_without_a_chain_wakes_the_manager_once(self):
        # a finished lane without a chain once never reached the manager
        self.start(self.mkgoal('NIGHTLANE-full.md', '- [x] a\n')); self.finish(); self.sup('manager', 'MGR')
        self.sup('tick'); self.sup('tick')
        self.assertEqual(self.calls().count('NIGHTLANE-full.md finished'), 1)
        self.assertNotIn('send --surface MGR /clear', self.calls())  # the prompt itself asks for a `Safe to /clear` line

    def test_lane_stopped_by_command_never_wakes_the_manager(self):
        # 27 Nov 23:5x: manager stopped a dead lane tab by hand, v2 then woke the manager about its own stop
        self.start(self.mkgoal('NIGHTLANE-full.md', '- [x] a\n')); self.finish(); self.sup('manager', 'MGR')
        self.patch(finished_reason='stopped by command')
        self.sup('tick')
        self.assertNotIn('finished', self.calls())

    def test_old_unchained_finish_and_the_managers_own_lane_stay_silent(self):
        self.start(self.mkgoal('NIGHTLANE-full.md', '- [x] a\n')); self.finish(); self.sup('manager', 'MGR')
        self.patch(finished_at=(dt.datetime.now() - dt.timedelta(hours=7)).isoformat(timespec='seconds'))
        self.sup('tick')
        self.assertNotIn('paste', self.calls())
        self.patch(finished_at=dt.datetime.now().isoformat(timespec='seconds')); self.sup('manager', 'LANE')
        self.sup('tick')
        self.assertNotIn('finished', self.calls())

    def test_all_units_closed_starts_the_next_goal_in_the_same_tab(self):
        nxt = self.mkgoal('NIGHTLANE-two.md', '- [ ] z\n')
        self.start(self.mkgoal('NIGHTLANE-full.md', '- [x] a\n- [!] b\n')); self.finish()
        self.sup('queue', 'LANE', nxt, '--max-cycles', '7')
        self.sup('tick')
        c = self.calls()
        self.assertIn('send --surface LANE /clear', c)
        self.assertRegex(c, r'paste --surface LANE --submit Run this command: `python3 \S+core\.py start \S+NIGHTLANE-two\.md --until \d\d:\d\d --max-cycles 7`, ')
        self.assertEqual(_rj(os.path.join(self.state, 'supervisor', 'queue.json'))['chains']['LANE'], [])
        self.sup('tick')  # same finish is handled once; the pending start is not typed twice within the wait
        self.start(nxt)   # the tab's session ran the typed command
        self.sup('tick')
        self.assertIn('confirmed running: NIGHTLANE-two.md', self.suplog())
        self.assertNotIn('pending', self.mem())

    def test_finish_is_not_acted_on_while_the_summary_is_still_being_written(self):
        nxt = self.mkgoal('NIGHTLANE-two.md', '- [ ] z\n')
        self.start(self.mkgoal('NIGHTLANE-full.md', '- [x] a\n')); self.finish(); self.sup('queue', 'LANE', nxt)
        self.screen('LANE', BUSY); self.sup('tick')
        self.assertNotIn('paste', self.calls())
        self.screen('LANE', IDLE); self.sup('tick')
        self.assertIn('NIGHTLANE-two.md', self.calls())

    def test_done_with_open_units_holds_the_chain_and_wakes_the_manager(self):
        nxt = self.mkgoal('NIGHTLANE-two.md', '- [ ] z\n')
        # a lane can no longer finish DONE with units open; a unit reopened after the finish (or a finish by an
        # older nightlane) still holds the chain
        _w(self.goal, '- [x] a\n- [x] b\n'); self.start(); self.finish(); _w(self.goal, '- [x] a\n- [ ] b\n')
        self.sup('queue', 'LANE', nxt); self.sup('manager', 'MGR')
        self.sup('tick'); self.sup('tick')
        c = self.calls()
        self.assertNotIn('paste --surface LANE', c)
        self.assertEqual(c.count('paste --surface MGR --submit SUPERVISOR EVENT'), 1)
        self.assertIn('reported DONE with 1 open units', c)

    def test_budget_end_with_open_units_restarts_the_same_goal_at_most_twice(self):
        self.sup('queue', 'LANE', self.mkgoal('NIGHTLANE-two.md', '- [ ] z\n'))
        for i in range(3):
            self.start(self.goal, '--max-cycles', '1'); self.sup('tick')  # tick = confirms the restart it typed
            self.finish('NIGHTLANE: CONTINUE')
            self.assertIn('max cycles', self.st()['finished_reason'])
            # finished_at has 1 s resolution: give each ending its own earlier second instead of sleeping 1.1 s
            back = dt.datetime.now().replace(microsecond=0) - dt.timedelta(seconds=10 * (i + 1))
            self.patch(finished_at=back.isoformat())
            self.sup('tick')
        self.assertEqual(self.calls().count('NIGHTLANE-one.md --until'), 2)
        self.assertNotIn('NIGHTLANE-two.md', self.calls())
        self.assertIn('ALERT budget', self.suplog())

    def test_stop_by_command_does_not_chain(self):
        self.start(self.mkgoal('NIGHTLANE-full.md', '- [x] a\n')); self.ap('stop')
        self.sup('queue', 'LANE', self.mkgoal('NIGHTLANE-two.md', '- [ ] z\n')); self.sup('tick')
        self.assertNotIn('paste', self.calls())

    def test_start_that_never_lands_is_retried_then_reported(self):
        self.start(self.mkgoal('NIGHTLANE-full.md', '- [x] a\n')); self.finish()
        self.sup('queue', 'LANE', self.mkgoal('NIGHTLANE-two.md', '- [ ] z\n'))
        for _ in range(6):
            self.sup('tick')
        self.assertEqual(self.calls().count('paste --surface LANE'), 3)
        self.assertIn('ALERT start:', self.suplog())

    def test_empty_chain_end_tells_the_manager(self):
        self.start(self.mkgoal('NIGHTLANE-full.md', '- [x] a\n')); self.finish(); self.sup('manager', 'MGR')
        with open(os.path.join(self.state, 'supervisor', 'queue.json')) as f:
            q = json.load(f)
        q['chains']['LANE'] = []; _wj(os.path.join(self.state, 'supervisor', 'queue.json'), q)
        self.sup('tick')
        self.assertIn('chain is empty', self.calls())

    def test_paused_lane_is_never_resumed(self):
        self.start(); self.env['NIGHTLANE_SUP_SILENT'] = '0'; self.patch(cycle_started=0)
        self.assertEqual(self.ap('pause').returncode, 0)
        self.sup('tick')
        self.assertNotIn('RESUME by command', self.lane_log())
        self.assertEqual(self.st()['status'], 'paused')

    # ---- closing finished tabs (they used to stay open until closed by hand)
    def summarized(self, verdict='Safe to /clear — next: nothing'):
        self.start(self.mkgoal('NIGHTLANE-full.md', '- [x] a\n')); self.finish()
        self.ap('hook-prompt', stdin=json.dumps({'prompt': 'NIGHTLANE SUMMARY — nightlane finished'}))
        self.screen('LANE', f'⏺ summary\n  {verdict}\n❯ \n  ⏵⏵ bypass permissions on\n')
        self.patch(launcher='run')  # only a tab `nightlane run` opened closes by itself
        self.env['NIGHTLANE_SUP_CLOSE_GRACE'] = '0'

    def test_finished_safe_tab_is_closed_once_after_its_screen_settles(self):
        self.summarized()
        self.sup('tick'); self.assertNotIn('close-surface', self.calls())  # first look only records the screen
        self.sup('tick'); self.sup('tick')
        self.assertEqual(self.calls().count('close-surface --surface LANE --force'), 1)
        self.assertIn('CLOSE finished tab LANE', self.suplog())

    def test_last_surface_refusal_closes_the_lanes_workspace(self):
        exe = self.env['CMUX_BUNDLED_CLI_PATH']
        _w(exe, FAKE_CMUX.replace('#!/bin/sh\n', '#!/bin/sh\n[ "$1" = close-surface ] && { echo "$@" >> "$FAKE_DIR/calls"; exit 1; }\n', 1))
        self.summarized(); self.patch(workspace='WS-LANE')
        self.sup('tick'); self.sup('tick')
        self.assertIn('workspace close --workspace WS-LANE --force', self.calls())

    def test_not_safe_summary_keeps_the_tab_open(self):
        self.summarized('NOT safe to /clear — waiting on your password')
        self.sup('tick'); self.sup('tick')
        self.assertNotIn('close-', self.calls())

    def test_tab_the_owner_typed_into_after_the_summary_is_never_closed(self):
        self.summarized()
        self.ap('hook-prompt', stdin=json.dumps({'prompt': 'why did you close my sessions'}))
        self.sup('tick'); self.sup('tick')
        self.assertNotIn('close-', self.calls())

    def test_system_turn_in_a_finished_tab_does_not_count_as_the_owner(self):
        self.summarized()
        self.ap('hook-prompt', stdin=json.dumps({'prompt': '<task-notification>done</task-notification>'}))
        self.assertNotIn('human_at', self.st())

    def test_tab_with_a_queued_goal_or_the_manager_tab_is_never_closed(self):
        self.summarized(); self.sup('queue', 'LANE', self.goal)
        self.sup('tick'); self.sup('tick')
        self.assertNotIn('close-', self.calls())
        self.setUp(); self.summarized(); self.sup('manager', 'LANE')
        self.sup('tick'); self.sup('tick')
        self.assertNotIn('close-', self.calls())

    def test_screen_still_changing_or_grace_not_over_keeps_the_tab(self):
        self.summarized(); self.env['NIGHTLANE_SUP_CLOSE_GRACE'] = '3600'
        self.sup('tick'); self.sup('tick')
        self.assertNotIn('close-', self.calls())
        self.env['NIGHTLANE_SUP_CLOSE_GRACE'] = '0'; _w(os.path.join(self.fake, 'ticking-LANE'), '')
        self.sup('tick'); self.sup('tick')
        self.assertNotIn('close-', self.calls())

    def test_lane_without_a_summary_prompt_is_not_closed(self):
        self.start(self.mkgoal('NIGHTLANE-full.md', '- [x] a\n')); self.finish()
        self.screen('LANE', '⏺ x\n  Safe to /clear — next: y\n❯ \n'); self.env['NIGHTLANE_SUP_CLOSE_GRACE'] = '0'
        self.sup('tick'); self.sup('tick')
        self.assertNotIn('close-', self.calls())

    def test_daemon_stays_live_until_the_finished_tab_is_closed(self):
        self.summarized(); self.sup('manager', 'MGR')
        self.patch(finished_at=(dt.datetime.now() - dt.timedelta(hours=1)).isoformat(timespec='seconds'))
        code = 'import sys; sys.path.insert(0, %r); from nightlane import supervisor as s; print(s.live())' % os.path.join(HERE, '..')
        live = lambda: subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=self.env).stdout.strip()
        self.sup('tick'); self.assertEqual(live(), 'True')
        self.sup('tick'); self.assertEqual(live(), 'False')

    # ---- plumbing
    def test_supervisor_files_do_not_break_nightlane_status_all(self):
        self.start(); self.sup('queue', 'LANE', self.goal); self.sup('tick')
        r = self.ap('status', '--all')
        self.assertIn('running', r.stdout); self.assertEqual(r.stderr, '')

    def test_concurrent_queue_writers_lose_nothing(self):
        goals = [self.mkgoal(f'NIGHTLANE-g{i}.md', '- [ ] z\n') for i in range(12)]
        self.env['NIGHTLANE_SUP_INTERVAL'] = '0.2'
        ps = [subprocess.Popen([sys.executable, SUP, 'queue', 'LANE', g], env=self.env, stdout=subprocess.DEVNULL) for g in goals]
        for p in ps:
            self.assertEqual(p.wait(), 0)
        got = [e['goal'] for e in _rj(os.path.join(self.state, 'supervisor', 'queue.json'))['chains']['LANE']]
        self.assertEqual(sorted(got), sorted(os.path.abspath(g) for g in goals))

    @unittest.skipIf(os.path.isfile(os.path.join(HERE, '..', '.git')),
                     "a lane's worktree: `ensure` starts the installed supervisor there by design (W62), not this "
                     "checkout's code, so this would test the wrong copy (or none under an isolated HOME)")
    def test_ensure_starts_one_daemon_only_when_a_lane_is_live_and_it_exits_when_asked(self):
        del self.env['NIGHTLANE_SUP_NO_DAEMON']; self.sup('ensure')
        self.assertIn('NOT running', self.sup('status'))  # nothing live → no daemon
        self.start(); self.env['NIGHTLANE_SUP_INTERVAL'] = '0.2'
        self.sup('ensure'); self.sup('ensure')
        pidf = os.path.join(self.state, 'supervisor', 'pid')
        # U40: wait for the daemon to come up, then two intervals for a second one to show
        end = time.time() + _fsutil.scaled(30)
        while time.time() < end and not (os.path.exists(pidf) and 'supervisor up' in self.suplog()):
            time.sleep(0.05)
        time.sleep(0.4)
        pid = int(_r(pidf))
        try:
            self.assertEqual(self.suplog().count('supervisor up'), 1)
            self.assertIn(f'pid {pid}', self.sup('status'))
        finally:
            os.kill(pid, 15)


if __name__ == '__main__':
    unittest.main()
