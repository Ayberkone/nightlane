"""From a cycle's diff, testpick picks the test modules to run — the changed test files and the test modules
that import a changed module (directly, or through the package's own imports) — and narrows a unittest-discover or
pytest Verify-all to them. When it is unsure it says "full" with the reason, so the caller runs everything."""
import os, shlex, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
from _fsutil import _w  # noqa: E402
from nightlane import testpick  # noqa: E402

UT = "python3 -m unittest discover -s tests -p 'test_*.py'"

FILES = {
    'pkg/__init__.py': '',
    'pkg/__main__.py': 'from pkg import cli\ncli.main()\n',
    'pkg/util.py': 'def two():\n    return 2\n',
    'pkg/core.py': 'from . import util\n\ndef four():\n    return util.two() * 2\n',
    'pkg/cli.py': 'def main():\n    from pkg.extra import thing\n    print(thing())\n',
    'pkg/extra.py': 'def thing():\n    return "x"\n',
    'tools/lonely.py': 'X = 1\n',
    'tests/_helper.py': 'def h():\n    return 1\n',
    'tests/test_core.py': ('import unittest\nfrom pkg import core\n\n'
                           'class T(unittest.TestCase):\n    def test_four(self):\n'
                           '        self.assertEqual(core.four(), 4)\n'),
    'tests/test_util.py': ('import unittest\nimport pkg.util\n\n'
                           'class T(unittest.TestCase):\n    def test_two(self):\n'
                           '        self.assertEqual(pkg.util.two(), 2)\n'),
    'tests/test_cli_run.py': ('import subprocess, sys, unittest\n\n'
                              'class T(unittest.TestCase):\n    def test_run(self):\n'
                              "        subprocess.run([sys.executable, '-m', 'pkg'], check=True)\n"),
    'tests/test_patch.py': ('import unittest\nfrom unittest import mock\n\n'
                            'class T(unittest.TestCase):\n'
                            "    @mock.patch('pkg.extra.thing', return_value='y')\n"
                            '    def test_p(self, m):\n        pass\n'),
    'tests/test_scan.py': ('import os, unittest\n\n'
                           'class T(unittest.TestCase):\n    def test_scan(self):\n'
                           "        for d, _, fs in os.walk(os.path.join(os.path.dirname(__file__), '..', 'pkg')):\n"
                           '            pass\n'),
    'tests/test_lonely.py': 'import unittest\n\nclass T(unittest.TestCase):\n    def test_x(self):\n        pass\n',
    'tests/test_base.py': ('import unittest\n\nclass Base(unittest.TestCase):\n'
                           '    def test_b(self):\n        pass\n'),
    'tests/test_derived.py': ('import unittest\nimport test_base\n\n'
                              'class D(unittest.TestCase):\n    def test_d(self):\n'
                              '        self.assertTrue(test_base.Base)\n'),
    'README.md': '# demo\n',
}


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = self.tmp.name
        for rel, text in FILES.items():
            self.write(rel, text)
        git(self.repo, 'init', '-q')
        git(self.repo, 'add', '-A')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'base')
        self.base = git(self.repo, 'rev-parse', 'HEAD')

    def write(self, rel, text):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _w(path, text)

    def commit(self, **files):
        for rel, text in files.items():
            rel = rel.replace('__', '/')
            if text is None:
                os.remove(os.path.join(self.repo, rel))
            else:
                self.write(rel, text)
        git(self.repo, 'add', '-A')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'change')
        return git(self.repo, 'rev-parse', 'HEAD')

    def pick(self, changed, cmd=UT):
        return testpick.pick_for(self.repo, changed, cmd)


class PicksImporters(Repo):
    def test_a_changed_module_picks_its_direct_and_indirect_importers(self):
        p = self.pick(['pkg/util.py'])
        self.assertEqual(p.kind, 'picked', p.reason)
        # test_util imports it, test_core through pkg.core's relative import, test_scan walks the pkg folder
        self.assertEqual(p.modules, ['test_core', 'test_scan', 'test_util'])
        self.assertIn("-k 'test_core.*'", p.cmd)
        self.assertTrue(p.cmd.startswith(UT))

    def test_mock_patch_strings_and_python_m_count_as_imports(self):
        p = self.pick(['pkg/cli.py'])
        self.assertEqual(p.kind, 'picked', p.reason)
        self.assertEqual(p.modules, ['test_cli_run', 'test_scan'])  # -m pkg runs pkg/__main__.py, which imports cli
        self.assertEqual(self.pick(['pkg/extra.py']).modules, ['test_patch', 'test_scan'])

    def test_a_tests_own_lazy_import_counts_but_a_package_functions_does_not(self):
        # pkg.cli imports pkg.extra inside main(): not followed (in a coupled package that reaches every test;
        # the full run covers it). A test that imports it inside a test method is picked.
        self.assertNotIn('test_cli_run', self.pick(['pkg/extra.py']).modules)
        self.write('tests/test_lazy.py', ('import unittest\n\nclass T(unittest.TestCase):\n'
                                          '    def test_l(self):\n        from pkg import extra\n'))
        self.assertIn('test_lazy', self.pick(['pkg/extra.py']).modules)

    def test_a_changed_test_module_picks_itself_and_the_tests_that_import_it(self):
        p = self.pick(['tests/test_base.py'])
        self.assertEqual(p.modules, ['test_base', 'test_derived'])

    def test_a_deleted_module_still_picks_its_importers(self):
        os.remove(os.path.join(self.repo, 'pkg/util.py'))
        p = self.pick(['pkg/util.py'])
        self.assertIn('test_util', p.modules)
        self.assertIn('test_core', p.modules)

    def test_a_module_no_test_imports_picks_nothing(self):
        p = self.pick(['tools/lonely.py'])
        self.assertEqual(p.kind, 'none')
        self.assertEqual(p.modules, [])

    def test_lane_bookkeeping_alone_picks_nothing(self):
        p = self.pick(['.claude/plans/active/NIGHTLANE-x-PROGRESS.md'])
        self.assertEqual(p.kind, 'none', p.reason)

    def test_a_test_with_a_dynamic_import_is_always_picked(self):
        self.write('tests/test_dyn.py', ('import importlib, unittest\n\nclass T(unittest.TestCase):\n'
                                         '    def test_d(self):\n        for n in ("a", "b"):\n'
                                         '            importlib.import_module("pkg." + n)\n'))
        p = self.pick(['pkg/util.py'])
        self.assertIn('test_dyn', p.modules)

    def test_the_narrowed_command_runs_only_the_picked_modules(self):
        p = self.pick(['pkg/util.py'])
        r = subprocess.run(p.cmd, shell=True, cwd=self.repo, capture_output=True, text=True,
                           timeout=_fsutil.scaled(120))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('Ran 3 tests', r.stderr)
        full = subprocess.run(UT, shell=True, cwd=self.repo, capture_output=True, text=True,
                              timeout=_fsutil.scaled(120))
        self.assertIn('Ran 8 tests', full.stderr)

    def test_pick_reads_the_diff_between_two_commits(self):
        sha = self.commit(**{'pkg__core.py': 'from . import util\n\ndef four():\n    return 4\n'})
        p = testpick.pick(self.repo, self.base, sha, UT)
        self.assertEqual(p.kind, 'picked', p.reason)
        self.assertEqual(p.modules, ['test_core', 'test_scan'])

    def test_pytest_line_is_narrowed_to_the_picked_files(self):
        p = self.pick(['pkg/util.py'], 'python3 -m pytest -q tests')
        self.assertEqual(p.kind, 'picked', p.reason)
        self.assertEqual(shlex.split(p.cmd), ['python3', '-m', 'pytest', '-q', 'tests/test_core.py',
                                              'tests/test_scan.py', 'tests/test_util.py'])
        p = self.pick(['pkg/util.py'], 'pytest')
        self.assertEqual(shlex.split(p.cmd)[1:], ['tests/test_core.py', 'tests/test_scan.py', 'tests/test_util.py'])


class FailsSafe(Repo):
    def assertFull(self, p, word):
        self.assertEqual(p.kind, 'full', p)
        self.assertIn(word, p.reason)

    def test_a_test_helper_change_runs_everything(self):
        self.assertFull(self.pick(['tests/_helper.py']), 'tests/_helper.py')
        self.assertFull(self.pick(['tests/conftest.py']), 'conftest.py')

    def test_runner_config_and_non_python_files_run_everything(self):
        self.assertFull(self.pick(['pyproject.toml']), 'pyproject.toml')
        self.assertFull(self.pick(['tools/run.sh']), 'tools/run.sh')  # docs pick their readers
        self.assertFull(self.pick(['pkg/data.json', 'pkg/util.py']), 'pkg/data.json')

    def test_a_file_that_does_not_parse_runs_everything(self):
        self.write('pkg/util.py', 'def two(:\n')
        self.assertFull(self.pick(['pkg/util.py']), 'pkg/util.py')

    def test_a_verify_all_it_cannot_narrow_runs_everything(self):
        for cmd in ('make test', 'npm test', 'cd x && python3 -m unittest discover -s tests',
                    'python3 -m unittest tests.test_core', UT + ' -k foo', "python3 -m unittest discover -s 'tests",
                    'python3 -m pytest -p no:cacheprovider tests', '', None):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.pick(['pkg/util.py'], cmd).kind, 'full')

    def test_reaching_every_test_module_is_said_as_full(self):
        p = self.pick(['tests/test_core.py', 'tests/test_util.py', 'tests/test_cli_run.py', 'tests/test_patch.py',
                       'tests/test_scan.py', 'tests/test_lonely.py', 'tests/test_base.py'])
        self.assertFull(p, 'every test module')

    def test_an_unreadable_diff_runs_everything(self):
        p = testpick.pick(self.repo, 'nosuchref', 'HEAD', UT)
        self.assertFull(p, 'diff')

    def test_full_keeps_the_original_command(self):
        p = self.pick(['pyproject.toml'])
        self.assertEqual(p.cmd, UT)


if __name__ == '__main__':
    unittest.main()
