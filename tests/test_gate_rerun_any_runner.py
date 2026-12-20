"""On 20 Dec at load ~100 a lane in a JavaScript repo (vitest, pnpm workspace) was refused once: `verify-all: Verify-all
(full) fails at <sha> (exit 1) and it passed before the lane started`. The failures were vitest `Test timed out in
5000ms`, caused by load; the next tick passed with no code change. The gate's flaky-test re-run fired only when the
run had new failing ids, and the parser read only unittest and pytest ids, so any other runner's red run was refused
at once. Now the parser reads vitest and jest ids, and every rejecting red run that finished gets one re-run.
Canned runner output and a fake `_run_cmd` only: no JavaScript toolchain runs here."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import shutil, tempfile, unittest  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import baseline, rules  # noqa: E402

NAME = "go-live: its check of the three blanks says what the build's does (site-pages.ts siteBlanks)"
VITEST_LINES = [
    f"   × {NAME} 7409ms",
    "     → Test timed out in 5000ms.",
    "⎯⎯⎯⎯⎯⎯⎯ Failed Tests 1 ⎯⎯⎯⎯⎯⎯⎯",
    f" FAIL  test/ops-go-live.test.ts > {NAME}",
    "Error: Test timed out in 5000ms.",
    " Test Files  1 failed | 80 passed (81)",
    "      Tests  1 failed | 786 passed (787)",
]
VITEST = '\n'.join(VITEST_LINES) + '\n'
VITEST_WS = ''.join(f'packages/server test: {ln}\n' for ln in VITEST_LINES)
VITEST_ID = f'test/ops-go-live.test.ts > {NAME}'
VITEST_WS_ID = f'packages/server/test/ops-go-live.test.ts > {NAME}'

JEST = """\
FAIL src/sum.test.js
  ● math › adds two numbers

    expect(received).toBe(expected) // Object.is equality

  ● math › subtracts

    thrown: "Exceeded timeout of 5000 ms for a test."
PASS src/other.test.js
Summary of all failing tests
FAIL src/sum.test.js
  ● math › adds two numbers
  ● math › subtracts

Tests:       2 failed, 7 passed, 9 total
"""

UNITTEST = """\
======================================================================
FAIL: test_x (tests.test_a.A.test_x)
----------------------------------------------------------------------
ERROR: test_y (tests.test_b.B)
----------------------------------------------------------------------
FAILED (failures=1, errors=1)
"""
PYTEST = """\
FAILED tests/test_a.py::test_one - AssertionError: assert 1 == 2
ERROR tests/test_b.py::test_two
FAILED tests/test_a.py::test_one - AssertionError: assert 1 == 2
"""

UNREADABLE = 'running 412 checks\ncheck 17 went wrong: took too long\n2 problems\n'
GREEN = 'all 787 tests passed\n'
SHA = 'a' * 40
CLEAN = {'status': 'done', 'exit': 0, 'failed': [], 'cmd': 'run-tests'}
RED_NO_IDS = {'status': 'done', 'exit': 1, 'failed': [], 'tail': ['some old output', '1 failed'],
              'cmd': 'run-tests'}


class ParseIds(unittest.TestCase):
    def test_vitest_gives_one_id_per_failing_test_with_file_and_name(self):
        self.assertEqual(baseline.parse_failures(VITEST), [VITEST_ID])

    def test_a_workspace_prefix_puts_the_package_dir_in_the_id(self):
        self.assertEqual(baseline.parse_failures(VITEST_WS), [VITEST_WS_ID])

    def test_the_progress_cross_line_adds_nothing(self):
        cross_only = '\n'.join(ln for ln in VITEST_LINES if 'FAIL ' not in ln)
        self.assertEqual(baseline.parse_failures(cross_only), [])

    def test_the_workspace_id_and_the_plain_id_are_one_test(self):
        self.assertTrue(baseline._same(VITEST_ID, VITEST_WS_ID))

    def test_jest_gives_one_id_per_bullet_line(self):
        self.assertEqual(baseline.parse_failures(JEST), ['src/sum.test.js > math › adds two numbers',
                                                         'src/sum.test.js > math › subtracts'])

    def test_unittest_ids_are_as_before(self):
        self.assertEqual(baseline.parse_failures(UNITTEST), ['tests.test_a.A.test_x', 'tests.test_b.B.test_y'])

    def test_pytest_ids_are_as_before(self):
        self.assertEqual(baseline.parse_failures(PYTEST), ['tests/test_a.py::test_one', 'tests/test_b.py::test_two'])


class ParseEdges(unittest.TestCase):
    def test_jest_console_blocks_and_passing_files_add_nothing(self):
        out = ('PASS src/ok.test.js\n  ● Console\n\n    console.log hi\n'
               'FAIL src/bad.test.js (5.2 s)\n  ● Console\n  ● bad › breaks\n')
        self.assertEqual(baseline.parse_failures(out), ['src/bad.test.js > bad › breaks'])

    def test_jest_in_a_workspace_names_the_package_dir(self):
        out = 'packages/web test: FAIL src/a.test.js\npackages/web test:   ● a › works\n'
        self.assertEqual(baseline.parse_failures(out), ['packages/web/src/a.test.js > a › works'])

    def test_a_vitest_file_that_could_not_run_and_a_project_name(self):
        out = (' FAIL  test/broken.test.ts [ test/broken.test.ts ]\n'
               ' FAIL  |server| test/a.test.ts > suite > case\n')
        self.assertEqual(baseline.parse_failures(out), ['test/broken.test.ts', 'test/a.test.ts > suite > case'])

    def test_js_false_reads_only_unittest_and_pytest_ids(self):
        self.assertEqual(baseline.parse_failures(VITEST + JEST + PYTEST, js=False),
                         ['tests/test_a.py::test_one', 'tests/test_b.py::test_two'])


class FakeRuns:
    """A fake `_run_cmd`: hands out the canned (rc, output) results in order and counts the calls."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = 0

    def __call__(self, cmd, cwd, timeout, slot=False):
        self.calls += 1
        if not self.results:
            raise AssertionError(f'run {self.calls}: no third run was wanted')
        return self.results.pop(0)


class RerunAnyRunner(unittest.TestCase):
    def check(self, base, *results):
        runs = FakeRuns(*results)
        with mock.patch.object(rules._baseline, '_run_cmd', runs):
            ok, rule, detail = rules.check_verify_all('/nowhere', 'run-tests', SHA, base, 60)
        self.assertEqual(rule, 'verify-all')
        return ok, detail, runs.calls

    def test_d_a_red_vitest_run_that_passes_on_rerun_is_ok(self):
        ok, detail, calls = self.check(CLEAN, (1, VITEST), (0, GREEN))
        self.assertTrue(ok, detail)
        self.assertIn('passed on rerun (first run: ', detail)
        self.assertIn(VITEST_ID, detail)
        self.assertEqual(calls, 2)

    def test_e_a_red_run_nothing_can_read_is_rerun_too(self):
        ok, detail, calls = self.check(CLEAN, (1, UNREADABLE), (0, GREEN))
        self.assertTrue(ok, detail)
        self.assertIn('passed on rerun (first run: exit 1)', detail)
        self.assertEqual(calls, 2)

    def test_f_two_red_runs_refuse_once_with_no_third_run(self):
        for out in (UNREADABLE, VITEST, VITEST_WS):
            with self.subTest(out=out[:20]):
                ok, detail, calls = self.check(CLEAN, (1, out), (1, out))
                self.assertFalse(ok, detail)
                self.assertEqual(calls, 2)

    def test_g_a_run_that_did_not_finish_is_not_rerun(self):
        ok, detail, calls = self.check(CLEAN, (None, VITEST))
        self.assertFalse(ok)
        self.assertIn('did not finish within 1 min', detail)
        self.assertEqual(calls, 1)

    def test_g_a_run_that_could_not_start_is_not_rerun(self):
        ok, detail, calls = self.check(CLEAN, (127, 'sh: pnpm: command not found\n'))
        self.assertFalse(ok)
        self.assertIn('could not run', detail)
        self.assertEqual(calls, 1)

    def test_a_new_failing_test_whose_traceback_reads_like_cant_run_is_still_rerun(self):
        # before this lane a run with new ids was always rerun; a test's own `No module named` traceback must not
        # take that rerun away (the "could not start" line is only a reason not to rerun when no id was read)
        base = {'status': 'done', 'exit': 1, 'failed': ['tests.test_old.O.test_old'], 'cmd': 'run-tests'}
        out = ("ERROR: test_new (tests.test_a.A.test_new)\n"
               "ModuleNotFoundError: No module named 'flaky_plugin'\nFAILED (errors=1)\n")
        ok, detail, calls = self.check(base, (1, out), (0, GREEN))
        self.assertTrue(ok, detail)
        self.assertIn('passed on rerun (first run: tests.test_a.A.test_new)', detail)
        self.assertEqual(calls, 2)

    def test_h_an_old_red_baseline_without_ids_still_judges_as_before(self):
        for out in (VITEST, VITEST_WS, JEST):
            with self.subTest(out=out[:20]):
                ok, detail, calls = self.check(RED_NO_IDS, (1, out))
                self.assertTrue(ok, detail)
                self.assertIn('as before the lane', detail)
                self.assertNotIn('has a new failure', detail)
                self.assertEqual(calls, 1)

    def test_an_old_red_baseline_with_pytest_ids_still_judges_as_before(self):
        # recorded before the vitest and jest readers: a JavaScript test failing then could not be named, so a
        # vitest id now is not "new" (only the pytest id is compared, and it was red before too)
        base = {'status': 'done', 'exit': 1, 'failed': ['tests/test_a.py::test_one'], 'cmd': 'run-tests'}
        ok, detail, calls = self.check(base, (1, PYTEST_ASSERT + VITEST))
        self.assertTrue(ok, detail)
        self.assertIn('as before the lane', detail)
        self.assertEqual(calls, 1)

    def test_a_baseline_recorded_now_is_marked_and_names_javascript_tests(self):
        res = self.record(1, PYTEST_ASSERT)
        self.assertEqual(res['ids'], baseline.IDS)
        self.assertEqual(res['failed'], ['tests/test_a.py::test_one'])
        # marked: the vitest id is new against it (rerun, then the refusal names it)
        ok, detail, calls = self.check(res, (1, PYTEST_ASSERT + VITEST), (1, PYTEST_ASSERT + VITEST))
        self.assertFalse(ok, detail)
        self.assertIn(f'has a new failure: {VITEST_ID}', detail)
        self.assertEqual(calls, 2)

    def test_a_red_baseline_recorded_now_without_ids_reads_javascript_ids(self):
        res = self.record(1, UNREADABLE)
        self.assertEqual((res['failed'], res['ids']), ([], baseline.IDS))
        ok, detail, calls = self.check(res, (1, VITEST), (1, VITEST))
        self.assertFalse(ok, detail)
        self.assertIn(f'has a new failure: {VITEST_ID}', detail)
        self.assertEqual(calls, 2)

    def record(self, rc, output):
        """A baseline record as baseline.run writes it today, from a fake run (no repo, no real command)."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(baseline, '_timed_run', return_value=(rc, output)):
            return baseline.run(_os.path.join(tmp, 'L.baseline.json'), 'run-tests', None, None, tmp, 60)


JEST_TIMEOUTS = """\
FAIL src/slow.test.js
  ● io › reads the file

    thrown: "Exceeded timeout of 5000 ms for a test."

  ● io › writes the file

    thrown: "Exceeded timeout of 5000 ms for a test."
Summary of all failing tests
FAIL src/slow.test.js
  ● io › reads the file
  ● io › writes the file
"""
PYTEST_ASSERT = 'FAILED tests/test_a.py::test_one - AssertionError: assert 1 == 2\n'


class FakeLoad:
    """A fake load reader: hands out the canned loads in order, then the last one forever."""

    def __init__(self, *loads):
        self.loads = list(loads)
        self.reads = 0

    def __call__(self):
        self.reads += 1
        return self.loads.pop(0) if len(self.loads) > 1 else self.loads[0]


class LoadBeforeRerun(unittest.TestCase):
    """U4: before the rerun the gate waits a bounded time for an overloaded machine (load over 3 × cores) to calm
    down, and a refusal whose failures were all timeouts under that load says so. Fake load reader and fake sleep."""

    def check(self, loads, *results, env=None, log_path=None, base=CLEAN):
        runs, slept = FakeRuns(*results), []
        with mock.patch.object(rules._baseline, '_run_cmd', runs), \
                mock.patch.object(rules, '_read_load', FakeLoad(*loads)), \
                mock.patch.object(rules, '_sleep', slept.append), \
                mock.patch.object(rules.os, 'cpu_count', return_value=14), \
                mock.patch.dict(_os.environ, env or {}):
            for k in ('NIGHTLANE_GATE_RERUN_LOAD', 'NIGHTLANE_GATE_RERUN_WAIT'):
                if k not in (env or {}):
                    _os.environ.pop(k, None)
            ok, _, detail = rules.check_verify_all('/nowhere', 'run-tests', SHA, base, 60, log_path=log_path)
        return ok, detail, runs.calls, slept

    def test_over_the_limit_it_waits_for_the_load_to_fall_then_reruns(self):
        ok, detail, calls, slept = self.check([98, 98, 98, 20], (1, VITEST), (0, GREEN))
        self.assertTrue(ok, detail)
        self.assertEqual(slept, [15, 15, 15])
        self.assertEqual(calls, 2)

    def test_the_wait_is_bounded_and_the_rerun_comes_anyway(self):
        ok, detail, calls, slept = self.check([98], (1, VITEST), (0, GREEN), env={'NIGHTLANE_GATE_RERUN_WAIT': '240'})
        self.assertTrue(ok, detail)
        self.assertEqual(sum(slept), 240)
        self.assertEqual(calls, 2)
        ok, detail, calls, slept = self.check([98], (1, VITEST), (0, GREEN))
        self.assertEqual(sum(slept), 600)  # the default cap

    def test_under_the_limit_there_is_no_wait(self):
        ok, detail, calls, slept = self.check([41], (1, VITEST), (0, GREEN))
        self.assertTrue(ok, detail)
        self.assertEqual(slept, [])
        self.assertEqual(calls, 2)

    def test_wait_zero_means_no_wait(self):
        ok, detail, calls, slept = self.check([98], (1, VITEST), (0, GREEN), env={'NIGHTLANE_GATE_RERUN_WAIT': '0'})
        self.assertTrue(ok, detail)
        self.assertEqual(slept, [])
        self.assertEqual(calls, 2)

    def test_the_load_factor_is_a_knob(self):
        ok, detail, calls, slept = self.check([98], (1, VITEST), (0, GREEN), env={'NIGHTLANE_GATE_RERUN_LOAD': '10'})
        self.assertEqual(slept, [])

    def test_both_knobs_can_live_in_the_config_file(self):
        # R2: configuration.md says every setting can live in config.toml; an env-only read ignored these two.
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            cfg = _os.path.join(d, 'config.toml')
            with open(cfg, 'w', encoding='utf-8') as f:
                f.write('[gate]\nrerun_wait = 240\n')
            ok, detail, calls, slept = self.check([98], (1, VITEST), (0, GREEN), env={'NIGHTLANE_CONFIG': cfg})
            self.assertTrue(ok, detail)
            self.assertEqual(sum(slept), 240)
            with open(cfg, 'w', encoding='utf-8') as f:
                f.write('[gate]\nrerun_load = 10\nrerun_wait = 600\n')
            _os.utime(cfg, (1, 1))  # config.load caches by mtime: make the rewrite a new mtime
            ok, detail, calls, slept = self.check([98], (1, VITEST), (0, GREEN), env={'NIGHTLANE_CONFIG': cfg})
            self.assertEqual(slept, [])
            self.assertEqual(calls, 2)

    def test_a_green_first_run_never_looks_at_the_load(self):
        load = FakeLoad(98)
        with mock.patch.object(rules._baseline, '_run_cmd', FakeRuns((0, GREEN))), \
                mock.patch.object(rules, '_read_load', load), mock.patch.object(rules, '_sleep', self.fail):
            ok, _, _ = rules.check_verify_all('/nowhere', 'run-tests', SHA, CLEAN, 60)
        self.assertTrue(ok)
        self.assertEqual(load.reads, 0)

    def test_the_gate_log_notes_the_wait(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            log = _os.path.join(d, 'gate.log')
            self.check([98], (1, VITEST), (1, VITEST), env={'NIGHTLANE_GATE_RERUN_WAIT': '240'}, log_path=log)
            with open(log, encoding='utf-8') as f:
                text = f.read()
        self.assertIn('--- run 2 of 2 ---\nwaited 4 min for load 98 on 14 cores', text)
        self.assertNotIn('waited', text.split('--- run 2 of 2 ---')[0])

    def test_a_refusal_of_timeouts_under_load_says_so(self):
        for out in (VITEST, VITEST_WS, JEST_TIMEOUTS):
            with self.subTest(out=out[:20]):
                ok, detail, calls, _ = self.check([98], (1, out), (1, out), env={'NIGHTLANE_GATE_RERUN_WAIT': '60'})
                self.assertFalse(ok)
                self.assertTrue(detail.endswith('(both runs at load 98 on 14 cores; every failure was a timeout)'),
                                detail)
                self.assertEqual(calls, 2)

    def test_no_load_words_when_a_failure_was_no_timeout_or_the_load_fell(self):
        cases = [([98], JEST), ([98], PYTEST_ASSERT), ([98], UNREADABLE), ([98, 20], VITEST), ([20], VITEST)]
        for loads, out in cases:
            with self.subTest(loads=loads, out=out[:20]):
                ok, detail, calls, _ = self.check(loads, (1, out), (1, out), env={'NIGHTLANE_GATE_RERUN_WAIT': '60'})
                self.assertFalse(ok)
                self.assertNotIn('every failure was a timeout', detail)
                self.assertEqual(calls, 2)

    def test_only_the_refusals_new_failures_must_be_timeouts(self):
        # R3: a test red before the lane (in the baseline, or marked fail today) is not what refuses the run, so an
        # assertion there does not take the note away when every new failure timed out under load
        red_before = {'status': 'done', 'exit': 1, 'failed': ['tests/test_a.py::test_one'], 'ids': baseline.IDS,
                      'cmd': 'run-tests'}
        fail_today = dict(CLEAN, fail_today=['tests/test_a.py::test_one'], fail_today_unit='U1')
        for base in (red_before, fail_today):
            with self.subTest(base=base.get('exit')):
                ok, detail, calls, _ = self.check([98], (1, VITEST + PYTEST_ASSERT), (1, VITEST + PYTEST_ASSERT),
                                                  env={'NIGHTLANE_GATE_RERUN_WAIT': '60'}, base=base)
                self.assertFalse(ok)
                self.assertIn(f'has a new failure: {VITEST_ID}', detail)
                self.assertTrue(detail.endswith('(both runs at load 98 on 14 cores; every failure was a timeout)'),
                                detail)
                self.assertEqual(calls, 2)
        # and the other way round: an old timeout does not make a new assertion failure read as load, also when
        # vitest's timeout lines follow the pytest summary line (that line alone is the pytest test's block)
        timed_before = dict(red_before, failed=[VITEST_ID])
        ok, detail, _, _ = self.check([98], (1, PYTEST_ASSERT + VITEST), (1, PYTEST_ASSERT + VITEST),
                                      env={'NIGHTLANE_GATE_RERUN_WAIT': '60'}, base=timed_before)
        self.assertIn('has a new failure: tests/test_a.py::test_one', detail)
        self.assertNotIn('every failure was a timeout', detail)

    def test_all_timeouts_can_judge_only_some_ids(self):
        for out in (VITEST + PYTEST_ASSERT, PYTEST_ASSERT + VITEST):
            with self.subTest(first=out[:6]):
                self.assertFalse(rules.all_timeouts(out))
                self.assertTrue(rules.all_timeouts(out, [VITEST_ID]))
                self.assertFalse(rules.all_timeouts(out, ['tests/test_a.py::test_one']))
                self.assertFalse(rules.all_timeouts(out, []))  # no failing id named: not known to be a timeout

    def test_all_timeouts_reads_each_failing_tests_own_block(self):
        self.assertTrue(rules.all_timeouts(VITEST))
        self.assertTrue(rules.all_timeouts(JEST_TIMEOUTS))
        self.assertFalse(rules.all_timeouts(JEST))  # one of the two failed an expect
        self.assertFalse(rules.all_timeouts(UNREADABLE))
        self.assertTrue(rules.all_timeouts('FAILED tests/test_a.py::test_one - TimeoutError: slow\n'))


if __name__ == '__main__':
    unittest.main()
