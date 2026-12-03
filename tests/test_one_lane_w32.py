"""W32 (part): one live lane per goal file and per worktree. `run`, `start` and `headless` refuse to start a lane
when a live lane (running, stalled, paused, blocked, quarantined) already has the same goal file or works in the same
worktree; the refusal names that lane and how to stop it, exit 2. The same lane (same id) may still resume."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, subprocess, sys, tempfile, unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core, headless, run as aprun  # noqa: E402


def git(cwd, *args):
    subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True)


def write(path, text):
    with open(path, 'w') as f:
        f.write(text)


class OneLane(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.repo = os.path.realpath(tempfile.mkdtemp())
        git(self.repo, 'init', '-q', '-b', 'work')
        git(self.repo, 'config', 'user.email', 't@example.invalid')
        git(self.repo, 'config', 'user.name', 'T')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        write(os.path.join(self.repo, 'README'), 'x\n')
        self.goal = os.path.join(self.repo, 'NIGHTLANE-demo.md')
        write(self.goal, '# goal\n- [ ] U1 a\n')
        self.other_goal = os.path.join(self.repo, 'NIGHTLANE-other.md')
        write(self.other_goal, '# other\n- [ ] U1 b\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'first')
        self.elsewhere = os.path.realpath(tempfile.mkdtemp())
        p = mock.patch.object(core, 'STATE_DIR', self.state)
        p.start()
        self.addCleanup(p.stop)

    def lane(self, sid, goal, workdir, status='running', **kw):
        st = {'status': status, 'goal': goal, 'cycle': 3, 'repo': workdir, 'surface': sid}
        st.update(kw)
        core.save(st, sid)
        return sid

    def run_cli(self, *argv):
        out = io.StringIO()
        rc = aprun.cli([*argv, '--backend', 'headless', '--agent-cmd', 'true', '--dry-run', '--cwd', self.repo], out)
        return rc, out.getvalue()

    # --- the shared check --------------------------------------------------------------------------------------
    def test_same_goal_refused(self):
        self.lane('tab-1', self.goal, self.elsewhere)
        rc, out = self.run_cli(self.goal)
        self.assertEqual(rc, 2, out)
        self.assertIn('tab-1', out)
        self.assertIn('NIGHTLANE_LANE=tab-1 nightlane stop', out)
        self.assertNotIn('dry run', out)

    def test_same_goal_through_a_symlink_refused(self):
        link = os.path.join(self.elsewhere, 'link.md')
        os.symlink(self.goal, link)
        self.lane('tab-1', link, self.elsewhere)
        self.assertEqual(self.run_cli(self.goal)[0], 2)

    def test_same_worktree_refused(self):
        self.lane('tab-2', self.other_goal, self.repo, status='paused')
        rc, out = self.run_cli(self.goal)
        self.assertEqual(rc, 2, out)
        self.assertIn('NIGHTLANE_LANE=tab-2 nightlane stop', out)
        self.assertIn(self.repo, out)

    def test_headless_lane_cwd_counts_as_its_worktree(self):
        self.lane('headless-x', self.other_goal, None, cwd=self.repo, status='quarantined')
        self.assertEqual(self.run_cli(self.goal)[0], 2)

    def test_a_finished_or_stopped_lane_does_not_block(self):
        self.lane('tab-1', self.goal, self.repo, status='finished', finished_reason='stopped by command')
        rc, out = self.run_cli(self.goal)
        self.assertEqual(rc, 0, out)
        self.assertIn('dry run', out)

    def test_other_goal_in_other_worktree_does_not_block(self):
        self.lane('tab-1', self.other_goal, self.elsewhere)
        self.assertEqual(self.run_cli(self.goal)[0], 0)

    def test_the_same_lane_may_resume(self):
        sid = headless.lane_id(self.goal)
        self.lane(sid, self.goal, self.repo, cwd=self.repo, runner_pid=0)
        self.assertIsNone(core.lane_in_the_way(self.goal, self.repo, me=sid))
        self.assertEqual(core.lane_in_the_way(self.goal, self.repo)[0], sid)

    def test_broken_state_files_are_ignored(self):
        write(os.path.join(self.state, 'junk.json'), '{not json')
        write(os.path.join(self.state, 'list.json'), '[1, 2]')
        self.assertIsNone(core.lane_in_the_way(self.goal, self.repo))

    # --- each entry point --------------------------------------------------------------------------------------
    def test_headless_refuses_before_running_anything(self):
        self.lane('tab-1', self.goal, self.elsewhere)
        err = io.StringIO()
        a = mock.Mock(goal=self.goal, cwd=self.repo, fallback_agent=None, fallback_agent_cmd=None)
        with mock.patch.object(headless.agents, 'fallback_error', return_value=None), \
                mock.patch.object(headless, 'Runner') as runner, redirect_stderr(err):
            rc = headless.start(a)
        self.assertEqual(rc, 2)
        runner.assert_not_called()
        self.assertIn('NIGHTLANE_LANE=tab-1 nightlane stop', err.getvalue())
        self.assertIsNone(core.load(headless.lane_id(self.goal)))

    def test_tab_start_refuses_a_goal_another_lane_has(self):
        self.lane('headless-y', self.goal, self.elsewhere, cwd=self.elsewhere)
        out = io.StringIO()
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'tab-9'}), redirect_stdout(out):
            rc = core.cli(['start', self.goal])
        self.assertEqual(rc, 2, out.getvalue())
        self.assertIn('NIGHTLANE_LANE=headless-y nightlane stop', out.getvalue())
        self.assertIsNone(core.load('tab-9'))


if __name__ == '__main__':
    unittest.main()
