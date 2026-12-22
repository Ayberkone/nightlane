"""A linter that could not start is a rejection only when the commit changed a tool or
dependency file AND the tool ran before the commit. check_lint used to reject whenever the commit touched such a file
and the changed linted files were all new (nothing to run at the base), which is the 1 Dec case again: a new test
file, ESLint can't load its config, plus a package.json change → "eslint could not run after this commit"."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
from nightlane import rules  # noqa: E402
from test_gate_best_practice import TEST_TWO  # noqa: E402
import test_gate_cannot_run_is_skip as u6  # noqa: E402
from test_gate_cannot_run_is_skip import BROKEN_CFG, GOOD_CFG  # noqa: E402

PKG = '{"name": "app", "version": "1.0.0"}\n'
PKG2 = '{"name": "app", "version": "1.0.0", "devDependencies": {"jest": "^29.0.0"}}\n'


class NewFileAndToolFile(u6.Eslint):
    # the fake eslint and its setUp come from U6; its own tests run there, not again here
    locals().update({n: None for n in dir(u6.Eslint) if n.startswith('test_')})

    def test_broken_before_and_after_with_a_new_file_is_skipped(self):
        # the review's case: the config could not load at the base either; the commit adds a test and a dependency
        self.configure(BROKEN_CFG, {'package.json': PKG})
        ok, detail = self.rule('lint', {'src/slug.test.ts': 'expect(1).toBe(1)\n', 'package.json': PKG2,
                                        't/test_app.py': TEST_TWO})
        self.assertTrue(ok, detail)
        self.assertIn('skipped (eslint could not run: ', detail)
        self.assertNotIn('after this commit', detail)

    def test_a_commit_that_breaks_the_config_and_adds_only_new_files_is_rejected(self):
        # the tool ran at the base on the same new file; the commit's config change stopped it
        self.configure(GOOD_CFG, {'package.json': PKG})
        ok, detail = self.rule('lint', {'eslint.config.mjs': BROKEN_CFG, 'src/slug.test.ts': 'expect(1).toBe(1)\n',
                                        't/test_app.py': TEST_TWO})
        self.assertFalse(ok, detail)
        self.assertIn('eslint could not run after this commit', detail)

    def test_the_base_checkout_is_removed(self):
        self.configure(BROKEN_CFG, {'package.json': PKG})
        self.rule('lint', {'src/slug.test.ts': 'x\n', 'package.json': PKG2, 't/test_app.py': TEST_TWO})
        self.assertEqual(len(rules.verify._git(self.repo, 'worktree', 'list').splitlines()), 1)


if __name__ == '__main__':
    unittest.main()
