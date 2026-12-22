"""A lane never finishes DONE without one full Verify-all pass at its last commit. When every tick check ran while
the lane's baseline was still running (Verify-all `skipped: no baseline to compare with`), the gate kept no record of a
full run, so nothing is proven: the DONE cycle runs the whole Verify-all at HEAD first — waiting for the baseline to
finish when it is still running — and a red result unticks the last ticked unit like any failed final run. A goal with
no Verify-all at all finishes as before."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
import io
import json
import os
import time
import unittest
from unittest import mock

import test_gate_picked_tests as u2  # noqa: E402  (the module, so its test cases don't run here too)
import test_handoff_block as hb  # noqa: E402  (the module: only its setUp/helpers are borrowed)
from nightlane import baseline, core, headless, rules  # noqa: E402

TODAY = '2026-12-11'
BREAK_A = {'pkg/a.py': 'def one():\n    return 0\n'}
RUNNING = {'status': 'running', 'sha': 'b' * 40}


class Base(u2.Base):
    def setUp(self):
        super().setUp()
        self.state = os.path.dirname(self.log)
        os.makedirs(self.state, exist_ok=True)
        p = mock.patch.object(core, 'STATE_DIR', self.state)
        p.start()
        self.addCleanup(p.stop)

    def skipped_tick(self, more=False):
        """U1 ticked while the baseline still ran: the gate's Verify-all check is skipped, nothing ran."""
        sha = self.tick({'pkg/b.py': 'def two():\n    return 1 + 1\n'}, more=more)
        res = rules.check_cycle(self.goal, self.repo, self.before, since=self.start, baseline=dict(RUNNING),
                                log_path=self.log)
        va = [c for c in res[0]['checks'] if c[1] == 'verify-all'][0]
        self.assertTrue(va[0], va)
        self.assertEqual(va[1:], ('verify-all', rules.SKIP_BASELINE_RUNNING))
        self.assertTrue(va[2].startswith('skipped: no baseline to compare with'), va)
        return sha

    def commit(self, files, msg='fix: later'):
        for rel, text in files.items():
            u2.write(os.path.join(self.repo, rel), text)
        u2.git(self.repo, 'add', '-A')
        u2.git(self.repo, 'commit', '-q', '-m', msg)
        return u2.git(self.repo, 'rev-parse', 'HEAD')

    def st(self, base=None):
        return {'goal': self.goal, 'repo': self.repo, 'cwd': self.repo, 'baseline': dict(base or RUNNING),
                'status': 'running', 'cycle': 3}

    def baseline_finishes_on_wait(self):
        """The background baseline writes its result while nightlane waits (time.sleep is the wait; no real sleep)."""
        calls = []

        def fake_sleep(secs):
            calls.append(secs)
            u2.write(baseline.result_path(self.state, 'lane'), json.dumps(dict(u2.CLEAN, sha=RUNNING['sha'])))
        p = mock.patch.object(time, 'sleep', side_effect=fake_sleep)
        p.start()
        self.addCleanup(p.stop)
        return calls


class SkippedChecksNeedTheFinalRun(Base):
    def test_skipped_ticks_leave_the_last_commit_unproven(self):
        sha = self.skipped_tick()
        self.assertEqual(rules.needs_final(self.repo, self.log), sha)

    def test_a_tab_lane_done_owes_the_final_run(self):
        sha = self.skipped_tick()
        st = dict(self.st(), surface='lane')
        self.assertEqual(core.final_sha(st, 'lane'), sha)
        self.assertTrue(core.rules_pending(st, 'lane', 'DONE'))

    def test_no_verify_all_finishes_as_before(self):
        u2.write(self.goal, u2.goal_text().replace(f'Verify-all: `{u2.VERIFY_ALL}`\n', ''))
        self.before = rules.ticked(self.goal)
        sha = self.tick({'pkg/b.py': 'def two():\n    return 1 + 1\n'}, more=False)
        u2.write(self.goal, u2.goal_text(sha, more=False).replace(f'Verify-all: `{u2.VERIFY_ALL}`\n', ''))
        res = rules.check_cycle(self.goal, self.repo, self.before, since=self.start, baseline=dict(RUNNING),
                                log_path=self.log)
        self.assertIn((True, 'verify-all', 'the goal has no Verify-all'), res[0]['checks'])
        self.assertIsNone(rules.needs_final(self.repo, self.log))
        self.assertFalse(core.rules_pending(dict(self.st(), surface='lane'), 'lane', 'DONE'))


class LogSaysSkipped(Base):
    """U3: a tick whose Verify-all was skipped while the baseline still ran reads `verify-all skipped (baseline still
    running)` in the lane log, the timeline and `nightlane status` — never `verify-all ok`."""
    SKIPPED = 'verify-all skipped (baseline still running)'

    def test_event_text_says_skipped(self):
        self.skipped_tick()
        res = rules.check_cycle(self.goal, self.repo, set(), since=self.start, baseline=dict(RUNNING),
                                log_path=self.log)
        line = rules.event_text(res[0])
        self.assertIn(self.SKIPPED, line)
        self.assertNotIn('verify-all ok', line)

    def test_lane_log_event_and_status_say_skipped(self):
        self.tick({'pkg/b.py': 'def two():\n    return 1 + 1\n',
                   't/test_b.py': u2._test('b', 'two', 2) + '\n    def test_again(self):\n        self.assertTrue(b.two())\n'},
                  more=False)
        st = dict(self.st(), surface='lane', ticked_before=sorted(self.before), start_sha=self.start,
                  started='2026-12-11T00:28:00', progress=self.goal + '.progress.md')
        core.check_ticks(st, 'lane')
        with open(os.path.join(self.state, 'lane.log')) as f:
            log = f.read()
        self.assertIn(self.SKIPPED, log)
        self.assertNotIn('verify-all ok', log)
        with open(os.path.join(self.state, 'lane.events.jsonl')) as f:
            rows = [json.loads(x) for x in f if x.strip()]
        details = [r['detail'] for r in rows if r['kind'] == 'rules']
        self.assertTrue(details and all(self.SKIPPED in d for d in details), details)
        from nightlane import report
        out = report.render([report.lane_report('lane', st, self.state)], lang='en', width=200)
        self.assertIn(self.SKIPPED, out)
        self.assertNotIn('verify-all ok', out)
        self.assertNotIn('nightlane ran Verify-all', out)  # a skip is not counted as a Verify-all run

    def test_a_real_check_still_says_ok(self):
        self.assertEqual(rules.event_text({'unit': 'U1', 'ok': True, 'checks': [
            (True, 'verify-all', 'Verify-all passes at abc1234'),
            (True, 'verify-all', 'skipped: no baseline to compare with')]}),
            'U1 passed — verify-all ok, verify-all ok')


class FinalGateWaitsForTheBaseline(Base):
    def test_waits_for_the_baseline_then_runs_the_whole_suite(self):
        sha = self.skipped_tick()
        waits = self.baseline_finishes_on_wait()
        check, actions = rules.final_gate(self.st(), 'lane', self.state, head=sha, today=TODAY)
        self.assertTrue(waits, 'the final gate must wait for the running baseline')
        self.assertEqual(check, (True, 'verify-all', f'Verify-all (full, final) passes at {sha[:7]}'))
        self.assertEqual(actions, [])
        self.assertNotIn(' -k ', self.ran())
        self.assertEqual(json.loads(u2.read(self.record))['last_full'], sha)
        self.assertIsNone(rules.needs_final(self.repo, self.log))

    def test_a_red_final_run_unticks_the_last_unit(self):
        self.skipped_tick()
        later = self.commit(BREAK_A)
        self.baseline_finishes_on_wait()
        check, actions = rules.final_gate(self.st(), 'lane', self.state, head=later, today=TODAY)
        self.assertIsNotNone(check, 'the final gate must run the whole suite')
        self.assertFalse(check[0])
        self.assertTrue(check[2].startswith(f'Verify-all (full, final at {later[:7]}) has a new failure'), check)
        self.assertEqual([(a['unit'], a['action']) for a in actions], [('U1', 'rejected')])
        self.assertIn('- [ ] U1 Work.', u2.read(self.goal))

    def test_a_baseline_that_never_finishes_still_gets_the_full_run(self):
        self.skipped_tick()
        later = self.commit(BREAK_A)
        clock = [1000.0]
        p1 = mock.patch.object(time, 'time', side_effect=lambda: clock[0])
        p2 = mock.patch.object(time, 'sleep', side_effect=lambda secs: clock.__setitem__(0, clock[0] + secs))
        # the fake clock when the wait ends and the full run starts: the run's own polls (time.sleep, faked here too)
        # move it further, more of them the slower the machine (2108 s on a loaded CI runner, Dec 2026)
        ran_at, real_check = [], rules.final_check
        p3 = mock.patch.object(rules, 'final_check', side_effect=lambda *a, **k: (ran_at.append(clock[0]),
                                                                                   real_check(*a, **k))[1])
        p1.start(), p2.start(), p3.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)
        self.addCleanup(p3.stop)
        check, actions = rules.final_gate(dict(self.st(), baseline=dict(RUNNING, started=1000, timeout=600)), 'lane',
                                          self.state, head=later, today=TODAY)
        self.assertEqual(len(ran_at), 1, 'the full run starts once')
        self.assertGreaterEqual(ran_at[0], 1000 + 600, 'waits out the baseline\'s own timeout, no longer')
        self.assertLess(ran_at[0], 1000 + 600 + 60 + rules.BASELINE_POLL)
        self.assertFalse(check[0], check)
        self.assertEqual([(a['unit'], a['action']) for a in actions], [('U1', 'rejected')])


    def ended_without_result(self, status):
        # review round 2: a baseline that ended as timeout/error (not running any more) skipped the final run
        sha = self.skipped_tick()
        st = self.st({'status': status, 'cmd': 'x', 'sha': RUNNING['sha'], 'started': 1000})
        check, actions = rules.final_gate(st, 'lane', self.state, head=sha, today=TODAY)
        self.assertIsNotNone(check, f'a {status} baseline must not skip the final run')
        self.assertTrue(check[0], check)
        self.assertNotIn(' -k ', self.ran())

    def test_a_timed_out_baseline_still_gets_the_full_run(self):
        self.ended_without_result('timeout')

    def test_an_errored_baseline_still_gets_the_full_run(self):
        self.ended_without_result('error')

class TabLane(Base):
    def test_done_runs_the_final_gate_at_head(self):
        sha = self.skipped_tick()
        st = dict(self.st(), surface='lane')
        with mock.patch.object(rules, 'final_gate', return_value=((True, 'verify-all', 'ok'), [])) as fg:
            self.assertEqual(core.final_marker(st, 'lane', 'DONE'), 'DONE')
        fg.assert_called_once()
        self.assertEqual(fg.call_args.kwargs.get('head'), sha)

    def test_a_red_final_run_turns_done_into_continue(self):
        self.skipped_tick(more=True)
        later = self.commit(BREAK_A)
        self.baseline_finishes_on_wait()
        st = dict(self.st(), surface='lane')
        core.save(st, 'lane')
        self.assertEqual(core.final_marker(st, 'lane', 'DONE'), 'CONTINUE')
        self.assertIn('- [ ] U1 Work.', u2.read(self.goal))
        self.assertEqual(rules.needs_final(self.repo, self.log), later)


class OpenReviewFindings(Base):
    """Review round 2 (the last) answers with a must-fix: the lane ends, and the finding is kept as one line."""
    def test_last_round_must_fix_becomes_a_unit_and_stays_listed_while_open(self):
        from nightlane import review
        st = self.st()
        st['review'] = {'rounds': [{'round': 1}], 'done': False, 'open': [], 'nits': []}
        text = ('FINDING: must-fix | nightlane/core.py:40 | DONE passes with no full run | a regression lands\n'
                'FINDING: nit | README.md:1 | typo | -\nNIGHTLANE: DONE\n')
        with mock.patch.object(core, 'event'):
            self.assertEqual(review.record(st, 'lane', text), 'CONTINUE')  # the lane fixes it before it can end
        self.assertTrue(st['review']['done'])  # but no third round
        self.assertIn('- [ ] R1 Review finding: DONE passes with no full run (nightlane/core.py:40)', u2.read(self.goal))
        self.assertIn('- [ ] R2 Review nit: typo (README.md:1)', u2.read(self.goal))  # a nit is fixed too
        self.assertEqual(review.open_lines(st), ['nightlane/core.py:40 — DONE passes with no full run',
                                                 'README.md:1 — typo'])
        u2.write(self.goal, u2.read(self.goal).replace('- [ ] R1 ', '- [x] R1 '))
        self.assertEqual(review.open_lines(st), ['README.md:1 — typo'])
        u2.write(self.goal, u2.read(self.goal).replace('- [ ] R2 ', '- [x] R2 '))
        self.assertEqual(review.open_lines(st), [])  # fixed and ticked: nothing open

    def test_a_clean_review_leaves_nothing_open(self):
        from nightlane import review
        self.assertEqual(review.open_lines({'review': {'done': True, 'open': []}}), [])
        self.assertEqual(review.open_lines({}), [])


class OpenFindingsReachTheManager(unittest.TestCase):
    """End to end: the last review round answers with a must-fix that the lane never fixes; the hand-off block names it
    under '- Open review findings:' and the morning report says the lane needs the owner (not ready to merge)."""
    setUp = hb.HandoffBlock.setUp
    text = hb.HandoffBlock.text
    all_ticked = hb.HandoffBlock.all_ticked

    def test_review_round_two_must_fix_reaches_handoff_and_report(self):
        from nightlane import handoff, report, review
        self.all_ticked()
        self.st['review'] = {'rounds': [{'round': 1}], 'done': False, 'open': [], 'nits': []}
        text = 'FINDING: must-fix | nightlane/core.py:40 | DONE passes with no full run | a regression lands\nNIGHTLANE: DONE\n'
        with mock.patch.object(core, 'event'):
            self.assertEqual(review.record(self.st, 'LANE', text), 'CONTINUE')
        # the lane then ran out of cycles before it fixed R<n>: the hand-off and the morning still name the finding
        handoff.write('LANE', self.st, state_dir=self.state)
        block = self.text()
        self.assertIn('- Open review findings:\n  - nightlane/core.py:40 — DONE passes with no full run\n', block)
        self.assertLess(block.index('- Open review findings:'), block.index('- Next:'))
        with mock.patch.object(core, 'STATE_DIR', self.state):
            r = report.lane_report('LANE', self.st)
        self.assertEqual(r['outcome'], 'r_needs_review')
        self.assertTrue(report.needs_you(r))
        self.assertIn('nightlane/core.py:40 — DONE passes with no full run', report.render([r], lang='en', width=200))


class HeadlessLane(Base):
    def test_done_after_skipped_checks_runs_all_tests_first(self):
        self.skipped_tick()
        st = self.st()
        core.save(st, 'lane')
        r = headless.Runner('lane', out=io.StringIO())
        self.baseline_finishes_on_wait()
        self.assertEqual(r.final_check(st), 'DONE')
        self.assertIn('DONE — the whole Verify-all at', r.out.getvalue())
        self.assertEqual(json.loads(u2.read(self.record))['last_reason'], 'final run at DONE')


class NestedRepoLane(Base):
    """Review R1: the lane's work is in a repo nested in the root (svc/). Its skipped tick checks must still leave
    the DONE cycle owing the whole Verify-all, run in that nested repo at its last commit."""

    def setUp(self):
        super().setUp()
        self.sub = os.path.join(self.repo, 'svc')
        os.makedirs(self.sub)
        u2.git(self.sub, 'init', '-q', '-b', 'main')
        u2.git(self.sub, 'config', 'user.email', 't@example.com')
        u2.git(self.sub, 'config', 'user.name', 't')
        for rel, text in u2.FILES.items():
            u2.write(os.path.join(self.sub, rel), text)
        u2.git(self.sub, 'add', '-A')
        u2.git(self.sub, 'commit', '-q', '-m', 'start')

    def nested(self, files, msg):
        for rel, text in files.items():
            u2.write(os.path.join(self.sub, rel), text)
        u2.git(self.sub, 'add', '-A')
        u2.git(self.sub, 'commit', '-q', '-m', msg)
        return u2.git(self.sub, 'rev-parse', 'HEAD')

    def nested_skipped_tick(self):
        sha = self.nested({'pkg/b.py': 'def two():\n    return 1 + 1\n'}, 'feat: U1 work')
        u2.write(self.goal, u2.goal_text(sha, more=False))
        res = rules.check_cycle(self.goal, self.repo, self.before, since=self.start, since_ts=1,
                                baseline=dict(RUNNING), log_path=self.log)
        va = [c for c in res[0]['checks'] if c[1] == 'verify-all'][0]
        self.assertEqual(va, (True, 'verify-all', rules.SKIP_BASELINE_RUNNING))
        return sha

    def test_a_nested_skipped_tick_owes_the_final_run(self):
        sha = self.nested_skipped_tick()
        self.assertEqual(rules.needs_final(self.repo, self.log), sha)
        self.assertEqual(core.final_sha(self.st(), 'lane'), sha)

    def test_the_final_run_goes_green_in_the_nested_repo(self):
        sha = self.nested_skipped_tick()
        self.baseline_finishes_on_wait()
        check, actions = rules.final_gate(self.st(), 'lane', self.state, head=sha, today=TODAY)
        self.assertEqual(check, (True, 'verify-all', f'Verify-all (full, final) passes at {sha[:7]}'))
        self.assertEqual(actions, [])
        self.assertNotIn(' -k ', self.ran())
        self.assertIsNone(rules.needs_final(self.repo, self.log), 'a full pass settles the nested skip')

    def test_a_red_nested_final_run_unticks_the_last_unit(self):
        self.nested_skipped_tick()
        later = self.nested(BREAK_A, 'fix: later')
        self.assertEqual(rules.needs_final(self.repo, self.log), later)
        self.baseline_finishes_on_wait()
        check, actions = rules.final_gate(self.st(), 'lane', self.state, head=later, today=TODAY)
        self.assertIsNotNone(check, 'the final gate must run the whole suite in the nested repo')
        self.assertFalse(check[0])
        self.assertTrue(check[2].startswith(f'Verify-all (full, final at {later[:7]}) has a new failure'), check)
        self.assertEqual([(a['unit'], a['action']) for a in actions], [('U1', 'rejected')])
        self.assertIn('- [ ] U1 Work.', u2.read(self.goal))


if __name__ == '__main__':
    unittest.main()
