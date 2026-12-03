"""W70: every one-command start printed `worktree: … (reusing)` for a brand-new worktree: oneshot made it a moment
earlier (worktree.ensure), then `nightlane run --worktree` found it there. The start now says `(created)` unless the
worktree existed before the command ran; `nightlane run --worktree` alone on an existing worktree still says reusing."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import io, os, shutil, tempfile, types, unittest  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import oneshot, run  # noqa: E402


class Stop(Exception):
    pass


class WorktreeCreated(unittest.TestCase):
    def run_cli(self, extra, action):
        out = io.StringIO()
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        goal = os.path.join(d, 'NIGHTLANE-x.md')
        with open(goal, 'w') as f:
            f.write('# x\n- [ ] U1 x\n')
        wt = {'path': '/wt', 'branch': 'nightlane/x', 'action': action, 'repo': '/r', 'goal': '/wt/NIGHTLANE-x.md'}
        with mock.patch('nightlane.worktree.ensure', return_value=wt), \
                mock.patch('nightlane.worktree.bring_deps', return_value={}), \
                mock.patch('nightlane.run.goal_untracked', side_effect=Stop), \
                mock.patch('nightlane.run.pick_backend', return_value='headless'), \
                mock.patch('nightlane.run.on_protected', return_value=None), \
                mock.patch('sys.stdout', out), mock.patch('sys.stderr', out):
            try:  # stops right after the worktree line
                run.cli([goal, '--worktree', '--for', '1h', '--backend', 'headless',
                         '--permission-mode', 'auto'] + extra)
            except Stop:
                pass
        return out.getvalue()

    def task(self):
        return types.SimpleNamespace(until=None, for_='2h', pr=False)

    def test_one_command_start_passes_worktree_new_for_a_fresh_worktree(self):
        self.assertIn('--worktree-new', oneshot.run_argv(self.task(), 'g.md', 'b', '/r', 'headless', new=True))
        self.assertNotIn('--worktree-new', oneshot.run_argv(self.task(), 'g.md', 'b', '/r', 'headless'))

    def test_a_worktree_made_by_the_same_command_says_created(self):
        said = self.run_cli(['--worktree-new'], 'reuse')
        self.assertIn('(created)', said)
        self.assertNotIn('reusing', said)

    def test_run_alone_on_an_existing_worktree_still_says_reusing(self):
        self.assertIn('(reusing)', self.run_cli([], 'reuse'))

    def test_run_alone_creating_one_still_says_creating(self):
        self.assertIn('(creating)', self.run_cli([], 'create'))

    def test_oneshot_tells_run_when_it_made_the_worktree(self):
        seen = {}
        for action, new in (('create', True), ('checkout', True), ('reuse', False)):
            argv = self.start(action)
            seen[action] = '--worktree-new' in argv
            self.assertEqual(seen[action], new, action)

    def start(self, action):
        """oneshot.cli up to run.cli with worktree.ensure giving `action`; returns the argv run.cli got."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        wt_goal = os.path.join(d, '.claude', 'plans', 'active', 'NIGHTLANE-x.md')
        wt = {'path': d, 'branch': 'nightlane/x', 'action': action, 'repo': d, 'goal': wt_goal}
        got = []
        with mock.patch('nightlane.worktree.ensure', return_value=wt), \
                mock.patch('nightlane.worktree._git', return_value=(True, '')), \
                mock.patch('nightlane.run.cli', side_effect=lambda argv: got.append(argv) or 1):
            oneshot.start_lane(self.task(), 'x', '# x\n', os.path.join(d, 'NIGHTLANE-x.md'), d, 'nightlane/x', 'headless')
        return got[0]


if __name__ == '__main__':
    unittest.main()
