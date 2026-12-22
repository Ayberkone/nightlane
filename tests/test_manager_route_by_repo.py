"""A finished lane's hand-off and wake go to the manager of its own repo only.

Two repos share one state dir, each with its own manager. Lanes of repo A and B finish: A's hand-off file gets
only A's block and only A's manager is woken for it, B's likewise. A lane of a repo with no manager writes no block,
wakes nobody and says so in one log line. An old single registration (no `managers` key) counts for its own repo."""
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


class RouteByRepo(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(os.path.join(self.state, 'supervisor'))
        self.queue = os.path.join(self.state, 'supervisor', 'queue.json')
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
        self.q = {'manager_surface': 'TB', 'handoff': self.plans['b'],
                  'managers': {self.repos['a']: {'surface': 'TA', 'handoff': self.plans['a']},
                               self.repos['b']: {'surface': 'TB', 'handoff': self.plans['b']}}}
        _wj(self.queue, self.q)
        self._old = core.STATE_DIR, supervisor.slog
        core.STATE_DIR = self.state
        self.logged = []
        supervisor.slog = self.logged.append  # never the real supervisor log

    def tearDown(self):
        core.STATE_DIR, supervisor.slog = self._old

    def write(self, k):
        return handoff.write(f'L{k.upper()}', self.lanes[k], state_dir=self.state)

    def test_each_repo_file_gets_only_its_own_lanes_block(self):
        self.assertEqual(self.write('a'), self.plans['a'])
        self.assertEqual(self.write('b'), self.plans['b'])
        a, b = _r(self.plans['a']), _r(self.plans['b'])
        self.assertIn('NIGHTLANE-lane-a.md finished', a)
        self.assertNotIn('NIGHTLANE-lane-b.md', a)
        self.assertIn('NIGHTLANE-lane-b.md finished', b)
        self.assertNotIn('NIGHTLANE-lane-a.md', b)
        self.assertFalse(os.path.exists(os.path.join(self.state, 'handoff.md')))

    def test_a_lane_whose_repo_has_no_manager_writes_no_block_and_no_pointer(self):
        self.assertIsNone(self.write('c'))
        for k in ('a', 'b'):
            self.assertNotIn('lane-c', _r(self.plans[k]))
        self.assertFalse(os.path.exists(os.path.join(self.state, 'handoff.md')))
        self.assertEqual(handoff.pointer(self.lanes['c'], state_dir=self.state), '')
        self.assertIn(self.plans['a'], handoff.pointer(self.lanes['a'], state_dir=self.state))

    def test_each_manager_is_woken_only_for_its_own_lanes(self):
        typed = []
        old = supervisor.wake_manager
        supervisor.wake_manager = lambda mgr, text, q: typed.append((mgr, text, q.get('handoff'))) or True
        try:
            mem = {k: {'wake': f'lane {k} finished.'} for k in ('LA', 'LB', 'LC')}
            states = {'LA': self.lanes['a'], 'LB': self.lanes['b'], 'LC': self.lanes['c']}
            orig = supervisor.drop_stale
            supervisor.drop_stale = lambda s, m, st: False  # the worktrees are live; no landed check needed here
            try:
                self.assertTrue(supervisor.deliver_wakes(mem, self.q, states))
            finally:
                supervisor.drop_stale = orig
        finally:
            supervisor.wake_manager = old
        self.assertEqual(sorted(typed), [('TA', 'lane LA finished.', self.plans['a']),
                                         ('TB', 'lane LB finished.', self.plans['b'])])
        self.assertFalse(any(m.get('wake') for m in mem.values()))  # C's wake went nowhere and is gone

    def test_backup_handoff_says_so_in_one_log_line(self):
        m, logged = {}, self.logged
        supervisor.backup_handoff('LC', self.lanes['c'], m, supervisor.ts(self.lanes['c']['finished_at']) + 5)
        supervisor.backup_handoff('LC', self.lanes['c'], m, supervisor.ts(self.lanes['c']['finished_at']) + 65)
        self.assertEqual(len(logged), 1, logged)
        self.assertIn('no manager for repo', logged[0])
        self.assertIn(self.repos['c'], logged[0])

    def test_an_old_single_registration_counts_for_its_own_repo_only(self):
        _wj(self.queue, {'manager_surface': 'TA', 'handoff': self.plans['a']})
        self.assertEqual(self.write('a'), self.plans['a'])
        self.assertIsNone(self.write('b'))
        self.assertNotIn('lane-b', _r(self.plans['a']))
        q = {'manager_surface': 'TA', 'handoff': self.plans['a']}
        self.assertEqual(supervisor.route(q, self.lanes['a'])['surface'], 'TA')
        self.assertIsNone(supervisor.route(q, self.lanes['b']))

    def test_no_manager_at_all_keeps_the_state_dir_file(self):
        _wj(self.queue, {})
        self.assertEqual(self.write('c'), os.path.join(self.state, 'handoff.md'))

    def test_a_manager_outside_any_repo_takes_only_what_no_repos_manager_claims(self):
        loose = os.path.join(self.state, 'handoff.md')
        q = {'managers': {self.repos['a']: {'surface': 'TA', 'handoff': self.plans['a']},
                          self.state: {'surface': 'TS', 'handoff': loose}}}
        self.assertEqual(supervisor.route(q, self.lanes['a'])['surface'], 'TA')
        self.assertEqual(supervisor.route(q, self.lanes['c'])['surface'], 'TS')

    def test_end_alert_never_treats_another_repos_manager_tab_as_a_lane(self):
        self.assertTrue(supervisor.is_manager(self.q, 'TA'))
        self.assertTrue(supervisor.is_manager(self.q, 'TB'))
        self.assertFalse(supervisor.is_manager(self.q, 'LA'))


if __name__ == '__main__':
    unittest.main()
