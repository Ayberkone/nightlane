"""A picked test module that holds no tests is dropped from the pick. Narrowed to only such modules,
unittest exits 5 ("NO TESTS RAN") and pytest 5 ("no tests collected"), which the gate would read as a red run and
reject a lane whose baseline is green. When nothing with tests is left, the pick is 'none'."""
import os, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
from _fsutil import _w  # noqa: E402
from nightlane import testpick  # noqa: E402

UT = "python3 -m unittest discover -s tests -p 'test_*.py'"
CASE = 'import unittest\n{imp}\n\nclass T(unittest.TestCase):\n    def test_x(self):\n        pass\n'

FILES = {
    'pkg/__init__.py': '',
    'pkg/a.py': 'A = 1\n',
    'pkg/b.py': 'B = 1\n',
    'tests/test_real.py': CASE.format(imp='from pkg import a'),
    'tests/test_other.py': CASE.format(imp=''),
    'tests/test_shared.py': 'from pkg import a, b\n\ndef data():\n    return a.A\n',
    'tests/test_reuse.py': 'from test_base_case import SomeTestCase  # noqa\nfrom pkg import b\n',
    'tests/test_base_case.py': CASE.format(imp='').replace('class T', 'class SomeTestCase'),
    'tests/test_inherit.py': 'import test_base_case\nfrom pkg import b\n\nclass D(test_base_case.SomeTestCase):\n    pass\n',
    'tests/test_loader.py': 'from pkg import b\n\ndef load_tests(loader, tests, pattern):\n    return tests\n',
}


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class NoTestModules(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = tmp.name
        for rel, text in FILES.items():
            path = os.path.join(self.repo, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            _w(path, text)

    def test_a_module_without_tests_is_left_out(self):
        p = testpick.pick_for(self.repo, ['pkg/a.py'], UT)
        self.assertEqual(p.kind, 'picked')
        self.assertEqual(p.modules, ['test_real'])

    def test_only_modules_without_tests_reach_none(self):
        self.write_b_only()
        p = testpick.pick_for(self.repo, ['pkg/b.py'], UT)
        self.assertEqual(p.kind, 'none')
        self.assertIn('no tests', p.reason)

    def write_b_only(self):
        for rel in ('tests/test_reuse.py', 'tests/test_loader.py', 'tests/test_inherit.py'):
            os.remove(os.path.join(self.repo, rel))

    def test_imported_or_inherited_test_case_or_load_tests_keeps_the_module(self):
        p = testpick.pick_for(self.repo, ['pkg/b.py'], UT)
        self.assertEqual(p.kind, 'picked')
        self.assertEqual(p.modules, ['test_inherit', 'test_loader', 'test_reuse'])

    def test_pytest_pick_drops_it_too(self):
        p = testpick.pick_for(self.repo, ['pkg/a.py'], 'python3 -m pytest -q tests')
        self.assertEqual(p.kind, 'picked')
        self.assertEqual(p.modules, ['tests/test_real.py'])


if __name__ == '__main__':
    unittest.main()
