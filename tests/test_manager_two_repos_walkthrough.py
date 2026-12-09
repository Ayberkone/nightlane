"""Walk-through — two repos share one state dir, each with its own manager, two lanes each.

Simulated supervisor ticks (fake clock, headless lanes, the manager wake stubbed): lane A1 and B1 finish, a tick;
A2 and B2 finish, more ticks. Repo A's hand-off file holds exactly A1 and A2, B's exactly B1 and B2; manager TA is
woken only for A's lanes, TB only for B's, each wake naming its own file. A lane of a third repo with no manager is
named by `nightlane doctor` and `supervisor status`, and its end reaches nobody."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import io, json, os, shutil, subprocess, sys, tempfile, unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core, doctor, supervisor  # noqa: E402
from nightlane.backends.cmux import CmuxBackend  # noqa: E402

T0 = 1_800_000_000  # fixed fake clock
MARK = '<!-- nightlane:handoff '


def iso(at):
    return dt.datetime.fromtimestamp(at).isoformat(timespec='seconds')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True,
                          env=dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
                                   GIT_COMMITTER_EMAIL='t@t')).stdout.strip()


class TwoReposTwoLanes(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state'); sup = os.path.join(self.state, 'supervisor'); os.makedirs(sup)
        envp = mock.patch.dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_SUP_NO_DAEMON='1',
                               NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_LANG='en', NIGHTLANE_NO_NOTIFY='1',
                               NIGHTLANE_SUP_WATCHDOG='0')  # never restart a (fake) headless runner
        envp.start(); self.addCleanup(envp.stop)
        for p in (mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'MEM', os.path.join(sup, 'mem.json')),
                  mock.patch.object(supervisor, 'PID', os.path.join(sup, 'pid')),
                  mock.patch.object(supervisor, 'HEARTBEAT', os.path.join(sup, 'heartbeat.json')),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')),
                  mock.patch.object(supervisor, 'SETTLE', 240), mock.patch.object(supervisor, 'INTERVAL', 60),
                  mock.patch.object(supervisor, 'tab_exists', lambda s: True),
                  mock.patch.object(core, 'notify', lambda *a, **k: None),
                  # never read or type into a real terminal tab: every cmux call answers "failed"
                  mock.patch.object(CmuxBackend, 'run', lambda self, *a, **k: subprocess.CompletedProcess(a, 1, '', ''))):
            p.start(); self.addCleanup(p.stop)
        self.repos, self.plans, self.wts = {}, {}, {}
        for k in ('a', 'b', 'c'):
            r = os.path.join(self.tmp, f'repo-{k}'); os.makedirs(os.path.join(r, 'docs'))
            git(r, 'init', '-q', '-b', 'main')
            with open(os.path.join(r, 'docs', 'PLAN.md'), 'w') as f:
                f.write(f'# plan {k}\n')
            git(r, 'add', '-A'); git(r, 'commit', '-qm', 'init')
            self.repos[k], self.plans[k] = r, os.path.join(r, 'docs', 'PLAN.md')
        with open(supervisor.QUEUE, 'w') as f:
            json.dump({'manager_surface': 'TB', 'handoff': self.plans['b'],
                       'managers': {self.repos['a']: {'surface': 'TA', 'handoff': self.plans['a']},
                                    self.repos['b']: {'surface': 'TB', 'handoff': self.plans['b']}}}, f)
        self.wakes = []
        p = mock.patch.object(supervisor, 'MGR_NUDGE', 10**9)  # the idle-manager nudge has its own test
        p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(supervisor, 'wake_manager',
                              side_effect=lambda mgr, text, q: self.wakes.append((mgr, text, q.get('handoff'))) or True)
        p.start(); self.addCleanup(p.stop)

    def lane(self, k, n, status='running', at=T0):
        """Lane <K><n> of repo k: its own worktree + branch with one unit commit, a headless lane record."""
        r, name = self.repos[k], f'{k}{n}'
        wt = os.path.join(self.tmp, f'wt-{name}')
        if not os.path.isdir(wt):
            git(r, 'worktree', 'add', '-q', '-b', f'nightlane/lane-{name}', wt)
            git(wt, 'commit', '-q', '--allow-empty', '-m', f'feat: U1 lane {name}')
        start = git(r, 'rev-parse', 'main')
        goal = os.path.join(wt, f'NIGHTLANE-lane-{name}.md')
        with open(goal, 'w') as f:
            f.write('# g\n\n## Units\n\n- [x] U1 a\n')
        st = {'status': status, 'goal': goal, 'deadline': iso(at + 3 * 3600), 'cycle': 2, 'backend': 'headless',
              'repo': wt, 'worktree': wt, 'branch': f'nightlane/lane-{name}', 'base': 'main', 'start_sha': start,
              'start_units': 0}
        if status == 'finished':
            st.update(finished_at=iso(at), finished_reason='model reported DONE')
        with open(os.path.join(self.state, f'L{name.upper()}.json'), 'w') as f:
            json.dump(st, f)
        return st

    def read(self, k):
        with open(self.plans[k]) as f:
            return f.read()

    def test_each_repos_manager_gets_only_its_own_two_lanes(self):
        for k in ('a', 'b'):
            for n in (1, 2):
                self.lane(k, n)
        supervisor.tick(at=T0)  # all four running: nothing handed off yet
        self.assertEqual(self.wakes, [])
        self.lane('a', 1, 'finished', T0 + 30); self.lane('b', 1, 'finished', T0 + 40)
        supervisor.tick(at=T0 + 60)
        supervisor.tick(at=T0 + 120)
        self.lane('a', 2, 'finished', T0 + 150); self.lane('b', 2, 'finished', T0 + 160)
        for at in (T0 + 180, T0 + 240, T0 + 600, T0 + 1200):
            supervisor.tick(at=at)
        a, b = self.read('a'), self.read('b')
        self.assertEqual(a.count(MARK), 2, a)
        self.assertEqual(b.count(MARK), 2, b)
        for n in (1, 2):
            self.assertIn(f'NIGHTLANE-lane-a{n}.md', a)
            self.assertNotIn(f'NIGHTLANE-lane-a{n}.md', b)
            self.assertIn(f'NIGHTLANE-lane-b{n}.md', b)
            self.assertNotIn(f'NIGHTLANE-lane-b{n}.md', a)
        self.assertFalse(os.path.exists(os.path.join(self.state, 'handoff.md')))
        self.assertTrue(self.wakes)
        for mgr, text, handoff in self.wakes:
            own, other = ('a', 'b') if mgr == 'TA' else ('b', 'a')
            self.assertIn(mgr, ('TA', 'TB'))
            self.assertEqual(handoff, self.plans[own])
            self.assertIn(f'NIGHTLANE-lane-{own}', text)
            self.assertNotIn(f'NIGHTLANE-lane-{other}', text)
        woken = {m for m, _, _ in self.wakes}
        self.assertEqual(woken, {'TA', 'TB'})
        for n in (1, 2):  # every lane's news reached its manager exactly once
            for k, m in (('a', 'TA'), ('b', 'TB')):
                self.assertEqual(sum(f'NIGHTLANE-lane-{k}{n}.md' in t for mg, t, _ in self.wakes if mg == m), 1,
                                 self.wakes)

    def test_a_lane_of_a_repo_with_no_manager_is_named_and_reaches_nobody(self):
        self.lane('a', 1)
        self.lane('c', 1)
        lines = supervisor.unrouted_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn('LC1', lines[0]); self.assertIn('NIGHTLANE-lane-c1.md', lines[0])
        self.assertIn(self.repos['c'], lines[0])
        r = doctor.c_manager()
        self.assertEqual(r['status'], doctor.WARN, r)
        self.assertIn('LC1', r['detail']); self.assertIn(self.repos['c'], r['detail'])
        self.assertNotIn('LA1', r['detail'])
        self.assertIn('supervisor manager', r['fix'])
        out = io.StringIO()
        with redirect_stdout(out):
            supervisor.cli(['status'])
        self.assertIn('LC1', out.getvalue())
        self.lane('c', 1, 'finished', T0 + 30)
        for at in (T0 + 60, T0 + 120, T0 + 600):
            supervisor.tick(at=at)
        self.assertEqual(self.wakes, [])
        for k in ('a', 'b'):
            self.assertNotIn('lane-c1', self.read(k))
        self.assertEqual(supervisor.unrouted(), [])  # finished: not live any more, doctor stops naming it

    def test_every_live_lane_routed_keeps_doctor_ok(self):
        self.lane('a', 1); self.lane('b', 1)
        self.assertEqual(supervisor.unrouted(), [])
        self.assertEqual(doctor.c_manager()['status'], doctor.OK)

    def test_no_manager_registered_at_all_is_the_old_warning_not_a_lane_list(self):
        with open(supervisor.QUEUE, 'w') as f:
            json.dump({}, f)
        self.lane('c', 1)
        self.assertEqual(supervisor.unrouted(), [])
        r = doctor.c_manager()
        self.assertEqual(r['status'], doctor.WARN)
        self.assertNotIn('LC1', r['detail'])


if __name__ == '__main__':
    unittest.main()
