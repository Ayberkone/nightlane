"""A "regression tests (fail today)" unit can be ticked with its own commit.

Nearly every lane starts with `U1 Regression tests (fail today): …`, whose tests fail by design until the fix
lands. The tick check ran the unit's `verify:` at its commit and rejected it, so lanes ticked it with the fix's
commit and the red-first proof was lost. Now a unit whose title says `(fail today)` (also `(fails today)`,
`(red first)`, case aside) passes its tick check at its own commit when its tests fail there; a verify that cannot
run (no such module, syntax error, import error, no tests ran) or that already passes is still refused. Once the
fix is ticked the tests must pass: a later tick that leaves no unit open with the fail-today tests still red is
rejected, and `nightlane verify --run-verify --at-commit` says red at its commit, green at the later one."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
from nightlane import rules, verify  # noqa: E402

PY = sys.executable
VERIFY_ALL = f"{PY} -m unittest discover -s t -p 'test_*.py'"
RED_VERIFY = f'{PY} -m unittest red_test'
FIX_VERIFY = f'{PY} -c "pass"'
TEST_OK = 'import unittest\n\nclass A(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n'
# The regression test: a.txt must say good (it says bad until the fix)
RED = ('import unittest\n\nclass Red(unittest.TestCase):\n    def test_good(self):\n'
       '        self.assertEqual(open("a.txt").read().strip(), "good")\n')
ERRORS = ('import unittest\n\nclass Red(unittest.TestCase):\n    def test_good(self):\n'
          '        self.assertTrue(open("a.txt").read().strip().is_good())\n')  # AttributeError: the fix is missing
GREEN_ALREADY = ('import unittest\n\nclass Red(unittest.TestCase):\n    def test_bad(self):\n'
                 '        self.assertEqual(open("a.txt").read().strip(), "bad")\n')
# A regression test that needs the fix in shop.py (a code file), and that fix
SHOP_RED = ('import unittest\n\nclass Red(unittest.TestCase):\n    def test_good(self):\n'
            '        import shop\n        self.assertEqual(shop.good(), "good")\n')
SHOP_FIX = 'def good():\n    return "good"\n'
CANT_RUN = {
    'no such module': None,  # red_test.py is never written
    'syntax error': 'import unittest\n\nclass Red(unittest.TestCase):\n    def test_good(self)\n        pass\n',
    'import error': 'import unittest\nimport nosuch_module_xyz\n\nclass Red(unittest.TestCase):\n'
                    '    def test_good(self):\n        self.assertTrue(True)\n',
    'no tests ran': 'import unittest\n\nclass Red(unittest.TestCase):\n    pass\n',
}
U1_TITLE = 'Regression tests (fail today): a.txt says good.'


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def goal_text(ticks=None, u1_title=U1_TITLE, u2_verify=FIX_VERIFY, u1_verify=RED_VERIFY):
    ticks = ticks or {}

    def box(uid, title):
        sha = ticks.get(uid)
        return f'- [x] {uid} {title} done: {sha}' if sha else f'- [ ] {uid} {title}'
    return (f'# g\n\nVerify-all: `{VERIFY_ALL}`\n\n## Units\n\n'
            f'{box("U1", u1_title)}\n  - verify: `{u1_verify}`\n'
            f'{box("U2", "Make a.txt good.")}\n  - verify: `{u2_verify}`\n'
            f'{box("U3", "Write the docs.")}\n')


class Base(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix='nl-fail-today-')
        self.addCleanup(shutil.rmtree, self.repo, True)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.email', 't@example.com')
        git(self.repo, 'config', 'user.name', 't')
        self.goal = os.path.join(self.repo, 'GOAL.md')
        write(self.goal, goal_text())
        write(os.path.join(self.repo, 'GOAL-PROGRESS.md'), '# progress\n')
        write(os.path.join(self.repo, 'a.txt'), 'bad\n')
        write(os.path.join(self.repo, 't', 'test_a.py'), TEST_OK)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'start')
        self.start = git(self.repo, 'rev-parse', 'HEAD')

    def commit(self, files, msg):
        for rel, text in files.items():
            write(os.path.join(self.repo, rel), text)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', msg)
        return git(self.repo, 'rev-parse', 'HEAD')

    def red_commit(self, text=RED, msg='test: U1 regression test for a.txt'):
        return self.commit({'red_test.py': text}, msg)

    def tick_goal(self, before=None, **kw):
        """Tick the goal as `before` says (the units ticked when the cycle started), then as `kw` says (ticked
        this cycle); returns `before` as rules.ticked reads it."""
        u1_title = kw.pop('u1_title', U1_TITLE)
        u2_verify = kw.pop('u2_verify', FIX_VERIFY)
        write(self.goal, goal_text(before, u1_title, u2_verify))
        was = rules.ticked(self.goal)
        write(self.goal, goal_text({**(before or {}), **kw}, u1_title, u2_verify))
        return was

    def check(self, before):
        return rules.check_cycle(self.goal, self.repo, before, since=self.start, baseline=None)

    def row(self, res, uid):
        rows = [r for r in res if r['unit'] == uid]
        self.assertEqual(len(rows), 1, res)
        return rows[0]

    def detail(self, row, rule):
        found = [c for c in row['checks'] if c[1] == rule]
        self.assertTrue(found, (rule, row))
        return found[0]


class RedAtItsOwnCommit(Base):
    def test_tests_failing_at_its_own_commit_pass_the_tick_and_say_so(self):
        sha = self.red_commit()
        res = self.check(self.tick_goal(U1=sha))
        row = self.row(res, 'U1')
        self.assertTrue(row['ok'], row)
        self.assertEqual(self.detail(row, 'verify'),
                         (True, 'verify', f"U1's tests fail at {sha[:7]} as the unit says (fail today); they must "
                                          f"pass once the fix is ticked"))

    def test_an_error_inside_a_test_is_red_too(self):
        sha = self.red_commit(ERRORS)
        row = self.row(self.check(self.tick_goal(U1=sha)), 'U1')
        self.assertTrue(row['ok'], row)
        self.assertIn('as the unit says (fail today)', self.detail(row, 'verify')[2])

    def test_every_spelling_of_the_marker_counts(self):
        for title in ('Regression tests (fails today): a.txt.', 'Tests (Red First) for a.txt.',
                      'REGRESSION TESTS (FAIL TODAY): a.txt.'):
            with self.subTest(title=title):
                git(self.repo, 'reset', '-q', '--hard', self.start)  # first: a failed subTest skips its block's end
                sha = self.red_commit(msg=f'test: U1 {title}')
                row = self.row(self.check(self.tick_goal(U1=sha, u1_title=title)), 'U1')
                self.assertTrue(row['ok'], (title, row))
                self.assertIn('as the unit says', self.detail(row, 'verify')[2])

    def test_a_unit_without_the_marker_still_fails_when_red(self):
        sha = self.red_commit()
        row = self.row(self.check(self.tick_goal(U1=sha, u1_title='Regression tests: a.txt says good.')), 'U1')
        self.assertFalse(row['ok'], row)
        ok, _, detail = self.detail(row, 'verify')
        self.assertFalse(ok)
        self.assertIn(f"U1's verify command fails at {sha[:7]}", detail)


class NotARegressionTest(Base):
    def test_a_verify_that_cannot_run_is_still_a_failed_tick(self):
        for why, text in CANT_RUN.items():
            with self.subTest(why=why):
                git(self.repo, 'reset', '-q', '--hard', self.start)  # first: a failed subTest skips its block's end
                files = {'red_test.py': text} if text else {'notes.py': '# the test file is somewhere else\n'}
                sha = self.commit(files, f'test: U1 {why}')
                row = self.row(self.check(self.tick_goal(U1=sha)), 'U1')
                self.assertFalse(row['ok'], (why, row))
                ok, _, detail = self.detail(row, 'verify')
                self.assertFalse(ok, (why, detail))
                self.assertNotIn('as the unit says', detail)
                self.assertIn(f'at {sha[:7]}', detail)

    def test_tests_that_already_pass_at_its_own_commit_are_refused(self):
        sha = self.red_commit(GREEN_ALREADY)
        row = self.row(self.check(self.tick_goal(U1=sha)), 'U1')
        self.assertFalse(row['ok'], row)
        ok, _, detail = self.detail(row, 'verify')
        self.assertFalse(ok)
        self.assertIn(f'passes at {sha[:7]} before any fix: the tests do not catch the bug', detail)

    def test_tests_that_pass_beside_a_code_change_say_how_to_split_it(self):
        """The 21 Dec suite-limit-follows-load U7: its tests and fix were one commit, the refusal said "the tests
        do not catch the bug", and the lane's split (a commit taking the fix back out) was refused again by
        check_tests for changing code with no test, so U7 was blocked though its tests were red there."""
        both = self.commit({'red_test.py': SHOP_RED, 'shop.py': SHOP_FIX}, 'test: U1 regression test and the fix')
        ok, _, detail = self.detail(self.row(self.check(self.tick_goal(U1=both)), 'U1'), 'verify')
        self.assertFalse(ok)
        self.assertIn(f'passes at {both[:7]}, a commit that also changes code (shop.py)', detail)
        self.assertIn(f'`no-test: red-first split of {both[:7]}`', detail)
        self.assertNotIn('do not catch the bug', detail)
        os.remove(os.path.join(self.repo, 'shop.py'))
        split = self.commit({}, f'test: U1 the fix taken back out\n\nno-test: red-first split of {both[:7]}')
        row = self.row(self.check(self.tick_goal(U1=split)), 'U1')
        self.assertTrue(row['ok'], row)
        self.assertIn('as the unit says (fail today)', self.detail(row, 'verify')[2])
        self.assertTrue(self.detail(row, 'tests')[0], row)

    def test_ticked_with_the_fix_commit_as_lanes_do_today_still_passes(self):
        self.red_commit()
        fix = self.commit({'a.txt': 'good\n'}, 'feat: U2 make a.txt good')
        res = self.check(self.tick_goal(U1=fix, U2=fix))
        self.assertTrue(self.row(res, 'U1')['ok'], res)
        self.assertTrue(self.row(res, 'U2')['ok'], res)


class VerifyAllAtTheRedCommit(Base):
    """The tick's Verify-all check runs the whole suite at the red commit too: the unit's own red tests are not a
    new failure there, any other new failure still is."""
    CLEAN = {'status': 'done', 'exit': 0, 'failed': [], 'cmd': VERIFY_ALL}
    U1_VERIFY = f"{PY} -m unittest discover -s t -p 'test_red.py'"

    def tick(self, files):
        sha = self.commit(files, 'test: U1 regression test for a.txt')
        write(self.goal, goal_text(u1_verify=self.U1_VERIFY))
        before = rules.ticked(self.goal)
        write(self.goal, goal_text({'U1': sha}, u1_verify=self.U1_VERIFY))
        res = rules.check_cycle(self.goal, self.repo, before, since=self.start, baseline=self.CLEAN)
        return sha, self.row(res, 'U1')

    def test_its_own_red_tests_are_no_new_failure(self):
        sha, row = self.tick({'t/test_red.py': RED})
        self.assertTrue(row['ok'], row)
        ok, _, detail = self.detail(row, 'verify-all')
        self.assertTrue(ok, detail)
        self.assertIn(f"Verify-all at {sha[:7]} fails only in U1's (fail today) tests: ", detail)
        self.assertIn('test_red.Red.test_good', detail)

    def test_another_new_failure_still_fails_verify_all(self):
        broken = TEST_OK.replace('assertTrue(True)', 'assertTrue(False)')
        _, row = self.tick({'t/test_red.py': RED, 't/test_a.py': broken})
        self.assertFalse(row['ok'], row)
        ok, _, detail = self.detail(row, 'verify-all')
        self.assertFalse(ok, detail)
        self.assertIn('test_a.A.test_ok', detail)
        self.assertNotIn('test_red', detail)


class VerifyIsVerifyAll(VerifyAllAtTheRedCommit):
    """A fail-today unit whose `verify:` is the goal's Verify-all line, with a finished baseline: its verify is not
    waved through as "checked by the Verify-all check"; it is read as red (or already green) at its own commit, and
    its red tests are no new failure of that Verify-all check."""
    U1_VERIFY = VERIFY_ALL
    test_its_own_red_tests_are_no_new_failure = test_another_new_failure_still_fails_verify_all = None

    def test_its_own_red_tests_pass_both_checks(self):
        sha, row = self.tick({'t/test_red.py': RED})
        self.assertTrue(row['ok'], row)
        ok, _, detail = self.detail(row, 'verify')
        self.assertTrue(ok, detail)
        self.assertIn(f"U1's tests fail at {sha[:7]} as the unit says (fail today)", detail)
        ok, _, detail = self.detail(row, 'verify-all')
        self.assertTrue(ok, detail)
        self.assertIn(f"Verify-all at {sha[:7]} fails only in U1's (fail today) tests: ", detail)

    def test_tests_that_already_pass_are_refused(self):
        sha, row = self.tick({'t/test_red.py': GREEN_ALREADY})
        self.assertFalse(row['ok'], row)
        ok, _, detail = self.detail(row, 'verify')
        self.assertFalse(ok, detail)
        self.assertIn(f'passes at {sha[:7]} before any fix', detail)


class VerifyAllWithABrokenModuleAlready(VerifyIsVerifyAll):
    """The repo already has a test module that cannot load (it failed at the base too). A fail-today unit whose
    verify is the whole suite still reads as red by its tests at its own commit: the one broken module does not
    turn every red run into "could not run"."""
    BROKEN = 'import nosuch_module_xyz\n'

    def setUp(self):
        super().setUp()
        self.start = self.commit({'t/test_broken.py': self.BROKEN}, 'chore: a test module that cannot load')
        out = subprocess.run(VERIFY_ALL, shell=True, cwd=self.repo, capture_output=True, text=True)
        from nightlane import baseline
        failed = baseline.parse_failures(out.stdout + out.stderr)
        self.assertEqual(len(failed), 1, failed)
        self.CLEAN = {'status': 'done', 'exit': 1, 'failed': failed, 'cmd': VERIFY_ALL}

    test_tests_that_already_pass_are_refused = None

    def test_the_broken_module_is_not_called_its_red_test(self):
        _, row = self.tick({'t/test_red.py': RED})
        detail = self.detail(row, 'verify-all')[2]
        self.assertIn('test_red.Red.test_good', detail)
        self.assertNotIn('test_broken', detail)


class TestsOutcome(unittest.TestCase):
    """verify.tests_outcome: a module that cannot load is "not run" only when nothing else in the run failed."""
    LOAD_ERROR = ('ERROR: test_broken (unittest.loader._FailedTest.test_broken)\n'
                  '-----\nImportError: Failed to import test module: test_broken\n'
                  "ModuleNotFoundError: No module named 'nosuch_xyz'\n\n")
    FAILURE = 'FAIL: test_good (test_red.Red.test_good)\n-----\nAssertionError: 1 != 2\n\n'

    def test_a_load_error_alone_is_not_run(self):
        out, why = verify.tests_outcome(self.LOAD_ERROR + 'Ran 1 test\n\nFAILED (errors=1)\n', 1)
        self.assertEqual(out, 'not run')
        self.assertIn('Failed to import test module: test_broken', why)

    def test_a_load_error_beside_a_failing_test_is_failed(self):
        text = self.LOAD_ERROR + self.FAILURE + 'Ran 2 tests\n\nFAILED (failures=1, errors=1)\n'
        self.assertEqual(verify.tests_outcome(text, 1), ('failed', ''))

    def test_a_pytest_collection_error_beside_a_failing_test_is_failed(self):
        text = ('ERROR tests/test_broken.py - ModuleNotFoundError: No module named x\n'
                'FAILED tests/test_red.py::test_good - assert 1 == 2\n1 failed, 1 error in 0.1s\n')
        self.assertEqual(verify.tests_outcome(text, 1), ('failed', ''))

    def test_no_tests_ran_stays_not_run(self):
        self.assertEqual(verify.tests_outcome('Ran 0 tests in 0.000s\n\nNO TESTS RAN\n', 5)[0], 'not run')


class LaterTick(Base):
    def setUp(self):
        super().setUp()
        self.red = self.red_commit()

    def test_a_later_tick_with_the_tests_green_says_so(self):
        fix = self.commit({'a.txt': 'good\n'}, 'feat: U2 make a.txt good')
        row = self.row(self.check(self.tick_goal({'U1': self.red}, U2=fix)), 'U2')
        self.assertTrue(row['ok'], row)
        ok, _, detail = self.detail(row, 'fail-today')
        self.assertTrue(ok)
        self.assertIn(f"U1's tests pass at {fix[:7]}", detail)

    def test_a_later_tick_with_units_still_open_may_leave_them_red(self):
        part = self.commit({'b.txt': 'half the fix\n'}, 'feat: U2 half the fix')
        row = self.row(self.check(self.tick_goal({'U1': self.red}, U2=part)), 'U2')
        self.assertTrue(row['ok'], row)
        ok, _, detail = self.detail(row, 'fail-today')
        self.assertTrue(ok)
        self.assertIn(f"U1's tests still fail at {part[:7]}", detail)

    def test_the_last_tick_with_the_tests_still_red_is_rejected(self):
        part = self.commit({'b.txt': 'not the fix\n'}, 'feat: U2 not the fix')
        docs = self.commit({'docs.md': '# docs\n'}, 'docs: U3 write the docs')
        before = self.tick_goal({'U1': self.red, 'U2': part}, U3=docs)
        row = self.row(self.check(before), 'U3')
        self.assertFalse(row['ok'], row)
        ok, _, detail = self.detail(row, 'fail-today')
        self.assertFalse(ok)
        self.assertIn(f"U1's tests still fail at {docs[:7]}", detail)
        actions = rules.apply(self.goal, [row], '2026-12-19')
        self.assertEqual([a['unit'] for a in actions], ['U3'])
        text = _fsutil._r(self.goal)
        self.assertIn('- [ ] U3 Write the docs.', text)
        self.assertIn('- [x] U1', text)

    def test_two_ticks_in_one_cycle_reject_only_the_last(self):
        part = self.commit({'b.txt': 'not the fix\n'}, 'feat: U2 not the fix')
        docs = self.commit({'docs.md': '# docs\n'}, 'docs: U3 write the docs')
        res = self.check(self.tick_goal({'U1': self.red}, U2=part, U3=docs))
        self.assertTrue(self.row(res, 'U2')['ok'], res)
        self.assertFalse(self.row(res, 'U3')['ok'], res)

    def test_the_last_tick_with_only_blocked_units_open_names_them(self):
        docs = self.commit({'docs.md': '# docs\n'}, 'docs: U3 write the docs')
        before = self.tick_goal({'U1': self.red}, U3=docs)
        text = _fsutil._r(self.goal).replace(f'  - verify: `{FIX_VERIFY}`\n',
                                             f'  - verify: `{FIX_VERIFY}`\n'
                                             '  - BLOCKED(owner): which word? — since 2026-12-19\n')
        write(self.goal, text)
        row = self.row(self.check(before), 'U3')
        self.assertFalse(row['ok'], row)
        detail = self.detail(row, 'fail-today')[2]
        self.assertIn(f"U1's tests still fail at {docs[:7]}, and no workable unit is left open (U2 is blocked)",
                      detail)
        self.assertNotIn('no unit is left open', detail)

    def test_the_last_tick_with_the_tests_green_passes(self):
        fix = self.commit({'a.txt': 'good\n'}, 'feat: U2 make a.txt good')
        docs = self.commit({'docs.md': '# docs\n'}, 'docs: U3 write the docs')
        row = self.row(self.check(self.tick_goal({'U1': self.red, 'U2': fix}, U3=docs)), 'U3')
        self.assertTrue(row['ok'], row)
        self.assertIn(f"U1's tests pass at {docs[:7]}", self.detail(row, 'fail-today')[2])


class LaterTickCouldNotRun(Base):
    """A later tick where the fail-today tests could not run says so, not "still fail"."""
    def setUp(self):
        super().setUp()
        self.red = self.red_commit()

    def test_units_open_says_could_not_run_and_why(self):
        broke = self.commit({'red_test.py': CANT_RUN['syntax error']}, 'feat: U2 break the test')
        row = self.row(self.check(self.tick_goal({'U1': self.red}, U2=broke)), 'U2')
        ok, _, detail = self.detail(row, 'fail-today')
        self.assertTrue(ok, row)
        self.assertIn(f"U1's tests could not run at {broke[:7]} (", detail)
        self.assertNotIn('still fail', detail)

    def test_the_last_tick_says_could_not_run_and_is_rejected(self):
        part = self.commit({'red_test.py': CANT_RUN['import error']}, 'feat: U2 break the test')
        docs = self.commit({'docs.md': '# docs\n'}, 'docs: U3 write the docs')
        row = self.row(self.check(self.tick_goal({'U1': self.red, 'U2': part}, U3=docs)), 'U3')
        ok, _, detail = self.detail(row, 'fail-today')
        self.assertFalse(ok, row)
        self.assertIn(f"U1's tests could not run at {docs[:7]} (", detail)
        self.assertIn('no unit is left open', detail)
        self.assertNotIn('still fail', detail)

    def test_a_checkout_that_failed_names_its_error(self):
        res = {'ok': False, 'rc': None, 'timeout': False, 'tail': 'could not check out abc1234 in a worktree: bad'}
        self.assertEqual(verify.why_not_run(res), 'could not check out abc1234 in a worktree: bad')
        self.assertEqual(verify.why_not_run({'ok': False, 'rc': 1, 'timeout': False}), 'exit 1, no failing test named')
        self.assertEqual(verify.why_not_run({'timeout': True, 'limit': 30}), 'timed out after 30 s')


class LaterTickVerifyAll(VerifyAllAtTheRedCommit):
    """While units are open, a later tick's Verify-all check does not count the fail-today tests still red there."""
    test_its_own_red_tests_are_no_new_failure = test_another_new_failure_still_fails_verify_all = None

    def test_still_red_at_a_later_tick_is_no_new_failure_of_its_verify_all(self):
        red = self.commit({'t/test_red.py': RED}, 'test: U1 regression test for a.txt')
        part = self.commit({'b.txt': 'half the fix\n'}, 'feat: U2 half the fix')
        write(self.goal, goal_text({'U1': red}, u1_verify=self.U1_VERIFY))
        before = rules.ticked(self.goal)
        write(self.goal, goal_text({'U1': red, 'U2': part}, u1_verify=self.U1_VERIFY))
        res = rules.check_cycle(self.goal, self.repo, before, since=self.start, baseline=self.CLEAN)
        row = self.row(res, 'U2')
        self.assertTrue(row['ok'], row)
        ok, _, detail = self.detail(row, 'verify-all')
        self.assertTrue(ok, detail)
        self.assertIn(f"Verify-all at {part[:7]} fails only in U1's (fail today) tests: ", detail)


class TwoFailTodayUnits(VerifyAllAtTheRedCommit):
    """Two (fail today) units: the Verify-all wording names only the units whose tests are still red at the tick."""
    test_its_own_red_tests_are_no_new_failure = test_another_new_failure_still_fails_verify_all = None
    RED_B = RED.replace('a.txt', 'b.txt').replace('class Red', 'class RedB')

    def write_goal(self, ticks):
        def box(uid, title, cmd=None):
            sha = ticks.get(uid)
            line = f'- [x] {uid} {title} done: {sha}' if sha else f'- [ ] {uid} {title}'
            return line + (f'\n  - verify: `{cmd}`' if cmd else '')
        write(self.goal, f'# g\n\nVerify-all: `{VERIFY_ALL}`\n\n## Units\n\n' + '\n'.join([
            box('U1', 'Regression tests (fail today): a.txt says good.',
                f"{PY} -m unittest discover -s t -p 'test_red_a.py'"),
            box('U2', 'Regression tests (fail today): b.txt says good.',
                f"{PY} -m unittest discover -s t -p 'test_red_b.py'"),
            box('U3', 'Make a.txt good.', FIX_VERIFY), box('U4', 'Make b.txt good.', FIX_VERIFY)]) + '\n')

    def cycle(self, before, now):
        self.write_goal(before)
        was = rules.ticked(self.goal)
        self.write_goal({**before, **now})
        return rules.check_cycle(self.goal, self.repo, was, since=self.start, baseline=self.CLEAN)

    def test_a_unit_whose_tests_pass_now_is_not_named(self):
        a = self.commit({'t/test_red_a.py': RED}, 'test: U1 regression test for a.txt')
        b = self.commit({'t/test_red_b.py': self.RED_B, 'b.txt': 'bad\n'}, 'test: U2 regression test for b.txt')
        fix = self.commit({'a.txt': 'good\n'}, 'fix: U3 a.txt says good')
        row = self.row(self.cycle({'U1': a, 'U2': b}, {'U3': fix}), 'U3')
        self.assertTrue(row['ok'], row)
        ok, _, detail = self.detail(row, 'verify-all')
        self.assertTrue(ok, detail)
        self.assertIn(f"Verify-all at {fix[:7]} fails only in U2's (fail today) tests: ", detail)
        self.assertIn('test_red_b.RedB.test_good', detail)

    def test_the_unit_ticked_at_its_own_red_commit_is_named_too(self):
        a = self.commit({'t/test_red_a.py': RED}, 'test: U1 regression test for a.txt')
        b = self.commit({'t/test_red_b.py': self.RED_B, 'b.txt': 'bad\n'}, 'test: U2 regression test for b.txt')
        row = self.row(self.cycle({'U1': a}, {'U2': b}), 'U2')
        self.assertTrue(row['ok'], row)
        ok, _, detail = self.detail(row, 'verify-all')
        self.assertTrue(ok, detail)
        self.assertIn(f"Verify-all at {b[:7]} fails only in U1, U2's (fail today) tests: ", detail)


class OneRedFileForTwoFixes(Base):
    """U1 (fail today) adds one test file holding the tests of both fixes (U2 fixes pkg/a.py, U3 pkg/b.py) and is
    ticked at its own commit. U2's tick, with U3's half of that file still red, passes: its Verify-all check, whole
    suite or picked modules, calls the rest only U1's red tests. U3's tick, the last one, finds U1 green."""
    U1_VERIFY = f"{PY} -m unittest discover -s t -p 'test_red.py'"
    U1_LOG = False  # U1's tick keeps no gate log: no last check for U7's tests rule to read
    RED_AB = ('import unittest\nfrom pkg import a, b\n\nclass Red(unittest.TestCase):\n'
              '    def test_a(self):\n        self.assertEqual(a.word(), "good")\n\n'
              '    def test_b(self):\n        self.assertEqual(b.word(), "good")\n')

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {'HOME': self.repo, 'NIGHTLANE_CONFIG': os.path.join(self.repo, 'c.toml')})
        env.start()
        self.addCleanup(env.stop)
        for k in ('NIGHTLANE_LANE_CHECKS', 'NIGHTLANE_LANE_FULL_CHECKS_EVERY'):
            os.environ.pop(k, None)
        self.log = os.path.join(tempfile.mkdtemp(prefix='nl-fail-today-state-'), 'lane.gate.log')
        self.addCleanup(shutil.rmtree, os.path.dirname(self.log), True)
        self.start = self.commit({'pkg/__init__.py': '', 'pkg/a.py': 'def word():\n    return "bad"\n',
                                  'pkg/b.py': 'def word():\n    return "bad"\n'}, 'start: pkg')
        self.red = self.commit({'t/test_red.py': self.RED_AB}, 'test: U1 regression tests for a and b')
        self.ticks = {}
        self.assertTrue(self.row(self.cycle('U1', self.red, self.U1_LOG), 'U1')['ok'])

    def commit(self, files, msg):  # only these files: the goal file stays out of the unit's commit, as in a lane
        for rel, text in files.items():
            write(os.path.join(self.repo, rel), text)
        git(self.repo, 'add', *files)
        git(self.repo, 'commit', '-q', '-m', msg)
        return git(self.repo, 'rev-parse', 'HEAD')

    def write_goal(self, ticks):
        def box(uid, title, cmd):
            sha = ticks.get(uid)
            line = f'- [x] {uid} {title} done: {sha}' if sha else f'- [ ] {uid} {title}'
            return f'{line}\n  - verify: `{cmd}`'
        write(self.goal, f'# g\n\nVerify-all: `{VERIFY_ALL}`\n\n## Units\n\n' + '\n'.join([
            box('U1', 'Regression tests (fail today): a and b say good.', self.U1_VERIFY),
            box('U2', 'Make a say good.', FIX_VERIFY), box('U3', 'Make b say good.', FIX_VERIFY)]) + '\n')

    def cycle(self, uid, sha, log=False):
        self.write_goal(self.ticks)
        was = rules.ticked(self.goal)
        self.ticks[uid] = sha
        self.write_goal(self.ticks)
        return rules.check_cycle(self.goal, self.repo, was, since=self.start,
                                 baseline=VerifyAllAtTheRedCommit.CLEAN, log_path=self.log if log else None)

    def fix_u2(self, log):
        fix = self.commit({'pkg/a.py': 'def word():\n    return "good"\n'},
                          'fix: U2 a says good\n\nno-test: U1\'s test_red.Red.test_a covers it')
        row = self.row(self.cycle('U2', fix, log), 'U2')
        self.assertTrue(row['ok'], row)
        ok, _, detail = self.detail(row, 'fail-today')
        self.assertTrue(ok, detail)
        self.assertIn(f"U1's tests still fail at {fix[:7]}", detail)
        ok, _, detail = self.detail(row, 'verify-all')
        self.assertTrue(ok, detail)
        self.assertIn(f"at {fix[:7]} fails only in U1's (fail today) tests: ", detail)
        self.assertIn('test_red.Red.test_b', detail)
        self.assertNotIn('test_red.Red.test_a', detail)
        return detail

    def fix_u3_last(self):
        fix = self.commit({'pkg/b.py': 'def word():\n    return "good"\n'},
                          'fix: U3 b says good\n\nno-test: U1\'s test_red.Red.test_b covers it')
        row = self.row(self.cycle('U3', fix, log=True), 'U3')
        self.assertTrue(row['ok'], row)
        self.assertEqual(self.detail(row, 'fail-today')[2], f"U1's tests pass at {fix[:7]}")
        ok, _, detail = self.detail(row, 'verify-all')
        self.assertTrue(ok, detail)
        self.assertIn(f'Verify-all (full) passes at {fix[:7]}', detail)

    def test_the_whole_suite_at_u2_calls_the_rest_u1s_red_tests_then_u3_is_green(self):
        self.assertTrue(self.fix_u2(log=False).startswith('Verify-all at '))
        self.fix_u3_last()

    def test_picked_modules_at_u2_call_the_rest_u1s_red_tests_then_u3_is_green(self):
        self.assertTrue(self.fix_u2(log=True).startswith('Verify-all (picked 1 module) at '))
        self.fix_u3_last()



class FixOfATestRedInTheLastCheck(OneRedFileForTwoFixes):
    """U7: the `tests` rule takes a code-only fix with no test and no `no-test:` line when a test that failed in the
    lane's last gate Verify-all check (its gate log) passes at the fix. A code change that turns nothing green
    still needs a test or `no-test:`, as does any code-only fix when there is no last check to read."""
    U1_LOG = True
    test_the_whole_suite_at_u2_calls_the_rest_u1s_red_tests_then_u3_is_green = None
    test_picked_modules_at_u2_call_the_rest_u1s_red_tests_then_u3_is_green = None

    def tick_row(self, uid, files, msg, log=True):
        sha = self.commit(files, msg)
        row = self.row(self.cycle(uid, sha, log), uid)
        return sha, row, self.detail(row, 'tests')

    def test_fixes_named_from_the_last_check_then_the_next_fix_from_the_check_after(self):
        fix_a, row, tests = self.tick_row('U2', {'pkg/a.py': 'def word():\n    return "good"\n'},
                                           'fix: U2 a says good')
        self.assertEqual(tests, (True, 'tests', f'fixes test_red.Red.test_a, red in the last check at {self.red[:7]}'))
        self.assertTrue(row['ok'], row)
        # the last check is now U2's (test_b still red there): U3's fix names it
        fix_b, row, tests = self.tick_row('U3', {'pkg/b.py': 'def word():\n    return "good"\n'},
                                           'fix: U3 b says good')
        self.assertEqual(tests, (True, 'tests', f'fixes test_red.Red.test_b, red in the last check at {fix_a[:7]}'))
        self.assertTrue(row['ok'], row)

    def test_a_code_change_that_turns_nothing_green_still_needs_a_test(self):
        sha, row, tests = self.tick_row('U2', {'pkg/a.py': 'def word():\n    return "bad" + ""\n'},
                                         'fix: U2 a, still bad')
        self.assertFalse(tests[0], tests)
        self.assertIn(f'commit {sha[:7]} changes code (pkg/a.py) but adds or changes no test', tests[2])
        self.assertFalse(row['ok'], row)

    def test_no_last_check_to_read_still_needs_a_test(self):
        _, row, tests = self.tick_row('U2', {'pkg/a.py': 'def word():\n    return "good"\n'},
                                       'fix: U2 a says good', log=False)
        self.assertFalse(tests[0], tests)
        self.assertIn('but adds or changes no test', tests[2])

    def test_a_test_red_in_the_last_check_is_run_alone_at_the_fix(self):
        self.assertEqual(rules.last_red(self.log), (self.red, ['test_red.Red.test_a', 'test_red.Red.test_b']))
        self.assertEqual(rules.red_cmd(VERIFY_ALL, 'test_red.Red.test_a'), VERIFY_ALL + " -k '*test_red.Red.test_a'")
        self.assertEqual(rules.red_cmd('pytest -q tests', 'tests/test_x.py::A::test_y'),
                         'pytest -q tests/test_x.py::A::test_y')
        self.assertIsNone(rules.red_cmd('make test', 'test_red.Red.test_a'))
        self.assertEqual(rules.last_red(os.path.join(self.repo, 'no-such.gate.log')), (None, []))

    def rerun_log(self, second):
        """Rewrite the gate log as a check that ran twice (a rerun): U1's red run first, then `second`."""
        with open(self.log, encoding='utf-8') as f:
            first = f.read().split('result: exit 1\n\n', 1)[1]
        self.assertTrue(rules._gate_log(self.log, VERIFY_ALL, self.red, [(1, first), second]))

    def test_after_a_rerun_only_the_run_that_stood_counts(self):
        # R8: test_a failed in run 1 only (a flaky test): the rerun passed, so it was never red in the last check
        self.rerun_log((0, 'Ran 2 tests in 0.01s\n\nOK\n'))
        self.assertEqual(rules.last_red(self.log), (self.red, []))
        sha, row, tests = self.tick_row('U2', {'pkg/a.py': 'def word():\n    return "good"\n'},
                                         'fix: U2 a says good')
        self.assertFalse(tests[0], tests)
        self.assertIn(f'commit {sha[:7]} changes code (pkg/a.py) but adds or changes no test', tests[2])

    def test_after_a_rerun_that_still_failed_its_ids_count(self):
        with open(self.log, encoding='utf-8') as f:
            again = f.read().split('result: exit 1\n\n', 1)[1]
        self.rerun_log((1, again))
        self.assertEqual(rules.last_red(self.log), (self.red, ['test_red.Red.test_a', 'test_red.Red.test_b']))

class TickedLast(Base):
    """A fail-today unit ticked last, at its own commit after the fix: its tests must pass at HEAD."""
    def tick_u1_last(self, fixed):
        red = self.red_commit()
        later = self.commit({'a.txt': 'good\n' if fixed else 'bad\n', 'b.txt': 'x\n'}, 'feat: U2 the fix')
        docs = self.commit({'docs.md': '# docs\n'}, 'docs: U3 write the docs')
        row = self.row(self.check(self.tick_goal({'U2': later, 'U3': docs}, U1=red)), 'U1')
        return docs, row

    def test_green_at_head_passes(self):
        head, row = self.tick_u1_last(True)
        self.assertTrue(row['ok'], row)
        self.assertIn(f"U1's tests pass at {head[:7]}", self.detail(row, 'fail-today')[2])

    def test_still_red_at_head_is_rejected(self):
        head, row = self.tick_u1_last(False)
        self.assertFalse(row['ok'], row)
        ok, _, detail = self.detail(row, 'fail-today')
        self.assertFalse(ok)
        self.assertIn(f"U1's tests still fail at {head[:7]}", detail)


class LastTickAtAnEarlierCommit(Base):
    """The last tick names a commit that does not come after the fail-today unit's red commit (an `already done`
    sha, say): the fail-today unit's verify runs at the repo's HEAD instead of being skipped."""
    def tick_u3_last(self, fixed):
        docs = self.commit({'docs.md': '# docs\n'}, 'docs: U3 write the docs')
        red = self.red_commit()
        fix = self.commit({'a.txt': 'good\n' if fixed else 'bad\n', 'b.txt': 'x\n'}, 'feat: U2 the fix')
        row = self.row(self.check(self.tick_goal({'U1': red, 'U2': fix}, U3=docs)), 'U3')
        return fix, row

    def test_green_at_head_passes_and_says_so(self):
        head, row = self.tick_u3_last(True)
        self.assertTrue(row['ok'], row)
        self.assertIn(f"U1's tests pass at {head[:7]}", self.detail(row, 'fail-today')[2])

    def test_still_red_at_head_is_rejected(self):
        head, row = self.tick_u3_last(False)
        self.assertFalse(row['ok'], row)
        ok, _, detail = self.detail(row, 'fail-today')
        self.assertFalse(ok)
        self.assertIn(f"U1's tests still fail at {head[:7]}", detail)
        self.assertIn('no unit is left open', detail)

    def test_red_commit_at_head_is_rejected(self):
        part = self.commit({'b.txt': 'not the fix\n'}, 'feat: U2 not the fix')
        docs = self.commit({'docs.md': '# docs\n'}, 'docs: U3 write the docs')
        red = self.red_commit()
        row = self.row(self.check(self.tick_goal({'U1': red, 'U2': part}, U3=docs)), 'U3')
        self.assertFalse(row['ok'], row)
        ok, _, detail = self.detail(row, 'fail-today')
        self.assertFalse(ok)
        self.assertIn(f"U1's tests fail at its own commit {red[:7]}, the repo's HEAD", detail)


class TickedLastAtHead(VerifyAllAtTheRedCommit):
    """A fail-today unit ticked last, at its own commit, which is HEAD: no later commit can show its tests green, so
    the tick is rejected (unticked) and the red tests are no allowance for that last tick's Verify-all check."""
    test_its_own_red_tests_are_no_new_failure = test_another_new_failure_still_fails_verify_all = None

    def tick_u1_last_at_head(self, baseline=None):
        part = self.commit({'b.txt': 'not the fix\n'}, 'feat: U2 not the fix')
        docs = self.commit({'docs.md': '# docs\n'}, 'docs: U3 write the docs')
        red = self.commit({'t/test_red.py': RED}, 'test: U1 regression test for a.txt')
        write(self.goal, goal_text({'U2': part, 'U3': docs}, u1_verify=self.U1_VERIFY))
        before = rules.ticked(self.goal)
        write(self.goal, goal_text({'U1': red, 'U2': part, 'U3': docs}, u1_verify=self.U1_VERIFY))
        res = rules.check_cycle(self.goal, self.repo, before, since=self.start, baseline=baseline)
        return red, self.row(res, 'U1')

    def test_ticked_last_at_head_is_rejected(self):
        red, row = self.tick_u1_last_at_head()
        self.assertFalse(row['ok'], row)
        self.assertTrue(self.detail(row, 'verify')[0], row)  # red at its own commit, as the unit says
        ok, _, detail = self.detail(row, 'fail-today')
        self.assertFalse(ok)
        self.assertIn(f"U1 is ticked last at its own commit {red[:7]}", detail)
        self.assertIn('no unit is left open', detail)
        actions = rules.apply(self.goal, [row], '2026-12-19')
        self.assertEqual([a['unit'] for a in actions], ['U1'])
        self.assertIn('- [ ] U1 ', _fsutil._r(self.goal))

    def test_its_red_tests_are_no_allowance_on_the_last_tick(self):
        red, row = self.tick_u1_last_at_head(self.CLEAN)
        ok, _, detail = self.detail(row, 'verify-all')
        self.assertFalse(ok, detail)
        self.assertNotIn('fails only in', detail)
        self.assertIn('test_red.Red.test_good', detail)


class VerifyReadsItTheSameWay(Base):
    def audit_row(self, uid='U1'):
        res = verify.audit(self.goal, self.repo, run_verify_cmds=True, at_commit=True)
        rows = [r for r in res['units'] if r['id'] == uid]
        self.assertEqual(len(rows), 1, res)
        row = rows[0]
        return row, ' '.join(str(row.get(k) or '') for k in ('reason', 'note'))

    def test_red_at_its_commit_and_green_later_is_verified(self):
        red = self.red_commit()
        fix = self.commit({'a.txt': 'good\n'}, 'feat: U2 make a.txt good')
        write(self.goal, goal_text({'U1': red, 'U2': fix}))
        row, words = self.audit_row()
        self.assertEqual(row['status'], 'VERIFIED', row)
        self.assertIn(f'red at {red[:7]}', words)
        self.assertIn(f'green at {fix[:7]}', words)

    def test_red_at_its_commit_and_still_red_is_claimed(self):
        red = self.red_commit()
        head = self.commit({'b.txt': 'not the fix\n'}, 'feat: U2 not the fix')
        write(self.goal, goal_text({'U1': red}))
        row, words = self.audit_row()
        self.assertEqual(row['status'], 'CLAIMED', row)
        self.assertIn(f'red at {red[:7]}', words)
        self.assertIn(head[:7], words)

    def test_green_at_its_own_commit_is_claimed(self):
        sha = self.red_commit(GREEN_ALREADY)
        write(self.goal, goal_text({'U1': sha}))
        row, words = self.audit_row()
        self.assertEqual(row['status'], 'CLAIMED', row)
        self.assertIn('before any fix', words)

    def checkout_fails_at(self, bad):
        """run_verify_at as it answers when `git worktree add` fails at `bad` (no exit code), real elsewhere."""
        real = verify.run_verify_at

        def fake(cmd, repo, sha, timeout, sub=None):
            if sha.startswith(bad):
                return {'cmd': cmd, 'ok': False, 'rc': None, 'timeout': False, 'at': sha[:12],
                        'tail': f'could not check out {sha[:7]} in a worktree: fatal: disk full'}
            return real(cmd, repo, sha, timeout, sub)
        return mock.patch.object(verify, 'run_verify_at', fake)

    def test_a_checkout_that_failed_at_its_commit_names_the_error_not_exit_none(self):
        red = self.red_commit()
        write(self.goal, goal_text({'U1': red}))
        with self.checkout_fails_at(red):
            row, words = self.audit_row()
        self.assertEqual(row['status'], 'CLAIMED', row)
        self.assertIn(f'could not run at {red[:7]} (could not check out {red[:7]} in a worktree: fatal: disk full)',
                      words)
        self.assertNotIn('exit None', words)

    def test_a_checkout_that_failed_at_head_says_could_not_run_not_still_red(self):
        red = self.red_commit()
        head = self.commit({'a.txt': 'good\n'}, 'feat: U2 make a.txt good')
        write(self.goal, goal_text({'U1': red, 'U2': head}))
        with self.checkout_fails_at(head):
            row, words = self.audit_row()
        self.assertEqual(row['status'], 'CLAIMED', row)
        self.assertIn(f'red at {red[:7]}', words)
        self.assertIn(f'could not run at {head[:7]} (could not check out', words)
        self.assertNotIn('still red', words)
        self.assertNotIn('exit None', words)


class TheRulesLineSaysRed(VerifyAllAtTheRedCommit):
    """The lane log's `rules` line, which `nightlane status` and the morning report print per unit, says a
    fail-today unit's verify was red at its commit (not `verify ok`), whether a later check found it green or still
    red, and that a Verify-all check only passed by its red tests; the report still counts that as Verify-all ok."""
    test_its_own_red_tests_are_no_new_failure = test_another_new_failure_still_fails_verify_all = None

    def test_the_red_tick_reads_red(self):
        sha, row = self.tick({'t/test_red.py': RED})
        line = rules.event_text(row)
        self.assertTrue(line.startswith('U1 passed — '), line)
        self.assertIn('verify red (fail today)', line)
        self.assertIn('verify-all ok (only fail-today tests red)', line)
        self.assertNotIn('verify ok', line)
        from nightlane import report
        self.assertEqual(report.verify_all_tests([line]), ('tests_rules', {'n': 1}))

    def test_a_later_tick_says_green_or_still_red(self):
        red = self.red_commit()
        part = self.commit({'b.txt': 'half the fix\n'}, 'feat: U2 half the fix')
        line = rules.event_text(self.row(rules.check_cycle(
            self.goal, self.repo, self.tick_goal({'U1': red}, U2=part), since=self.start), 'U2'))
        self.assertIn('fail-today still red', line)
        self.assertNotIn('fail-today ok', line)
        fix = self.commit({'a.txt': 'good\n'}, 'feat: U3 make a.txt good')
        line = rules.event_text(self.row(rules.check_cycle(
            self.goal, self.repo, self.tick_goal({'U1': red, 'U2': part}, U3=fix), since=self.start), 'U3'))
        self.assertIn('fail-today green', line)
        self.assertNotIn('fail-today ok', line)


class TheRuleIsWritten(unittest.TestCase):
    """The base prompt and the goal templates name the allowance in one line, with a marker the gate reads."""

    def test_plan_and_templates_carry_one_line(self):
        from nightlane import plan
        r = plan.FAIL_TODAY
        self.assertNotIn('\n', r)
        self.assertTrue(verify.fail_today({'title': 'Regression tests ' + r[r.index('('):r.index(')') + 1]}),
                        'the rule quotes a marker the tick checks read')
        md = plan.render('add a login page', 'make test', branch='nightlane/x', repo_name='app')
        rows = md.splitlines()
        self.assertEqual(rows.index('- ' + r), rows.index(next(x for x in rows if x.startswith('- Tick a unit'))) + 1)
        self.assertEqual(plan.validate(md), [])
        for rel in ('nightlane/templates/goal-template.md', 'examples/goal-template.md'):
            with open(os.path.join(HERE, '..', rel)) as f:
                self.assertEqual(f.read().count('- ' + r + '\n'), 1, rel)

    def test_how_it_works_says_green_by_the_last_tick(self):
        # R7: a fail-today unit may stay red while units are open (check_fail_today); only the last tick needs it green.
        with open(os.path.join(HERE, '..', 'docs', 'how-it-works.md')) as f:
            row = next(l for l in f.read().splitlines() if '`(fail today)`' in l)
        self.assertIn('pass by the time the last unit is ticked', row)
        self.assertNotIn('pass once a later unit is ticked', row)


class TheCodeKeepsTheFileStyle(unittest.TestCase):
    """R12: the modules this lane changed keep PEP 8's two blank lines around top-level code (E302, E303)."""

    def test_two_blank_lines_before_each_top_level_def_and_never_three(self):
        bad = []
        for rel in ('nightlane/rules.py', 'nightlane/verify.py'):
            with open(os.path.join(HERE, '..', rel)) as f:
                rows = f.read().split('\n')
            for i, row in enumerate(rows):
                if i >= 3 and rows[i - 1] == rows[i - 2] == rows[i - 3] == '' and row:
                    bad.append(f'{rel}:{i + 1} three blank lines before it')
                if row.startswith(('def ', 'class ', '@')) and i > 2 and not rows[i - 1].startswith('@'):
                    above = i - 1  # as pycodestyle counts: the blank lines above a comment block count for the def
                    while above > 0 and (rows[above] == '' or rows[above].startswith('#')):
                        above -= 1
                    if sum(1 for r in rows[above + 1:i] if r == '') < 2:
                        bad.append(f'{rel}:{i + 1} not two blank lines before {row[:40]}')
        self.assertEqual(bad, [])

    def test_the_fail_today_wording_stays_under_120(self):
        with open(os.path.join(HERE, '..', 'nightlane', 'rules.py')) as f:
            long_ = [n for n, row in enumerate(f, 1) if len(row.rstrip('\n')) > 120 and 'fail today' in row]
        self.assertEqual(long_, [])


if __name__ == '__main__':
    unittest.main()
