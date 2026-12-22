"""The cycle prompt names how long Verify-all takes and which tests already failed before the lane started;
the report shows per lane whether the last recorded Verify-all has new failures."""
import json, os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
from nightlane import baseline, core, report  # noqa: E402

IDS = [f'tests.test_m.T.test_{i}' for i in range(13)]


def done(failed=(), duration=272.0, exit_=None):
    return {'status': 'done', 'exit': (1 if failed else 0) if exit_ is None else exit_, 'failed': list(failed),
            'tail': [], 'duration': duration, 'sha': 'abc', 'cmd': 'python3 -m unittest'}


class PromptText(unittest.TestCase):
    def test_duration_and_timeout(self):
        t = baseline.prompt_text(done(duration=272.0))
        # R1: through `--suite` the slot wait has no bound, so the old "timeout of at least 2n min" advice is gone
        self.assertIn('Verify-all takes about 5 min, not counting the wait for a test slot.', t)
        self.assertIn('always run it in the background and wait for it inside this cycle', t)
        self.assertNotIn('Bash timeout 600000', t)
        self.assertNotIn('already failed', t)

    def test_long_run_goes_to_the_background(self):
        t = baseline.prompt_text(done(duration=9 * 60))
        self.assertIn('Verify-all takes about 9 min', t)
        self.assertIn('run it in the background', t)

    def test_quick_run_has_no_timeout_advice(self):
        self.assertNotIn('timeout', baseline.prompt_text(done(duration=12)))

    def test_failed_ids_max_10_and_more(self):
        t = baseline.prompt_text(done(IDS))
        self.assertIn('These tests already failed before this lane started: ' + ', '.join(IDS[:10]) + ' and 3 more.', t)
        self.assertNotIn(IDS[10], t)
        self.assertIn("Don't fix or ask about them unless a unit says so; your goal is no NEW failures.", t)

    def test_failed_without_ids(self):
        t = baseline.prompt_text(done(exit_=2))
        self.assertIn('Verify-all already failed before this lane started', t)

    def test_timeout_and_running_and_none(self):
        t = baseline.prompt_text({'status': 'timeout', 'duration': 1200, 'sha': 'abc'})
        self.assertIn('did not finish within 20 min', t)
        self.assertEqual(baseline.prompt_text(None), '')
        self.assertNotIn('takes about', baseline.prompt_text({'status': 'running', 'sha': 'abc'}))

    def test_asks_the_agent_to_record_the_result(self):
        self.assertIn('Verify-all: failed <test ids>', baseline.prompt_text(done(IDS[:1])))


class Rules(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        p = mock.patch.object(core, 'STATE_DIR', self.d)
        p.start()
        self.addCleanup(p.stop)
        self.st = {'max_agents': 3, 'deadline': '2026-11-30T22:39:00', 'cycle': 2, 'max_cycles': 25,
                   'baseline': {'status': 'running', 'sha': 'abc'}}

    def test_rules_read_the_finished_baseline(self):
        self.assertNotIn('takes about', core.rules(self.st, 'L1'))
        with open(baseline.result_path(self.d, 'L1'), 'w') as f:
            json.dump(done(IDS[:2]), f)
        t = core.rules(self.st, 'L1')
        self.assertIn('Verify-all takes about 5 min', t)
        self.assertIn(f'{IDS[0]}, {IDS[1]}.', t)

    def test_no_baseline_no_text(self):
        st = dict(self.st)
        st.pop('baseline')
        self.assertNotIn('Verify-all', core.rules(st, 'L1'))


class LastVerify(unittest.TestCase):
    def check(self, text):
        return baseline.last_verify_text(text)

    def test_not_run(self):
        self.assertIsNone(self.check('### cycle 1 — U1\nResult: x\nEvidence: unit tests OK\n'))

    def test_passed_forms(self):
        self.assertEqual(self.check('Evidence: Verify-all: passed\n'), [])
        self.assertEqual(self.check('Evidence: x. Verify-all → Ran 1341 tests in 273s, OK (skipped=1). sha e3\n'), [])

    def test_failed_ids(self):
        self.assertEqual(self.check('Evidence: Verify-all: failed tests.test_a.A.test_old, tests/test_x.py::test_k\n'),
                         ['tests.test_a.A.test_old', 'tests/test_x.py::test_k'])

    def test_failed_without_ids(self):
        self.assertEqual(self.check('Evidence: Verify-all → FAILED (failures=2)\n'), ['?'])

    def test_newest_wins(self):
        self.assertEqual(self.check('Verify-all: failed tests.test_a.A.test_x\n\nlater\nVerify-all: passed\n'), [])

    def test_goal_words_are_not_a_result(self):
        self.assertIsNone(self.check('**Next:** U5 — run Verify-all and the walk-through\n'))


class ReportLine(unittest.TestCase):
    def test_three_cases(self):
        b = done(IDS[:3])
        self.assertEqual(baseline.tests_status(b, IDS[:3]), ('tests_ok', {'n': 3}))
        self.assertEqual(baseline.tests_status(b, []), ('tests_ok', {'n': 3}))
        self.assertEqual(baseline.tests_status(b, [IDS[0], IDS[5]]), ('tests_new', {'ids': IDS[5]}))
        self.assertEqual(baseline.tests_status(b, None), ('tests_notrun', {}))
        self.assertEqual(baseline.tests_status(done(), []), ('tests_clean', {}))
        self.assertEqual(baseline.tests_status(b, ['?']), ('tests_failed', {}))
        self.assertIsNone(baseline.tests_status(None, []))

    def test_same_test_with_a_package_prefix(self):
        b = done(['test_a.A.test_old'])
        self.assertEqual(baseline.tests_status(b, ['tests.test_a.A.test_old']), ('tests_ok', {'n': 1}))
        self.assertEqual(baseline.tests_status(b, ['tests.test_a.A.test_new'])[0], 'tests_new')

    def render(self, progress_text, lang='en'):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        goal = os.path.join(d, 'G.md')
        prog = os.path.join(d, 'G-PROGRESS.md')
        with open(goal, 'w') as f:
            f.write('# G\n\nVerify-all: `python3 -m unittest`\n\n## Units\n\n- [ ] U1 thing\n')
        with open(prog, 'w') as f:
            f.write(progress_text)
        st = {'goal': goal, 'progress': prog, 'status': 'running', 'cycle': 2, 'baseline': done(IDS[:3])}
        r = report.lane_report('L1', st)
        return report.render([r], lang=lang, width=200)

    def test_report_lines(self):
        self.assertIn('tests: no new failures (3 failed before)', self.render('Evidence: Verify-all: passed\n'))
        self.assertIn(f'tests: new failures: {IDS[7]}',
                      self.render(f'Evidence: Verify-all: failed {IDS[0]}, {IDS[7]}\n'))
        self.assertIn('tests: not run since start', self.render('Evidence: unit tests OK\n'))

    def test_turkish(self):
        self.assertIn('testler:', self.render('Evidence: Verify-all: passed\n', lang='tr'))

    def test_no_baseline_no_line(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        st = {'goal': os.path.join(d, 'nope.md'), 'progress': None, 'status': 'running', 'cycle': 1}
        self.assertNotIn('tests:', report.render([report.lane_report('L1', st)], lang='en', width=200))


if __name__ == '__main__':
    unittest.main()
