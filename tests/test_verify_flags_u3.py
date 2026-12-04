"""fix-verify-flags U3: `nightlane accept` runs the same suspicious checks verify runs on the sha it is given and prints
each flag instead of a bare "git proves it: VERIFIED"; a commit that touches only the goal/progress files (or no file)
is refused with one line naming --force, and accept --force still prints the flag."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, sys, unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import settle, verify  # noqa: E402
from test_verify import Repo, git  # noqa: E402


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


class Accept(Repo):
    def repro(self):
        """launch-check.md's repro: U1 and U2 share a sha, U3's commit sits on a side branch, then U4 is added to
        the goal in a commit that only edits the goal file."""
        self.s1 = self.commit('feat: U1 b', {'b': 'b\n'})
        git(self.repo, 'checkout', '-qb', 'side')
        self.s3 = self.commit('feat: U3 c', {'c': 'c\n'})
        git(self.repo, 'checkout', '-q', '-')
        self.set_goal(f'# G\n\n- [x] U1 one\n  - done: {self.s1[:7]}\n- [x] U2 two\n  - done: {self.s1[:7]}\n'
                      f'- [x] U3 three\n  - done: {self.s3[:7]}\n')
        self.commit('chore: goal')
        with open(self.goal, 'a', encoding='utf-8') as f:
            f.write('- [ ] U4 four\n')
        self.g2 = self.commit('chore: goal 2')

    def accept(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = settle.cli('accept', [self.goal, *args, '--repo', self.repo])
        return rc, out.getvalue(), err.getvalue()

    def test_goal_only_commit_is_refused_naming_force(self):
        self.repro()
        before = read(self.goal)
        rc, out, err = self.accept('U4', '--sha', self.g2[:7])
        self.assertEqual(rc, 1)
        self.assertEqual(read(self.goal), before)  # nothing changed
        self.assertNotIn('VERIFIED', out + err)
        lines = err.strip().splitlines()
        self.assertEqual(len(lines), 1, err)
        self.assertIn('only touches the goal/progress files', lines[0])
        self.assertIn(f'--sha {self.g2[:7]} --force', lines[0])

    def test_force_accepts_and_still_prints_the_flag(self):
        self.repro()
        rc, out, err = self.accept('U4', '--sha', self.g2[:7], '--force')
        self.assertEqual(rc, 0, err)
        self.assertIn('- [x] U4 four', read(self.goal))
        self.assertNotIn('git proves it: VERIFIED', out)
        self.assertIn('! suspicious: only touches the goal/progress files', out)
        self.assertIn('flags it', out)

    def test_empty_commit_is_refused_too(self):
        self.repro()
        e = self.commit('feat: U4 nothing')  # nothing staged: an empty commit
        rc, out, err = self.accept('U4', '--sha', e[:7])
        self.assertEqual(rc, 1)
        self.assertIn('is an empty commit', err)
        self.assertIn('--force', err)
        rc, out, err = self.accept('U4', '--sha', e[:7], '--force')
        self.assertEqual(rc, 0)
        self.assertIn('! suspicious: empty commit (touches no files)', out)

    def test_progress_file_only_commit_is_refused(self):
        self.repro()
        p = self.commit('progress', {'docs/GOAL-PROGRESS.md': 'cycle 1\n'})
        rc, _, err = self.accept('U4', '--sha', p[:7])
        self.assertEqual(rc, 1)
        self.assertIn('only touches the goal/progress files', err)

    def test_reused_sha_prints_its_flag(self):
        self.repro()
        rc, out, err = self.accept('U4', '--sha', self.s1[:7])
        self.assertEqual(rc, 0, err)
        self.assertNotIn('git proves it: VERIFIED', out)
        self.assertIn('! suspicious: same sha as U1, U2', out)

    def test_side_branch_commit_prints_its_flag(self):
        self.repro()
        rc, out, err = self.accept('U4', '--sha', self.s3[:7])
        self.assertEqual(rc, 0, err)
        self.assertNotIn('git proves it: VERIFIED', out)
        self.assertIn("! suspicious: not in HEAD's history", out)

    def test_flags_match_verify(self):
        self.repro()
        self.accept('U4', '--sha', self.s3[:7])
        row = next(r for r in verify.audit(self.goal, self.repo)['units'] if r['id'] == 'U4')
        _, out, _ = self.accept('U4', '--sha', self.s3[:7])
        for f in row['flags']:
            self.assertIn(f'! suspicious: {f}', out)

    def test_clean_commit_still_says_verified(self):
        self.repro()
        c = self.commit('feat: U4 d', {'d': 'd\n'})
        rc, out, err = self.accept('U4', '--sha', c[:7])
        self.assertEqual(rc, 0, err)
        self.assertIn('git proves it: VERIFIED.', out)
        self.assertNotIn('suspicious', out)

    def test_usage_names_force(self):
        out = io.StringIO()
        with redirect_stdout(out):
            settle.cli('accept', ['--help'])
        self.assertIn('--force', out.getvalue())

    def test_docs_name_force(self):
        doc = read(os.path.join(ROOT, 'docs', 'reference', 'cli.md'))
        self.assertIn('[--force]', doc)
        self.assertIn('accept --force', doc)


if __name__ == '__main__':
    unittest.main()
