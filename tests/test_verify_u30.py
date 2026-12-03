"""v3 U30 (Wave-3 audit): a goal file committed after the work must not turn honest ticks into CLAIMED, the cheat
(an old commit ticked after the goal was committed) stays CLAIMED, and plan/run tell you to commit the goal first."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, subprocess, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
from nightlane import gha, plan, run, verify  # noqa: E402
from test_verify import Repo, git, write  # noqa: E402  (Repo has no tests of its own)


class LateGoal(Repo):
    def setUp(self):
        super().setUp()
        # the base fixture commits a goal; this one wants a goal file that git first sees after the work
        self.goal = os.path.join(self.repo, 'plans', 'NIGHTLANE-late.md')

    def test_ticks_that_arrive_with_the_goal_file_are_verified_with_a_note(self):
        a = self.commit('U1 work', {'a.py': 'x = 1\n'})
        b = self.commit('U2 work', {'b.py': 'y = 2\n'})
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n- [x] U2 b. done: {b[:7]}\n- [ ] U3 c\n')
        self.commit('goal, committed after the lane')
        res = self.audit()
        self.assertEqual([r['status'] for r in res['units']], ['VERIFIED', 'VERIFIED'])
        self.assertIn('first committed', res['units'][0]['note'])
        self.assertEqual(res['summary']['undated'], 2)
        self.assertTrue(res['summary']['ok'])
        text = verify.render(res)
        self.assertIn('age is not checked', text)
        self.assertIn('commit the goal file before the lane starts', text)
        self.assertIn('age is not checked', verify.render_markdown(res))

    def test_an_old_sha_ticked_after_the_goal_was_committed_is_still_claimed(self):
        self.set_goal('- [ ] U1 a\n')
        self.commit('goal')
        self.set_goal(f'- [x] U1 a. done: {self.old[:7]}\n')
        r = self.row(self.audit(), 'U1')
        self.assertEqual(r['status'], 'CLAIMED')
        self.assertIn('predates the goal file', r['reason'])
        self.assertIsNone(r['note'])

    def test_a_retick_with_another_old_sha_is_claimed(self):
        a = self.commit('U1 work', {'a.py': 'x = 1\n'})
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n')
        self.commit('goal')
        self.set_goal(f'- [x] U1 a. done: {self.old[:7]}\n')  # swapped for a commit the goal never carried
        self.assertEqual(self.row(self.audit(), 'U1')['status'], 'CLAIMED')

    def test_other_notations_at_birth_count_too(self):
        a = self.commit('work', {'a.py': 'x\n'})
        self.set_goal(f'- [x] fix the parser (commit {a[:7]})\n')
        self.commit('checklist')
        res = self.audit()
        self.assertEqual(res['units'][0]['status'], 'VERIFIED')
        self.assertEqual(res['summary']['undated'], 1)

    def test_a_renamed_goal_file_uses_its_first_version(self):
        a = self.commit('U1 work', {'a.py': 'x\n'})
        old = os.path.join(self.repo, 'plans', 'OLD.md')
        write(old, f'- [x] U1 a. done: {a[:7]}\n')
        self.commit('goal under its first name')
        os.makedirs(os.path.dirname(self.goal), exist_ok=True)
        git(self.repo, 'mv', os.path.relpath(old, self.repo), os.path.relpath(self.goal, self.repo))
        self.commit('rename the goal')
        self.assertEqual(self.row(self.audit(), 'U1')['status'], 'VERIFIED')

    def test_the_action_passes_a_late_committed_goal(self):
        a = self.commit('U1 work', {'a.py': 'x\n'})
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n')
        self.commit('goal')
        tmp = os.path.join(self.tmp, 'rt'); os.makedirs(tmp)
        env = {'AP_GOAL': os.path.relpath(self.goal, self.repo), 'GITHUB_WORKSPACE': self.repo, 'RUNNER_TEMP': tmp,
               'GITHUB_OUTPUT': os.path.join(tmp, 'out'), 'GITHUB_STEP_SUMMARY': os.path.join(tmp, 'sum')}
        out = io.StringIO()
        self.assertEqual(gha.main(env, out), 0)
        self.assertNotIn('::warning', out.getvalue())
        with open(os.path.join(tmp, 'sum')) as f:
            self.assertIn('age is not checked', f.read())


class Reminders(Repo):
    def test_goal_untracked(self):
        self.assertFalse(run.goal_untracked(self.goal))  # the base fixture commits it
        loose = os.path.join(self.repo, 'plans', 'NIGHTLANE-x.md')
        write(loose, '- [ ] U1 a\n')
        self.assertTrue(run.goal_untracked(loose))
        outside = os.path.join(self.tmp, 'nogit', 'G.md')
        write(outside, '- [ ] U1 a\n')
        self.assertFalse(run.goal_untracked(outside))

    def test_plan_says_to_commit_the_goal_before_run(self):
        out = io.StringIO()
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        with mock.patch.dict(os.environ, NIGHTLANE_CONFIG=os.devnull):
            rc = plan.cli(['greet cli', '--verify', 'true'], out=out)
        self.assertEqual(rc, 0)
        text = out.getvalue()
        steps = text[text.index('next:'):]
        self.assertLess(steps.index('git add'), steps.index('nightlane run'))
        self.assertIn('git commit -m "goal: NIGHTLANE-greet-cli"', steps)

    def run_out(self, goal, *extra):
        out = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k not in ('TMUX', 'CMUX_SURFACE_ID', 'HERDR_PANE_ID', 'HERDR_ENV')}
        env.update(NIGHTLANE_CONFIG=os.devnull, HOME=self.tmp, NIGHTLANE_STATE_DIR=os.path.join(self.tmp, 'state'))
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(run, 'run_headless', return_value=0) as rh:
            rc = run.cli([goal, '--backend', 'headless', '--permission-mode', 'acceptEdits', '--cwd', self.repo,
                          '--allow-protected', *extra], out=out)  # v3 U35: the temp repo is on master
        return rc, out.getvalue(), rh

    def test_run_notes_an_untracked_goal(self):
        loose = os.path.join(self.repo, 'plans', 'NIGHTLANE-x.md')
        write(loose, '- [ ] U1 a\n')
        rc, text, rh = self.run_out(loose)
        self.assertEqual(rc, 0)
        self.assertTrue(rh.called)
        self.assertIn('the goal file is not committed yet', text)
        self.assertIn('git add', text)

    def test_run_is_quiet_for_a_committed_goal_and_on_dry_run(self):
        # a committed goal gets no "not committed" note, on a real run or a dry run
        self.assertNotIn('not committed', self.run_out(self.goal)[1])
        self.assertNotIn('not committed', self.run_out(self.goal, '--dry-run')[1])

    def test_run_is_quiet_for_a_committed_goal_and_says_it_on_dry_run(self):
        self.assertNotIn('not committed', self.run_out(self.goal)[1])
        loose = os.path.join(self.repo, 'plans', 'NIGHTLANE-x.md')
        write(loose, '- [ ] U1 a\n')
        # fix-first-run U3: --dry-run prints every warning a real run would; it only skips the actions
        self.assertIn('not committed', self.run_out(loose, '--dry-run')[1])


if __name__ == '__main__':
    unittest.main()
