"""The lane log line after a hand-off names the file the block really went to.

Two repos share one state dir, each with its own manager. The log line of a lane of repo A names A's file and the
one of repo B names B's file (not the last registered `handoff`). A lane of a repo with no manager says
'no manager for <repo>: kept in its report'. A finish that gets no block (stopped by command) logs nothing."""
import os, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _w, _wj  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import core, handoff, supervisor  # noqa: E402

GOAL = '# demo\n\n## Units\n\n- [x] U1 first done: {a}\n- [ ] U2 second\n'
PROGRESS = '# progress\n\n### 2026-12-03 10:00 cycle 1 — U1\nResult: did U1\n**Next:** U2 — second\n'


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True,
                          env=dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
                                   GIT_COMMITTER_EMAIL='t@t')).stdout.strip()


class LogLineNamesRealFile(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(os.path.join(self.state, 'supervisor'))
        self.repos, self.plans, self.lanes = {}, {}, {}
        for k in ('a', 'b', 'c'):
            r = os.path.join(self.tmp, f'repo-{k}'); os.makedirs(os.path.join(r, 'docs'))
            git(r, 'init', '-q', '-b', 'main')
            _w(os.path.join(r, 'docs', 'PLAN.md'), f'# plan {k}\n')
            git(r, 'add', '-A'); git(r, 'commit', '-qm', 'init')
            start = git(r, 'rev-parse', 'HEAD')
            wt = os.path.join(self.tmp, f'wt-{k}')
            git(r, 'worktree', 'add', '-q', '-b', f'nightlane/lane-{k}', wt)
            git(wt, 'commit', '-q', '--allow-empty', '-m', f'feat: U1 lane {k}')
            sha = git(wt, 'rev-parse', 'HEAD')
            goal = os.path.join(wt, f'NIGHTLANE-lane-{k}.md'); _w(goal, GOAL.format(a=sha[:7]))
            prog = os.path.join(wt, f'NIGHTLANE-lane-{k}-PROGRESS.md'); _w(prog, PROGRESS)
            self.repos[k], self.plans[k] = r, os.path.join(r, 'docs', 'PLAN.md')
            self.lanes[k] = {'status': 'finished', 'goal': goal, 'progress': prog, 'deadline': '2026-12-03T20:00:00',
                             'finished_at': '2026-12-03T12:00:00', 'finished_reason': 'model reported DONE',
                             'cycle': 1, 'repo': wt, 'worktree': wt, 'start_sha': start, 'start_units': 0,
                             'branch': f'nightlane/lane-{k}'}
        # the last registered manager is B's: its file is the queue's single `handoff`
        _wj(os.path.join(self.state, 'supervisor', 'queue.json'),
            {'manager_surface': 'TB', 'handoff': self.plans['b'],
             'managers': {self.repos['a']: {'surface': 'TA', 'handoff': self.plans['a']},
                          self.repos['b']: {'surface': 'TB', 'handoff': self.plans['b']}}})
        self._old = core.STATE_DIR, supervisor.slog
        core.STATE_DIR = self.state
        supervisor.slog = lambda *_a, **_k: None  # never the real supervisor log

    def tearDown(self):
        core.STATE_DIR, supervisor.slog = self._old

    def line(self, k):
        return handoff.log_line(f'L{k.upper()}', self.lanes[k], state_dir=self.state)

    def test_lane_of_repo_a_names_a_file_not_the_last_registered_one(self):
        self.assertEqual(self.line('a'), f"hand-off written to {self.plans['a']}")
        self.assertIn('NIGHTLANE-lane-a.md finished', _r(self.plans['a']))

    def test_lane_of_repo_b_names_b_file(self):
        self.assertEqual(self.line('b'), f"hand-off written to {self.plans['b']}")

    def test_lane_of_a_repo_with_no_manager_says_kept_in_its_report(self):
        self.assertEqual(self.line('c'), 'no manager for repo-c: kept in its report')
        for k in ('a', 'b'):
            self.assertNotIn('lane-c', _r(self.plans[k]))

    def test_a_second_finish_or_a_stopped_lane_logs_nothing(self):
        self.line('a')
        self.assertIsNone(self.line('a'))  # the block is already there
        st = dict(self.lanes['c'], finished_reason=handoff.SKIP_REASON)
        self.assertIsNone(handoff.log_line('LC', st, state_dir=self.state))

    def test_core_finish_logs_the_line(self):
        src = _r(os.path.join(os.path.dirname(core.__file__), 'core.py'))
        self.assertIn('handoff.log_line(s, st)', src)
        self.assertNotIn("log(f'hand-off written to {handoff.path()}'", src)


if __name__ == '__main__':
    unittest.main()
