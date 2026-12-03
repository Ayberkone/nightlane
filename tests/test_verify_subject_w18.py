"""Wave 6 W18: a tick without `done: <sha>` is VERIFIED when exactly one commit newer than the goal file has a
subject that starts with the unit's id (`feat: U4 …`, `U4: …`); none or two or more matches stay CLAIMED."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, sys, unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from test_verify import Repo  # noqa: E402
from nightlane import verify  # noqa: E402


class SubjectMatch(Repo):
    def test_one_matching_commit_verifies_the_tick(self):
        c = self.commit('feat: U1 final check, nothing to change', {'notes.txt': 'ok\n'})
        self.set_goal('- [x] U1 final check\n- [ ] U2 b\n')
        r = self.row(self.audit(), 'U1')
        self.assertEqual(r['status'], 'VERIFIED')
        self.assertEqual(r['note'], 'matched by commit subject')
        self.assertEqual(r['commit']['sha'], c[:12])
        self.assertEqual(r['sha_from'], None)
        res = self.audit()
        self.assertEqual(res['summary']['undated'], 0)
        self.assertNotIn('already in the goal file', verify.render(res))

    def test_plain_id_colon_subject_matches(self):
        self.commit('U1: done', {'a.txt': '1\n'})
        self.set_goal('- [x] U1 a\n')
        self.assertEqual(self.row(self.audit(), 'U1')['status'], 'VERIFIED')

    def test_no_match_stays_claimed(self):
        self.commit('feat: U2 other work', {'a.txt': '1\n'})
        self.commit('feat: U11 not U1', {'b.txt': '1\n'})
        self.commit('docs: mention U1 in passing', {'c.txt': '1\n'})
        self.set_goal('- [x] U1 a\n')
        r = self.row(self.audit(), 'U1')
        self.assertEqual(r['status'], 'CLAIMED')
        self.assertIn('done: <sha>', r['reason'])

    def test_two_matches_are_ambiguous(self):
        self.commit('feat: U1 part one', {'a.txt': '1\n'})
        self.commit('fix(x): U1 part two', {'b.txt': '1\n'})
        self.set_goal('- [x] U1 a\n')
        r = self.row(self.audit(), 'U1')
        self.assertEqual(r['status'], 'CLAIMED')
        self.assertIn('ambiguous', r['reason'])

    def test_older_match_is_ignored(self):
        import shutil, tempfile
        from test_verify import git, write
        repo = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, repo, True)
        git(repo, 'init', '-q')
        git(repo, 'config', 'commit.gpgsign', 'false')
        git(repo, 'config', 'core.hooksPath', os.devnull)
        write(os.path.join(repo, 'a.txt'), '1\n')
        git(repo, 'add', '-A')
        git(repo, 'commit', '-q', '-m', 'feat: U1 from an older goal')
        goal = os.path.join(repo, 'GOAL.md')
        write(goal, '- [ ] U1 a\n')
        git(repo, 'add', '-A')
        git(repo, 'commit', '-q', '-m', 'add goal')
        write(goal, '- [x] U1 a\n')
        r = verify.audit(goal)['units'][0]
        self.assertEqual(r['status'], 'CLAIMED')

    def test_a_sha_on_the_line_wins(self):
        a = self.commit('work', {'a.txt': '1\n'})
        self.commit('feat: U1 other', {'b.txt': '1\n'})
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n')
        r = self.row(self.audit(), 'U1')
        self.assertEqual(r['commit']['sha'], a[:12])
        self.assertIsNone(r['note'])

    def test_text_and_json_say_how_it_was_matched(self):
        self.commit('feat: U1 final check', {'a.txt': '1\n'})
        self.set_goal('- [x] U1 a\n')
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            rc = verify.cli([self.goal])
        self.assertEqual(rc, 0)
        self.assertIn('matched by commit subject', out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            verify.cli([self.goal, '--json'])
        self.assertEqual(json.loads(out.getvalue())['units'][0]['matched'], 'subject')

    def test_helper_for_other_proof_readers(self):
        rows = [{'sha': 'a' * 40, 'subject': 'feat: U4 final check'}, {'sha': 'b' * 40, 'subject': 'U41 x'}]
        self.assertEqual(verify.subject_match('U4', rows), ['a' * 40])
        self.assertEqual(verify.subject_match('U5', rows), [])
        self.assertEqual(verify.subject_match(None, rows), [])


class Templates(unittest.TestCase):
    def test_templates_say_always_write_done_sha(self):
        root = os.path.abspath(os.path.join(HERE, '..'))
        for rel in ('nightlane/templates/goal-template.md', 'examples/goal-template.md'):
            with open(os.path.join(root, rel)) as f:
                text = f.read()
            self.assertIn('also for a unit that changes no code', text, rel)


if __name__ == '__main__':
    unittest.main()
