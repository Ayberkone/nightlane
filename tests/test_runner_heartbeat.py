"""watchdog/heartbeat hardening — the headless runner beats while it waits out a usage limit (and while it
is paused, retrying, or running an agent), and a live pid only counts as a live runner with a fresh beat: a stale
beat on a pid that is not an nightlane runner is pid reuse after a reboot, so the watchdog restarts the lane."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, subprocess, sys, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_headless import Base, WORK  # noqa: E402
from test_linux_parity import WatchdogBase, dead_pid  # noqa: E402
from nightlane import core, doctor, headless, run, supervisor  # noqa: E402
from _fsutil import _r  # noqa: E402


def sleeper(*tail):
    """A live process whose command line ends with `tail` (to look like a runner, or like anything else)."""
    p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', *tail],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return p


class Clock:
    """An injected clock: SLEEP advances it, time.time() reads it."""
    def __init__(self, t=1_000_000.0):
        self.t = t
        self.beats = []

    def time(self):
        return self.t

    def sleep(self, secs):
        self.t += secs


class Beats(Base):
    def lane(self, **kw):
        s = headless.lane_id(self.goal)
        st = {'status': 'running', 'backend': 'headless', 'goal': self.goal, 'cwd': self.repo, 'cycle': 1,
              'surface': s, 'deadline': (core.now() + core.dt.timedelta(hours=2)).isoformat(timespec='seconds')}
        st.update(kw)
        core.save(st, s)
        return s

    def test_a_limit_wait_beats_every_step_on_the_injected_clock(self):
        s = self.lane()
        clock = Clock()
        beats = []
        fake_time = mock.Mock(time=clock.time)
        with mock.patch.object(headless, 'time', fake_time), mock.patch.object(headless, 'SLEEP', clock.sleep), \
                mock.patch.object(headless, 'PAUSE_POLL', 30), \
                mock.patch.object(headless, 'touch', side_effect=lambda lane: beats.append(clock.t)):
            self.assertTrue(headless.Runner(s, io.StringIO()).sleep_live(600))
        self.assertGreaterEqual(len(beats), 20)  # 600 s in 30-s steps
        gaps = [b - a for a, b in zip(beats, beats[1:])]
        self.assertLessEqual(max(gaps), 30)  # never silent longer than one poll step
        self.assertLess(30, 2 * supervisor.WATCHDOG_GRACE)

    def test_the_wait_stops_beating_once_the_lane_is_stopped(self):
        s = self.lane()
        clock = Clock()
        beats = []

        def sleep(secs):
            clock.sleep(secs)
            if len(beats) == 3:
                st = core.load(s)
                st['status'] = 'finished'
                core.save(st, s)
        with mock.patch.object(headless, 'time', mock.Mock(time=clock.time)), mock.patch.object(headless, 'SLEEP', sleep), \
                mock.patch.object(headless, 'PAUSE_POLL', 30), \
                mock.patch.object(headless, 'touch', side_effect=lambda lane: beats.append(clock.t)):
            self.assertFalse(headless.Runner(s, io.StringIO()).sleep_live(600))
        self.assertEqual(len(beats), 3)

    def test_touch_writes_the_runner_file_and_last_beat_reads_it(self):
        s = self.lane(heartbeat=100)
        st = core.load(s)
        self.assertEqual(headless.last_beat(st, s), 100)
        headless.touch(s)
        self.assertTrue(os.path.exists(headless.hb_path(s)))
        self.assertGreater(headless.last_beat(st, s), time.time() - 30)
        self.assertGreater(headless.last_beat(st), time.time() - 30)  # the lane id from st['surface']
        self.assertEqual(headless.last_beat({'heartbeat': 'junk'}, 'headless-none-000'), 0)

    def test_touch_never_raises(self):
        with mock.patch.object(core, 'STATE_DIR', os.path.join(self.state, 'README-not-a-dir', 'x')), \
                mock.patch.object(headless.os, 'makedirs', side_effect=OSError('ro')):
            headless.touch('headless-x-1')

    def test_a_real_run_with_a_limit_leaves_a_fresh_beat(self):
        reset = int(time.time()) + 3  # headroom: a slow CI runner can eat a 1s window before the limit is parsed
        self.steps({'is_error': True, 'result': f'Claude AI usage limit reached|{reset}'},
                   dict(WORK, next='U2', result='NIGHTLANE: DONE'), {})
        t0 = time.time()
        with mock.patch.object(headless, 'touch', wraps=headless.touch) as tw:
            rc, out, st = self.run_lane()
        self.assertEqual(rc, 0, out)
        self.assertGreaterEqual(tw.call_count, 3)  # start + the limit wait steps (+ agent polls)
        self.assertGreaterEqual(os.path.getmtime(headless.hb_path(headless.lane_id(self.goal))), int(t0))

    def test_a_paused_runner_beats(self):
        s = self.lane(status='paused')
        n = []

        def sleep(_secs):
            n.append(1)
            if len(n) >= 2:
                st = core.load(s)
                st['status'] = 'finished'
                core.save(st, s)
        with mock.patch.object(headless, 'SLEEP', sleep), mock.patch.object(headless, 'touch') as tw:
            headless.Runner(s, io.StringIO()).run()
        self.assertGreaterEqual(tw.call_count, 2)


class State(unittest.TestCase):
    def setUp(self):
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            p.kill()
            p.wait()

    def spawn(self, *tail):
        p = sleeper(*tail)
        self.procs.append(p)
        return p.pid

    def test_dead_pid_is_dead(self):
        self.assertEqual(headless.runner_state({'runner_pid': dead_pid(), 'heartbeat': int(time.time())}), 'dead')
        self.assertEqual(headless.runner_state({}), 'dead')

    def test_live_pid_with_a_fresh_beat_is_alive_whatever_it_is(self):
        pid = self.spawn()
        at = time.time()
        self.assertEqual(headless.runner_state({'runner_pid': pid, 'heartbeat': int(at) - 10}, 'x', at, 240), 'alive')

    def test_stale_beat_on_a_reused_pid_is_dead(self):
        pid = self.spawn('some', 'other', 'program')
        at = time.time() + 10_000  # the injected clock: hours after the last beat
        self.assertEqual(headless.runner_state({'runner_pid': pid, 'heartbeat': int(time.time())}, 'x', at, 240),
                         'dead')

    def test_stale_beat_on_an_nightlane_runner_is_hung_not_dead(self):
        pid = self.spawn('-m', 'nightlane', 'headless', 'goal.md')
        at = time.time() + 10_000
        self.assertEqual(headless.runner_state({'runner_pid': pid, 'heartbeat': 0}, 'x', at, 240), 'hung')

    def test_the_default_stale_window_is_twice_the_grace(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_SUP_WATCHDOG_GRACE': '50'}):
            self.assertEqual(headless.stale_after(), 100)
        pid = self.spawn('unrelated')
        now = time.time()
        with mock.patch.dict(os.environ, {'NIGHTLANE_SUP_WATCHDOG_GRACE': '50'}):
            self.assertEqual(headless.runner_state({'runner_pid': pid, 'heartbeat': now - 90}, 'x', now), 'alive')
            self.assertEqual(headless.runner_state({'runner_pid': pid, 'heartbeat': now - 110}, 'x', now), 'dead')

    def test_looks_like_runner(self):
        self.assertTrue(headless.looks_like_runner('/usr/bin/python3 -m nightlane headless /r/g.md --max-cycles 5'))
        self.assertTrue(headless.looks_like_runner('/home/u/.local/bin/nightlane run g.md --foreground'))
        self.assertFalse(headless.looks_like_runner('/usr/sbin/sshd -D'))
        self.assertFalse(headless.looks_like_runner('nightlane supervisor run'))
        self.assertFalse(headless.looks_like_runner(None))

    def test_a_runner_whose_command_line_is_wider_than_the_terminal_is_still_a_runner(self):
        # procps `ps` cuts its output at $COLUMNS even into a pipe (CI, 4 Dec: a long interpreter path pushed
        # `-m nightlane headless` past 100 columns and the runner read as pid reuse → 'dead')
        pid = self.spawn('x' * 300, '-m', 'nightlane', 'headless', 'goal.md')
        with mock.patch.dict(os.environ, {'COLUMNS': '40'}):
            self.assertTrue(headless.cmdline(pid).endswith('-m nightlane headless goal.md'))
            self.assertEqual(headless.runner_state({'runner_pid': pid, 'heartbeat': 0}, 'x', time.time() + 10_000,
                                                   240), 'hung')

    def test_cmdline_is_failure_tolerant(self):
        self.assertIn('time.sleep', headless.cmdline(self.spawn()))
        self.assertIsNone(headless.cmdline(dead_pid()))
        self.assertIsNone(headless.cmdline('junk'))
        with mock.patch.object(headless.subprocess, 'run', side_effect=OSError('no ps')):
            self.assertIsNone(headless.cmdline(os.getpid()))


class Watchdog(WatchdogBase):
    def setUp(self):
        super().setUp()
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            p.kill()
            p.wait()
        super().tearDown()

    def spawn(self, *tail):
        p = sleeper(*tail)
        self.procs.append(p)
        return p.pid

    def test_pid_reused_after_a_reboot_is_restarted(self):
        pid = self.spawn('launchd-child')  # alive, but not ours
        st = self.lane(runner_pid=pid, heartbeat=int(self.at - 3 * 120))
        self.assertEqual(supervisor.watchdog(self.s, st, {}, self.at), 'restart')
        self.assertIn(f'DRY watchdog restart {self.s}', self.slog())

    def test_inside_two_graces_a_live_pid_is_left_alone(self):
        pid = self.spawn('launchd-child')
        st = self.lane(runner_pid=pid, heartbeat=int(self.at - 200))  # > grace, < 2 × grace
        self.assertIsNone(supervisor.watchdog(self.s, st, {}, self.at))

    def test_a_runner_waiting_out_a_limit_is_alive_by_its_beat_file(self):
        pid = self.spawn('launchd-child')
        st = self.lane(runner_pid=pid, heartbeat=int(self.at - 5 * 3600),  # the state's beat: from cycle start
                       limit={'until': 'x'})
        headless.touch(self.s)
        self.assertIsNone(supervisor.watchdog(self.s, st, {}, time.time()))

    def test_a_silent_nightlane_runner_is_hung_and_logged_once(self):
        pid = self.spawn('-m', 'nightlane', 'headless', self.goal)
        st = self.lane(runner_pid=pid, heartbeat=int(self.at - 3600))
        m = {}
        self.assertEqual(supervisor.watchdog(self.s, st, m, self.at), 'hung')
        self.assertEqual(supervisor.watchdog(self.s, st, m, self.at + 60), 'hung')
        self.assertEqual(self.slog().count('alive but silent'), 1)
        self.assertNotIn('watchdog restart', self.slog())
        headless.touch(self.s)
        self.assertIsNone(supervisor.watchdog(self.s, st, m, time.time()))
        self.assertNotIn('hung', m)

    def test_a_dead_runner_with_a_fresh_beat_file_waits(self):
        st = self.lane(heartbeat=0)
        headless.touch(self.s)
        self.assertEqual(supervisor.watchdog(self.s, st, {}, time.time()), 'wait')


class Refusals(Base):
    def setUp(self):
        super().setUp()
        self.procs = []
        self.s = headless.lane_id(self.goal)

    def tearDown(self):
        for p in self.procs:
            p.kill()
            p.wait()
        super().tearDown()

    def old_lane(self, *tail, beat):
        p = sleeper(*tail)
        self.procs.append(p)
        st = {'status': 'running', 'backend': 'headless', 'goal': self.goal, 'cwd': self.repo, 'cycle': 4,
              'max_cycles': 9, 'max_agents': 2, 'runner_pid': p.pid, 'heartbeat': beat, 'surface': self.s,
              'progress': self.goal[:-3] + '-PROGRESS.md',
              'deadline': (core.now() + core.dt.timedelta(hours=2)).isoformat(timespec='seconds')}
        core.save(st, self.s)
        return p.pid

    def test_start_refuses_over_a_hung_runner(self):
        self.old_lane('-m', 'nightlane', 'headless', self.goal, beat=0)
        with mock.patch('sys.stderr', io.StringIO()) as err:
            rc, _out, _st = self.run_lane()
        self.assertEqual(rc, 1)
        self.assertIn('already running', err.getvalue())

    def test_start_continues_over_a_reused_pid(self):
        self.old_lane('unrelated', beat=0)
        self.steps(dict(WORK, next='U2', result='NIGHTLANE: DONE'), {})
        rc, out, st = self.run_lane()
        self.assertEqual(rc, 0, out)
        self.assertIn('continuing lane', out)
        self.assertEqual(st['cycles'][0]['n'], 4)

    def test_run_refuses_over_a_live_runner_but_not_a_reused_pid(self):
        a = mock.Mock(foreground=False)
        self.old_lane('-m', 'nightlane', 'headless', self.goal, beat=int(time.time()))
        out = io.StringIO()
        self.assertEqual(run.run_headless(a, self.goal, self.repo, out), 1)
        self.assertIn('already running', out.getvalue())
        self.old_lane('unrelated', beat=0)
        with mock.patch.object(headless, 'spawn', side_effect=RuntimeError('spawned')):
            with self.assertRaisesRegex(RuntimeError, 'spawned'):
                run.run_headless(a, self.goal, self.repo, io.StringIO())

    def test_doctor_warns_on_a_hung_runner_and_fails_on_a_reused_pid(self):
        with mock.patch.object(supervisor, 'lanes', side_effect=lambda: [(self.s, core.load(self.s))]):
            self.old_lane('-m', 'nightlane', 'headless', self.goal, beat=0)
            r = doctor.c_headless()
            self.assertEqual(r['status'], doctor.WARN)
            self.assertIn('stale heartbeat', r['detail'])
            self.assertIn(f'{self.s}.runner.log', r['fix'])
            self.old_lane('unrelated', beat=0)
            self.assertEqual(doctor.c_headless()['status'], doctor.FAIL)
            self.old_lane('unrelated', beat=int(time.time()))
            self.assertEqual(doctor.c_headless()['status'], doctor.OK)


if __name__ == '__main__':
    unittest.main()
