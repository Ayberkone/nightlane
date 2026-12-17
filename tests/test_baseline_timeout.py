"""A lane whose start baseline timed out (or errored, or never ran) still gets its full test runs, and says so.

16–17 Dec: every lane's baseline ended `status: timeout` at the 20-min default while the full suite took 20–25 min.
From then on each tick's Verify-all check was `skipped: no baseline to compare with`, the rules line read
`verify-all ok`, and the skip kept no record, so the DONE lane's final full Verify-all never ran: a lane finished
"6/6 proven" with no full run at all. Here: the skip is recorded and the DONE lane runs the whole Verify-all plain
(exit 0); the words say `verify-all skipped (baseline timed out after 20 min)` and `Verify-all not run yet`; the
default timeout follows the suite length measured in the repo (×2, 20 min floor, 2 h cap, config wins); a timed-out
baseline is retried once in the background with double the time. The suite is a tiny repo of its own; clocks, slots
and the baseline's command runner are faked."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import test_done_needs_full_run as dn  # noqa: E402  (the module, so its test cases don't run here too)
import test_gate_picked_tests as u2  # noqa: E402
import test_land_merge as lm  # noqa: E402  (LandCase has no tests of its own)
from nightlane import baseline, core, dashboard_data, dashboard_page, land, report, rules  # noqa: E402

TODAY = '2026-12-17'
AT = 1_800_000_000.0
BREAK_A = dn.BREAK_A
SHA = 'b' * 40
TIMED_OUT = {'status': 'timeout', 'exit': None, 'failed': [], 'tail': ['....'], 'duration': 1200.0, 'sha': SHA,
             'cmd': u2.VERIFY_ALL, 'started': 1000, 'finished': 2200}
ERRORED = {'status': 'error', 'error': 'could not check out the starting commit: gone', 'sha': SHA,
           'cmd': u2.VERIFY_ALL}
SKIPPED = 'verify-all skipped (baseline timed out after 20 min)'
NOT_RUN = 'Verify-all not run yet'
# A Verify-all that is not unittest: it fails with an exit code only, no test id to read
CHECK_PY = 'import sys\nfrom pkg import a\nprint("boom" if a.one() != 1 else "fine")\nsys.exit(0 if a.one() == 1 else 3)\n'
CHECK = f'{u2.PY} check.py'
# A tick that passes the gate's other checks (a code change with a test change)
WORK = {'pkg/b.py': 'def two():\n    return 1 + 1\n',
        't/test_b.py': u2._test('b', 'two', 2) + '\n    def test_again(self):\n        self.assertTrue(b.two())\n'}


class Base(dn.Base):
    def skipped_tick(self, base=TIMED_OUT, more=False, cmd=None):
        """U1 ticked while the lane's baseline is `base` (timed out, errored, None): the gate's Verify-all check is
        skipped, nothing runs."""
        files = dict(WORK)
        if cmd:
            files['check.py'] = CHECK_PY
        sha = self.tick(files, more=more)
        if cmd:
            u2.write(self.goal, u2.goal_text(sha, more).replace(u2.VERIFY_ALL, cmd))
        res = rules.check_cycle(self.goal, self.repo, self.before, since=self.start,
                                baseline=dict(base) if base else None, log_path=self.log)
        self.assertEqual(len(res), 1, res)
        va = [c for c in res[0]['checks'] if c[1] == 'verify-all'][0]
        self.assertTrue(va[0], va)
        self.assertTrue(va[2].startswith('skipped: no baseline to compare with'), va)
        self.assertFalse(os.path.exists(self.log), 'a skipped check runs nothing')
        return sha, res

    def st(self, base=TIMED_OUT):
        st = {'goal': self.goal, 'repo': self.repo, 'cwd': self.repo, 'status': 'running', 'cycle': 3,
              'surface': 'lane', 'max_cycles': 25}
        if base:
            st['baseline'] = dict(base)
        return st

    def events(self):
        path = os.path.join(self.state, 'lane.events.jsonl')
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(x) for x in f if x.strip()]


class SkipIsRecorded(Base):
    """(1) The skip is recorded, so the DONE cycle still owes the whole suite."""

    def test_a_timed_out_baseline_keeps_a_record_of_the_skip(self):
        sha, _ = self.skipped_tick(TIMED_OUT)
        self.assertEqual(rules.needs_final(self.repo, self.log), sha)

    def test_an_errored_baseline_keeps_a_record_too(self):
        sha, _ = self.skipped_tick(ERRORED)
        self.assertEqual(rules.needs_final(self.repo, self.log), sha)

    def test_no_baseline_at_all_keeps_a_record_too(self):
        sha, _ = self.skipped_tick(None)
        self.assertEqual(rules.needs_final(self.repo, self.log), sha)

    def test_a_tab_lane_done_owes_the_final_run(self):
        sha, _ = self.skipped_tick()
        st = self.st()
        self.assertEqual(core.final_sha(st, 'lane'), sha)
        self.assertTrue(core.rules_pending(st, 'lane', 'DONE'))


class FinalRunIsPlain(Base):
    """(1) The DONE lane's final run happens, plain: exit 0 passes, anything else fails; nothing to compare with."""

    def test_a_fake_suite_that_fails_is_caught(self):
        self.skipped_tick()
        later = self.commit(BREAK_A)  # never checked by a tick: only the final run can see it
        check, actions = rules.final_gate(self.st(), 'lane', self.state, head=later, today=TODAY)
        self.assertIsNotNone(check, 'a timed-out baseline must not skip the final full run')
        self.assertFalse(check[0], check)
        self.assertTrue(check[2].startswith(f'Verify-all (full, final at {later[:7]}) has a new failure: '
                                            'test_a.T.test_it'), check)
        self.assertEqual([(a['unit'], a['action']) for a in actions], [('U1', 'rejected')])
        self.assertIn('- [ ] U1 Work.', u2.read(self.goal))

    def test_a_red_exit_without_test_ids_still_fails(self):
        """Plain means exit 0: with no baseline, a red run with no readable test id is not "as before the lane"."""
        self.skipped_tick(cmd=CHECK)
        later = self.commit(BREAK_A)
        check, actions = rules.final_gate(self.st(), 'lane', self.state, head=later, today=TODAY)
        self.assertIsNotNone(check, 'a timed-out baseline must not skip the final full run')
        self.assertFalse(check[0], check)
        self.assertIn('exit 3', check[2])
        self.assertNotIn('as before the lane', check[2])
        self.assertNotIn('passed before the lane started', check[2])  # nobody knows: the baseline never finished
        self.assertEqual([(a['unit'], a['action']) for a in actions], [('U1', 'rejected')])

    def test_a_green_final_run_passes_and_is_recorded(self):
        sha, _ = self.skipped_tick()
        check, actions = rules.final_gate(self.st(), 'lane', self.state, head=sha, today=TODAY)
        self.assertEqual(check, (True, 'verify-all', f'Verify-all (full, final) passes at {sha[:7]}'))
        self.assertEqual(actions, [])
        self.assertNotIn(' -k ', self.ran())
        self.assertEqual(json.loads(u2.read(self.record))['last_full'], sha)
        self.assertIsNone(rules.needs_final(self.repo, self.log))

    def test_the_final_run_is_logged_like_any_final_run(self):
        sha, _ = self.skipped_tick()
        st = self.st()
        core.save(st, 'lane')
        self.assertEqual(core.final_marker(st, 'lane', 'DONE'), 'DONE')
        details = [e['detail'] for e in self.events() if e['kind'] == 'rules']
        self.assertIn(f'final passed — Verify-all (full, final) passes at {sha[:7]}', details)


class Words(Base):
    """(2) The rules line and the events say skipped, never ok."""

    def word(self, base):
        chk = rules.check_verify_all(self.repo, u2.VERIFY_ALL, 'a' * 40, base)
        self.assertTrue(chk[0], chk)
        return rules.event_text({'unit': 'U1', 'ok': True, 'checks': [chk]})

    def test_the_rules_line_says_skipped_not_ok(self):
        _, res = self.skipped_tick()
        line = rules.event_text(res[0])
        self.assertIn(SKIPPED, line)
        self.assertNotIn('verify-all ok', line)

    def test_the_minutes_are_the_baselines_own(self):
        self.assertIn('verify-all skipped (baseline timed out after 40 min)',
                      self.word(dict(TIMED_OUT, duration=2400.0, timeout=2400)))

    def test_errored_and_missing_baselines_say_skipped_too(self):
        for base in (ERRORED, None):
            with self.subTest(base=base):
                line = self.word(base)
                self.assertIn('verify-all skipped (', line)
                self.assertNotIn('verify-all ok', line)

    def test_each_reason_has_its_own_short_word(self):
        """The rules line names why nothing ran, in a few words: the error text itself stays in the detail."""
        self.assertIn('verify-all skipped (baseline could not run)', self.word(ERRORED))
        self.assertIn('verify-all skipped (no baseline ran)', self.word(None))
        self.assertIn('verify-all skipped (baseline still running)', self.word({'status': 'running', 'sha': SHA}))
        chk = rules.check_verify_all(self.repo, u2.VERIFY_ALL, 'a' * 40, ERRORED)
        self.assertIn('could not check out the starting commit: gone', chk[2])

    def test_the_lane_log_and_events_say_skipped(self):
        self.tick(dict(WORK), more=False)
        st = dict(self.st(), ticked_before=sorted(self.before), start_sha=self.start, started='2026-12-17T00:28:00',
                  progress=self.goal + '.progress.md')
        core.check_ticks(st, 'lane')
        with open(os.path.join(self.state, 'lane.log')) as f:
            log = f.read()
        self.assertIn(SKIPPED, log)
        self.assertNotIn('verify-all ok', log)
        details = [e['detail'] for e in self.events() if e['kind'] == 'rules']
        self.assertTrue(details and all(SKIPPED in d for d in details), details)


class NotRunYet(Base):
    """(2) status, report and dashboard do not call the lane proven for Verify-all until a full run passed."""

    def finished(self):
        self.tick(dict(WORK), more=False)
        st = dict(self.st(), ticked_before=sorted(self.before), start_sha=self.start, started='2026-12-17T00:28:00',
                  progress=self.goal + '.progress.md')
        core.check_ticks(st, 'lane')
        st.update(status='finished', finished_reason='model reported DONE', finished_at='2026-12-17T03:00:00')
        core.save(st, 'lane')
        return st

    def report_text(self, st):
        return report.render([report.lane_report('lane', st, self.state)], lang='en', width=200)

    def test_status_says_verify_all_not_run_yet(self):
        st = self.finished()
        line = core.status_line(st)
        self.assertIn('1/1 proven', line)
        self.assertIn(NOT_RUN, line)

    def test_the_report_says_not_run_yet(self):
        out = self.report_text(self.finished())
        self.assertIn(NOT_RUN, out)
        self.assertNotIn('no new failures', out)
        self.assertNotIn('nightlane ran Verify-all', out)

    def test_the_dashboard_says_not_run_yet(self):
        st = self.finished()
        lane = dashboard_data.build_lane(self.state, 'lane', st, AT, AT, {}, {})
        self.assertIn(NOT_RUN, dashboard_page.handoff_summary(lane))

    def test_a_full_pass_ends_it(self):
        st = self.finished()
        sha = u2.git(self.repo, 'rev-parse', 'HEAD')
        check, _ = rules.final_gate(st, 'lane', self.state, head=sha, today=TODAY)
        self.assertTrue(check and check[0], check)
        self.assertNotIn(NOT_RUN, core.status_line(st))
        self.assertNotIn(NOT_RUN, self.report_text(st))
        lane = dashboard_data.build_lane(self.state, 'lane', st, AT, AT, {}, {})
        self.assertNotIn(NOT_RUN, dashboard_page.handoff_summary(lane))

    def test_a_finished_baseline_says_nothing_new(self):
        st = dict(self.finished(), baseline=dict(u2.CLEAN))
        self.assertNotIn(NOT_RUN, core.status_line(st))

    def test_the_retry_after_a_timeout_is_not_proven_either(self):
        """R1: while the one retry runs (the baseline reads `running` again, with `first_try`), status, the report
        and the dashboard still say Verify-all not run yet."""
        st = self.finished()
        st['baseline'] = {'status': 'running', 'sha': SHA, 'cmd': u2.VERIFY_ALL, 'started': 2300, 'timeout': 2400,
                          'first_try': {'status': 'timeout', 'duration': 1200.0, 'timeout': 1200}}
        core.save(st, 'lane')
        self.assertIn(NOT_RUN, core.status_line(st))
        self.assertIn(NOT_RUN, self.report_text(st))
        lane = dashboard_data.build_lane(self.state, 'lane', st, AT, AT, {}, {})
        self.assertIn(NOT_RUN, dashboard_page.handoff_summary(lane))

    def test_a_first_run_a_tick_check_was_skipped_for_is_not_proven(self):
        """R1: the first baseline run still going while a tick check was already skipped for it: not proven."""
        st = self.finished()
        st['baseline'] = {'status': 'running', 'sha': SHA, 'cmd': u2.VERIFY_ALL, 'started': 1000, 'timeout': 1200}
        self.assertIn(NOT_RUN, core.status_line(st))

    def test_a_running_first_baseline_with_nothing_skipped_says_nothing_new(self):
        st = self.st(base={'status': 'running', 'sha': SHA, 'cmd': u2.VERIFY_ALL, 'started': 1000, 'timeout': 1200})
        self.assertFalse(rules.verify_all_unproven(st, 'lane', self.state))


def _git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class TimeoutFollowsTheRepo(unittest.TestCase):
    """(3) The default timeout is twice the longest full-suite run measured in this repo recently (baselines, final
    runs, land checks), never under 20 min, at most 2 h; an explicit `baseline_timeout` wins."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-baseline-timeout-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        _git(self.repo, 'init', '-q', '-b', 'main')
        _git(self.repo, 'config', 'user.email', 't@example.com')
        _git(self.repo, 'config', 'user.name', 't')
        u2.write(os.path.join(self.repo, 'a.txt'), 'a\n')
        _git(self.repo, 'add', '-A')
        _git(self.repo, 'commit', '-q', '-m', 'start')
        self.other = os.path.join(self.tmp, 'other')
        os.makedirs(self.other)
        _git(self.other, 'init', '-q', '-b', 'main')
        env = mock.patch.dict(os.environ, {'NIGHTLANE_CONFIG': os.path.join(self.tmp, 'c.toml')})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('NIGHTLANE_BASELINE_TIMEOUT', None)

    def baseline_file(self, lane, minutes, status='done', home=None, lane_repo=None, days_ago=1):
        res = {'status': status, 'duration': minutes * 60.0, 'exit': 0 if status == 'done' else None, 'failed': [],
               'sha': 'c' * 40, 'cmd': 'python3 -m unittest', 'finished': int(time.time() - days_ago * 86400)}
        if home:
            res['home'] = home
        u2.write(baseline.result_path(self.state, lane), json.dumps(res))
        if lane_repo:
            u2.write(os.path.join(self.state, f'{lane}.json'), json.dumps({'repo': lane_repo, 'status': 'finished'}))

    def secs(self):
        return baseline.timeout_secs(self.repo, self.state)

    def test_no_measurement_keeps_twenty_minutes(self):
        self.assertEqual(self.secs(), 20 * 60)
        self.assertEqual(baseline.timeout_secs(), 20 * 60)

    def test_twice_the_longest_recent_baseline(self):
        self.baseline_file('l1', 25, home=self.repo)
        self.baseline_file('l2', 18, home=self.repo)
        self.assertEqual(self.secs(), 50 * 60)

    def test_an_older_baseline_is_placed_by_its_lane_worktree(self):
        """Baselines written before this change have no `home`: the lane's own record names its worktree."""
        wt = os.path.join(self.tmp, 'wt')
        _git(self.repo, 'worktree', 'add', '-q', '-b', 'lane', wt)
        self.baseline_file('l1', 24, lane_repo=wt)
        self.assertEqual(self.secs(), 48 * 60)

    def test_never_under_twenty_minutes(self):
        self.baseline_file('l1', 5, home=self.repo)
        self.assertEqual(self.secs(), 20 * 60)

    def test_at_most_two_hours(self):
        self.baseline_file('l1', 90, home=self.repo)
        self.assertEqual(self.secs(), 2 * 3600)

    def test_an_explicit_setting_wins(self):
        self.baseline_file('l1', 25, home=self.repo)
        with mock.patch.dict(os.environ, {'NIGHTLANE_BASELINE_TIMEOUT': '30'}):
            self.assertEqual(self.secs(), 30 * 60)

    def test_other_repos_old_runs_and_timeouts_do_not_count(self):
        self.baseline_file('l1', 15, home=self.repo)
        self.baseline_file('l2', 50, home=self.other)
        self.baseline_file('l3', 50, home=self.repo, days_ago=30)
        self.baseline_file('l4', 50, status='timeout', home=self.repo)  # a timeout is no length, only a floor
        self.assertEqual(self.secs(), 30 * 60)

    def test_final_runs_and_land_checks_count(self):
        baseline.note_run(self.state, self.repo, 40 * 60, 'final', 'python3 -m unittest')
        baseline.note_run(self.state, self.repo, 30 * 60, 'land', 'python3 -m unittest')
        baseline.note_run(self.state, self.other, 59 * 60, 'land', 'python3 -m unittest')
        self.assertEqual(self.secs(), 80 * 60)

    def test_a_run_noted_in_a_worktree_counts_for_its_repo(self):
        wt = os.path.join(self.tmp, 'wt')
        _git(self.repo, 'worktree', 'add', '-q', '-b', 'lane', wt)
        baseline.note_run(self.state, wt, 30 * 60, 'final', 'python3 -m unittest')
        self.assertEqual(self.secs(), 60 * 60)
        self.assertEqual(baseline.timeout_secs(wt, self.state), 60 * 60)

    def test_rows_with_wrong_types_are_skipped_and_never_raise(self):
        """R4: one bad row in suite-runs.jsonl or a bad baseline file made longest_run raise TypeError: the tick
        checks crashed ("ticks left as they are") and the lane start had no guard at all."""
        now = int(time.time())
        rows = [{'home': self.repo, 'secs': 99 * 60, 'kind': 'final', 'at': 'x'},
                {'home': 5, 'secs': 99 * 60, 'kind': 'land', 'at': now},
                {'home': self.repo, 'secs': True, 'kind': 'land', 'at': now},
                {'home': self.repo, 'secs': 30 * 60, 'kind': 'final', 'at': now}]
        u2.write(os.path.join(self.state, baseline.RUNS_FILE), '\n'.join(json.dumps(r) for r in rows) + '\n[1]\n')
        u2.write(baseline.result_path(self.state, 'bad1'), json.dumps(
            {'status': 'done', 'duration': 99 * 60.0, 'finished': 'yesterday', 'home': self.repo}))
        u2.write(baseline.result_path(self.state, 'bad2'), json.dumps(
            {'status': 'done', 'duration': 99 * 60.0, 'finished': now, 'home': 5}))
        u2.write(baseline.result_path(self.state, 'bad3'), json.dumps(
            {'status': 'done', 'duration': 99 * 60.0, 'finished': now}))
        u2.write(os.path.join(self.state, 'bad3.json'), json.dumps({'repo': ['not', 'a', 'path']}))
        self.assertEqual(baseline.longest_run(self.repo, self.state), 30 * 60)
        self.assertEqual(self.secs(), 60 * 60)

    def test_a_measurement_that_crashes_keeps_the_default(self):
        with mock.patch.object(baseline, 'longest_run', side_effect=TypeError('bad row')):
            self.assertEqual(self.secs(), 20 * 60)

    def test_two_runs_finishing_at_once_both_keep_their_row(self):
        """R5: note_run read and rewrote the file with no lock: a second run noted between the first one's read and
        its replace was lost. Here the second note starts right then, in another thread."""
        import threading
        real_replace = os.replace
        second = []

        def replace(src, dst):
            if not second and dst.endswith(baseline.RUNS_FILE):
                th = threading.Thread(target=baseline.note_run,
                                      args=(self.state, self.repo, 50 * 60, 'land', 'python3 -m unittest'))
                second.append(th)
                th.start()
                th.join(0.5)  # with the lock it waits for this note to finish; without it, it writes first
            real_replace(src, dst)
        with mock.patch.object(baseline.os, 'replace', side_effect=replace):
            baseline.note_run(self.state, self.repo, 40 * 60, 'final', 'python3 -m unittest')
            second[0].join(10)
        with open(os.path.join(self.state, baseline.RUNS_FILE)) as f:
            kinds = sorted(json.loads(x)['kind'] for x in f if x.strip())
        self.assertEqual(kinds, ['final', 'land'])

    def test_the_lane_start_uses_it(self):
        self.baseline_file('l1', 25, home=self.repo)
        goal = os.path.join(self.repo, 'G.md')
        u2.write(goal, '# g\n\nVerify-all: `python3 -m unittest`\n\n## Units\n\n- [ ] U1 x\n')
        jobs = []
        st = {'goal': goal, 'repo': self.repo, 'cwd': self.repo, 'start_sha': 'c' * 40}
        with mock.patch.dict(os.environ, {'NIGHTLANE_BASELINE': 'on'}):
            line = baseline.begin(st, 'lane', self.state, spawner=lambda job, d, lane: jobs.append(job) or 4242)
        self.assertEqual(jobs[0]['timeout'], 50 * 60)
        self.assertIn('up to 50 min', line)
        self.assertEqual(st['baseline']['timeout'], 50 * 60)


class GateRunsFollowTheRepo(Base):
    """(3) The gate's own whole-suite runs use the same measured timeout, and a final run notes its length."""

    def test_the_final_run_uses_the_measured_timeout_and_notes_its_length(self):
        sha, _ = self.skipped_tick()
        baseline.note_run(self.state, self.repo, 25 * 60, 'land', u2.VERIFY_ALL)
        seen, real = [], baseline._run_cmd

        def spy(cmd, cwd, timeout, slot=False):
            seen.append(timeout)
            return real(cmd, cwd, timeout, slot)
        with mock.patch.object(baseline, '_run_cmd', side_effect=spy), \
                mock.patch.object(baseline, 'note_run', wraps=baseline.note_run) as noted:
            check, _ = rules.final_gate(self.st(), 'lane', self.state, head=sha, today=TODAY)
        self.assertTrue(check and check[0], check)
        self.assertEqual(seen, [50 * 60])
        self.assertEqual([c.args[3] for c in noted.call_args_list], ['final'])


class TickChecksFollowTheRepo(Base):
    """(3) The tick's own Verify-all runs get the measured timeout too: a 25-min suite under a 20-min limit would
    reject a good tick with "did not finish"."""

    def test_the_tick_checks_get_the_measured_timeout(self):
        self.tick(dict(WORK), more=False)
        baseline.note_run(self.state, self.repo, 25 * 60, 'land', u2.VERIFY_ALL)
        st = dict(self.st(dict(u2.CLEAN)), ticked_before=sorted(self.before), start_sha=self.start,
                  started='2026-12-17T00:28:00', progress=self.goal + '.progress.md')
        seen, real = [], baseline._run_cmd

        def spy(cmd, cwd, timeout, slot=False):
            seen.append(timeout)
            return real(cmd, cwd, timeout, slot)
        with mock.patch.object(baseline, '_run_cmd', side_effect=spy):
            core.check_ticks(st, 'lane')
        self.assertTrue(seen, 'the tick ran Verify-all')
        self.assertEqual(set(seen), {50 * 60})


class LandNotesItsLength(lm.LandCase):
    """(3) `nightlane land`'s check is a whole-suite run of the repo: its length counts, the slot wait does not."""

    def test_a_land_check_notes_its_length_for_the_repo(self):
        env = mock.patch.dict(os.environ, {'NIGHTLANE_CONFIG': os.path.join(self.tmp, 'c.toml')})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('NIGHTLANE_BASELINE_TIMEOUT', None)
        self.lane()
        clock = mock.Mock()
        clock.monotonic.side_effect = [100.0, 100.0 + 30 * 60]
        with mock.patch.object(land, 'time', clock):
            rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 0, out)
        with open(os.path.join(self.state, baseline.RUNS_FILE)) as f:
            rows = [json.loads(x) for x in f if x.strip()]
        self.assertEqual([(r['kind'], r['home'], r['secs']) for r in rows], [('land', self.repo, 1800.0)])
        self.assertEqual(baseline.timeout_secs(self.repo, self.state), 60 * 60)


class RetryOnce(unittest.TestCase):
    """(4) A timed-out baseline is retried once in the background with double the time, so later ticks compare."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-baseline-retry-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, 'state', 'lane.baseline.json')
        p = mock.patch.object(baseline, '_slot', lambda cmd, cwd, *a, **k: contextlib.nullcontext())
        p.start()
        self.addCleanup(p.stop)

    def run_with(self, results, timeout=1200):
        """baseline.run with a fake command runner answering `results` in turn; returns (result, timeouts asked,
        the result file as it was during each call)."""
        asked, during = [], []

        def fake(cmd, cwd, t, slot=False):
            asked.append(t)
            try:
                during.append(json.loads(u2.read(self.out)))
            except OSError:
                during.append(None)
            return results[len(asked) - 1]
        with mock.patch.object(baseline, '_run_cmd', side_effect=fake):
            res = baseline.run(self.out, 'python3 -m unittest', None, None, self.tmp, timeout)
        return res, asked, during

    def test_a_timed_out_baseline_is_retried_with_double_the_time(self):
        res, asked, during = self.run_with([(None, 'slow'), (0, 'Ran 3 tests\n\nOK\n')])
        self.assertEqual(asked, [1200, 2400])
        self.assertEqual((res['status'], res['exit']), ('done', 0))
        self.assertEqual(json.loads(u2.read(self.out))['status'], 'done')
        # while the retry runs, the lane sees a running baseline with the new time (wait_baseline waits for it)
        self.assertIsNone(during[0])
        self.assertEqual((during[1]['status'], during[1]['timeout']), ('running', 2400))

    def test_only_once(self):
        res, asked, _ = self.run_with([(None, 'slow'), (None, 'slower')])
        self.assertEqual(asked, [1200, 2400])
        self.assertEqual((res['status'], res['timeout']), ('timeout', 2400))
        chk = rules.check_verify_all(self.tmp, 'python3 -m unittest', 'a' * 40, res)
        self.assertIn('verify-all skipped (baseline timed out after 40 min)',
                      rules.event_text({'unit': 'U1', 'ok': True, 'checks': [chk]}))

    def test_a_finished_baseline_is_not_retried(self):
        res, asked, _ = self.run_with([(1, 'FAIL: test_x (tests.test_a.A)\n')])
        self.assertEqual(asked, [1200])
        self.assertEqual((res['status'], res['failed']), ('done', ['tests.test_a.A.test_x']))

    def test_reading_the_retrys_note_again_is_no_change(self):
        """The lane copies the retry's running note once; reading the same note again does not make it save again."""
        note = {'status': 'running', 'sha': SHA, 'cmd': 'x', 'started': 1600, 'timeout': 1200}
        u2.write(self.out, json.dumps(note))
        st = {'baseline': {'status': 'running', 'sha': SHA, 'cmd': 'x', 'started': 1000, 'timeout': 600}}
        b, changed = baseline.read(st, 'lane', os.path.dirname(self.out))
        self.assertTrue(changed)
        self.assertEqual((b['started'], b['timeout']), (1600, 1200))
        self.assertEqual(baseline.read(st, 'lane', os.path.dirname(self.out)), (note, False))

    def test_the_final_gate_waits_for_the_retry(self):
        """The lane's record still says running from the first start; the retry's own start and time are waited
        out, not the first run's."""
        state = os.path.dirname(self.out)
        st = {'baseline': {'status': 'running', 'sha': SHA, 'cmd': 'x', 'started': 1000, 'timeout': 600}}
        clock = [1000.0]

        def fake_sleep(secs):
            clock[0] += secs
            if clock[0] >= 2500:  # the retry finished
                u2.write(self.out, json.dumps({'status': 'done', 'exit': 0, 'failed': [], 'sha': SHA, 'cmd': 'x'}))
            elif clock[0] >= 1600 and not os.path.exists(self.out):  # the first run timed out: the retry starts
                u2.write(self.out, json.dumps({'status': 'running', 'sha': SHA, 'cmd': 'x', 'started': 1600,
                                               'timeout': 1200}))
        with mock.patch.object(time, 'time', side_effect=lambda: clock[0]), \
                mock.patch.object(time, 'sleep', side_effect=fake_sleep):
            b = rules.wait_baseline(st, 'lane', state)
        self.assertEqual(b['status'], 'done', b)
        self.assertLess(clock[0], 1600 + 1200 + 60 + rules.BASELINE_POLL)


class FinalWaitSaysSo(unittest.TestCase):
    """R2: a DONE lane whose final check waits for the baseline (or its retry) does not sit under the row `final
    check: the whole test suite at <sha>`: the row says what it waits for and until when, then names the run."""

    setUp = RetryOnce.setUp

    def test_the_wait_is_told_when_it_starts_and_when_the_retry_moves_its_end(self):
        state = os.path.dirname(self.out)
        st = {'baseline': {'status': 'running', 'sha': SHA, 'cmd': 'x', 'started': 1000, 'timeout': 600}}
        clock, told = [1000.0], []

        def fake_sleep(secs):
            clock[0] += secs
            if clock[0] >= 2500:
                u2.write(self.out, json.dumps({'status': 'done', 'exit': 0, 'failed': [], 'sha': SHA, 'cmd': 'x'}))
            elif clock[0] >= 1600 and not os.path.exists(self.out):
                u2.write(self.out, json.dumps({'status': 'running', 'sha': SHA, 'cmd': 'x', 'started': 1600,
                                               'timeout': 1200, 'first_try': {'status': 'timeout'}}))
        with mock.patch.object(time, 'time', side_effect=lambda: clock[0]), \
                mock.patch.object(time, 'sleep', side_effect=fake_sleep):
            b = rules.wait_baseline(st, 'lane', state, note=lambda b, until: told.append((bool(b.get('first_try')),
                                                                                         until)))
        self.assertEqual(b['status'], 'done')
        self.assertEqual(told, [(False, 1000 + 600 + 60), (True, 1600 + 1200 + 60)])

    def test_the_final_gate_tells_the_wait_and_then_the_run(self):
        st = {'goal': 'G.md', 'repo': self.tmp, 'cwd': self.tmp,
              'baseline': {'status': 'running', 'sha': SHA, 'cmd': 'x', 'started': 1000, 'timeout': 600,
                           'first_try': {'status': 'timeout'}}}
        told = []

        def fake_wait(st_, lane, state_dir, deadline=None, note=None):
            note(st_['baseline'], 2860)
            return {'status': 'done', 'exit': 0, 'failed': [], 'sha': SHA, 'cmd': 'x'}
        with mock.patch.object(rules, 'wait_baseline', side_effect=fake_wait), \
                mock.patch.object(rules._baseline, 'verify_all', return_value='python3 -m unittest'), \
                mock.patch.object(rules, 'needs_final', return_value=SHA), \
                mock.patch.object(rules, 'final_check', return_value=None):
            rules.final_gate(st, 'lane', self.tmp, head=SHA, wait_note=lambda b, until: told.append(until))
        self.assertEqual(told, [2860, None])

    def test_the_row_says_what_it_waits_for_and_until_when(self):
        state = os.path.join(self.tmp, 'state')
        os.makedirs(state, exist_ok=True)
        st = {'status': 'running', 'cycle': 5, 'surface': 'lane'}
        saved = []
        with mock.patch.object(core, 'save', side_effect=lambda st_, s: saved.append(dict(st_['doing']))), \
                mock.patch.object(core, 'load', return_value={'status': 'paused', 'cycle': 5}):
            note = core.final_wait_note(st, 'lane', 'abcdef1234')
            until = time.mktime((2026, 12, 17, 14, 20, 0, 0, 0, -1))
            note({'status': 'running', 'first_try': {'status': 'timeout'}}, until)
            note({'status': 'running'}, until)
            note(None, None)
        self.assertEqual([d['what'] for d in saved], [
            'final check: waiting for the baseline retry (until 14:20), then the whole test suite at abcdef1',
            'final check: waiting for the baseline (until 14:20), then the whole test suite at abcdef1',
            'final check: the whole test suite at abcdef1'])
        self.assertEqual({d['short'] for d in saved}, {'final check'})

    def test_the_final_gate_saves_the_row_on_the_lane_as_it_is_now(self):
        """With no note given, final_gate writes the waiting row onto the lane's saved record (a pause made while
        it waits is kept), and the run's own row once the wait is over."""
        state = os.path.join(self.tmp, 'lanes')  # its own state dir: a lane saved in the shared one shows up in
        os.makedirs(state, exist_ok=True)       # every later test that lists lanes (`status` outside a tab)
        p = mock.patch.object(core, 'STATE_DIR', state)
        p.start()
        self.addCleanup(p.stop)
        st = {'goal': 'G.md', 'repo': self.tmp, 'cwd': self.tmp, 'status': 'running', 'cycle': 5,
              'baseline': {'status': 'running', 'sha': SHA, 'cmd': 'x', 'started': 1000, 'timeout': 600}}
        core.save(dict(st, status='paused'), 'lane-r2')
        rows = []

        def fake_wait(st_, lane, state_dir, deadline=None, note=None):
            note(st_['baseline'], time.mktime((2026, 12, 17, 14, 20, 0, 0, 0, -1)))
            rows.append(core.load('lane-r2'))
            return {'status': 'done', 'exit': 0, 'failed': [], 'sha': SHA, 'cmd': 'x'}
        with mock.patch.object(rules, 'wait_baseline', side_effect=fake_wait), \
                mock.patch.object(rules._baseline, 'verify_all', return_value='python3 -m unittest'), \
                mock.patch.object(rules, 'needs_final', return_value=SHA), \
                mock.patch.object(rules, 'final_check', return_value=None):
            rules.final_gate(st, 'lane-r2', self.tmp, head=SHA)
        self.assertEqual(rows[0]['doing']['what'], 'final check: waiting for the baseline (until 14:20), then the '
                                                   f'whole test suite at {SHA[:7]}')
        self.assertEqual(rows[0]['status'], 'paused')
        self.assertEqual(core.load('lane-r2')['doing']['what'], f'final check: the whole test suite at {SHA[:7]}')


class DocsSayALane(unittest.TestCase):
    """R3: tab lanes run the final full Verify-all too, so no reference page says it is only before a headless lane
    finishes DONE (cli.md was fixed with U4, configuration.md's `NIGHTLANE_LANE_CHECKS` row was not)."""

    def test_no_reference_page_says_headless_only(self):
        ref = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'docs', 'reference')
        for name in ('configuration.md', 'cli.md'):
            with open(os.path.join(ref, name), encoding='utf-8') as f:
                text = f.read()
            self.assertNotIn('before a headless lane finishes DONE', text, name)
            self.assertNotIn('before a headless lane may finish DONE', text, name)
        with open(os.path.join(ref, 'configuration.md'), encoding='utf-8') as f:
            row = [x for x in f if x.startswith('| `NIGHTLANE_LANE_CHECKS`')][0]
        self.assertIn('before a lane finishes DONE', row)


if __name__ == '__main__':
    unittest.main()
