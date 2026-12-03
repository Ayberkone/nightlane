"""W87: a lane on another repo committed its goal + progress files (.claude/plans/active/NIGHTLANE-*.md) into the
branch (humanize lane: the `goal:` commit, and a "U4" commit of only those files), so a PR from that branch carried
them. On a repo that is not nightlane's own, the start now keeps them out of git (the repo's `info/exclude`) and
records the lane's start as `refs/nightlane/start/<branch>`, which `verify` dates ticks against instead of the goal
commit. Nightlane's own repo still commits them (`goal: <name>`)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os, shutil, subprocess, tempfile, types, unittest  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import oneshot, run, verify, worktree  # noqa: E402

GOAL_DIR = os.path.join('.claude', 'plans', 'active')


def git(d, *args):
    return subprocess.run(['git', '-C', d, *args], capture_output=True, text=True, check=True).stdout.strip()


class PlanFilesOut(unittest.TestCase):
    def repo(self, own=False):
        d = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        git(d, 'init', '-q', '-b', 'main')
        git(d, 'config', 'user.email', 't@example.com')
        git(d, 'config', 'user.name', 't')
        git(d, 'config', 'commit.gpgsign', 'false')
        with open(os.path.join(d, 'README.md'), 'w') as f:
            f.write('hi\n')
        if own:
            os.makedirs(os.path.join(d, 'nightlane'))
            with open(os.path.join(d, 'nightlane', '__init__.py'), 'w') as f:
                f.write('')
            with open(os.path.join(d, 'pyproject.toml'), 'w') as f:
                f.write('[project]\nname = "nightlane"\n')
        git(d, 'add', '-A')
        git(d, 'commit', '-q', '-m', 'first')
        return d

    def start(self, root, name='x'):
        goal = os.path.join(root, GOAL_DIR, f'NIGHTLANE-{name}.md')
        wt_path = os.path.join(os.path.realpath(tempfile.mkdtemp()), 'wt')
        self.addCleanup(shutil.rmtree, os.path.dirname(wt_path), True)
        self.addCleanup(subprocess.run, ['git', '-C', root, 'worktree', 'remove', '--force', wt_path],
                        capture_output=True)
        task = types.SimpleNamespace(until=None, for_='2h', pr=False)
        real = worktree.ensure
        with mock.patch('nightlane.worktree.ensure', lambda g, c, b: real(g, c, b, wt_path)), \
                mock.patch('nightlane.run.cli', return_value=1), mock.patch('sys.stderr'):
            oneshot.start_lane(task, name, '# x\n\n## Units\n\n- [ ] U1 One thing\n', goal, root,
                               f'nightlane/{name}', 'headless')
        return wt_path, os.path.join(wt_path, GOAL_DIR, f'NIGHTLANE-{name}.md')

    def test_foreign_lane_branch_has_no_plan_file_commit(self):
        root = self.repo()
        wt, goal = self.start(root)
        self.assertTrue(os.path.isfile(goal))
        self.assertEqual(git(root, 'log', '--format=%s', 'main..nightlane/x'), '')
        self.assertEqual(git(wt, 'status', '--porcelain'), '')  # git doesn't list them
        # a later `git add -A` in the lane still leaves them out
        with open(os.path.join(wt, 'a.py'), 'w') as f:
            f.write('x = 1\n')
        git(wt, 'add', '-A')
        git(wt, 'commit', '-q', '-m', 'feat: U1 a')
        files = git(root, 'log', '--format=', '--name-only', 'main..nightlane/x').split()
        self.assertEqual(files, ['a.py'])

    def test_foreign_lane_records_its_start(self):
        root = self.repo()
        self.start(root)
        self.assertEqual(worktree.lane_start(root, 'nightlane/x'), git(root, 'rev-parse', 'main'))

    def test_verify_dates_ticks_against_the_start(self):
        root = self.repo()
        wt, goal = self.start(root)
        with open(os.path.join(wt, 'a.py'), 'w') as f:
            f.write('x = 1\n')
        git(wt, 'add', '-A')
        git(wt, 'commit', '-q', '-m', 'feat: U1 a')
        sha = git(wt, 'rev-parse', 'HEAD')
        base = git(root, 'rev-parse', 'main')
        with open(goal, 'w') as f:
            f.write(f'# x\n\n## Units\n\n- [x] U1 One thing. done: {sha[:7]}\n'
                    f'- [x] U2 Old thing. done: {base[:7]}\n')
        res = verify.audit(goal)
        rows = {r['id']: r for r in res['units']}
        self.assertEqual(rows['U1']['status'], 'VERIFIED', rows['U1'])
        self.assertEqual(rows['U2']['status'], 'CLAIMED', rows['U2'])
        self.assertFalse(run.goal_untracked(goal))  # no "commit the goal file" note for such a lane

    def test_earlier_lane_without_goal_commit_is_still_found(self):
        root = self.repo()
        self.start(root)
        found = oneshot.earlier_lanes(root, GOAL_DIR, 'x')
        self.assertEqual([e['branch'] for e in found], ['nightlane/x'])
        self.assertFalse(found[0]['started'])
        self.assertIsNone(oneshot.remove_lane(root, found[0]))
        self.assertIsNone(worktree.lane_start(root, 'nightlane/x'))

    def test_nightlane_own_repo_still_commits_them(self):
        root = self.repo(own=True)
        self.start(root)
        self.assertEqual(git(root, 'log', '--format=%s', 'main..nightlane/x'), 'goal: x')
        self.assertIsNone(worktree.lane_start(root, 'nightlane/x'))


if __name__ == '__main__':
    unittest.main()
