"""fix-verify-flags U2: `nightlane verify --strict` exits 1 when any tick is suspicious or only claimed; plain verify keeps
today's exit codes. The GitHub Action takes the input `strict` (default false), passed through gha.py."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, re, sys, unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import gha, verify  # noqa: E402
from test_verify import Repo, git  # noqa: E402


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


class Strict(Repo):
    def repro(self):
        """launch-check.md's repro: U1 and U2 share a sha, U3's commit sits on a side branch."""
        s1 = self.commit('feat: U1 b', {'b': 'b\n'})
        git(self.repo, 'checkout', '-qb', 'side')
        s3 = self.commit('feat: U3 c', {'c': 'c\n'})
        git(self.repo, 'checkout', '-q', '-')
        self.set_goal(f'- [x] U1 one\n  - done: {s1[:7]}\n- [x] U2 two\n  - done: {s1[:7]}\n'
                      f'- [x] U3 three\n  - done: {s3[:7]}\n')

    def clean(self):
        s1 = self.commit('feat: U1 b', {'b': 'b\n'})
        self.set_goal(f'- [x] U1 one. done: {s1[:7]}\n')

    def cli(self, *args, goals=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = verify.cli([*(goals or [self.goal]), '--repo', self.repo, *args])
        return rc, out.getvalue(), err.getvalue()

    # -- the CLI --
    def test_plain_verify_keeps_exit_0_on_suspicious(self):
        self.repro()
        self.assertEqual(self.cli()[0], 0)

    def test_strict_exits_1_on_suspicious_and_says_why(self):
        self.repro()
        rc, out, err = self.cli('--strict')
        self.assertEqual(rc, 1)
        self.assertIn('! 3/3 ticks found in git, 3 suspicious', out)
        self.assertIn('--strict: 3 suspicious ticks', err)

    def test_strict_exits_1_on_claimed(self):
        s1 = self.commit('feat: U1 b', {'b': 'b\n'})
        self.set_goal(f'- [x] U1 one. done: {s1[:7]}\n- [x] U2 two. done: deadbee\n')
        self.assertEqual(self.cli()[0], 1)
        self.assertEqual(self.cli('--strict')[0], 1)

    def test_strict_clean_pass_exits_0_and_is_quiet(self):
        self.clean()
        rc, out, err = self.cli('--strict')
        self.assertEqual(rc, 0)
        self.assertEqual(err, '')
        self.assertIn('✓ 1/1 ticks proven by git', out)

    def test_strict_with_json_and_markdown(self):
        self.repro()
        self.assertEqual(self.cli('--strict', '--json')[0], 1)
        self.assertEqual(self.cli('--strict', '--markdown')[0], 1)

    def test_strict_covers_every_goal_file(self):
        self.clean()
        other = os.path.join(self.repo, 'docs', 'OTHER.md')
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'feat: U1 empty')  # nothing staged: an empty commit
        e = git(self.repo, 'rev-parse', 'HEAD').strip()
        with open(other, 'w', encoding='utf-8') as f:
            f.write(f'- [x] U1 one. done: {e[:7]}\n')
        self.assertEqual(self.cli(goals=[self.goal, other])[0], 0)
        self.assertEqual(self.cli('--strict', goals=[self.goal, other])[0], 1)

    def test_unreadable_goal_still_exits_2(self):
        rc, _, _ = self.cli('--strict', goals=[os.path.join(self.tmp, 'missing.md')])
        self.assertEqual(rc, 2)

    def test_usage_names_strict(self):
        self.assertIn('--strict', verify.USAGE)
        self.assertRegex(verify.USAGE, r'exit:.*--strict')

    # -- the Action --
    def gha(self, **ap):
        tmp = os.path.join(self.tmp, 'rt')
        os.makedirs(tmp, exist_ok=True)
        env = {'AP_GOAL': os.path.relpath(self.goal, self.repo), 'GITHUB_WORKSPACE': self.repo, 'RUNNER_TEMP': tmp,
               'GITHUB_OUTPUT': os.path.join(tmp, 'out'), 'GITHUB_STEP_SUMMARY': os.path.join(tmp, 'sum')}
        env.update({'AP_' + k.upper(): v for k, v in ap.items()})
        out = io.StringIO()
        return gha.main(env, out), out.getvalue()

    def test_action_strict_off_by_default(self):
        self.repro()
        rc, log = self.gha()
        self.assertEqual(rc, 0)
        self.assertIn('::warning file=docs/GOAL.md,title=suspicious U1::', log)  # flags are annotated either way

    def test_action_strict_true_fails_on_suspicious(self):
        self.repro()
        rc, log = self.gha(strict='true')
        self.assertEqual(rc, 1)
        self.assertIn('::error title=nightlane verify::strict: 3 suspicious ticks', log)

    def test_action_strict_fails_on_claimed_even_with_fail_on_claimed_false(self):
        s1 = self.commit('feat: U1 b', {'b': 'b\n'})
        self.set_goal(f'- [x] U1 one. done: {s1[:7]}\n- [x] U2 two. done: deadbee\n')
        self.assertEqual(self.gha(fail_on_claimed='false')[0], 0)
        self.assertEqual(self.gha(fail_on_claimed='false', strict='true')[0], 1)

    def test_action_strict_clean_pass(self):
        self.clean()
        rc, log = self.gha(strict='true')
        self.assertEqual(rc, 0)
        self.assertNotIn('::error', log)

    def test_action_strict_bad_value_is_an_input_error(self):
        self.clean()
        rc, log = self.gha(strict='maybe')
        self.assertEqual(rc, 2)
        self.assertIn('strict must be true or false', log)

    def test_action_yml_has_the_input(self):
        t = read(os.path.join(ROOT, 'action.yml'))
        self.assertRegex(t, r"\n  strict:\n(    .*\n)*?    default: 'false'\n")
        self.assertIn('AP_STRICT: ${{ inputs.strict }}', t)

    def test_docs_name_strict(self):
        self.assertIn('`strict`', read(os.path.join(ROOT, 'docs', 'reference', 'github-action.md')))
        cli = read(os.path.join(ROOT, 'docs', 'reference', 'cli.md'))
        self.assertIn('--strict', cli)
        self.assertTrue(re.search(r'Exit codes:.*--strict', cli), 'the exit-code line names --strict')


if __name__ == '__main__':
    unittest.main()
