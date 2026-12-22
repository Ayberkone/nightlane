"""A check that can't run is not a failed check. On 1 Dec ESLint could not load its own config in a checkout
(`Error [ERR_MODULE_NOT_FOUND] … at ModuleLoader.resolve`), nightlane called that "eslint fails on <the new test
file>", rejected the unit twice and the lane ended. A linter that could not run is now `lint: skipped (eslint could
not run: <one line>)`; a linter that reports a problem in a changed file is still a rejection. A verify / Verify-all
command that can't run is not held against the tick when the base commit can't run it the same way."""
import os
import stat
import subprocess
import sys
import tempfile
import shutil
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
from nightlane import rules  # noqa: E402
from test_gate_tick_check import Base, CLEAN, VERIFY_ALL, goal_text, write  # noqa: E402
from test_gate_best_practice import Practice, TEST_TWO  # noqa: E402

# A stand-in eslint. With a config that imports a package node_modules does not have, it fails the way ESLint 9 did
# on the real run (exit 2, the loader's stack); otherwise it reports files containing BAD (exit 1), as eslint does.
FAKE_ESLINT = r'''#!{py}
import os, sys
cfg = open('eslint.config.mjs').read() if os.path.isfile('eslint.config.mjs') else ''
if 'missing-pkg' in cfg:
    sys.stderr.write("\nOops! Something went wrong! :(\n\nESLint: 9.30.1\n\n"
        "Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'missing-pkg' imported from " + os.getcwd() +
        "/eslint.config.mjs\n    at packageResolve (node:internal/modules/esm/resolve:873:9)\n"
        "    at moduleResolve (node:internal/modules/esm/resolve:946:18)\n"
        "    at ModuleLoader.resolve (node:internal/modules/esm/loader:708:38)\n")
    sys.exit(2)
bad = [p for p in sys.argv[1:] if os.path.isfile(p) and 'BAD' in open(p).read()]
for p in bad:
    print(os.path.abspath(p) + "\n  1:1  error  'BAD' is not defined  no-undef\n")
if bad:
    print("✖ %d problem (1 error, 0 warnings)" % len(bad))
sys.exit(1 if bad else 0)
'''
GOOD_CFG = 'export default [];\n'
BROKEN_CFG = "import js from 'missing-pkg';\nexport default [js.configs.recommended];\n"


class Eslint(Practice):
    def setUp(self):
        super().setUp()
        self.bin = tempfile.mkdtemp(prefix='nl-u6-bin-')
        self.addCleanup(shutil.rmtree, self.bin, True)
        exe = os.path.join(self.bin, 'eslint')
        write(exe, FAKE_ESLINT.replace('{py}', sys.executable))
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        p = mock.patch.dict(os.environ, {'PATH': self.bin + os.pathsep + os.environ.get('PATH', '')})
        p.start()
        self.addCleanup(p.stop)

    def configure(self, cfg, extra=None):
        files = {'eslint.config.mjs': cfg}
        files.update(extra or {})
        self.commit(files, 'chore: eslint')
        self.start = rules.verify._git(self.repo, 'rev-parse', 'HEAD')

    def test_a_config_that_cannot_load_skips_a_new_file(self):
        # the real run: a new test file, ESLint can't load its config → skipped, not "eslint fails on <file>"
        self.configure(BROKEN_CFG)
        ok, detail = self.rule('lint', {'src/slug.test.ts': 'expect(1).toBe(1)\n', 't/test_app.py': TEST_TWO})
        self.assertTrue(ok, detail)
        self.assertTrue(detail.startswith('skipped (eslint could not run: '), detail)
        self.assertIn("Cannot find package 'missing-pkg'", detail)
        self.assertNotIn('fails on', detail)

    def test_a_config_that_cannot_load_skips_a_changed_file(self):
        self.configure(BROKEN_CFG, {'src/slug.ts': 'export const a = 1;\n'})
        ok, detail = self.rule('lint', {'src/slug.ts': 'export const a = 2;\n', 't/test_app.py': TEST_TWO})
        self.assertTrue(ok, detail)
        self.assertIn('eslint could not run', detail)
        self.assertEqual(len(rules.verify._git(self.repo, 'worktree', 'list').splitlines()), 1)

    def test_a_problem_in_a_changed_file_is_still_rejected(self):
        self.configure(GOOD_CFG)
        ok, detail = self.rule('lint', {'src/slug.ts': 'BAD\n', 't/test_app.py': TEST_TWO})
        self.assertFalse(ok)
        self.assertIn('eslint fails on src/slug.ts', detail)
        self.assertRegex(detail, r'at [0-9a-f]{7}: \S')  # a reason that says something, never empty
        self.assertNotIn('could not run', detail)

    def test_a_commit_that_breaks_the_config_is_rejected(self):
        # the tool ran before this commit and not after it: the commit broke it
        self.configure(GOOD_CFG, {'src/slug.ts': 'export const a = 1;\n'})
        ok, detail = self.rule('lint', {'eslint.config.mjs': BROKEN_CFG, 'src/slug.ts': 'export const a = 2;\n',
                                        't/test_app.py': TEST_TWO})
        self.assertFalse(ok, detail)
        self.assertIn('eslint could not run after this commit', detail)
        self.assertIn('missing-pkg', detail)

    def test_the_unit_is_not_rejected_and_the_event_says_skipped(self):
        self.configure(BROKEN_CFG)
        self.tick(self.commit({'a.txt': 'good\n', 'src/slug.test.ts': 'x\n', 't/test_app.py': TEST_TWO}))
        res = self.check()
        self.assertTrue(res[0]['ok'], res)
        self.assertEqual(rules.apply(self.goal, res, '2026-12-01'), [])
        self.assertIn('lint ok', rules.event_text(res[0]))


class CantRun(unittest.TestCase):
    def test_reasons(self):
        self.assertEqual(rules.cant_run('sh: 1: eslint: not found', 127), 'sh: 1: eslint: not found')
        self.assertEqual(rules.cant_run('zsh: command not found: jest', 1), 'zsh: command not found: jest')
        self.assertIn('Cannot find module', rules.cant_run("Error: Cannot find module 'x'\n  at y", 1))
        self.assertIn('No module named pytest', rules.cant_run('/usr/bin/python3: No module named pytest', 1))
        self.assertEqual(rules.cant_run('', 127), 'exit 127 (command not found)')
        self.assertEqual(rules.cant_run('Oops! Something went wrong! :(', 2), 'Oops! Something went wrong! :(')

    def test_findings_are_not_reasons(self):
        self.assertEqual(rules.cant_run("src/a.ts\n  1:1  error  'x' is not defined  no-undef", 1), '')
        self.assertEqual(rules.cant_run('FAILED (failures=1)', 1), '')
        self.assertEqual(rules.cant_run('', 1), '')
        self.assertEqual(rules.cant_run('', 0), '')


MISSING = 'nl-u6-no-such-tool-xyz'


class Verify(Base):
    def goal_with(self, verify, sha=None):
        text = goal_text(sha).replace(goal_text(sha).split('  - verify: ')[1].split('\n')[0], f'`{verify}`')
        write(self.goal, text)

    def test_a_verify_that_cannot_run_here_or_on_the_base_is_skipped(self):
        sha = self.commit({'a.txt': 'good\n'})
        self.goal_with(MISSING + ' --check', sha)
        res = self.check()
        hit = [c for c in res[0]['checks'] if c[1] == 'verify'][0]
        self.assertTrue(hit[0], hit)
        self.assertTrue(hit[2].startswith('skipped ('), hit)
        self.assertIn('could not run', hit[2])
        self.assertIn('the same at the base commit', hit[2])
        self.assertTrue(res[0]['ok'], res)

    def test_a_verify_that_ran_on_the_base_and_cannot_run_now_fails(self):
        # the commit deleted the script the verify runs
        write(os.path.join(self.repo, 'check.sh'), 'exit 0\n')
        os.chmod(os.path.join(self.repo, 'check.sh'), 0o755)
        self.start = self.commit({'check.sh': 'exit 0\n'}, 'chore: check')
        os.remove(os.path.join(self.repo, 'check.sh'))
        sha = self.commit({'a.txt': 'good\n'})
        self.goal_with('./check.sh', sha)
        res = self.check()
        hit = [c for c in res[0]['checks'] if c[1] == 'verify'][0]
        self.assertFalse(hit[0], hit)
        self.assertIn('fails at', hit[2])

    def test_a_red_verify_still_fails(self):
        sha = self.commit({'a.txt': 'still bad\n'})
        self.tick(sha)
        hit = [c for c in self.check()[0]['checks'] if c[1] == 'verify'][0]
        self.assertFalse(hit[0], hit)


class VerifyAll(Base):
    def run_all(self, base):
        sha = self.commit({'a.txt': 'good\n'})
        return rules.check_verify_all(self.repo, MISSING + ' run', sha, base, timeout=_fsutil.scaled(60))

    def test_cannot_run_here_and_on_the_base_is_skipped(self):
        # the base run's own words, from this machine's /bin/sh (dash: `/bin/sh: 1: x: not found`; bash and zsh:
        # `…: x: command not found`): the base and this run go through the same shell
        r = subprocess.run(f'{MISSING} run', shell=True, capture_output=True, text=True)
        base = {'status': 'done', 'exit': r.returncode, 'failed': [], 'tail': r.stderr.strip().splitlines()}
        ok, rule, detail = self.run_all(base)
        self.assertTrue(ok, detail)
        self.assertTrue(detail.startswith('skipped (Verify-all could not run'), detail)

    def test_cannot_run_now_but_it_passed_before_fails(self):
        ok, rule, detail = self.run_all(CLEAN)
        self.assertFalse(ok, detail)
        self.assertIn('could not run', detail)
        self.assertIn('passed before the lane started', detail)

    def test_a_new_failure_is_still_a_failure(self):
        write(os.path.join(self.repo, 't', 'test_b.py'), 'import unittest\n\nclass B(unittest.TestCase):\n'
              '    def test_b(self):\n        self.assertEqual(1, 2)\n')
        sha = self.commit({'a.txt': 'good\n'})
        ok, rule, detail = rules.check_verify_all(self.repo, VERIFY_ALL, sha, CLEAN, timeout=_fsutil.scaled(60))
        self.assertFalse(ok, detail)
        self.assertIn('new failure', detail)


if __name__ == '__main__':
    unittest.main()
