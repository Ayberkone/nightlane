"""U5 of the one-command lane: the final walk-through's findings. Temp dirs only; never a real claude."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from nightlane import plancheck, preflight


class VerifyRunLeavesNoTrace(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.repo, True)
        os.makedirs(os.path.join(self.repo, 'tests'))
        with open(os.path.join(self.repo, 'tests', 'test_a.py'), 'w') as f:
            f.write('import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n')
        g = ['git', '-C', self.repo, '-c', 'user.email=t@t', '-c', 'user.name=t']
        subprocess.run(g[:3] + ['init', '-q'], check=True)
        subprocess.run(g[:3] + ['add', '.'], check=True)
        subprocess.run(g + ['commit', '-qm', 'init'], check=True)

    def test_checking_a_python_verify_writes_no_pycache_into_the_checkout(self):
        why, how = plancheck.run_problem(f'"{sys.executable}" -m unittest discover -s tests', self.repo)
        self.assertIsNone(why)
        self.assertEqual(how, 'passes')
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'tests', '__pycache__')))
        self.assertEqual(preflight.uncommitted(self.repo), 0)


if __name__ == '__main__':
    unittest.main()
