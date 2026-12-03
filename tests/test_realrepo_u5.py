"""realrepo U5 (W67): running the same task again. An earlier lane for the task that never started (its branch has only
the one-command start's `goal: <name>` commit, no lane file, a clean worktree) is removed and the new lane takes its
name, instead of a new `…-2` beside it. One that did start (commits, a lane file, uncommitted work) is kept: the plan
says so and Enter (or --yes) starts a new lane beside it. A branch nightlane did not make is never touched.
Temp repos, a fake HOME and state dir; `run` is stubbed; never a real claude."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, time, unittest  # noqa: E402
from unittest import mock  # noqa: E402

from test_oneshot_u3 import TASK, Base, git  # noqa: E402
from nightlane import oneshot, worktree  # noqa: E402

SLUG = 'greet-function'
BRANCH = 'nightlane/' + SLUG


class Rerun(Base):
    def setUp(self):
        super().setUp()
        from nightlane import supervisor
        sup = os.path.join(self.state, 'supervisor')
        for p in (mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json'))):
            p.start()
            self.addCleanup(p.stop)

    def start(self, *extra, tty=False, answer=''):
        with mock.patch('nightlane.run.cli', return_value=0) as run, mock.patch('nightlane.supervisor.ensure'):
            rc, out, err, asked = self.run_cli([TASK, *extra], tty=tty, answer=answer)
        argv = run.call_args[0][0] if run.called else None
        return rc, out, err, asked, argv

    def lane(self, branch=BRANCH):
        return next(w for w in worktree.worktrees(self.repo) if w['branch'] == branch)

    def first(self):
        rc, _, err, _, argv = self.start('--yes')
        self.assertEqual(rc, 0, err)
        self.assertEqual(argv[argv.index('--branch') + 1], BRANCH)
        return self.lane()

    def test_a_lane_that_never_started_is_replaced_not_left_beside_a_2(self):
        old = self.first()
        rc, out, err, _, argv = self.start('--yes')
        self.assertEqual(rc, 0, err)
        self.assertEqual(argv[argv.index('--branch') + 1], BRANCH)
        self.assertNotIn(BRANCH + '-2', self.branches())
        # the `removed:` line below shows the branch was made again; W87: on this (not nightlane's own) repo the
        # lane has no `goal:` commit, only its start ref
        self.assertEqual(git(self.repo, 'log', '--format=%s', 'work..' + BRANCH), '')
        self.assertEqual(git(self.repo, 'rev-parse', 'refs/nightlane/start/' + BRANCH), git(self.repo, 'rev-parse', 'work'))
        self.assertTrue(os.path.isdir(old['path']))  # the same place, made again
        self.assertIn(f'earlier:    {BRANCH} never started', out)
        self.assertIn(f'removed: the earlier lane {BRANCH}', err)

    def test_dry_run_says_so_and_removes_nothing(self):
        self.first()
        old_sha = git(self.repo, 'rev-parse', BRANCH)
        rc, out, err, _, _ = self.start('--dry-run')
        self.assertEqual(rc, 0, err)
        self.assertIn(f'earlier:    {BRANCH} never started', out)
        self.assertIn(f'--branch {BRANCH} ', out)
        self.assertEqual(git(self.repo, 'rev-parse', BRANCH), old_sha)
        self.assertNotIn('removed:', err)

    def test_ctrl_c_at_the_question_removes_nothing(self):
        self.first()
        old_sha = git(self.repo, 'rev-parse', BRANCH)
        with mock.patch('nightlane.oneshot.agent_plan', side_effect=lambda t, text, *a, **k: (text, 'template')):
            rc, _, _, _, argv = self.start(tty=True, answer=KeyboardInterrupt())
        self.assertEqual(rc, 1)
        self.assertIsNone(argv)
        self.assertEqual(git(self.repo, 'rev-parse', BRANCH), old_sha)

    def assert_kept(self, why):
        old_sha = git(self.repo, 'rev-parse', BRANCH)
        rc, out, err, _, argv = self.start('--yes')
        self.assertEqual(rc, 0, err)
        self.assertEqual(argv[argv.index('--branch') + 1], BRANCH + '-2')
        self.assertEqual(git(self.repo, 'rev-parse', BRANCH), old_sha)
        self.assertIn(f'earlier:    {BRANCH} already ran on this task ({why})', out)
        self.assertIn('a new lane beside it', out)
        self.assertNotIn('removed:', err)

    def test_a_lane_with_commits_is_kept_and_a_new_one_starts_beside_it(self):
        wt = self.first()['path']
        with open(os.path.join(wt, 'greet.py'), 'w') as f:
            f.write('def greet(): pass\n')
        git(wt, 'add', 'greet.py')
        git(wt, 'commit', '-qm', 'feat: U1 greet')
        self.assert_kept('1 commit')

    def test_a_lane_that_wrote_a_lane_file_is_kept(self):
        wt = self.first()['path']
        goal = os.path.join(wt, '.claude', 'plans', 'active', f'NIGHTLANE-{SLUG}.md')
        self.assertTrue(os.path.exists(goal))
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, 'lane1.json'), 'w') as f:
            json.dump({'goal': goal, 'status': 'running'}, f)
        self.assert_kept('it has a lane file')

    def test_a_lane_with_uncommitted_work_is_kept(self):
        wt = self.first()['path']
        with open(os.path.join(wt, 'app.py'), 'w') as f:
            f.write('x = 2\n')
        self.assert_kept('uncommitted changes')

    def test_a_tab_launched_a_moment_ago_is_not_taken_for_a_failed_start(self):
        wt = self.first()['path']
        goal = os.path.join(wt, '.claude', 'plans', 'active', f'NIGHTLANE-{SLUG}.md')
        from nightlane import supervisor
        with supervisor.queue_locked() as q:
            q.setdefault('tabs', {})['%1'] = {'backend': 'tmux', 'goal': goal, 'launch': '/x.sh', 'ts': time.time()}
        self.assert_kept('its tab was launched under 2 minutes ago')

    def test_interactive_enter_starts_a_new_lane_beside_a_started_one(self):
        wt = self.first()['path']
        git(wt, 'commit', '-q', '--allow-empty', '-m', 'wip')
        with mock.patch('nightlane.oneshot.agent_plan', side_effect=lambda t, text, *a, **k: (text, 'template')):
            rc, _, err, asked, argv = self.start(tty=True, answer='')
        self.assertEqual(rc, 0, err)
        self.assertEqual(argv[argv.index('--branch') + 1], BRANCH + '-2')
        self.assertIn('Press Enter to start a new lane beside it', asked[-1])

    def test_a_branch_nightlane_did_not_make_is_never_touched(self):
        git(self.repo, 'branch', BRANCH)
        sha = git(self.repo, 'rev-parse', BRANCH)
        rc, out, err, _, argv = self.start('--yes')
        self.assertEqual(rc, 0, err)
        self.assertEqual(argv[argv.index('--branch') + 1], BRANCH + '-2')
        self.assertEqual(git(self.repo, 'rev-parse', BRANCH), sha)
        self.assertNotIn('earlier:', out)

    def test_every_never_started_lane_of_the_task_goes(self):
        self.first()
        two = os.path.join(self.state, 'worktrees', 'repo-' + SLUG + '-2')
        git(self.repo, 'worktree', 'add', '-q', '-b', BRANCH + '-2', two, 'work')
        git(two, 'commit', '-q', '--allow-empty', '-m', f'goal: {SLUG}-2')
        rc, out, err, _, argv = self.start('--yes')
        self.assertEqual(rc, 0, err)
        self.assertEqual(argv[argv.index('--branch') + 1], BRANCH)
        self.assertNotIn(BRANCH + '-2', self.branches())
        self.assertFalse(os.path.exists(two))
        self.assertEqual(err.count('removed: the earlier lane'), 2)


class Unit(Base):
    def test_earlier_lanes_lists_only_nightlane_made_branches(self):
        self.assertEqual(oneshot.earlier_lanes(self.repo, '.claude/plans/active', SLUG), [])


if __name__ == '__main__':
    unittest.main()
