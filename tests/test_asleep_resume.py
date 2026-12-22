"""16 Dec: a lane's reply died at 17:18:26 with "API Error: Your computer went to sleep mid-response" (StopFailure
server_error). The lid was closed (pmset: clamshell sleep 17:13:23 → full wake 19:10:47, only 5–15 s dark wakes in
between), so every supervisor tick of that spell was a "slept" tick: it held every resume and restarted the lane's
quiet timer (`woke`, plus the deadline move that touched the state file), and the backoff timers were shifted by the
whole tick gap, awake part included. Nothing could resume the lane while it slept, and after the real wake the
supervisor would still have waited two more awake ticks; meanwhile `nightlane status` said "running" for 2 h and the
owner resumed it by hand at 19:11:16.

Now a failed reply's wait counts awake time only (the monotonic clock stops while the Mac sleeps): its next try goes on
the first tick the Mac stays awake once that wait has passed, however often it slept in between, and a slept tick defers
it that one tick only. `nightlane status`, `status --all` and the dashboard say "reply failed (<error>, n in a row) ·
resumes ~HH:MM" instead of plain running.

In-process supervisor ticks on a fake clock (wall `at` + a fake monotonic), a fake terminal backend, no real tab, no
sleep."""
import os as _os, sys as _sys; _sys.path[:0] = [_os.path.dirname(_os.path.abspath(__file__)),  # tests/, repo
                                               _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))]
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, datetime as dt, io, json, os, shutil, tempfile, unittest  # noqa: E401
from unittest import mock

from nightlane import backends, core, supervisor as sup  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402
import test_manager_stopfail as ms  # noqa: E402  module import: its test classes must not run twice

T0 = 1_800_000_000.0  # a whole minute: the failure's times below read as exact HH:MM
PROMPT = '╭──────────────╮\n│ >            │\n╰──────────────╯\n  ? for shortcuts\n'
SLEPT = ('API Error: Your computer went to sleep mid-response. The response above may be incomplete.')


def iso(at):
    return dt.datetime.fromtimestamp(at).isoformat(timespec='seconds')


def hhmm(at):
    return dt.datetime.fromtimestamp(at).strftime('%H:%M')


class AsleepResume(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        sd = os.path.join(self.state, 'supervisor')
        os.makedirs(sd)
        env = mock.patch.dict(os.environ, {'NIGHTLANE_STATE_DIR': self.state, 'NIGHTLANE_LONG_TURN_MIN': '',
                                           'NIGHTLANE_LANG': 'en', 'NIGHTLANE_NO_NOTIFY': '1'})
        env.start()
        self.addCleanup(env.stop)
        for obj, name, val in ((core, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sd),
                               (sup, 'LOG', os.path.join(sd, 'log')), (sup, 'MEM', os.path.join(sd, 'mem.json')),
                               (sup, 'QUEUE', os.path.join(sd, 'queue.json')), (sup, 'PID', os.path.join(sd, 'pid')),
                               (sup, 'HEARTBEAT', os.path.join(sd, 'heartbeat.json')),
                               (sup, 'INTERVAL', 60), (sup, 'STALL_GRACE', 120), (sup, 'STOPFAIL_CAP', 600),
                               (sup, 'QUAR_MAX', 99), (sup, 'MGR_NUDGE', 10 ** 9)):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.fake = FakeBackend(ready={'LANE': 'idle'}, screens={'LANE': PROMPT}, agents={'LANE': 'agent'})
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.resumed = []
        for obj, name, kw in ((sup, 'run_resume', {'side_effect': lambda *a: self.resumed.append(self.at)}),
                              (sup, 'backoff_delay', {'return_value': 150}),  # a fixed backoff: no jitter
                              (sup.netcheck, 'probe', {'return_value': ('ok', 'api answers')}),
                              (sup.ap, 'notify', {}), (core, 'notify', {})):
            p = mock.patch.object(obj, name, **kw)
            p.start()
            self.addCleanup(p.stop)
        self.mono = 500_000.0
        p = mock.patch.object(core, 'mono_now', side_effect=lambda: self.mono)  # the clock every stamp reads
        p.start()
        self.addCleanup(p.stop)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-a.md')
        with open(self.goal, 'w') as f:
            f.write('# a lane\n\n## Units\n\n- [x] U1 first\n- [ ] U2 second\n')
        self.at = T0 - 30
        st = {'status': 'running', 'goal': self.goal, 'cycle': 8, 'max_cycles': 25, 'cycle_started': T0 - 900,
              'heartbeat': int(T0 - 60), 'started': iso(T0 - 8000), 'deadline': iso(T0 + 6 * 3600),
              'backend': 'cmux', 'repo': None}
        core.save(st, 'LANE')
        self.stamp(T0 - 60)
        with open(sup.MEM, 'w') as f:
            json.dump({'~tick': {'at': self.at, 'woke': 0, 'mono': self.mono}}, f)

    # ---- the fake world -----------------------------------------------------------------------------------------
    def files(self):
        return [os.path.join(self.state, f'LANE.{x}') for x in ('json', 'log')]

    def mtimes(self):
        return {p: os.path.getmtime(p) for p in self.files() if os.path.exists(p)}

    def stamp(self, at, before=None):
        """Files written since `before` carry the fake clock's time, as they would in real life (a deadline move after
        a sleep touches the lane's state file and log: that must not count as the lane coming back to life)."""
        for p, m in self.mtimes().items():
            if before is None or (before or {}).get(p) != m:
                os.utime(p, (at, at))

    def reply_dies(self, after=0):
        """The reply dies `after` s past the last tick, the Mac awake since (core.hook_stopfail on the fake clock)."""
        at, mono, before = self.at + after, self.mono, self.mtimes()
        self.mono += after
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'LANE'}), \
                mock.patch.object(core.time, 'time', return_value=at):
            self.assertEqual(core.hook_stopfail({'error': 'server_error', 'last_assistant_message': SLEPT}), 0)
        self.mono = mono
        self.stamp(at, before)
        return core.load('LANE')['stopfail']

    def tick(self, wall, awake):
        """The next supervisor tick, `wall` s after the last one; the Mac was awake for `awake` s of that."""
        self.at += wall
        self.mono += awake
        before = self.mtimes()
        sup.tick(at=self.at)
        self.stamp(self.at, before)
        return self.at

    def log(self):
        try:
            with open(sup.LOG) as f:
                return f.read()
        except OSError:
            return ''

    def status(self, *args):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'LANE'}), contextlib.redirect_stdout(out):
            core.cli(['status', *args])
        return out.getvalue()

    # ---- (a) sleeps of 300, 1900 and 3100 s between awake ticks -------------------------------------------------
    def test_a_failed_reply_is_resumed_on_the_first_awake_tick_past_its_backoff_however_the_mac_sleeps(self):
        self.reply_dies(30)                   # at T0
        self.tick(60, 60)               # awake 30 s since the failure
        self.tick(310, 10)              # slept 300 s: awake 40 s
        self.tick(60, 60)               # awake 100 s, though 400 s of wall clock passed: not yet
        self.assertEqual(self.resumed, [], 'wall-clock time asleep must not count as waiting')
        self.tick(1910, 10)             # slept 1900 s: awake 110 s
        a2 = self.tick(60, 60)          # awake 170 s ≥ the 120 s grace: the first awake tick past it
        self.assertEqual(self.resumed, [a2], self.log())
        self.assertEqual(self.reply_dies(20)['n'], 2)  # the resumed reply dies again; the Mac sleeps 3100 s at a2 + 40
        self.tick(3150, 50)             # 50 s awake since the try (backoff 150 s)
        self.tick(60, 60)               # 110 s
        self.assertEqual(self.resumed, [a2])
        a4 = self.tick(60, 60)          # 170 s ≥ 150 s: next try
        self.assertEqual(self.resumed, [a2, a4], self.log())

    # ---- (b) a slept tick defers it that one tick only -----------------------------------------------------------
    def test_a_slept_tick_defers_a_due_resume_by_that_one_tick_only(self):
        self.reply_dies(30)
        self.tick(60, 60)               # awake 30 s
        self.tick(700, 100)             # awake 90 s more, asleep 600 s, 10 s since the wake: 130 s, due, but this
        #                                 is the tick after a sleep
        self.assertEqual(self.resumed, [])
        a = self.tick(60, 60)           # the very next tick goes (not two ticks later on a restarted quiet timer)
        self.assertEqual(self.resumed, [a], self.log())

    def test_dark_wakes_hold_it_and_the_first_tick_the_mac_stays_awake_resumes_it(self):
        # lid closed: the Mac wakes for a few seconds every few minutes (pmset "DarkWake"), each wake one slept tick;
        # a reply started there dies again at the next sleep, so those ticks hold it however long it has waited
        self.reply_dies(30)
        self.tick(60, 60)
        for gap in (300, 1900, 3100, 1200):
            self.tick(gap, 15)
        self.assertEqual(self.resumed, [])
        a = self.tick(60, 60)           # the lid opened: the first awake tick
        self.assertEqual(self.resumed, [a], self.log())

    def test_a_long_tick_gap_with_the_mac_awake_is_no_sleep(self):
        # the supervisor was slow or stopped, the Mac was awake (monotonic moved with the wall clock): nothing slept
        self.reply_dies(30)
        self.tick(60, 60)
        a = self.tick(400, 400)
        self.assertEqual(self.resumed, [a], self.log())

    # ---- (c) status says it ----------------------------------------------------------------------------------------
    def test_status_says_the_reply_failed_and_when_it_resumes(self):
        self.reply_dies(30)
        self.tick(60, 60)               # awake 30 s of the 120 s grace: the next try at T0 + 120 if it stays awake
        want = f'reply failed (server_error, 1 in a row) · resumes ~{hhmm(T0 + 120)}'
        self.assertIn(want, self.status())
        self.assertIn(want, self.status('--all'))
        from nightlane import dashboard_data, dashboard_page
        model = dashboard_data.build(self.state, at=self.at)
        lane = next(x for x in model['lanes'] if x['surface'] == 'LANE')
        self.assertIn('reply failed (server_error, 1 in a row)', dashboard_page.now_card(model, lane, self.at))

    def test_status_after_a_sleep_moves_the_next_try_by_the_time_slept(self):
        self.reply_dies(30)
        self.tick(60, 60)               # 30 s awake
        self.tick(1950, 30)             # 60 s awake (asleep 1920 s): 60 s of the grace left
        self.assertIn(f'resumes ~{hhmm(self.at + 60)}', self.status())

    # ---- U2: the pieces the fix rests on -------------------------------------------------------------------------
    def test_the_failure_mark_carries_the_monotonic_clock(self):
        self.mono = 512_345.6
        self.assertEqual(self.reply_dies(30)['mono'], 512_375.6)  # awake time is measured from it

    def test_a_hook_after_the_failure_starts_the_wait_again(self):
        # the owner typed into the tab after the failure (a hook stamped the heartbeat): that reply is theirs, and a
        # /clear + resume right after it would wipe it, so the grace counts from that sign of life
        self.reply_dies(30)
        self.tick(60, 60)
        st = core.load('LANE')
        st['heartbeat'] = int(self.at + 70)
        core.save(st, 'LANE')
        self.stamp(self.at + 70)
        self.tick(120, 120)             # 150 s awake since the failure, 50 s since the hook
        self.tick(60, 60)               # 110 s since the hook
        self.assertEqual(self.resumed, [])
        a = self.tick(60, 60)           # 170 s
        self.assertEqual(self.resumed, [a], self.log())

    def test_status_says_when_it_is_not_resumed_again(self):
        for _ in range(sup.MAX_RESUMES):
            self.reply_dies(1)
        self.tick(60, 60)
        self.assertIn(f'reply failed (server_error, {sup.MAX_RESUMES} in a row) · not resumed again', self.status())
        self.assertEqual(self.resumed, [])

    def test_no_status_line_once_real_work_ends_the_run(self):
        self.reply_dies(30)
        self.tick(60, 60)
        core.clear_attention('LANE', 'a tool ran', work=True)
        self.assertNotIn('reply failed', self.status())

    # ---- U3: the lane's caffeinate through a failed reply, a deadline move and the resume -------------------------
    def fake_caffeinate(self):
        """A fake process table for core.keep_awake / release_awake: `caffeinate` is never started and no real process
        is ever signalled (pids above macOS's 99998 cannot name a real one). The clock core.now() reads is the fake one,
        so a caffeinate's `-t` can be checked to the second. The lane starts with a live caffeinate, as `go` gives it."""
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for k in ('NIGHTLANE_NO_CAFFEINATE', 'NIGHTLANE_DRY_SPAWN'):
            os.environ.pop(k, None)
        self.procs, self.stray = {}, []
        real_popen, real_kill, real_argv = core.subprocess.Popen, os.kill, core.awake_argv

        def popen(argv, *a, **kw):
            if argv and argv[0] != 'caffeinate':
                return real_popen(argv, *a, **kw)
            pid = 100_001 + len(self.procs)
            self.procs[pid] = {'argv': list(argv), 'alive': True}
            return mock.Mock(pid=pid)

        def kill(pid, sig):
            if pid not in self.procs:
                if sig == 0:
                    return real_kill(pid, 0)
                self.stray.append((pid, sig))  # never passed on: a test must not signal a real process
                return None
            if not self.procs[pid]['alive']:
                raise ProcessLookupError(pid)
            if sig:
                self.procs[pid]['alive'] = False
            return None
        for obj, name, kw in ((core.subprocess, 'Popen', {'side_effect': popen}), (core.os, 'kill', {'side_effect': kill}),
                              (core, 'awake_argv', {'side_effect': lambda secs: real_argv(secs, platform='darwin')}),
                              (core, 'now', {'side_effect': lambda: dt.datetime.fromtimestamp(self.at)})):
            p = mock.patch.object(obj, name, **kw)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: self.assertEqual(self.stray, [], 'a kill went to a pid that is not a fake caffeinate'))
        st = core.load('LANE')
        core.keep_awake(st)
        core.save(st, 'LANE')
        self.stamp(self.at)
        return st['caffeinate_pid']

    def awake(self):
        """The lane's caffeinate: (pid, its -t seconds) when the state names a live one, else (pid or None, None)."""
        pid = core.load('LANE').get('caffeinate_pid')
        p = self.procs.get(pid)
        if not p or not p['alive']:
            return pid, None
        self.assertEqual(p['argv'][:3], ['caffeinate', '-i', '-t'])
        return pid, int(p['argv'][3])

    def left(self):
        """Seconds from the fake now to the lane's deadline: what a fresh caffeinate's -t must be."""
        return int((dt.datetime.fromisoformat(core.load('LANE')['deadline']) -
                    dt.datetime.fromtimestamp(self.at)).total_seconds())

    def nightlane_resume(self):
        """What the supervisor's run_resume runs in the lane's tab (`nightlane resume`), in process; the /clear + resume
        typing is faked."""
        out = io.StringIO()
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'LANE'}), contextlib.redirect_stdout(out), \
                mock.patch.object(core, 'spawn_next_cycle') as spawn:
            self.assertEqual(core.cli(['resume']), 0, out.getvalue())
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(core.load('LANE')['status'], 'running')

    def alive(self):
        return sorted(pid for pid, p in self.procs.items() if p['alive'])

    def test_a_failed_reply_keeps_the_lanes_caffeinate_and_a_slept_deadline_move_re_arms_it_for_the_new_deadline(self):
        first = self.fake_caffeinate()
        self.assertEqual(self.awake(), (first, self.left()))
        self.reply_dies(30)                 # not a blocking error: the lane stays running, its caffeinate with it
        self.assertEqual(self.awake(), (first, self.left()))
        self.tick(60, 60)
        dl = core.load('LANE')['deadline']
        self.tick(1910, 10)                 # slept 1900 s: the deadline moves by it
        self.assertGreater(core.load('LANE')['deadline'], dl)
        pid, secs = self.awake()
        self.assertNotEqual(pid, first)
        self.assertEqual(secs, self.left(), 'the caffeinate must run to the moved deadline, not the old one')
        self.assertEqual(self.alive(), [pid], 'the old caffeinate is stopped, not left running beside the new one')
        self.tick(60, 60)                   # 100 s awake since the failure
        a = self.tick(60, 60)               # 160 s ≥ the 120 s grace
        self.assertEqual(self.resumed, [a], self.log())
        self.nightlane_resume()
        pid2, secs = self.awake()
        self.assertEqual((secs, self.alive()), (self.left(), [pid2]))

    def test_the_resume_after_a_failed_reply_gives_a_lane_whose_caffeinate_died_a_live_one(self):
        first = self.fake_caffeinate()
        self.reply_dies(30)
        self.procs[first]['alive'] = False  # it ended meanwhile (its -t ran out, or it was killed)
        self.tick(60, 60)
        self.tick(60, 60)
        a = self.tick(60, 60)
        self.assertEqual(self.resumed, [a], self.log())
        self.nightlane_resume()
        pid, secs = self.awake()
        self.assertNotEqual(pid, first)
        self.assertEqual((secs, self.alive()), (self.left(), [pid]))

    def test_a_resume_past_the_deadline_arms_the_caffeinate_for_the_fresh_window(self):
        self.fake_caffeinate()
        self.reply_dies(30)
        st = core.load('LANE')                        # the lane's whole window went by while its reply sat failed
        st.update(started=iso(self.at - 7200), deadline=iso(self.at - 60), window=3600)
        core.save(st, 'LANE')
        self.nightlane_resume()
        pid, secs = self.awake()
        self.assertEqual(core.load('LANE')['deadline'], iso(self.at + 3600))
        self.assertEqual((secs, self.alive()), (3600, [pid]))

    def test_a_blocking_reply_failure_stops_the_caffeinate_and_the_resume_starts_it_again(self):
        first = self.fake_caffeinate()
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'LANE'}):
            self.assertEqual(core.hook_stopfail({'error': 'authentication_failed',
                                                 'last_assistant_message': 'Invalid API key'}), 0)
        self.assertEqual(core.load('LANE')['status'], 'blocked')
        self.assertEqual((self.awake(), self.alive()), ((None, None), []), 'a blocked lane does not keep the Mac up')
        self.nightlane_resume()
        pid, secs = self.awake()
        self.assertNotEqual(pid, first)
        self.assertEqual((secs, self.alive()), (self.left(), [pid]))


class ManagerAsleep(ms.Base):
    """A manager tab whose reply failed (resume_failed_managers): nothing is typed on a tick after a sleep — with the
    lid closed that is a dark wake of a few seconds, and the "continue" would die again and use up a try."""

    def test_a_slept_tick_types_nothing_into_a_failed_manager_and_the_next_awake_tick_does(self):
        self.stopfail()
        sup.resume_failed_managers(self.q, self.mem, ms.T0 + 30 * ms.MIN, slept=True)
        self.assertEqual(self.pasted(), [])
        sup.resume_failed_managers(self.q, self.mem, ms.T0 + 31 * ms.MIN)
        self.assertEqual(len(self.pasted()), 1, self.log())


if __name__ == '__main__':
    unittest.main()
