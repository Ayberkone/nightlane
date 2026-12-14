"""`nightlane "<task>"` looked for a free lane name and for earlier lanes of the task with one `git rev-parse` per
candidate name (nightlane/x, x-2 … x-50): 50 git processes for every start, ~950 of the 1,800 subprocesses in
test_oneshot_rerun. The lane branches are now read once (`git for-each-ref refs/heads/nightlane/`); the names found
are the same. A temp repo; no agent."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os, shutil, subprocess, tempfile, unittest  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import oneshot, worktree  # noqa: E402

GOAL_DIR = '.claude/plans/active'
TEXT = '# Add a greet function\n'


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', *args], check=True,
                          capture_output=True, text=True).stdout.strip()


class LaneBranchesOnce(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        git(self.root, 'init', '-q', '-b', 'work')
        git(self.root, 'commit', '-q', '--allow-empty', '-m', 'init')
        self.base = oneshot.base_name(TEXT)
        st = mock.patch('nightlane.core.STATE_DIR', os.path.join(self.root, '.state'))
        st.start()
        self.addCleanup(st.stop)

    def counted(self, fn, *a, **k):
        calls = []
        real = worktree._git

        def spy(repo, *args, **kw):
            calls.append(args)
            return real(repo, *args, **kw)
        with mock.patch.object(worktree, '_git', spy):
            res = fn(*a, **k)
        return res, calls

    def test_lane_name_and_earlier_lanes_read_the_branches_once(self):
        git(self.root, 'branch', 'nightlane/' + self.base)
        (name, _, branch), calls = self.counted(oneshot.lane_name, TEXT, self.root, GOAL_DIR)
        self.assertEqual(branch, f'nightlane/{self.base}-2')
        self.assertLessEqual(len(calls), 1, calls)
        found, calls = self.counted(oneshot.earlier_lanes, self.root, GOAL_DIR, self.base)
        self.assertEqual(found, [])  # a branch nightlane did not make (no goal commit, no start ref)
        self.assertFalse([c for c in calls if c[:1] == ('rev-parse',) and c[-1].startswith('refs/heads/')], calls)
        self.assertLess(len(calls), 10, calls)

    def test_the_same_names_are_taken(self):
        for n in ('', '-2', '-3'):
            git(self.root, 'branch', f'nightlane/{self.base}{n}')
        git(self.root, 'tag', f'nightlane/{self.base}-4')  # a tag is not a branch
        git(self.root, 'branch', f'nightlane/{self.base}-5x')  # nor is a longer name
        self.assertEqual(oneshot.lane_name(TEXT, self.root, GOAL_DIR)[2], f'nightlane/{self.base}-4')
        self.assertEqual(oneshot.lane_name(TEXT, self.root, GOAL_DIR, free={self.base})[2], f'nightlane/{self.base}')
        self.assertEqual(oneshot._lane_branches(self.root),
                         {f'nightlane/{self.base}{n}' for n in ('', '-2', '-3', '-5x')})

    def test_not_a_repo_counts_no_branch_as_taken(self):
        d = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        self.assertEqual(oneshot._lane_branches(d), set())


if __name__ == '__main__':
    unittest.main()
