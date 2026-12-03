"""W85: the one-command start printed `deps: .venv cloned (18 packages)` twice: once in the plan block (oneshot) and
again after `worktree: …` (run.py, which brings the deps into the lane's worktree). The plan block already said it, so
`nightlane run` called by the one-command start stays quiet about deps unless bringing them failed."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import io, os, tempfile, types, unittest  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import oneshot, run  # noqa: E402

OK = {'deps': [{'dir': '.venv', 'how': 'cloned', 'packages': 18, 'fixed': 0}], 'kept': [], 'install': None,
      'error': None}
BAD = dict(OK, deps=[], error='could not bring .venv into /x: disk full')


class Stop(Exception):
    pass


class DepsOnce(unittest.TestCase):
    def run_cli(self, extra, res):
        out = io.StringIO()
        d = tempfile.mkdtemp()
        self.addCleanup(__import__('shutil').rmtree, d, True)
        goal = os.path.join(d, 'NIGHTLANE-x.md')
        with open(goal, 'w') as f:
            f.write('# x\n- [ ] U1 x\n')
        wt = {'path': '/wt', 'branch': 'nightlane/x', 'action': 'create', 'repo': '/r', 'goal': '/wt/NIGHTLANE-x.md'}
        with mock.patch('nightlane.worktree.ensure', return_value=wt), \
                mock.patch('nightlane.worktree.bring_deps', return_value=res), \
                mock.patch('nightlane.run.goal_untracked', side_effect=Stop), \
                mock.patch('sys.stdout', out), mock.patch('sys.stderr', out):
            try:  # stops right after the worktree / deps lines
                run.cli([goal, '--worktree', '--for', '1h', '--backend', 'headless',
                         '--permission-mode', 'auto'] + extra)
            except Stop:
                pass
        return out.getvalue()

    def test_one_command_start_passes_deps_said(self):
        task = types.SimpleNamespace(until=None, for_='2h', pr=False)
        self.assertIn('--deps-said', oneshot.run_argv(task, 'g.md', 'b', '/r', 'headless'))

    def test_run_quiet_about_deps_when_the_plan_block_said_them(self):
        with mock.patch('nightlane.run.pick_backend', return_value='headless'), \
                mock.patch('nightlane.run.on_protected', return_value=None):
            said = self.run_cli(['--deps-said'], OK)
        self.assertNotIn('deps:', said)

    def test_run_alone_still_says_deps(self):
        with mock.patch('nightlane.run.pick_backend', return_value='headless'), \
                mock.patch('nightlane.run.on_protected', return_value=None):
            said = self.run_cli([], OK)
        self.assertIn('deps: .venv cloned (18 packages)', said)

    def test_a_deps_error_is_said_even_with_deps_said(self):
        with mock.patch('nightlane.run.pick_backend', return_value='headless'), \
                mock.patch('nightlane.run.on_protected', return_value=None):
            said = self.run_cli(['--deps-said'], BAD)
        self.assertIn('deps: could not bring .venv', said)


if __name__ == '__main__':
    unittest.main()
