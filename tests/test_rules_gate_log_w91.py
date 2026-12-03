"""W91 (1 Dec): the verify-all gate rejected U2–U6 of fix-rough-edges-seen-real on a test that passed everywhere
else, and kept no output, so nobody could see why. U7: the gate writes its last Verify-all run (command, sha, exit
code, full output) to `<state>/<lane>.gate.log` and the REJECTED line names that file. U8: a run with new failures
is rerun once; only a second red run rejects, and the log keeps both runs."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402

import test_rules_u1 as u1  # noqa: E402  (module alias: discover does not collect its tests here)
from nightlane import rules  # noqa: E402

PY = u1.PY


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def fail_cmd(word):
    return f'{PY} -c "import sys; print(\'run {word}\'); print(\'FAIL: test_x (t.test_a.X)\'); sys.exit(1)"'


class GateLog(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='nl-gate-log-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.log = os.path.join(self.dir, 'S1.gate.log')

    def test_a_failing_run_is_kept_and_the_detail_names_the_file(self):
        ok, rule, detail = rules.check_verify_all(self.dir, fail_cmd('one'), 'a' * 40, u1.CLEAN, 60,
                                                  log_path=self.log)
        self.assertFalse(ok)
        self.assertEqual(rule, 'verify-all')
        self.assertTrue(detail.endswith(f'(output: {self.log})'), detail)
        text = read(self.log)
        self.assertIn(fail_cmd('one'), text)
        self.assertIn('a' * 7, text)
        self.assertIn('exit 1', text)
        self.assertIn('run one', text)
        self.assertIn('FAIL: test_x', text)

    def test_a_later_run_replaces_the_log(self):
        rules.check_verify_all(self.dir, fail_cmd('one'), 'a' * 40, u1.CLEAN, 60, log_path=self.log)
        rules.check_verify_all(self.dir, fail_cmd('two'), 'b' * 40, u1.CLEAN, 60, log_path=self.log)
        text = read(self.log)
        self.assertIn('run two', text)
        self.assertNotIn('run one', text)

    def test_a_passing_run_is_logged_and_its_detail_has_no_path(self):
        ok, _, detail = rules.check_verify_all(self.dir, f'{PY} -c "print(\'all good\')"', 'c' * 40, u1.CLEAN, 60,
                                               log_path=self.log)
        self.assertTrue(ok)
        self.assertNotIn('output:', detail)
        self.assertIn('all good', read(self.log))

    def test_without_a_log_path_nothing_is_written(self):
        ok, _, detail = rules.check_verify_all(self.dir, fail_cmd('one'), 'a' * 40, u1.CLEAN, 60)
        self.assertFalse(ok)
        self.assertNotIn('output:', detail)
        self.assertEqual(os.listdir(self.dir), [])


def counting_cmd(counter, fail_until):
    """Appends a line to `counter` per run; fails (with a test id) while the run number is <= fail_until."""
    code = (f"import sys; f=open({counter!r},'a'); f.write('x\\n'); f.close(); "
            f"n=len(open({counter!r}).read().split()); print('run', n); "
            f"(print('FAIL: test_flaky (t.test_a.X)'), sys.exit(1)) if n <= {fail_until} else print('OK')")
    return f'{PY} -c "{code}"'


class RerunOnce(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='nl-gate-rerun-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.log = os.path.join(self.dir, 'S1.gate.log')
        self.counter = os.path.join(self.dir, 'runs.txt')

    def runs(self):
        return len(read(self.counter).split()) if os.path.exists(self.counter) else 0

    def test_a_failure_that_passes_on_rerun_is_ok(self):
        ok, rule, detail = rules.check_verify_all(self.dir, counting_cmd(self.counter, 1), 'a' * 40, u1.CLEAN, 60,
                                                  log_path=self.log)
        self.assertTrue(ok, detail)
        self.assertEqual(rule, 'verify-all')
        self.assertIn('passed on rerun (first run: ', detail)
        self.assertIn('test_flaky', detail)
        self.assertNotIn('output:', detail)
        self.assertEqual(self.runs(), 2)
        text = read(self.log)
        self.assertIn('run 1', text)
        self.assertIn('run 2', text)
        self.assertIn('FAIL: test_flaky', text)

    def test_a_failure_that_stays_is_rejected_after_two_runs(self):
        ok, _, detail = rules.check_verify_all(self.dir, counting_cmd(self.counter, 99), 'a' * 40, u1.CLEAN, 60,
                                               log_path=self.log)
        self.assertFalse(ok)
        self.assertIn('test_flaky', detail)
        self.assertTrue(detail.endswith(f'(output: {self.log})'), detail)
        self.assertEqual(self.runs(), 2)
        text = read(self.log)
        self.assertIn('run 1', text)
        self.assertIn('run 2', text)

    def test_a_pass_runs_once(self):
        ok, _, detail = rules.check_verify_all(self.dir, counting_cmd(self.counter, 0), 'a' * 40, u1.CLEAN, 60,
                                               log_path=self.log)
        self.assertTrue(ok, detail)
        self.assertNotIn('rerun', detail)
        self.assertEqual(self.runs(), 1)
        self.assertNotIn('run 2', read(self.log))

    def test_an_old_failure_is_not_rerun(self):
        base = dict(u1.CLEAN, exit=1, failed=['t.test_a.X.test_flaky'])
        ok, _, detail = rules.check_verify_all(self.dir, counting_cmd(self.counter, 99), 'a' * 40, base, 60,
                                               log_path=self.log)
        self.assertTrue(ok, detail)
        self.assertEqual(self.runs(), 1)


class RejectedLineNamesTheLog(u1.Base):
    def test_the_rejected_line_carries_the_path(self):
        log = os.path.join(self.repo, '..', os.path.basename(self.repo) + '.gate.log')
        self.addCleanup(lambda: os.path.exists(log) and os.remove(log))
        self.tick(self.commit({'a.txt': 'good\n', 't/test_b.py': u1.TEST_BAD}))
        res = rules.check_cycle(self.goal, self.repo, self.before, since=self.start, baseline=u1.CLEAN,
                                log_path=log)
        self.assertEqual(rules.first_failure(res[0])[0], 'verify-all', res)
        rules.apply(self.goal, res, '2026-12-01')
        line = [ln for ln in read(self.goal).splitlines() if 'REJECTED(nightlane)' in ln][0]
        self.assertIn(f'(output: {log})', line)
        self.assertIn('test_bad', read(log))


if __name__ == '__main__':
    unittest.main()
