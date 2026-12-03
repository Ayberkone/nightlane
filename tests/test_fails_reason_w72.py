"""W72: the plan check's "fails for now" note showed the last output line, not the reason:
`(exit 5: ===== 395 deselected in 0.05s =====)` and `(exit 1: ===== 1 passed in 0.01s =====)` (the grep after the
tests failed). Now a test the unit has not written yet says "no test with that name yet (the unit writes it first)",
and a `&&` chain names the part that failed."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os, shlex, subprocess, sys, tempfile, unittest  # noqa: E402

from nightlane import plancheck  # noqa: E402

NO_TEST = 'fails for now (no test with that name yet (the unit writes it first))'
PY = shlex.quote(sys.executable)


def fake_run(rc, out='', err=''):
    def runner(cmd, **kw):
        return subprocess.CompletedProcess(cmd, rc, out, err)
    return runner


class Reason(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.dir, 'tests'))
        with open(os.path.join(self.dir, 'tests', '__init__.py'), 'w'):
            pass
        with open(os.path.join(self.dir, 'tests', 'test_old.py'), 'w') as f:
            f.write('import unittest\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        pass\n')
        with open(os.path.join(self.dir, 'notes.txt'), 'w') as f:
            f.write('nothing here\n')

    def how(self, cmd, **kw):
        why, how = plancheck.run_problem(cmd, self.dir, **kw)
        self.assertIsNone(why, how)
        return how

    def test_pytest_all_deselected_is_no_test_yet(self):
        self.assertEqual(self.how('python3 -m pytest tests -k overflow',
                                  runner=fake_run(5, out='===== 395 deselected in 0.05s =====')), NO_TEST)
        self.assertEqual(self.how('pytest tests/test_new.py',
                                  runner=fake_run(4, err='ERROR: file or directory not found: tests/test_new.py')),
                         NO_TEST)
        self.assertEqual(self.how('pytest -q', runner=fake_run(5, out='no tests ran in 0.01s')), NO_TEST)

    def test_unittest_missing_module_or_zero_tests_is_no_test_yet(self):
        self.assertEqual(self.how(f'{PY} -m unittest tests.test_new'), NO_TEST)        # real run: module missing
        self.assertEqual(self.how(f'{PY} -m unittest tests.test_old.T.test_new'), NO_TEST)  # real run: no such test
        self.assertEqual(self.how('python3 -m unittest tests.test_x -k nothing',
                                  runner=fake_run(5, err='\n----\nRan 0 tests in 0.000s\n\nNO TESTS RAN')), NO_TEST)

    def test_a_chain_names_the_part_that_failed(self):
        cmd = f'{PY} -m unittest tests.test_old && grep -q needle notes.txt'   # real run: tests pass, grep fails
        how = self.how(cmd)
        self.assertIn('`grep -q needle notes.txt` failed (exit 1)', how)
        self.assertNotIn('Ran 1 test', how)
        self.assertNotIn('OK', how)
        how = self.how(f'grep -q needle notes.txt && {PY} -m unittest tests.test_old')
        self.assertIn('`grep -q needle notes.txt` failed (exit 1)', how)

    def test_a_chain_whose_test_is_missing_says_so(self):
        self.assertEqual(self.how(f'{PY} -m unittest tests.test_new && grep -q nothing notes.txt'), NO_TEST)

    def test_other_failures_keep_the_exit_and_last_line(self):
        self.assertEqual(self.how('pytest', runner=fake_run(1, out='E   AssertionError\n=== 1 failed in 0.1s ===')),
                         'fails for now (exit 1: === 1 failed in 0.1s ===)')
        self.assertEqual(plancheck.run_problem('pytest', self.dir, runner=fake_run(0))[1], 'passes')

    def test_broken_commands_are_still_broken(self):
        why, how = plancheck.run_problem('nosuchprog-w72 && true', self.dir)
        self.assertEqual(how, 'broken')
        self.assertIn('not found', why)
        self.assertNotIn('+nightlane', why)


if __name__ == '__main__':
    unittest.main()
