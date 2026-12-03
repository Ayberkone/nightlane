"""bug-bash U2: verify / plan / init edge cases each give a clear one-line answer, never a traceback.

Walked: a tick whose sha is not in git, a sha on another branch, a ticked unit with no `verify:` line, a verify
that hangs, a renamed goal file, CRLF line endings, and a repo with no commits. Three answers were unclear and
are fixed here (no-commits repo in verify and init, the silent no-verify unit, a timeout without its limit); the
rest already answered well and are pinned so they stay that way.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, io, json, os, shutil, subprocess, tempfile, unittest

from nightlane import cli, verify


def run_cli(argv, cwd):
    out, err = io.StringIO(), io.StringIO()
    old = os.getcwd()
    try:
        os.chdir(cwd)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as e:
                rc = e.code
    finally:
        os.chdir(old)
    return rc, out.getvalue(), err.getvalue()


def git(d, *args):
    return subprocess.run(['git', '-C', d, '-c', 'user.email=t@t', '-c', 'user.name=t', *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def goal(sha, verify_cmd='true', eol='\n'):
    lines = ['# toy goal', '', '## Units', '- [x] U1 thing']
    if verify_cmd:
        lines.append(f'  - verify: `{verify_cmd}`')
    lines += [f'  - done: {sha}', '- [ ] U2 other', '']
    return eol.join(lines)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='bugbash-u2-')
        self.repo = os.path.join(self.tmp, 'toy')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q')
        git(self.repo, 'checkout', '-q', '-b', 'main')

    def tearDown(self):
        shutil.rmtree(self.tmp, True)

    def write(self, name, text):
        with open(os.path.join(self.repo, name), 'w', newline='') as f:
            f.write(text)

    def commit(self, msg, name=None):
        if name:
            self.write(name, msg)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', msg)
        return git(self.repo, 'rev-parse', '--short', 'HEAD')

    def verify(self, *args):
        rc, out, err = run_cli(['verify', *args], cwd=self.repo)
        self.assertNotIn('Traceback', out + err)
        return rc, out, err


class NoCommits(Base):
    def test_verify_says_the_repo_has_no_commits(self):
        self.write('g.md', goal('deadbeef1234'))
        rc, out, _ = self.verify('g.md')
        self.assertEqual(rc, 1)
        self.assertIn('sha deadbeef1234 is not a commit in this repo; the repo has no commits yet', out)

    def test_once_there_is_a_commit_the_hint_goes(self):
        self.write('g.md', goal('deadbeef1234'))
        self.commit('start')
        rc, out, _ = self.verify('g.md')
        self.assertEqual(rc, 1)
        self.assertIn('sha deadbeef1234 is not a commit in this repo', out)
        self.assertNotIn('no commits yet', out)

    def test_init_notes_that_a_lane_needs_a_commit(self):
        rc, out, err = run_cli(['init'], cwd=self.repo)
        self.assertEqual(rc, 0, err)
        self.assertNotIn('Traceback', out + err)
        self.assertIn('has no commits yet', out)
        self.assertIn('git add -A && git commit -m start', out)
        self.assertNotIn('not a git repository', out)

    def test_init_with_a_commit_has_no_note(self):
        self.commit('start')
        rc, out, _ = run_cli(['init'], cwd=self.repo)
        self.assertEqual(rc, 0)
        self.assertNotIn('no commits yet', out)

    def test_plan_works_in_a_repo_with_no_commits(self):
        rc, out, err = run_cli(['plan', 'add a thing', '--template', '--stdout'], cwd=self.repo)
        self.assertEqual(rc, 0, err)
        self.assertNotIn('Traceback', out + err)
        self.assertIn('# add a thing', out)


class Shas(Base):
    def test_a_sha_on_another_branch_is_flagged(self):
        self.commit('start')
        git(self.repo, 'checkout', '-q', '-b', 'side')
        side = self.commit('feat: U1 thing', 'a.txt')
        git(self.repo, 'checkout', '-q', 'main')
        self.write('g.md', goal(side))
        self.commit('goal')
        rc, out, _ = self.verify('g.md')
        self.assertIn("suspicious: not in HEAD's history", out)

    def test_a_sha_not_in_git_is_claimed_with_one_line(self):
        self.commit('start')
        self.write('g.md', goal('0123456789ab'))
        self.commit('goal')
        rc, out, _ = self.verify('g.md')
        self.assertEqual(rc, 1)
        self.assertIn('CLAIMED  U1  (sha 0123456789ab is not a commit in this repo)', out)


class VerifyLines(Base):
    def setUp(self):
        super().setUp()
        self.commit('start')
        self.write('g.md', goal('HEAD'))
        self.sha = self.commit('feat: U1 thing', 'a.txt')

    def test_a_unit_with_no_verify_line_says_so_when_asked_to_run(self):
        self.write('g.md', goal(self.sha, verify_cmd=None))
        rc, out, _ = self.verify('g.md', '--run-verify')
        self.assertEqual(rc, 0)
        self.assertIn('no `verify:` line, so nothing was run for this unit', out)

    def test_without_run_verify_there_is_no_such_line(self):
        self.write('g.md', goal(self.sha, verify_cmd=None))
        rc, out, _ = self.verify('g.md')
        self.assertNotIn('no `verify:` line', out)

    def test_a_hanging_verify_names_its_limit(self):
        self.write('g.md', goal(self.sha, verify_cmd='sleep 30'))
        rc, out, _ = self.verify('g.md', '--run-verify', '--timeout', '1')
        self.assertEqual(rc, 1)
        self.assertIn('verify command failed (timed out after 1 s)', out)
        self.assertIn('verify timed out after 1 s: sleep 30', out)

    def test_markdown_names_the_limit_too(self):
        self.write('g.md', goal(self.sha, verify_cmd='sleep 30'))
        rc, out, _ = self.verify('g.md', '--run-verify', '--timeout', '1', '--markdown')
        self.assertIn('verify timed out after 1 s', out)

    def test_json_keeps_timeout_a_bool(self):
        self.write('g.md', goal(self.sha, verify_cmd='sleep 30'))
        rc, out, _ = self.verify('g.md', '--run-verify', '--timeout', '1', '--json')
        vr = json.loads(out)['units'][0]['verify_result']
        self.assertIs(vr['timeout'], True)
        self.assertEqual(vr['limit'], 1)

    def test_crlf_goal_reads_like_lf(self):
        self.write('c.md', goal(self.sha, eol='\r\n'))
        rc, out, _ = self.verify('c.md', '--run-verify')
        self.assertEqual(rc, 0, out)
        self.assertIn('VERIFIED U1', out)
        self.assertIn('verify passed: true', out)
        self.assertNotIn('\r', out)

    def test_timed_out_without_a_limit_stays_short(self):
        self.assertEqual(verify.timed_out({'timeout': True}), 'timed out')


class Renamed(Base):
    def test_a_renamed_goal_keeps_its_age(self):
        self.commit('start')
        self.write('g.md', goal('HEAD'))
        self.commit('goal')
        sha = self.commit('feat: U1 thing', 'a.txt')
        self.write('g.md', goal(sha))
        self.commit('tick')
        git(self.repo, 'mv', 'g.md', 'g2.md')
        self.commit('rename')
        rc, out, _ = self.verify('g2.md')
        self.assertEqual(rc, 0, out)
        self.assertIn('VERIFIED U1', out)
        self.assertNotIn('predates', out)


if __name__ == '__main__':
    unittest.main()
