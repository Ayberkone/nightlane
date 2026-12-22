"""The best-practice checks on a ticked unit's commit — code changes come with a test (or `no-test:`), no
test is removed, skipped or weakened, the repo's own linters stay clean, no secrets, new dependencies are recorded."""
import os
import stat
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
from test_gate_tick_check import Base, write  # noqa: E402

TEST_TWO = ('import unittest\n\nclass A(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n\n'
            '    def test_two(self):\n        self.assertEqual(1, 1)\n        self.assertTrue(1)\n')
SKIP = '@unittest.' + 'skip("later")\n'      # built here, so this file holds no skip marker itself
AWS = 'AKIA' + 'Q' * 16
PEM = '-----BEGIN RSA ' + 'PRIVATE KEY-----'
# A stand-in linter: fails (and names the file) when a file it is given contains the word BAD.
FAKE_LINT = ('#!{py}\nimport os, sys\n'
             'bad = [p for p in sys.argv[1:] if os.path.isfile(p) and "BAD" in open(p).read()]\n'
             'print("\\n".join(p + ":1:1: E999 bad word" for p in bad))\nsys.exit(1 if bad else 0)\n')


class Practice(Base):
    """A commit on top of the lane start; `rule` returns that check's (ok, detail) from the full tick check."""

    def rule(self, name, files, msg='feat: U1 work'):
        files = dict(files)
        files.setdefault('a.txt', 'good\n')
        self.tick(self.commit(files, msg))
        res = self.check()
        self.assertEqual(len(res), 1, res)
        hit = [(c[0], c[2]) for c in res[0]['checks'] if c[1] == name]
        self.assertEqual(len(hit), 1, res)
        self.assertNotIn('\n', hit[0][1])
        return hit[0]


class Tests(Practice):
    def test_code_with_a_test_passes(self):
        ok, detail = self.rule('tests', {'app.py': 'X = 1\n', 't/test_app.py': TEST_TWO})
        self.assertTrue(ok, detail)

    def test_code_without_a_test_fails(self):
        ok, detail = self.rule('tests', {'app.py': 'X = 1\n'})
        self.assertFalse(ok)
        self.assertIn('changes code (app.py) but adds or changes no test', detail)
        self.assertIn('no-test: <reason>', detail)

    def test_no_test_reason_in_the_commit_message_passes(self):
        ok, detail = self.rule('tests', {'app.py': 'X = 1\n'}, 'feat: U1 rename\n\nno-test: a pure rename\n')
        self.assertTrue(ok)
        self.assertIn('a pure rename', detail)

    def test_docs_only_is_not_a_behaviour_change(self):
        self.assertTrue(self.rule('tests', {'README.md': 'hi\n'})[0])

    def test_test_file_names(self):
        for p in ('tests/x.py', 'pkg/test_x.py', 'x_test.go', 'src/a.test.ts', 'a.spec.js', '__tests__/a.js',
                  'spec/a_spec.rb', 'src/FooTest.java'):
            self.assertTrue(rules.is_test_file(p), p)
        for p in ('app.py', 'src/contest.py', 'latest.js'):
            self.assertFalse(rules.is_test_file(p), p)


class KeptTests(Practice):
    def setUp(self):
        super().setUp()
        self.commit({'t/test_a.py': TEST_TWO}, 'chore: two tests')
        self.start = rules.verify._git(self.repo, 'rev-parse', 'HEAD')

    def test_adding_a_test_passes(self):
        ok, detail = self.rule('kept-tests', {'t/test_a.py': TEST_TWO + '\n    def test_three(self):\n'
                                              '        self.assertTrue(3)\n'})
        self.assertTrue(ok, detail)

    def test_moving_a_test_to_another_file_passes(self):
        one = TEST_TWO.split('\n\n    def test_two')[0] + '\n'
        two = ('import unittest\n\nclass B(unittest.TestCase):\n    def test_two(self):\n'
               '        self.assertEqual(1, 1)\n        self.assertTrue(1)\n')
        self.assertTrue(self.rule('kept-tests', {'t/test_a.py': one, 't/test_b.py': two})[0])

    def test_removing_a_test_fails(self):
        ok, detail = self.rule('kept-tests', {'t/test_a.py': TEST_TWO.split('\n\n    def test_two')[0] + '\n'})
        self.assertFalse(ok)
        self.assertIn('removes 1 test: test_two', detail)

    def test_deleting_a_test_file_fails(self):
        os.remove(os.path.join(self.repo, 't', 'test_a.py'))
        ok, detail = self.rule('kept-tests', {})
        self.assertFalse(ok)
        self.assertIn('removes 2 tests: test_ok, test_two', detail)

    def test_a_new_skip_marker_fails(self):
        ok, detail = self.rule('kept-tests', {'t/test_a.py': TEST_TWO.replace('    def test_two', '    ' + SKIP +
                                                                              '    def test_two')})
        self.assertFalse(ok)
        self.assertIn('adds 1 skip marker to the tests', detail)

    def test_fewer_asserts_fails(self):
        ok, detail = self.rule('kept-tests', {'t/test_a.py': TEST_TWO.replace('        self.assertTrue(1)\n', '')})
        self.assertFalse(ok)
        self.assertIn('fewer asserts (3 before, 2 after)', detail)


class Secrets(Practice):
    def test_clean_lines_pass(self):
        self.assertTrue(self.rule('secrets', {'conf.txt': 'key = os.environ["KEY"]\n'})[0])

    def test_a_token_fails_without_showing_it(self):
        ok, detail = self.rule('secrets', {'conf.txt': 'one\n', 'deploy.sh.txt': f'x\nexport KEY={AWS}\n'})
        self.assertFalse(ok)
        self.assertIn('an AWS access key in deploy.sh.txt:2', detail)
        self.assertNotIn(AWS, detail)

    def test_a_private_key_fails(self):
        ok, detail = self.rule('secrets', {'id_rsa': PEM + '\nabc\n'})
        self.assertFalse(ok)
        self.assertIn('private key in id_rsa:1', detail)


class Deps(Practice):
    def test_no_manifest(self):
        self.assertEqual(self.rule('deps', {}), (True, 'no package manifest changed'))

    def test_a_changed_manifest_is_allowed_and_recorded(self):
        self.assertEqual(self.rule('deps', {'requirements.txt': 'requests\n'}),
                         (True, 'package manifest changed (recorded): requirements.txt'))


class Lint(Practice):
    def setUp(self):
        super().setUp()
        self.bin = tempfile.mkdtemp(prefix='nl-rules-u2-bin-')
        self.addCleanup(shutil.rmtree, self.bin, True)
        exe = os.path.join(self.bin, 'ruff')
        write(exe, FAKE_LINT.format(py=sys.executable))
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        p = mock.patch.dict(os.environ, {'PATH': self.bin + os.pathsep + os.environ.get('PATH', '')})
        p.start()
        self.addCleanup(p.stop)

    def configure(self, extra=None):
        files = {'ruff.toml': 'line-length = 120\n'}
        files.update(extra or {})
        self.commit(files, 'chore: ruff')
        self.start = rules.verify._git(self.repo, 'rev-parse', 'HEAD')

    def test_no_linter_configured_skips_quietly(self):
        ok, detail = self.rule('lint', {'app.py': 'BAD\n', 't/test_app.py': TEST_TWO})
        self.assertTrue(ok)
        self.assertTrue(detail.startswith('skipped'), detail)

    def test_configured_but_not_installed_skips_quietly(self):
        os.remove(os.path.join(self.bin, 'ruff'))
        self.configure()
        self.assertTrue(self.rule('lint', {'app.py': 'BAD\n', 't/test_app.py': TEST_TWO})[0])

    def test_clean_changed_files_pass(self):
        self.configure()
        self.assertEqual(self.rule('lint', {'app.py': 'X = 1\n', 't/test_app.py': TEST_TWO}),
                         (True, 'ruff clean on the changed files'))

    def test_a_lint_error_in_a_changed_file_fails(self):
        self.configure({'app.py': 'X = 1\n'})
        ok, detail = self.rule('lint', {'app.py': 'BAD = 1\n', 't/test_app.py': TEST_TWO})
        self.assertFalse(ok)
        self.assertIn('ruff fails on app.py', detail)
        self.assertIn('app.py:1:1: E999 bad word', detail)

    def test_a_file_that_was_not_clean_before_is_not_held_against_the_tick(self):
        self.configure({'app.py': 'BAD = 1\n'})
        ok, detail = self.rule('lint', {'app.py': 'BAD = 2\n', 't/test_app.py': TEST_TWO})
        self.assertTrue(ok, detail)
        self.assertIn('ruff not checked (it was not clean before this commit)', detail)
        self.assertEqual(len(rules.verify._git(self.repo, 'worktree', 'list').splitlines()), 1)


if __name__ == '__main__':
    unittest.main()
