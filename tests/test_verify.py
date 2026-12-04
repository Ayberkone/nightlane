"""v3 U13: `nightlane verify` — VERIFIED vs CLAIMED ticks for any repo + goal file, suspicious flags, --run-verify."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shutil, subprocess, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import cli as apcli, goalfile, verify  # noqa: E402


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@example.com')
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True,
                          env=env).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        git(self.repo, 'config', 'core.hooksPath', os.devnull)
        write(os.path.join(self.repo, 'old.txt'), 'before the goal\n')
        self.old = self.commit('old work')
        self.goal = os.path.join(self.repo, 'docs', 'GOAL.md')
        write(self.goal, '# goal\n- [ ] U1 a\n')
        self.goal_sha = self.commit('add goal')

    def commit(self, msg, files=None):
        for name, text in (files or {}).items():
            write(os.path.join(self.repo, name), text)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', msg)
        return git(self.repo, 'rev-parse', 'HEAD')

    def commit_sha(self, msg, files, n):
        """A commit whose n-char short sha has a digit: shas follow the clock, and about 1 in 1000 short shas is
        all letters, which nightlane rightly does not read as a sha (30 Nov: the suite went red once on that)."""
        sha = self.commit(msg, files)
        i = 0
        while not any(ch.isdigit() for ch in sha[:n]):
            i += 1
            git(self.repo, 'commit', '-q', '--amend', '--allow-empty', '-m', f'{msg} {i}')
            sha = git(self.repo, 'rev-parse', 'HEAD')
        return sha[:n]

    def set_goal(self, text):
        write(self.goal, text)

    def audit(self, **kw):
        return verify.audit(self.goal, **kw)

    def row(self, res, uid):
        return next(r for r in res['units'] if r['id'] == uid)


class Statuses(Repo):
    def test_real_sha_is_verified(self):
        a = self.commit('U1 work', {'a.py': 'x = 1\n'})
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n- [ ] U2 b\n')
        res = self.audit()
        r = self.row(res, 'U1')
        self.assertEqual(r['status'], 'VERIFIED')
        self.assertEqual(r['flags'], [])
        self.assertEqual(r['commit']['subject'], 'U1 work')
        self.assertTrue(res['summary']['ok'])
        self.assertEqual(res['summary']['open'], 1)

    def test_no_sha_unknown_sha_and_old_sha_are_claimed(self):
        self.set_goal(f'- [x] U1 a\n- [x] U2 b. done: deadbee\n- [x] U3 c. done: {self.old[:7]}\n')
        res = self.audit()
        self.assertEqual([r['status'] for r in res['units']], ['CLAIMED'] * 3)
        self.assertIn('add `done: <sha>`', self.row(res, 'U1')['reason'])
        self.assertIn('not a commit', self.row(res, 'U2')['reason'])
        self.assertIn('predates the goal file', self.row(res, 'U3')['reason'])
        self.assertFalse(res['summary']['ok'])
        self.assertEqual(res['summary']['claimed'], 3)

    def test_the_goal_commit_itself_is_not_too_old(self):
        self.set_goal(f'- [x] U1 a. done: {self.goal_sha[:7]}\n')
        self.assertEqual(self.row(self.audit(), 'U1')['status'], 'VERIFIED')

    def test_untracked_goal_skips_the_age_check(self):
        other = os.path.join(self.repo, 'NEW-GOAL.md')
        write(other, f'- [x] U1 a. done: {self.old[:7]}\n')
        res = verify.audit(other)
        self.assertIsNone(res['goal_added'])
        self.assertEqual(res['units'][0]['status'], 'VERIFIED')
        self.assertIn('not tracked', verify.render(res))

    def test_split_unit_ids(self):
        a = self.commit('U5a work', {'a.py': '1\n'})
        self.set_goal(f'- [x] U5a split. done: {a[:7]}\n- [ ] U5b rest after:U5a\n')
        res = self.audit()
        self.assertEqual(res['units'][0]['id'], 'U5a')
        self.assertEqual(goalfile.parse_goal(self.goal)['ready'], ['U5b'])


class ForeignNotation(Repo):
    """U21: goal files written by other tools tick with `commit <sha>`, `(sha)` etc., often without ids."""

    def test_other_sha_notations_are_read_when_done_is_missing(self):
        a = self.commit_sha('parser', {'a.py': 'x = 1\n'}, 7)
        b = self.commit_sha('flag', {'b.py': 'y = 2\n'}, 7)
        c = self.commit_sha('docs', {'c.md': 'z\n'}, 9)
        self.set_goal(f'- [x] Add parser — commit {a}\n- [x] Add flag ({b})\n- [x] Docs `{c}`\n'
                      f'- [x] Old (abc1234)\n- [x] Words (facade) and [added]\n- [ ] Open\n')
        res = self.audit()
        st = {r['title']: (r['status'], r['sha'], r['sha_from']) for r in res['units']}
        self.assertEqual(st[f'Add parser — commit {a}'], ('VERIFIED', a, f'commit {a}'))
        self.assertEqual(st[f'Add flag ({b})'], ('VERIFIED', b, f'({b})'))
        self.assertEqual(st[f'Docs `{c}`'][0], 'VERIFIED')
        self.assertEqual(st['Old (abc1234)'][0], 'CLAIMED')                 # read, but git doesn't know it
        self.assertEqual(st['Words (facade) and [added]'], ('CLAIMED', None, None))   # no digit: not a sha
        text = verify.render(res)
        self.assertIn('✓ VERIFIED Add parser  ', text)                      # the sha tag is not in the name
        self.assertIn('✓ VERIFIED Add flag  ', text)
        self.assertIn('note: 4 shas read from another notation', text)

    def test_done_wins_over_other_notations(self):
        a = self.commit('real', {'a.py': 'x\n'})[:7]
        self.set_goal(f'- [x] U1 see commit deadbee1. done: {a}\n')
        r = self.row(self.audit(), 'U1')
        self.assertEqual((r['status'], r['sha'], r['sha_from']), ('VERIFIED', a, None))
        self.assertNotIn('another notation', verify.render(self.audit()))


class Suspicious(Repo):
    def test_same_sha_on_two_units(self):
        a = self.commit('work', {'a.py': '1\n'})
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n- [x] U2 b. done: {a}\n')
        res = self.audit()
        self.assertIn('same sha as U2', self.row(res, 'U1')['flags'])
        self.assertIn('same sha as U1', self.row(res, 'U2')['flags'])
        self.assertTrue(res['summary']['ok'])  # flagged, not failed
        self.assertEqual(res['summary']['suspicious'], 2)

    def test_empty_and_bookkeeping_only_commits(self):
        e = self.commit('nothing')
        t = self.commit('tick', {'docs/GOAL-PROGRESS.md': 'did it\n'})
        self.set_goal(f'- [x] U1 a. done: {e[:7]}\n- [x] U2 b. done: {t[:7]}\n')
        res = self.audit()
        self.assertIn('empty commit (touches no files)', self.row(res, 'U1')['flags'])
        self.assertIn('only touches the goal/progress files', self.row(res, 'U2')['flags'])

    def test_commit_off_head(self):
        base = git(self.repo, 'rev-parse', '--abbrev-ref', 'HEAD')
        git(self.repo, 'checkout', '-q', '-b', 'side')
        s = self.commit('side work', {'s.py': '1\n'})
        git(self.repo, 'checkout', '-q', base)
        self.set_goal(f'- [x] U1 a. done: {s[:7]}\n')
        r = self.row(self.audit(), 'U1')
        self.assertEqual(r['status'], 'VERIFIED')
        self.assertIn("not in HEAD's history", r['flags'])


class RunVerify(Repo):
    def test_commands_only_run_when_asked(self):
        a = self.commit('w', {'a.py': '1\n'})
        marker = os.path.join(self.tmp, 'ran')
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n  - verify: touch {marker}\n')
        res = self.audit()
        self.assertFalse(os.path.exists(marker))
        self.assertIsNone(res['units'][0]['verify_result'])
        res = self.audit(run_verify_cmds=True)
        self.assertTrue(os.path.exists(marker))
        self.assertTrue(res['units'][0]['verify_result']['ok'])
        self.assertEqual(res['summary']['verify_ran'], 1)

    def test_failing_and_slow_commands_turn_a_tick_claimed(self):
        a = self.commit('w', {'a.py': '1\n'})
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n  - verify: echo boom; exit 3\n'
                      f'- [x] U2 b. done: {a[:7]}\n  - verify: sleep 5\n'
                      f'- [x] U3 c. done: {a[:7]}\n  - verify: test -f a.py\n')
        res = self.audit(run_verify_cmds=True, timeout=1)
        self.assertEqual(self.row(res, 'U1')['status'], 'CLAIMED')
        self.assertIn('exit 3', self.row(res, 'U1')['reason'])
        self.assertIn('boom', self.row(res, 'U1')['verify_result']['tail'])
        self.assertIn('timed out', self.row(res, 'U2')['reason'])
        self.assertEqual(self.row(res, 'U3')['status'], 'VERIFIED')  # runs in the repo root


class Cli(Repo):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = apcli.main(['verify', *args])
        return rc, out.getvalue(), err.getvalue()

    def test_exit_codes_and_text(self):
        a = self.commit('U1 work', {'a.py': '1\n'})
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n')
        rc, out, _ = self.run_cli(self.goal)
        self.assertEqual(rc, 0)
        self.assertIn('✓ VERIFIED U1', out)
        self.assertIn('1/1 ticks proven by git, 0 only claimed', out)
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n- [x] U2 b\n')
        rc, out, _ = self.run_cli(self.goal)
        self.assertEqual(rc, 1)
        self.assertIn('✗ CLAIMED  U2', out)

    def test_json_and_repo_flag(self):
        outside = os.path.join(self.tmp, 'GOAL.md')
        a = self.commit('w', {'a.py': '1\n'})
        write(outside, f'- [x] U1 a. done: {a[:7]}\n')
        rc, out, _ = self.run_cli(outside, '--repo', self.repo, '--json')
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data['repo'], self.repo)
        self.assertEqual(data['units'][0]['status'], 'VERIFIED')

    def test_usage_errors(self):
        empty = os.path.join(self.tmp, 'empty')  # easy-verify U1: no argument finds a plan; nothing to find → 2
        os.makedirs(empty)
        here = os.getcwd()
        os.chdir(empty)
        try:
            self.assertEqual(self.run_cli()[0], 2)
        finally:
            os.chdir(here)
        self.assertEqual(self.run_cli('--bogus')[0], 2)
        self.assertEqual(self.run_cli(os.path.join(self.tmp, 'missing.md'))[0], 2)
        nogit = os.path.join(self.tmp, 'plain')
        write(os.path.join(nogit, 'G.md'), '- [x] U1 a\n')
        rc, _, err = self.run_cli(os.path.join(nogit, 'G.md'), '--repo', nogit)
        self.assertEqual(rc, 2)
        self.assertIn('not a git repo', err)
        self.assertEqual(self.run_cli('--help')[0], 0)


if __name__ == '__main__':
    unittest.main()
