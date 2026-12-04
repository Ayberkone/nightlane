"""fix-verify-flags U1: a flagged tick never reads as a clean pass. With any suspicious tick the verify headline has
no ✓ and no "every unit is done"; it says how many ticks are suspicious. Repro from launch-check.md ## U4: one sha on
two units, a commit not in HEAD's history."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, sys, unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import verify  # noqa: E402
from test_verify import Repo, git  # noqa: E402


class FlaggedHeadline(Repo):
    def repro(self):
        """launch-check.md's repro: U1 and U2 share a sha, U3's commit sits on a side branch."""
        s1 = self.commit('feat: U1 b', {'b': 'b\n'})
        git(self.repo, 'checkout', '-qb', 'side')
        s3 = self.commit('feat: U3 c', {'c': 'c\n'})
        git(self.repo, 'checkout', '-q', '-')
        self.set_goal(f'- [x] U1 one\n  - done: {s1[:7]}\n- [x] U2 two\n  - done: {s1[:7]}\n'
                      f'- [x] U3 three\n  - done: {s3[:7]}\n')
        return self.audit()

    def cli(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = verify.cli([*args, self.goal, '--repo', self.repo])
        return rc, buf.getvalue()

    def test_repro_headline_names_the_suspicious_ticks(self):
        res = self.repro()
        self.assertEqual(res['summary']['suspicious'], 3, res['units'])
        line = verify.headline(res)
        self.assertEqual(line, '! 3/3 ticks found in git, 3 suspicious — see the flags below')
        self.assertNotIn('✓', line)
        self.assertNotIn('every unit is done', line)

    def test_cli_output_and_exit_code(self):
        self.repro()
        rc, out = self.cli()
        self.assertEqual(rc, 0)  # plain verify keeps today's exit code; --strict (U2) opts in to failing
        first = out.splitlines()[0]
        self.assertTrue(first.startswith('! 3/3 ticks found in git, 3 suspicious'), first)
        self.assertNotIn('every unit is done', out)
        self.assertIn('! suspicious:', out)

    def test_empty_commit_alone_is_flagged_in_the_headline(self):
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'feat: U1 nothing')
        e = git(self.repo, 'rev-parse', 'HEAD').strip()
        self.set_goal(f'- [x] U1 one. done: {e[:7]}\n')
        line = verify.headline(self.audit())
        self.assertEqual(line, '! 1/1 ticks found in git, 1 suspicious — see the flags below')

    def test_open_units_still_named(self):
        s1 = self.commit('feat: U1 b', {'b': 'b\n'})
        self.set_goal(f'- [x] U1 one. done: {s1[:7]}\n- [x] U2 two. done: {s1[:7]}\n- [ ] U3 open\n')
        line = verify.headline(self.audit())
        self.assertTrue(line.startswith('! 2/2 ticks found in git, 2 suspicious — see the flags below; 1 unit still open'),
                        line)

    def test_claimed_headline_also_counts_suspicious(self):
        s1 = self.commit('feat: U1 b', {'b': 'b\n'})
        self.set_goal(f'- [x] U1 one. done: {s1[:7]}\n- [x] U2 two. done: {s1[:7]}\n- [x] U3 three. done: deadbee\n')
        line = verify.headline(self.audit())
        self.assertTrue(line.startswith('✗ 2/3 ticks proven by git, 1 only claimed, 2 suspicious — next: check U3'), line)

    def test_clean_pass_unchanged(self):
        s1 = self.commit('feat: U1 b', {'b': 'b\n'})
        self.set_goal(f'- [x] U1 one. done: {s1[:7]}\n')
        self.assertEqual(verify.headline(self.audit()), '✓ 1/1 ticks proven by git; every unit is done')

    def test_json_gains_suspicious(self):
        self.repro()
        rc, out = self.cli('--json')
        data = json.loads(out)
        self.assertEqual(data['summary']['suspicious'], 3)
        self.assertTrue(all(u['suspicious'] is True for u in data['units']), data['units'])

    def test_markdown_heading_for_the_action(self):
        md = verify.render_markdown(self.repro())
        self.assertIn('### nightlane verify: 3/3 ticks found in git, 3 suspicious', md)
        self.assertIn(':warning:', md)
        self.assertNotIn(':white_check_mark: `', md)


if __name__ == '__main__':
    unittest.main()
