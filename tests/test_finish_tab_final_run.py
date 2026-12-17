"""A tab lane gets the final full Verify-all before DONE, like a headless lane. When the lane's last full
run is older than its last commit (rules.needs_final), the DONE cycle takes the detached `rules-end` path (never the
Stop hook itself: it takes minutes), which runs rules.final_gate, logs a `rules` event `final passed|failed — …`, shows
`final check: the whole test suite at <sha>` while it runs, and turns a failure into another cycle."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, subprocess, sys, tempfile, time, unittest  # noqa: E401
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import core, rules  # noqa: E402


def git(repo, *a):
    return subprocess.run(['git', '-C', repo, *a], capture_output=True, text=True, check=True).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def read(path):
    with open(path) as f:
        return f.read()


PASS = (True, 'verify-all', 'Verify-all (full, final) 10 tests OK')
FAIL = (False, 'verify-all', 'Verify-all (full, final at abc1234) 1 new failure: test_x')


class FinalRun(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-finish-u2-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q')
        for k, v in (('user.email', 't@example.invalid'), ('user.name', 'T'), ('commit.gpgsign', 'false')):
            git(self.repo, 'config', k, v)
        self.goal = os.path.join(self.repo, 'G.md')
        self.progress = os.path.join(self.repo, 'G-PROGRESS.md')
        write(self.goal, '# g\n\n- [x] U1 first done: 0000000\n')
        write(self.progress, '# p\n\n### cycle 1 — U1\nResult: x\n**Next:** none\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'goal')
        self.start = git(self.repo, 'rev-parse', 'HEAD')
        self.s = 'tab-finish-u2'
        env = {'HOME': os.path.join(self.tmp, 'home'), 'NIGHTLANE_STATE_DIR': self.state, 'NIGHTLANE_CONFIG': os.devnull,
               'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_DRY_SPAWN': '1', 'CMUX_SURFACE_ID': self.s,
               'NIGHTLANE_CMUX_SIDEBAR': '0'}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        for k in ('NIGHTLANE_RUN', 'CLAUDE_CODE_RETRY_WATCHDOG', 'NIGHTLANE_RULES_INLINE'):
            os.environ.pop(k, None)
        pt = mock.patch.object(core, 'STATE_DIR', self.state)
        pt.start()
        self.addCleanup(pt.stop)
        st = {'status': 'running', 'goal': self.goal, 'progress': self.progress, 'cycle': 3, 'max_cycles': 10,
              'max_agents': 3, 'agents_this_cycle': 0, 'started': '2026-12-03T09:00:00', 'deadline': '2099-01-01T08:00:00',
              'surface': self.s, 'backend': 'cmux', 'cwd': self.repo, 'repo': self.repo, 'start_sha': self.start,
              'start_units': 0, 'cycle_started': time.time() - 60}
        core.rules_snapshot(st)  # U1 was ticked (and checked) before: no new tick this cycle
        core.save(st, self.s)

    def stale_full_run(self):
        """The gate's picked-tests record: the last full pass is at the start commit, the lane committed since."""
        write(os.path.join(self.state, f'{self.s}.checks.json'),
              json.dumps({'last_full': self.start, 'last_ok': self.start, 'since_full': 2}))
        write(os.path.join(self.repo, 'app.py'), 'x = 1\n')
        git(self.repo, 'add', 'app.py')
        git(self.repo, 'commit', '-qm', 'fix: later')
        return git(self.repo, 'rev-parse', 'HEAD')

    def stop(self, marker='DONE', text='ok'):
        with mock.patch.object(core, 'spawn_next_cycle') as spawn, mock.patch.object(core, 'finish') as fin:
            core.hook_stop({'last_assistant_message': f'{text}\nNIGHTLANE: {marker}', 'session_id': f'sess-{time.time_ns()}',
                            'cwd': self.repo})
        return spawn, fin

    def rules_events(self):
        path = os.path.join(self.state, f'{self.s}.events.jsonl')
        if not os.path.exists(path):
            return []
        return [e['detail'] for e in map(json.loads, read(path).splitlines()) if e['kind'] == 'rules']

    def test_rules_pending_is_true_for_a_done_that_owes_the_final_run(self):
        st = core.load(self.s)
        self.assertFalse(core.rules_pending(st, self.s, 'DONE'))  # no picked-tests record: nothing owed
        self.stale_full_run()
        self.assertTrue(core.rules_pending(st, self.s, 'DONE'))
        self.assertFalse(core.rules_pending(st, self.s, 'CONTINUE'))
        self.assertFalse(core.rules_pending(st))  # check_ticks' own call: new ticks only
        st['no_rules'] = True
        self.assertFalse(core.rules_pending(st, self.s, 'DONE'))

    def test_a_passing_final_run_lets_the_lane_finish(self):
        head = self.stale_full_run()
        with mock.patch.object(rules, 'final_gate', return_value=(PASS, [])) as fg:
            spawn, fin = self.stop('DONE')
        fg.assert_called_once()
        self.assertEqual(fg.call_args.kwargs.get('head'), head)
        fin.assert_called_once()
        spawn.assert_not_called()
        self.assertEqual(self.rules_events(), ['final passed — Verify-all (full, final) 10 tests OK'])
        self.assertNotIn('doing', core.load(self.s))

    def test_a_failing_final_run_turns_done_into_another_cycle(self):
        self.stale_full_run()

        def gate(st, lane, state_dir, head=None):  # what apply() does to the goal on a failed final run
            write(self.goal, '# g\n\n- [ ] U1 first\n  - REJECTED(nightlane): verify-all: 1 new failure — 2026-12-03\n')
            return FAIL, [{'unit': 'U1', 'action': 'rejected', 'rule': 'verify-all', 'detail': '1 new failure'}]
        with mock.patch.object(rules, 'final_gate', side_effect=gate):
            spawn, fin = self.stop('DONE')
        fin.assert_not_called()
        spawn.assert_called_once()
        self.assertEqual(core.load(self.s)['cycle'], 4)
        self.assertEqual(self.rules_events(), ['final failed — ' + FAIL[2]])

    def test_no_record_or_a_continue_runs_no_final(self):
        with mock.patch.object(rules, 'final_gate') as fg:
            spawn, fin = self.stop('DONE')
        fg.assert_not_called()
        fin.assert_called_once()
        self.stale_full_run()
        st = core.load(self.s)
        st['status'], st['cycle_started'] = 'running', time.time() - 30
        core.save(st, self.s)
        with mock.patch.object(rules, 'final_gate') as fg:
            self.stop('CONTINUE')
        fg.assert_not_called()

    def test_a_crash_in_the_final_run_does_not_kill_the_lane(self):
        self.stale_full_run()
        with mock.patch.object(rules, 'final_gate', side_effect=RuntimeError('boom')):
            spawn, fin = self.stop('DONE')
        fin.assert_called_once()
        self.assertEqual(self.rules_events(), ['final crashed: RuntimeError: boom'])

    def test_the_hook_hands_the_final_run_to_the_detached_rules_end(self):
        self.stale_full_run()
        real, spawned = subprocess.Popen, []

        def popen(argv, *a, **kw):  # only the detached rules-end is held back; git still runs
            if 'rules-end' in argv:
                spawned.append(argv)
                return mock.Mock()
            return real(argv, *a, **kw)
        with mock.patch.dict(os.environ, {'NIGHTLANE_DRY_SPAWN': ''}), \
                mock.patch.object(core.subprocess, 'Popen', side_effect=popen), \
                mock.patch.object(rules, 'final_gate') as fg:
            spawn, fin = self.stop('DONE')
        fg.assert_not_called()  # never in the Stop hook itself
        fin.assert_not_called()
        self.assertEqual(spawned[0][-2:], ['rules-end', self.s])
        self.assertEqual(core.load(self.s)['rules_end']['marker'], 'DONE')
        seen = []

        def gate(st, lane, state_dir, head=None):
            seen.append(core.doing_text(core.load(self.s)))
            return PASS, []
        with mock.patch.object(rules, 'final_gate', side_effect=gate), \
                mock.patch.object(core, 'finish') as fin2, mock.patch.object(core, 'spawn_next_cycle') as spawn2:
            self.assertEqual(core.cli(['rules-end', self.s]), 0)
        self.assertTrue(seen[0].startswith('final check: the whole test suite at '), seen)
        fin2.assert_called_once()
        spawn2.assert_not_called()
        self.assertEqual(self.rules_events(), ['final passed — ' + PASS[2]])

    def test_a_pause_while_the_final_run_ran_wins(self):
        self.stale_full_run()
        st = core.load(self.s)
        st['rules_end'] = {'marker': 'DONE', 'streak': 0, 'cycle': 3}
        core.save(st, self.s)

        def gate(st_, lane, state_dir, head=None):
            cur = core.load(self.s)
            cur['status'] = 'paused'
            core.save(cur, self.s)
            return FAIL, [{'unit': 'U1', 'action': 'rejected', 'rule': 'verify-all', 'detail': 'x'}]
        with mock.patch.object(rules, 'final_gate', side_effect=gate), \
                mock.patch.object(core, 'finish') as fin, mock.patch.object(core, 'spawn_next_cycle') as spawn:
            core.cli(['rules-end', self.s])
        fin.assert_not_called()
        spawn.assert_not_called()
        self.assertEqual(core.load(self.s)['status'], 'paused')


    def review_cycle(self):
        """The cycle that was the fresh review (every unit ticked on CONTINUE, so the lane never said DONE itself)."""
        st = core.load(self.s)
        st['review_pending'] = 1
        core.save(st, self.s)

    def test_a_clean_review_still_owes_the_final_run(self):
        # 16 Dec: every tick check was skipped while the baseline ran, then a clean review ended the lane DONE
        # with no full Verify-all at all
        self.stale_full_run()
        self.review_cycle()
        with mock.patch.object(rules, 'final_gate', return_value=(PASS, [])) as fg:
            spawn, fin = self.stop('DONE', 'REVIEW: CLEAN')
        fg.assert_called_once()
        fin.assert_called_once()
        self.assertEqual(self.rules_events(), ['final passed — ' + PASS[2]])

    def test_a_clean_review_with_a_failing_final_run_goes_on(self):
        self.stale_full_run()
        self.review_cycle()

        def gate(st, lane, state_dir, head=None):
            write(self.goal, '# g\n\n- [ ] U1 first\n  - REJECTED(nightlane): verify-all: 1 new failure — 2026-12-16\n')
            return FAIL, [{'unit': 'U1', 'action': 'rejected', 'rule': 'verify-all', 'detail': '1 new failure'}]
        with mock.patch.object(rules, 'final_gate', side_effect=gate):
            spawn, fin = self.stop('DONE', 'REVIEW: CLEAN')
        fin.assert_not_called()
        spawn.assert_called_once()

    def test_a_clean_review_hands_the_final_run_to_rules_end_without_tick_checks(self):
        self.stale_full_run()
        self.review_cycle()
        real, spawned = subprocess.Popen, []

        def popen(argv, *a, **kw):
            if 'rules-end' in argv:
                spawned.append(argv)
                return mock.Mock()
            return real(argv, *a, **kw)
        with mock.patch.dict(os.environ, {'NIGHTLANE_DRY_SPAWN': ''}), \
                mock.patch.object(core.subprocess, 'Popen', side_effect=popen), \
                mock.patch.object(rules, 'final_gate') as fg:
            spawn, fin = self.stop('DONE', 'REVIEW: CLEAN')
        fg.assert_not_called()
        fin.assert_not_called()
        self.assertEqual(spawned[0][-2:], ['rules-end', self.s])
        self.assertTrue(core.load(self.s)['rules_end'].get('final_only'))
        with mock.patch.object(rules, 'final_gate', return_value=(PASS, [])), \
                mock.patch.object(core, 'check_ticks') as ct, \
                mock.patch.object(core, 'finish') as fin2, mock.patch.object(core, 'spawn_next_cycle'):
            self.assertEqual(core.cli(['rules-end', self.s]), 0)
        ct.assert_not_called()  # the review ticked its own unit: not a lane tick to check
        fin2.assert_called_once()

if __name__ == '__main__':
    unittest.main()
