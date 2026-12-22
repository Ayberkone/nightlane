"""`nightlane status` says when a tab lane is in its final full test run (s38). On 10 Dec a lane ended cycle 9 with
DONE at 18:21; the detached `rules-end` then checked its ticks until 23:54 and ran the final whole Verify-all until
00:09 (the Mac slept most of it). All that time `status` printed only `running at cycle 9/25 · 7/7 proven`: the
lane record had no `doing`. These tests read `status` (a real subprocess, like the owner) while `rules-end` is in
each phase: the tick checks of the DONE cycle, then the final full run."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os, subprocess, sys, time, unittest  # noqa: E401
from unittest import mock

import test_finish_tab_final_run as base  # noqa: E402  a module import: its own tests are not run twice
from nightlane import baseline, core, rules  # noqa: E402

PASS = base.PASS
CORE = os.path.join(base.ROOT, 'nightlane', 'core.py')


class StatusFinalRun(unittest.TestCase):
    setUp, stale_full_run = base.FinalRun.setUp, base.FinalRun.stale_full_run  # the tab lane, not its tests

    def status(self, *args):
        env = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_LANE=self.s)
        r = subprocess.run([sys.executable, CORE, 'status', *args], capture_output=True, text=True, env=env)
        return r.stdout + r.stderr

    def rules_end(self, **spies):
        """The state hook_stop leaves for a DONE cycle (rules_end pending), then the detached `rules-end` itself."""
        st = core.load(self.s)
        st['rules_end'] = {'marker': 'DONE', 'streak': 0, 'cycle': 3}
        core.save(st, self.s)
        with mock.patch.object(core, 'finish'), mock.patch.object(core, 'spawn_next_cycle'):
            with mock.patch.object(core, 'check_ticks', spies.get('check_ticks', core.check_ticks)), \
                    mock.patch.object(rules, 'final_gate', side_effect=spies['final_gate']):
                return core.cli(['rules-end', self.s])

    def test_status_names_the_final_full_run_and_its_start(self):
        head = self.stale_full_run()
        seen = {}

        def gate(st, lane, state_dir, head=None):
            seen['status'] = self.status()
            return PASS, []
        self.rules_end(final_gate=gate)
        self.assertIn('status', seen)
        self.assertRegex(seen['status'],
                         rf'final check: the whole test suite at {head[:7]},? since \d\d:\d\d \(\d+ min\)')

    def test_status_names_the_tick_checks_of_a_done_cycle(self):
        """The 10 Dec gap itself: 18:21–23:54 was rules-end's check_ticks, which left no `doing` on a tab lane."""
        self.stale_full_run()
        seen = {}
        real = core.check_ticks

        def ticks(st, sid):
            seen['status'] = self.status()
            return real(st, sid)
        self.rules_end(final_gate=lambda *a, **k: (PASS, []), check_ticks=ticks)
        self.assertIn('status', seen)
        self.assertRegex(seen['status'], r'doing: checking cycle 3 .*since \d\d:\d\d \(\d+ min\)')


    # --- U3: the machine slept (wall clock past the monotonic one; time.monotonic stops while a Mac sleeps) ---

    def doing_at(self, wall_min, mono_min, **extra):
        """A `doing` that began `wall_min` ago by the wall clock and `mono_min` ago by the monotonic one."""
        st = core.load(self.s)
        st['doing'] = dict({'what': 'final check: the whole test suite at 1acc205', 'short': 'final check',
                            'since': (core.now() - core.dt.timedelta(minutes=wall_min)).isoformat(timespec='seconds'),
                            'mono': core.mono_now() - mono_min * 60}, **extra)
        core.save(st, self.s)

    def test_status_says_the_machine_slept_during_the_final_run(self):
        """10 Dec: 18:21 → 00:09 by the clock, the lid shut 18:25 → 23:40 (5 h 15 min)."""
        self.doing_at(5 * 60 + 48, 33)
        self.assertRegex(self.status(), r'final check: the whole test suite at 1acc205,? since \d\d:\d\d '
                                        r'\(5 h 48 min, the machine slept 5 h 15 min of it\)')

    def test_status_says_nothing_about_sleep_when_the_clocks_agree(self):
        self.doing_at(42, 41)  # a minute apart: rounding, not sleep
        out = self.status()
        self.assertRegex(out, r'since \d\d:\d\d \(42 min\)')
        self.assertNotIn('slept', out)

    def test_old_doing_without_a_monotonic_start_reads_as_before(self):
        self.doing_at(42, 0, mono=None)
        out = self.status()
        self.assertRegex(out, r'since \d\d:\d\d \(42 min\)')
        self.assertNotIn('slept', out)

    def test_a_restart_since_the_doing_began_gives_no_sleep_note(self):
        """After a reboot the monotonic clock starts again from zero: below the recorded start → no claim."""
        self.doing_at(30, 0, mono=core.mono_now() + 3600)
        self.assertNotIn('slept', self.status())

    def test_doing_text_with_faked_clocks(self):
        st = {'status': 'running', 'doing': {'what': 'checking cycle 3 (all tests)', 'short': 'checking ticks',
                                              'since': '2026-12-10T18:21:00', 'mono': 1000.0}}
        with mock.patch.object(core, 'now', return_value=core.dt.datetime(2026, 12, 11, 0, 9)), \
                mock.patch.object(core, 'mono_now', return_value=1000.0 + 33 * 60):
            self.assertEqual(core.doing_text(st), 'checking cycle 3 (all tests) since 18:21 '
                                                  '(5 h 48 min, the machine slept 5 h 15 min of it)')
            self.assertEqual(core.doing_text(st, short=True), 'checking ticks since 18:21')

    def test_tick_checks_and_final_run_record_both_clocks(self):
        self.stale_full_run()
        seen = {}
        real = core.check_ticks

        def ticks(st, sid):
            seen['ticks'] = core.load(self.s).get('doing')
            return real(st, sid)

        def gate(st, lane, state_dir, head=None):
            seen['final'] = core.load(self.s).get('doing')
            return PASS, []
        self.rules_end(final_gate=gate, check_ticks=ticks)
        for k in ('ticks', 'final'):
            self.assertIsInstance(seen[k].get('mono'), float, k)
            self.assertTrue(seen[k].get('since'), k)

    # --- R1: the dashboard row shows the same `doing` line ---

    def dashboard_row(self):
        from nightlane import dashboard_data, dashboard_page
        at = time.time()
        model = dashboard_data.build(self.state, at=at)
        lane = next(x for x in model['lanes'] if x.get('surface') == self.s)
        return lane, dashboard_page.now_card(model, lane, at)

    def test_dashboard_row_shows_the_final_full_run(self):
        head = self.stale_full_run()
        seen = {}

        def gate(st, lane, state_dir, head=None):
            seen['row'] = self.dashboard_row()
            return PASS, []
        self.rules_end(final_gate=gate)
        lane, html = seen['row']
        self.assertRegex(lane['doing'], rf'final check: the whole test suite at {head[:7]} since \d\d:\d\d')
        self.assertIn(f'final check: the whole test suite at {head[:7]}', html)

    def test_dashboard_row_says_the_machine_slept(self):
        self.doing_at(5 * 60 + 48, 33)
        lane, html = self.dashboard_row()
        self.assertIn('the machine slept 5 h 15 min of it', lane['doing'])
        self.assertIn('the machine slept 5 h 15 min of it', html)

    def test_dashboard_row_keeps_a_stuck_reply_beside_doing(self):
        # review round 2: a headless lane always has a `doing` (`agent working on cycle N`); a long-turn mark must
        # still show on its row, or the dashboard can no longer say the lane is stuck
        from nightlane import dashboard_data, dashboard_page
        at = time.time()
        model = dashboard_data.build(self.state, at=at)
        lane = dict(next(x for x in model['lanes'] if x.get('surface') == self.s))
        lane.update(doing='agent working on cycle 3 since 01:00 (90 min)', long_turn={'min': 90})
        html = dashboard_page.now_card(model, lane, at)
        self.assertIn('agent working on cycle 3', html)
        self.assertIn(dashboard_data.long_turn_words({'min': 90}, 'en'), html)

    def test_dashboard_row_without_doing_has_none(self):
        lane, html = self.dashboard_row()
        self.assertIsNone(lane['doing'])
        self.assertNotIn('final check', html)

    def test_baseline_run_records_the_sleep_and_the_prompt_says_it(self):
        clocks = mock.Mock()
        clocks.monotonic.side_effect = [100.0, 100.0 + 20 * 60]  # 20 min of run by the monotonic clock
        clocks.time.side_effect = [0, 1000.0, 1000.0 + 20 * 60 + 3 * 3600, 99999]  # started, w0, after, finished
        out = os.path.join(self.state, 'b.json')
        with mock.patch.object(baseline, 'time', clocks), \
                mock.patch.object(baseline, '_run_cmd', return_value=(0, 'Ran 3 tests\nOK\n')):
            res = baseline.run(out, 'true', None, None, self.state, 60)
        self.assertEqual(res['duration'], 1200.0)
        self.assertEqual(res['slept'], 3 * 3600)
        self.assertIn('The machine slept 180 min during that run', baseline.prompt_text(res))

    def test_baseline_run_without_sleep_has_no_slept_key(self):
        clocks = mock.Mock()
        clocks.monotonic.side_effect = [100.0, 160.0]
        clocks.time.side_effect = [0, 1000.0, 1061.0, 2000]
        with mock.patch.object(baseline, 'time', clocks), \
                mock.patch.object(baseline, '_run_cmd', return_value=(0, 'OK\n')):
            res = baseline.run(os.path.join(self.state, 'b.json'), 'true', None, None, self.state, 60)
        self.assertNotIn('slept', res)
        self.assertNotIn('slept', baseline.prompt_text(res))


class SharedMonotonicClock(unittest.TestCase):
    """A `mono` stamp is written by one process and read by another. Python 3.9's time.monotonic() on macOS starts at 0
    in each process, so the macOS 3.9 CI job read every stamp as a sleep or a reboot (Dec 2026)."""

    def test_another_process_reads_the_same_clock(self):
        here = core.mono_now()
        out = subprocess.run([sys.executable, '-c', 'from nightlane import core; print(core.mono_now())'],
                             capture_output=True, text=True, cwd=base.ROOT, check=True).stdout
        there = float(out)
        self.assertGreaterEqual(there, here)
        self.assertLess(there - here, _fsutil.scaled(30))


if __name__ == '__main__':
    unittest.main()
