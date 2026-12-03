"""v3 U34: `verify --run-verify --at-commit` (each verify in a temp worktree at the unit's commit, removed
afterwards even on a timeout) and `--unit-age` (a tick older than the commit that added its unit line)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, sys, tempfile, time, unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from test_verify import Repo, git, write  # noqa: E402
from nightlane import gha, verify  # noqa: E402

ROOT = os.path.abspath(os.path.join(HERE, '..'))


class AtCommit(Repo):
    def setUp(self):
        super().setUp()
        self.scratch = os.path.join(self.tmp, 'scratch')
        os.makedirs(self.scratch)
        p = mock.patch('tempfile.tempdir', self.scratch)
        p.start()
        self.addCleanup(p.stop)
        # U1 ships flag.txt = one; later work changes it, so U1's verify only passes at U1's own commit
        self.u1 = self.commit('U1 work', {'flag.txt': 'one\n'})
        self.u2 = self.commit('U2 work', {'flag.txt': 'two\n'})
        self.set_goal(f'- [x] U1 a. done: {self.u1[:7]} verify: grep -q one flag.txt\n'
                      f'- [x] U2 b. done: {self.u2[:7]} verify: grep -q two flag.txt\n'
                      '- [x] U3 c. done: deadbee verify: true\n')
        self.commit('tick')

    def worktrees(self):
        return [l for l in git(self.repo, 'worktree', 'list', '--porcelain').splitlines() if l.startswith('worktree ')]

    def test_runs_at_each_units_commit_and_cleans_up(self):
        res = self.audit(run_verify_cmds=True, at_commit=True)
        u1, u2, u3 = (self.row(res, u) for u in ('U1', 'U2', 'U3'))
        self.assertEqual((u1['status'], u2['status']), ('VERIFIED', 'VERIFIED'))
        self.assertTrue(u1['verify_result']['ok'])
        self.assertEqual(u1['verify_result']['at'], self.u1[:12])
        self.assertEqual(u2['verify_result']['at'], self.u2[:12])
        self.assertIsNone(u3['verify_result'])      # nothing to check out; already CLAIMED
        self.assertEqual(u3['status'], 'CLAIMED')
        self.assertTrue(res['summary']['verify_at_commit'])
        self.assertEqual(res['summary']['verify_ran'], 2)
        self.assertEqual(len(self.worktrees()), 1)
        self.assertEqual(os.listdir(self.scratch), [])
        self.assertEqual(git(self.repo, 'status', '--porcelain'), '')

    def test_on_the_checkout_the_old_unit_fails(self):
        res = self.audit(run_verify_cmds=True)
        self.assertEqual(self.row(res, 'U1')['status'], 'CLAIMED')
        self.assertNotIn('at', self.row(res, 'U1')['verify_result'])
        self.assertFalse(res['summary']['verify_at_commit'])

    def test_failure_at_its_commit_is_claimed(self):
        self.set_goal(f'- [x] U1 a. done: {self.u1[:7]} verify: grep -q two flag.txt\n')
        res = self.audit(run_verify_cmds=True, at_commit=True)
        r = self.row(res, 'U1')
        self.assertEqual(r['status'], 'CLAIMED')
        self.assertIn('verify command failed (exit 1)', r['reason'])
        self.assertEqual(len(self.worktrees()), 1)

    def test_timeout_kills_the_group_and_removes_the_worktree(self):
        self.set_goal(f'- [x] U1 a. done: {self.u1[:7]} verify: (sleep 30; touch late) & sleep 30\n')
        t0 = time.monotonic()
        res = self.audit(run_verify_cmds=True, at_commit=True, timeout=1)
        self.assertLess(time.monotonic() - t0, 15)
        r = self.row(res, 'U1')
        self.assertTrue(r['verify_result']['timeout'])
        self.assertEqual(r['status'], 'CLAIMED')
        self.assertEqual(len(self.worktrees()), 1)
        self.assertEqual(os.listdir(self.scratch), [])

    def test_worktree_add_failure_is_reported_and_cleaned(self):
        real = verify._git_run

        def fake(repo, *args):
            if args[:2] == ('worktree', 'add'):
                return verify.subprocess.CompletedProcess(args, 128, '', 'fatal: boom')
            return real(repo, *args)
        with mock.patch.object(verify, '_git_run', side_effect=fake):
            r = verify.run_verify_at('true', self.repo, self.u1, 5)
        self.assertFalse(r['ok'])
        self.assertIn('fatal: boom', r['tail'])
        self.assertEqual(os.listdir(self.scratch), [])

    def test_text_markdown_and_cli(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = verify.cli([self.goal, '--run-verify', '--at-commit'])
        self.assertEqual(rc, 1)  # U3 is claimed
        self.assertIn(f'verify passed at {self.u1[:7]}: grep -q one flag.txt', out.getvalue())
        self.assertIn('2 verify commands run at their commits', out.getvalue())
        md = verify.render_markdown(self.audit(run_verify_cmds=True, at_commit=True))
        self.assertIn(f'verify passed at {self.u1[:7]}', md)
        self.assertIn("at each unit's own commit (temp worktrees)", md)
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            self.assertEqual(verify.cli([self.goal, '--at-commit']), 2)
        self.assertIn('--at-commit needs --run-verify', err.getvalue())


class UnitAge(Repo):
    def test_tick_older_than_its_unit_line_is_claimed(self):
        early = self.commit('early work', {'e.py': 'x\n'})
        self.set_goal('# goal\n- [ ] U1 a\n- [ ] U2 b\n')
        line = self.commit('add U2')
        u1 = self.commit('U1 work', {'a.py': 'x\n'})
        self.set_goal(f'# goal\n- [x] U1 a. done: {u1[:7]}\n- [x] U2 b. done: {early[:7]}\n')
        self.commit('ticks')
        plain = self.audit()
        self.assertEqual(self.row(plain, 'U2')['status'], 'VERIFIED')   # newer than the goal file
        res = self.audit(unit_age=True)
        r2 = self.row(res, 'U2')
        self.assertEqual(r2['status'], 'CLAIMED')
        self.assertEqual(r2['reason'], f'{early[:7]} predates the line that added U2 ({line[:7]})')
        self.assertEqual(r2['unit_added'], line[:12])
        r1 = self.row(res, 'U1')
        self.assertEqual((r1['status'], r1['unit_added']), ('VERIFIED', self.goal_sha[:12]))
        self.assertEqual(res['summary']['unit_dated'], 2)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(verify.cli([self.goal, '--unit-age']), 1)
        self.assertIn('2 ticks dated by their unit line', out.getvalue())

    def test_ambiguous_or_unknown_births_are_skipped(self):
        early = self.commit('early', {'e.py': 'x\n'})
        self.set_goal('# goal\n- [ ] U1 a\n- [ ] U2 b\n')
        self.commit('add U2')
        self.set_goal('# goal\n- [ ] U1 a\n')
        self.commit('drop U2')
        self.set_goal('# goal\n- [ ] U1 a\n- [ ] U2 b again\n')
        self.commit('re-add U2')
        # U3 arrived already ticked; prose mentioning "- [ ] U4" mid-line is not a unit line
        self.set_goal(f'# goal\nsee `- [ ] U4 x`\n- [ ] U1 a\n- [x] U2 b. done: {early[:7]}\n'
                      f'- [x] U3 c. done: {early[:7]}\n')
        self.commit('ticks')
        self.assertIsNone(verify.unit_added(self.repo, 'docs/GOAL.md', 'U2'))
        self.assertIsNone(verify.unit_added(self.repo, 'docs/GOAL.md', 'U3'))
        self.assertIsNone(verify.unit_added(self.repo, 'docs/GOAL.md', 'U4'))
        self.assertIsNone(verify.unit_added(self.repo, 'docs/GOAL.md', None))
        res = self.audit(unit_age=True)
        self.assertEqual([self.row(res, u)['status'] for u in ('U2', 'U3')], ['VERIFIED', 'VERIFIED'])

    def test_id_prefix_does_not_match(self):
        self.set_goal('# goal\n- [ ] U1 a\n- [ ] U10 ten\n')
        ten = self.commit('add U10')
        self.assertEqual(verify.unit_added(self.repo, 'docs/GOAL.md', 'U1'), self.goal_sha)
        self.assertEqual(verify.unit_added(self.repo, 'docs/GOAL.md', 'U10'), ten)


class Action(AtCommit):
    def env(self, **kw):
        out = os.path.join(self.tmp, 'out.txt')
        return dict({'AP_GOAL': self.goal, 'RUNNER_TEMP': self.tmp, 'GITHUB_OUTPUT': out}, **kw)

    def test_at_commit_and_unit_age_inputs(self):
        buf = io.StringIO()
        self.assertEqual(gha.main(self.env(AP_RUN_VERIFY='true', AP_AT_COMMIT='true', AP_UNIT_AGE='true',
                                           AP_FAIL_ON_CLAIMED='false'), out=buf), 0)
        with open(os.path.join(self.tmp, 'nightlane-verify.json')) as f:
            res = json.load(f)
        self.assertTrue(res['summary']['verify_at_commit'])
        self.assertTrue(res['summary']['unit_age'])
        self.assertEqual(next(r for r in res['units'] if r['id'] == 'U1')['verify_result']['at'], self.u1[:12])
        buf = io.StringIO()
        self.assertEqual(gha.main(self.env(AP_AT_COMMIT='true'), out=buf), 2)
        self.assertIn('at-commit needs run-verify', buf.getvalue())
        self.assertEqual(gha.main(self.env(AP_UNIT_AGE='maybe'), out=io.StringIO()), 2)

    def test_action_yml_declares_them(self):
        with open(os.path.join(ROOT, 'action.yml')) as f:
            t = f.read()
        for name in ('at-commit', 'unit-age'):
            self.assertIn(f'\n  {name}:\n', t)
            self.assertIn(f'AP_{name.upper().replace("-", "_")}: ${{{{ inputs.{name} }}}}', t)


if __name__ == '__main__':
    unittest.main()
