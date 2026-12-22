"""A goal file may name its base branch (`Base: <branch>`). When that branch gets commits after the lane started
that touch files this lane changed, the start output and each cycle's resume prompt say so in one line, so a lane does
not redo work another session already merged there (29→30 Nov). No `Base:` line, or nothing new: no line."""
import io, os, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
from nightlane import core, goalfile, headless  # noqa: E402


def git(cwd, *args):
    subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True)


def write(path, text):
    with open(path, 'w') as f:
        f.write(text)


GOAL = '# goal\n\nGoal: g.\n\nBase: main\n\n- [ ] U1 a\n'


class BaseNews(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        p = mock.patch.object(core, 'STATE_DIR', self.state)
        p.start()
        self.addCleanup(p.stop)
        # `headless.cli` starts the lane, and a lane keeps the machine awake (caffeinate / systemd-inhibit for hours,
        # its Popen dropped while running → a ResourceWarning that fails CI): not in a test
        p = mock.patch.dict(os.environ, {'NIGHTLANE_NO_CAFFEINATE': '1'})
        p.start()
        self.addCleanup(p.stop)
        self.repo = os.path.realpath(tempfile.mkdtemp())
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.email', 't@example.invalid')
        git(self.repo, 'config', 'user.name', 'T')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        for name in ('app.py', 'other.py'):
            write(os.path.join(self.repo, name), 'x\n')
        self.goal = os.path.join(self.repo, 'NIGHTLANE-g.md')
        write(self.goal, GOAL)
        self.commit('first')
        git(self.repo, 'checkout', '-q', '-b', 'lane')
        self.other = os.path.join(tempfile.mkdtemp(), 'main')  # another session's checkout of main
        git(self.repo, 'worktree', 'add', '-q', self.other, 'main')
        self.st = {'status': 'running', 'goal': self.goal, 'progress': self.goal[:-3] + '-PROGRESS.md', 'cycle': 2,
                   'max_cycles': 9, 'repo': self.repo, 'start_sha': core.head_sha(self.repo)}
        core.note_base(self.st)  # the lane starts here

    def commit(self, msg):
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', msg)

    def on_main(self, path, msg):
        """Another session commits to main while the lane works."""
        write(os.path.join(self.other, path), msg + '\n')
        git(self.other, 'add', '-A')
        git(self.other, 'commit', '-qm', msg)

    def lane_changes(self, path):
        write(os.path.join(self.repo, path), 'lane\n')
        self.commit('feat: U1 lane work')

    def test_goal_base_line(self):
        self.assertEqual(goalfile.goal_base(self.goal), 'main')
        write(self.goal, '# g\nBase: `batch`\n')
        self.assertEqual(goalfile.goal_base(self.goal), 'batch')
        write(self.goal, '# g\n<!-- Base: main -->\nsee `Base: x` below\n')
        self.assertIsNone(goalfile.goal_base(self.goal))

    def test_base_commit_touching_a_lane_file_gives_the_line(self):
        self.lane_changes('app.py')
        self.on_main('app.py', 'fix: owner decision on app')
        self.on_main('app.py', 'feat: second app change')
        line = core.base_news(self.st)
        self.assertEqual(line, 'main has 2 new commits touching files you changed (feat: second app change, '
                               'fix: owner decision on app); check them before redoing that work')
        p = core.resume_prompt(self.st)
        self.assertTrue(p.startswith(core.RESUME_PREFIX), p)
        self.assertIn(line, p)
        self.assertNotIn('\n', p)  # typed into a tab as one paste

    def test_uncommitted_lane_change_counts(self):
        write(os.path.join(self.repo, 'app.py'), 'wip\n')  # changed but not committed yet
        self.on_main('app.py', 'fix: app')
        self.assertIn('main has 1 new commit touching', core.base_news(self.st))

    def test_base_commit_touching_other_files_only_gives_no_line(self):
        self.lane_changes('app.py')
        self.on_main('other.py', 'feat: elsewhere')
        self.assertEqual(core.base_news(self.st), '')
        self.assertNotIn('new commit', core.resume_prompt(self.st))

    def test_commits_before_the_lane_started_do_not_count(self):
        self.on_main('app.py', 'old: before start')
        st = {k: v for k, v in self.st.items() if k not in ('base', 'base_sha')}
        core.note_base(st)  # this lane starts after that commit
        self.lane_changes('app.py')
        self.assertEqual(core.base_news(st), '')

    def test_no_base_line_gives_no_line(self):
        write(self.goal, '# goal\n\n- [ ] U1 a\n')
        self.lane_changes('app.py')
        self.on_main('app.py', 'fix: app')
        self.assertEqual(core.base_news(self.st), '')
        self.assertNotIn('new commit', core.resume_prompt(self.st))

    def test_already_merged_base_commits_do_not_count(self):
        self.lane_changes('app.py')
        self.on_main('app.py', 'fix: app')
        git(self.repo, 'merge', '-q', '--no-edit', '-X', 'theirs', 'main')  # the lane took them in
        self.assertEqual(core.base_news(self.st), '')

    def test_missing_branch_or_repo_is_quiet(self):
        write(self.goal, GOAL.replace('main', 'nope'))
        st = dict(self.st, base=None, base_sha=None)
        core.note_base(st)
        self.assertEqual(core.base_news(st), '')
        self.assertEqual(core.base_news({'goal': self.goal}), '')

    def test_headless_start_records_the_base_and_prints_the_line(self):
        out = io.StringIO()
        with mock.patch.object(headless.Runner, 'run', return_value=0):
            rc = headless.cli([self.goal, '--agent-cmd', 'true', '--cwd', self.repo], out)
        self.assertEqual(rc, 0, out.getvalue())
        s = headless.lane_id(self.goal)
        st = core.load(s)
        self.assertEqual(st['base'], 'main')
        self.assertEqual(st['base_sha'], subprocess.run(['git', '-C', self.repo, 'rev-parse', 'main'],
                                                        capture_output=True, text=True).stdout.strip())
        self.assertNotIn('new commit', out.getvalue())
        # the runner died; main moved and touched a file the lane changed → the continued start says so
        self.lane_changes('app.py')
        self.on_main('app.py', 'fix: app on main')
        st['status'] = 'stalled'
        core.save(st, s)
        out = io.StringIO()
        with mock.patch.object(headless.Runner, 'run', return_value=0), \
                mock.patch.object(headless, 'runner_state', return_value='dead'):
            headless.cli([self.goal, '--agent-cmd', 'true', '--cwd', self.repo], out)
        self.assertIn('main has 1 new commit touching files you changed (fix: app on main)', out.getvalue())


if __name__ == '__main__':
    unittest.main()
