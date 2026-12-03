"""`nightlane verify <the PROGRESS file>` by mistake: say so and name the goal file, instead of auditing it."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import verify  # noqa: E402


class ProgressFileArg(unittest.TestCase):
    def test_a_progress_file_is_refused_with_the_goal_named(self):
        d = tempfile.mkdtemp()
        goal = os.path.join(d, 'NIGHTLANE-x.md')
        prog = os.path.join(d, 'NIGHTLANE-x-PROGRESS.md')
        for p in (goal, prog):
            with open(p, 'w') as f:
                f.write('# g\n\n- [ ] U1 do it\n')
        err, out = io.StringIO(), io.StringIO()
        with redirect_stderr(err), redirect_stdout(out):
            rc = verify.cli([prog])
        self.assertEqual(rc, 2)
        self.assertIn('progress file', err.getvalue())
        self.assertIn(goal, err.getvalue())
        self.assertEqual(out.getvalue(), '')

    def test_without_a_sibling_goal_it_still_says_what_to_pass(self):
        d = tempfile.mkdtemp()
        prog = os.path.join(d, 'NIGHTLANE-y-PROGRESS.md')
        with open(prog, 'w') as f:
            f.write('# p\n')
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            rc = verify.cli([prog])
        self.assertEqual(rc, 2)
        self.assertIn('pass its goal file', err.getvalue())


if __name__ == '__main__':
    unittest.main()
