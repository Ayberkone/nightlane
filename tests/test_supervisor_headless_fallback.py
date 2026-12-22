"""When a tab lane's terminal program (cmux) stops answering for good, the supervisor moves the lane to
the headless backend by itself (29/30 Nov: the manager did it by hand three times). "cmux refuses this process"
(Access denied: the supervisor was not started inside cmux) is a different thing: it is never a reason to move a
lane, and `supervisor status` / `doctor` say how to fix it. Fake backend, fake clock: no wall-clock here."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import io, json, os, shutil, sys, tempfile, unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import backends, core, doctor, headless, supervisor  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = 1_800_000_000
MIN = 60
DENIED = 'Access denied - only processes started inside cmux can connect'


def hhmm(at):
    return f'{dt.datetime.fromtimestamp(at):%H:%M}'


class Cmux(FakeBackend):
    """A cmux that answers ('ok'), is gone ('down': connection refused) or refuses this process ('refused')."""
    name = 'cmux'

    def __init__(self):
        super().__init__(ready={'S1': 'busy', 'MGR': 'busy'})
        self.answer = 'ok'

    def ping(self):
        self.down = None
        if self.answer == 'down':
            self.down = 'Connection refused'
            return self.down
        if self.answer == 'refused':
            return DENIED
        return None


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp, True)
        sup = os.path.join(self.tmp, 'supervisor')
        envp = mock.patch.dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_SUP_NO_DAEMON='1',
                               NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_LANG='en', NIGHTLANE_NO_CAFFEINATE='1',
                               NIGHTLANE_DASHBOARD_DIR=self.tmp)
        envp.start(); self.addCleanup(envp.stop)
        os.environ.pop('NIGHTLANE_SUP_FALLBACK_AFTER', None)
        os.environ.pop('NIGHTLANE_DRY_SPAWN', None)
        for p in (mock.patch.object(core, 'STATE_DIR', self.tmp), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'MEM', os.path.join(sup, 'mem.json')),
                  mock.patch.object(supervisor, 'PID', os.path.join(sup, 'pid')),
                  mock.patch.object(supervisor, 'HEARTBEAT', os.path.join(sup, 'heartbeat.json')),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log'))):
            p.start(); self.addCleanup(p.stop)
        os.makedirs(sup)
        self.sent = []
        p = mock.patch.object(core, 'notify', side_effect=lambda text, **k: self.sent.append(text))
        p.start(); self.addCleanup(p.stop)
        self.cmux = Cmux()
        backends.use(self.cmux); self.addCleanup(backends.use, None)
        self.spawned = []

        def spawn(argv, cwd, lane):
            self.spawned.append((argv, cwd, lane))
            return mock.Mock(pid=4242), os.path.join(self.tmp, f'{lane}.runner.log')
        p = mock.patch.object(headless, 'spawn', side_effect=spawn)
        p.start(); self.addCleanup(p.stop)
        # the moved lane's runner is a mock that never beats: keep the dead-runner watchdog out of these tests
        p = mock.patch.object(supervisor, 'watchdog', return_value=None)
        p.start(); self.addCleanup(p.stop)
        # no process carries a tab id: the move never reads (or signals) the real process table here
        p = mock.patch.object(core, 'proc_table', return_value=[])
        p.start(); self.addCleanup(p.stop)
        self.repo = os.path.join(self.tmp, 'repo'); os.makedirs(self.repo)
        self.goal = os.path.join(self.repo, 'GOAL.md')
        with open(self.goal, 'w') as f:
            f.write('# goal\n- [ ] U1 a\n')
        self.deadline = dt.datetime.fromtimestamp(T0 + 6 * 3600).isoformat(timespec='seconds')
        self.lane(status='running')

    def lane(self, s='S1', **kw):
        st = {'status': 'running', 'goal': self.goal, 'progress': self.goal[:-3] + '-PROGRESS.md', 'cycle': 4,
              'max_cycles': 30, 'max_agents': 2, 'agents_this_cycle': 1, 'started': '2027-01-15T20:00:00',
              'deadline': self.deadline, 'surface': s, 'workspace': 'W1', 'backend': 'cmux', 'repo': self.repo,
              'permission_mode': 'auto', 'model': 'opus', 'max_tokens': 900000, 'tokens': 1234,
              'cycle_started': T0, 'heartbeat': T0, 'spawn': 'x:y:cycle', 'human_at': 'z'}
        st.update(kw)
        with open(os.path.join(self.tmp, f'{s}.json'), 'w') as f:
            json.dump(st, f)
        return st

    def state(self, s='S1'):
        with open(os.path.join(self.tmp, f'{s}.json')) as f:
            return json.load(f)

    def log(self):
        try:
            with open(supervisor.LOG) as f:
                return f.read()
        except OSError:
            return ''

    def ticks(self, start, minutes, answer=None):
        """One supervisor tick a minute from `start` for `minutes` minutes (the fake clock)."""
        if answer:
            self.cmux.answer = answer
        for i in range(minutes):
            supervisor.tick(at=start + i * MIN)


class MovesToHeadless(Base):
    def test_down_16_min_one_headless_start_same_goal_and_limits(self):
        self.ticks(T0, 17, 'down')  # T0 … T0+16 min
        self.assertEqual(len(self.spawned), 1, self.log())
        argv, cwd, lane = self.spawned[0]
        hid = headless.lane_id(self.goal)
        self.assertEqual(lane, hid)
        self.assertEqual(cwd, self.repo)
        self.assertIn(self.goal, argv)
        for flag, v in (('--max-cycles', '30'), ('--max-agents', '2'), ('--model', 'opus'),
                        ('--permission-mode', 'auto'), ('--cwd', self.repo), ('--max-tokens', '900000')):
            self.assertEqual(argv[argv.index(flag) + 1], v, argv)
        new = self.state(hid)  # the headless lane picks up where the tab lane was: same cycle, same deadline
        self.assertEqual((new['status'], new['backend'], new['cycle'], new['deadline'], new['tokens']),
                         ('running', 'headless', 4, self.deadline, 1234))
        self.assertEqual(new['moved_from'], 'S1')
        for k in ('spawn', 'human_at', 'workspace', 'runner_pid'):
            self.assertFalse(new.get(k), k)
        old = self.state('S1')
        self.assertEqual(old['status'], 'finished')
        self.assertIn('headless', old['finished_reason'])
        self.assertIsNone(old['spawn'])  # nothing types into the old tab any more
        self.assertEqual(len(self.sent), 1, self.sent)
        self.assertIn(f'cmux stopped answering at {hhmm(T0)}; GOAL.md carries on headless (pid 4242)', self.sent[0])
        self.assertIn('carries on headless (pid 4242)', self.log())

    def test_not_before_fallback_after(self):
        self.ticks(T0, 15, 'down')  # T0 … T0+14 min
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.state('S1')['status'], 'running')

    def test_back_at_10_min_nothing_and_timer_resets(self):
        self.ticks(T0, 10, 'down')
        self.ticks(T0 + 10 * MIN, 1, 'ok')
        self.ticks(T0 + 11 * MIN, 10, 'down')  # down again: a new 15 minutes, not the old ones
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.sent, [])
        self.assertIn('cmux answers again', self.log())

    def test_never_twice(self):
        self.ticks(T0, 17, 'down')
        self.ticks(T0 + 17 * MIN, 30)
        self.assertEqual(len(self.spawned), 1)
        self.assertEqual(len(self.sent), 1, self.sent)

    def test_off_does_nothing(self):
        for off in ('off', '0'):
            with mock.patch.dict(os.environ, NIGHTLANE_SUP_FALLBACK_AFTER=off):
                self.ticks(T0, 40, 'down')
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.state('S1')['status'], 'running')

    def test_fallback_after_from_config(self):
        with mock.patch.dict(os.environ, NIGHTLANE_SUP_FALLBACK_AFTER='5'):
            self.ticks(T0, 6, 'down')
        self.assertEqual(len(self.spawned), 1)

    def test_refused_is_never_a_move(self):
        self.ticks(T0, 40, 'refused')
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.sent, [])

    def test_lane_not_running_is_left_alone(self):
        for st in ({'status': 'paused'}, {'status': 'finished', 'finished_at': '2027-01-15T20:00:00'},
                   {'status': 'quarantined'}, {'status': 'running', 'deadline': '2020-01-01T00:00:00'}):
            self.lane(**st)
            self.ticks(T0, 20, 'down')
            self.assertEqual(self.spawned, [], st)

    def test_headless_lane_is_not_moved(self):
        self.lane(backend='headless', runner_pid=None)
        self.ticks(T0, 20, 'down')
        self.assertEqual(self.spawned, [])

    def test_slept_machine_does_not_count_the_sleep(self):
        self.ticks(T0, 5, 'down')
        supervisor.tick(at=T0 + 60 * MIN)  # the Mac slept 55 min: no move on the waking tick …
        self.assertEqual(self.spawned, [])
        self.ticks(T0 + 61 * MIN, 5, 'down')  # … and the sleep is not counted as time cmux was down
        self.assertEqual(self.spawned, [])
        self.ticks(T0 + 66 * MIN, 6, 'down')
        self.assertEqual(len(self.spawned), 1)

    def test_a_live_headless_lane_on_the_goal_blocks_the_move(self):
        self.lane(headless.lane_id(self.goal), backend='headless', runner_pid=os.getpid())
        self.ticks(T0, 20, 'down')
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.state('S1')['status'], 'running')


class TellsWhy(Base):
    def status(self):
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch.object(supervisor, 'running_pid', return_value=os.getpid()):
            supervisor.cli(['status'])
        return [ln for ln in buf.getvalue().splitlines() if not ln.startswith('[')]

    def test_refused_named_in_status_and_doctor(self):
        self.ticks(T0, 2, 'refused')
        out = '\n'.join(self.status())
        self.assertIn('cmux refuses the supervisor', out)
        self.assertIn('cmux tab', out)
        with mock.patch.object(doctor, '_pid_running', return_value=os.getpid()), \
                mock.patch.object(supervisor, 'old_code', return_value=None):
            c = doctor.c_supervisor(now=T0 + 2 * MIN)
        self.assertEqual(c['status'], doctor.WARN, c)
        self.assertIn('cmux refuses the supervisor', json.dumps(c))

    def test_down_named_in_status(self):
        self.ticks(T0, 3, 'down')
        out = '\n'.join(self.status())
        self.assertIn(f'cmux is not answering (Connection refused) since {hhmm(T0)}', out)
        self.assertIn(f'move to headless at {hhmm(T0 + 15 * MIN)}', out)

    def test_quiet_when_it_answers(self):
        self.ticks(T0, 2, 'refused')
        self.ticks(T0 + 2 * MIN, 1, 'ok')
        out = '\n'.join(self.status())
        self.assertNotIn('cmux', out)


if __name__ == '__main__':
    unittest.main()
