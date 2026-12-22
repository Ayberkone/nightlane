"""Background-task deferral, no-progress breaker, per-cycle facts in cycles[]."""
import json, os, subprocess, sys, tempfile, time, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _rj, _w, _wj  # noqa: E402

HOOK = os.environ.get('NIGHTLANE_HOOK_UNDER_TEST') or os.path.join(os.path.dirname(__file__), '..', 'nightlane', 'core.py')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


class CycleEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = os.path.realpath(tempfile.mkdtemp())
        git(self.repo, 'init', '-q')
        git(self.repo, 'config', 'user.email', 't@example.invalid'); git(self.repo, 'config', 'user.name', 'T')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        self.commit('first')
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp, CMUX_SURFACE_ID='SURF-CE',
                        NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_NO_NOTIFY='1')
        self.goal = os.path.join(self.repo, 'NIGHTLANE-x.md')
        _w(self.goal, '# goal\n- [ ] U1 a\n- [ ] U2 b\n- [ ] U3 c\n')
        self.progress = self.goal[:-3] + '-PROGRESS.md'
        r = self.run_('start', self.goal); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def commit(self, msg):
        with open(os.path.join(self.repo, 'f.txt'), 'a') as f:
            f.write(msg + '\n')
        git(self.repo, 'add', 'f.txt'); git(self.repo, 'commit', '-q', '-m', msg)

    def run_(self, *args, stdin=''):
        return subprocess.run([sys.executable, HOOK, *args], input=stdin, capture_output=True, text=True,
                              env=self.env, cwd=self.repo)

    def state(self):
        return _rj(os.path.join(self.tmp, 'SURF-CE.json'))

    def log_(self):
        return _r(os.path.join(self.tmp, 'SURF-CE.log'))

    def end_cycle(self, text='NIGHTLANE: CONTINUE', nxt='same thing', resume=True, **extra):
        time.sleep(0.01)
        with open(self.progress, 'a') as f:
            f.write(f'### entry\nResult: x\n**Next:** {nxt}\n')
        text = f'reply {time.time_ns()}\n{text}'  # identical replies are deduplicated as a re-fired Stop
        r = self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': text, 'cwd': self.repo,
                                                     'session_id': f'sess-{time.time_ns()}', **extra}))
        if resume and self.state()['status'] == 'running':
            self.run_('hook-prompt', stdin=json.dumps({'prompt': f"NIGHTLANE RESUME cycle {self.state()['cycle']}/25"}))
        return r

    def tick(self, n):
        t = _r(self.goal).replace(f'- [ ] U{n}', f'- [x] U{n}'); _w(self.goal, t)

    # ---- (a) background tasks
    def test_running_background_task_defers_the_clear(self):
        self.end_cycle(resume=False, background_tasks=[{'id': 'b1', 'status': 'running', 'description': 'tests'}])
        st = self.state()
        self.assertEqual(st['cycle'], 1)
        self.assertEqual(st['deferred_end'], 'CONTINUE')
        self.assertNotIn('DRY spawn', self.log_())
        self.assertIn('background task(s) running (b1)', self.log_())
        self.assertNotIn('cycles', st)
        # the task finished; the reply after its notification has no marker → the remembered end is used
        self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': 'tests passed, all good', 'cwd': self.repo,
                                                 'session_id': 'later', 'background_tasks': []}))
        st = self.state()
        self.assertEqual(st['cycle'], 2)
        self.assertNotIn('deferred_end', st)
        self.assertEqual(self.log_().count('DRY spawn'), 1)

    def test_a_background_task_holds_the_end_only_up_to_the_cap(self):
        # 9 Dec: a forgotten background shell deferred every cycle end of a lane for hours
        self.end_cycle(resume=False, background_tasks=[{'id': 'b1', 'status': 'running'}])
        self.assertEqual(self.state()['cycle'], 1)
        st = self.state(); st['deferred_since'] -= 1300; _wj(os.path.join(self.tmp, 'SURF-CE.json'), st)
        self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': 'still waiting\nNIGHTLANE: CONTINUE',
                                                 'cwd': self.repo, 'session_id': 'late',
                                                 'background_tasks': [{'id': 'b1', 'status': 'running'}]}))
        st = self.state()
        self.assertEqual(st['cycle'], 2)
        self.assertNotIn('deferred_since', st)
        self.assertIn('b1 still running 21 min after the cycle ended', self.log_())

    def test_a_deferral_left_by_an_older_nightlane_is_capped_from_the_cycle_start(self):
        # 9 Dec: a lane deferred before deferred_since existed restarted the 20-min wait on every Stop
        self.end_cycle(resume=False, background_tasks=[{'id': 'b1', 'status': 'running'}])
        st = self.state(); st.pop('deferred_since'); st['cycle_started'] -= 1300; st['deferred_cycle_started'] = st['cycle_started']
        _wj(os.path.join(self.tmp, 'SURF-CE.json'), st)
        self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': 'still waiting\nNIGHTLANE: CONTINUE',
                                                 'cwd': self.repo, 'session_id': 'late',
                                                 'background_tasks': [{'id': 'b1', 'status': 'running'}]}))
        self.assertEqual(self.state()['cycle'], 2)
        self.assertIn('b1 still running', self.log_())

    def test_finished_background_tasks_do_not_defer(self):
        self.end_cycle(resume=False, background_tasks=[{'id': 'b1', 'status': 'completed'}, {'id': 'b2', 'status': 'failed'}])
        self.assertEqual(self.state()['cycle'], 2)

    def test_background_task_defers_done_too(self):
        self.end_cycle('NIGHTLANE: DONE', resume=False, background_tasks=['shell-7'])
        self.assertEqual(self.state()['status'], 'running')
        self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': 'NIGHTLANE: DONE', 'cwd': self.repo,
                                                 'session_id': 'x2'}))
        # the deferral is over and the DONE is handled; with U1–U3 open it is refused, the next cycle starts
        self.assertEqual(self.state()['cycle'], 2)
        self.assertIn('DONE refused — U1, U2, U3 still open', self.log_())

    def test_deferred_marker_does_not_leak_into_the_next_cycle(self):
        self.end_cycle(resume=False, background_tasks=[{'id': 'b1'}])
        self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': 'NIGHTLANE: CONTINUE', 'cwd': self.repo,
                                                 'session_id': 'x3'}))
        self.run_('hook-prompt', stdin=json.dumps({'prompt': 'NIGHTLANE RESUME cycle 2/25'}))
        self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': 'mid reply, no marker', 'cwd': self.repo,
                                                 'session_id': 'x4'}))
        self.assertEqual(self.state()['cycle'], 2)

    # ---- (c) cycles[]
    def test_cycles_record_per_cycle_facts(self):
        self.commit('u1'); self.tick(1)
        self.end_cycle(nxt='U2 — build b')
        c = self.state()['cycles']
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0]['n'], 1)
        self.assertEqual(c[0]['marker'], 'CONTINUE')
        self.assertEqual(c[0]['sha'], git(self.repo, 'rev-parse', 'HEAD'))
        self.assertEqual(c[0]['units_done'], 1)
        self.assertEqual(c[0]['next'], 'U2 — build b')
        self.assertTrue(c[0]['progress'])
        self.assertTrue({'n', 'ended', 'marker', 'sha', 'units_done', 'next'} <= set(c[0]))

    def test_cycles_are_capped_at_60(self):
        st = self.state(); st['cycles'] = [{'n': i, 'sha': None, 'units_done': 0, 'next': str(i)} for i in range(60)]
        _wj(os.path.join(self.tmp, 'SURF-CE.json'), st)
        self.end_cycle(nxt='new')
        c = self.state()['cycles']
        self.assertEqual(len(c), 60)
        self.assertEqual(c[-1]['next'], 'new')
        self.assertEqual(c[0]['n'], 1)

    # ---- (b) no-progress breaker
    def test_three_cycles_without_progress_finish_the_lane(self):
        self.end_cycle(nxt='stuck')       # cycle 1: Next changed vs start → progress
        self.end_cycle(nxt='stuck')       # 2: nothing moved → 1
        self.end_cycle(nxt='stuck')       # 3 → 2
        self.assertEqual(self.state()['status'], 'running')
        self.end_cycle(nxt='stuck')       # 4 → 3 → breaker
        st = self.state()
        self.assertEqual(st['status'], 'finished')
        self.assertEqual(st['finished_reason'], 'no progress in 3 cycles')
        self.assertIn('NIGHTLANE SUMMARY', self.log_())  # summary still runs
        ev = [json.loads(l) for l in _r(os.path.join(self.tmp, 'SURF-CE.events.jsonl')).splitlines(True)]
        self.assertEqual(ev[-1]['kind'], 'finish')

    def test_any_signal_resets_the_streak(self):
        self.end_cycle(nxt='a')
        self.end_cycle(nxt='a'); self.end_cycle(nxt='a')
        self.commit('real work')
        self.end_cycle(nxt='a')                       # new commit
        self.end_cycle(nxt='a'); self.end_cycle(nxt='a')
        self.tick(1)
        self.end_cycle(nxt='a')                       # new tick
        self.end_cycle(nxt='a'); self.end_cycle(nxt='a')
        self.end_cycle(nxt='b')                       # new Next text
        st = self.state()
        self.assertEqual(st['status'], 'running')
        self.assertEqual(st['no_progress'], 0)
        self.assertEqual(st['cycle'], 11)

    def test_v1_state_without_baseline_counts_first_cycle_as_progress(self):
        st = self.state()
        for k in ('start_units', 'start_next', 'cycles', 'no_progress'):
            st.pop(k, None)
        _wj(os.path.join(self.tmp, 'SURF-CE.json'), st)
        self.end_cycle(nxt='')
        st = self.state()
        self.assertEqual(st['no_progress'], 0)
        self.assertTrue(st['cycles'][0]['progress'])


if __name__ == '__main__':
    unittest.main()
