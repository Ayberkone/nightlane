"""bug-bash (manager 09:57): `nightlane run` refuses a goal that is a folder or has no units, before any tab.

U1's walk found `nightlane run <folder> --dry-run` and `nightlane run <goal with no units> --dry-run` both said
"would open a cmux tab" with rc 0; a lane started on them could only spin.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, tempfile, unittest

from nightlane import run


def go(argv):
    out = io.StringIO()
    rc = run.cli(argv, out=out)
    return rc, out.getvalue()


class RunGoalCheck(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def test_a_folder_is_not_a_goal(self):
        rc, out = go([self.d, '--dry-run', '--cwd', self.d, '--allow-protected'])
        self.assertEqual(rc, 2)
        self.assertIn('is a folder, not a goal file', out)
        self.assertNotIn('would', out)

    def test_a_missing_goal_still_says_missing(self):
        rc, out = go([os.path.join(self.d, 'nope.md'), '--dry-run', '--cwd', self.d])
        self.assertEqual(rc, 2)
        self.assertIn('goal file missing', out)

    def test_a_goal_with_no_units(self):
        g = os.path.join(self.d, 'g.md')
        with open(g, 'w') as f:
            f.write('# Goal\n\nJust prose, no unit lines.\n')
        rc, out = go([g, '--dry-run', '--cwd', self.d, '--allow-protected'])
        self.assertEqual(rc, 2)
        self.assertIn('no units in', out)
        self.assertIn('- [ ] U1', out)
        self.assertNotIn('would', out)

    def test_a_binary_goal_has_no_units(self):
        g = os.path.join(self.d, 'g.md')
        with open(g, 'wb') as f:
            f.write(bytes(range(256)) * 4)
        rc, out = go([g, '--dry-run', '--cwd', self.d, '--allow-protected'])
        self.assertEqual(rc, 2)
        self.assertIn('no units in', out)


if __name__ == '__main__':
    unittest.main()
