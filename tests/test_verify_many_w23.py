"""Wave 6 W23: `verify a.md b.md` checks each goal file (one section each); exit 0 only if every file is proven.
`--json` gives a list only when more than one file is given."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, sys, unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from test_verify import Repo, write  # noqa: E402
from nightlane import verify  # noqa: E402


class ManyGoals(Repo):
    def setUp(self):
        super().setUp()
        self.goal_b = os.path.join(self.repo, 'docs', 'B.md')
        write(self.goal_b, '# b\n- [ ] U1 b\n')
        self.commit('add goal b')
        self.work = self.commit('some work', {'a.py': 'x = 1\n'})

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = verify.cli(list(args))
        return rc, out.getvalue(), err.getvalue()

    def test_both_proven_exit_0_one_section_each(self):
        self.set_goal(f'- [x] U1 a. done: {self.work[:7]}\n')
        write(self.goal_b, f'- [x] U1 b. done: {self.work[:7]}\n')
        rc, out, _ = self.run_cli(self.goal, self.goal_b)
        self.assertEqual(rc, 0)
        self.assertIn(f'goal: {self.goal}', out)
        self.assertIn(f'goal: {self.goal_b}', out)
        self.assertLess(out.index(f'goal: {self.goal}'), out.index(f'goal: {self.goal_b}'))
        self.assertIn('2 goal files: 2 proven', out)

    def test_one_claimed_makes_exit_1(self):
        self.set_goal(f'- [x] U1 a. done: {self.work[:7]}\n')
        write(self.goal_b, '- [x] U1 b\n')
        rc, out, _ = self.run_cli(self.goal, self.goal_b)
        self.assertEqual(rc, 1)
        self.assertIn('CLAIMED', out)
        self.assertIn('2 goal files: 1 proven, 1 not', out)

    def test_an_unreadable_file_is_named_and_the_rest_still_checked(self):
        self.set_goal(f'- [x] U1 a. done: {self.work[:7]}\n')
        missing = os.path.join(self.repo, 'nope.md')
        rc, out, err = self.run_cli(missing, self.goal)
        self.assertEqual(rc, 2)
        self.assertIn(f'cannot read goal file: {missing}', err)
        self.assertIn(f'goal: {self.goal}', out)
        self.assertIn('VERIFIED', out)

    def test_json_is_a_list_for_two_files_and_an_object_for_one(self):
        self.set_goal(f'- [x] U1 a. done: {self.work[:7]}\n')
        rc, out, _ = self.run_cli(self.goal, self.goal_b, '--json')
        data = json.loads(out)
        self.assertIsInstance(data, list)
        self.assertEqual([d['goal'] for d in data], [self.goal, self.goal_b])
        rc, out, _ = self.run_cli('--json', self.goal)
        self.assertIsInstance(json.loads(out), dict)

    def test_markdown_has_one_table_per_file(self):
        self.set_goal(f'- [x] U1 a. done: {self.work[:7]}\n')
        write(self.goal_b, f'- [x] U1 b. done: {self.work[:7]}\n')
        rc, out, _ = self.run_cli('--markdown', self.goal, self.goal_b)
        self.assertEqual(rc, 0)
        self.assertEqual(out.count('### nightlane verify'), 2)
        self.assertIn('`docs/GOAL.md`', out)
        self.assertIn('`docs/B.md`', out)

    def test_a_progress_file_among_them_is_refused(self):
        prog = os.path.join(self.repo, 'docs', 'GOAL-PROGRESS.md')
        write(prog, '# p\n')
        rc, out, err = self.run_cli(self.goal, prog)
        self.assertEqual(rc, 2)
        self.assertIn('progress file', err)
        self.assertEqual(out, '')

    def test_the_same_file_twice_is_checked_once(self):
        self.set_goal(f'- [x] U1 a. done: {self.work[:7]}\n')
        rc, out, _ = self.run_cli(self.goal, self.goal)
        self.assertEqual(rc, 0)
        self.assertEqual(out.count(f'goal: {self.goal}'), 1)
        self.assertNotIn('goal files', out)


if __name__ == '__main__':
    unittest.main()
