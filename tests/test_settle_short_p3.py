"""wave6-polish U3: short paths wherever a person reads them: verify's `goal:`/`repo:` lines, accept's "see the
commits: git -C …" and "next: …", reject's "next: nightlane run …" (same helper as the report). `--json` keeps
absolute paths."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
from nightlane import verify  # noqa: E402
import test_settle_w11 as base  # noqa: E402


class ShortPaths(base.Settle):
    def setUp(self):
        super().setUp()
        old = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, old)

    def assertNoAbs(self, text):
        self.assertNotIn(self.tmp, text, text)

    def test_verify_goal_and_repo_lines_are_short(self):
        rc, out, err = self.run_cli('verify', self.goal)
        lines = out.splitlines()
        self.assertIn('goal: GOAL.md', lines, out)
        self.assertIn('repo: .', lines, out)
        self.assertNoAbs(out)

    def test_verify_json_keeps_absolute_paths(self):
        _, out, _ = self.run_cli('verify', self.goal, '--json')
        data = json.loads(out)
        self.assertEqual(data['goal'], self.goal)
        self.assertEqual(data['repo'], self.repo)

    def test_accept_next_line_is_short(self):
        rc, out, err = self.run_cli('accept', self.goal, 'U3', '--sha', self.u3[:10])
        self.assertEqual(rc, 0, err)
        self.assertIn('nightlane verify GOAL.md', out)
        self.assertNoAbs(out + err)

    def test_accept_unknown_sha_points_at_short_repo(self):
        rc, out, err = self.run_cli('accept', self.goal, 'U3', '--sha', 'abcdef1234')
        self.assertEqual(rc, 1)
        self.assertIn('git -C . log --oneline', err)
        self.assertNoAbs(out + err)

    def test_reject_next_line_is_short(self):
        rc, out, err = self.run_cli('reject', self.goal, 'U3')
        self.assertEqual(rc, 0, err)
        self.assertIn('nightlane run GOAL.md', out)
        self.assertNoAbs(out + err)

    def test_short_path_of_the_current_directory_is_dot(self):
        self.assertEqual(verify.short_path(os.getcwd()), '.')


for _n in dir(base.Settle):  # only the tests above run here, not the inherited W11 ones a second time
    if _n.startswith('test_') and _n not in ShortPaths.__dict__:
        setattr(ShortPaths, _n, None)

if __name__ == '__main__':
    unittest.main()
