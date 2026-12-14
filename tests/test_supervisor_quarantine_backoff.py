"""supervisor robustness — restart-intensity quarantine, exponential backoff with full jitter, heartbeat.json
dead-man file, install-launchd. Same harness as test_nightlane_supervisor.py (real nightlane.py + fake cmux)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, plistlib, random, subprocess, sys, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_nightlane_supervisor as base  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
from nightlane import supervisor as sup  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
from _fsutil import _r, _rj, _wj  # noqa: E402


def written_during(hb, t0, t1):
    """The heartbeat came from a tick that ran between t0 and t1 (`ts` is the tick's start, truncated to whole s)."""
    return isinstance(hb.get('ts'), int) and int(t0) <= hb['ts'] <= t1


class HeartbeatWindow(unittest.TestCase):
    """The heartbeat check holds however long the tick takes, and still rejects a heartbeat from before the tick."""
    def test_a_slow_tick_under_load_still_counts(self):
        t0 = 1_800_000_000.4
        hb = {'ts': int(t0)}  # the tick started at t0 and took 30 s (two suites at once)
        self.assertTrue(written_during(hb, t0, t0 + 30))
        self.assertFalse(abs(hb['ts'] - (t0 + 30)) <= 5)  # the old check failed exactly here

    def test_a_heartbeat_from_before_the_tick_is_rejected(self):
        t0 = 1_800_000_000.4
        self.assertFalse(written_during({'ts': int(t0) - 3}, t0, t0 + 1))  # the old 5 s slack let this pass
        self.assertFalse(written_during({'ts': int(t0) + 5}, t0, t0 + 1))  # from a later tick
        self.assertFalse(written_during({}, t0, t0 + 1))


class SupervisorU7(unittest.TestCase):
    def setUp(self):
        base.Supervisor.setUp(self)

    for _n in ('mkgoal', 'screen', 'sup', 'ap', 'st', 'patch', 'calls', 'lane_log', 'suplog', 'mem', 'start', 'finish'):
        locals()[_n] = getattr(base.Supervisor, _n)
    del _n

    def mempath(self):
        return os.path.join(self.state, 'supervisor', 'mem.json')

    def setmem(self, s='LANE', **kv):
        p = self.mempath(); os.makedirs(os.path.dirname(p), exist_ok=True)
        m = _rj(p) if os.path.exists(p) else {}
        m.setdefault(s, {}).update(kv); _wj(p, m)

    def resumes(self):
        return self.lane_log().count('RESUME by command')

    # ---- restart intensity → quarantine
    def test_more_than_four_resumes_in_two_hours_quarantines_the_lane(self):
        self.start(); self.sup('manager', 'MGR', self.goal)
        now = time.time()
        self.setmem(acts=[now - 600 * i for i in range(1, 6)])  # 5 automatic actions in the last hour
        self.patch(status='stalled')
        self.sup('tick')
        self.assertEqual(self.resumes(), 0)
        st = self.st()
        self.assertEqual(st['status'], 'quarantined')
        self.assertEqual(st['quarantined']['from'], 'stalled')
        self.assertIsNone(st.get('spawn'))
        self.assertIn('QUARANTINED by the supervisor', self.lane_log())
        self.assertIn('QUARANTINE NIGHTLANE-one.md', self.suplog())
        ev = [json.loads(x) for x in _r(os.path.join(self.state, 'LANE.events.jsonl')).splitlines(True)]
        self.assertEqual(ev[-1]['kind'], 'quarantine')
        self.assertEqual(self.calls().count('paste --surface MGR --submit SUPERVISOR EVENT'), 1)
        # nothing automatic afterwards: more ticks type nothing and alert nothing more
        self.sup('tick'); self.sup('tick')
        self.assertEqual(self.resumes(), 0)
        self.assertEqual(self.suplog().count('ALERT quarantine:'), 1)
        self.assertEqual(self.calls().count('paste --surface MGR --submit SUPERVISOR EVENT'), 1)

    def test_old_actions_outside_the_window_do_not_count(self):
        self.start()
        self.setmem(acts=[time.time() - 7300 - i for i in range(10)] + [time.time() - 60])
        self.patch(status='stalled'); self.sup('tick')
        self.assertEqual(self.resumes(), 1)
        self.assertEqual(self.st()['status'], 'running')
        self.assertEqual(len(self.mem()['acts']), 2)  # pruned to the window + this resume

    def test_four_resumes_are_allowed_the_count_includes_this_one(self):
        self.start()
        self.setmem(acts=[time.time() - 60 * i for i in range(1, 5)])  # 4 → this one is the 5th, still allowed
        self.patch(status='stalled'); self.sup('tick')
        self.assertEqual(self.resumes(), 1)
        self.patch(status='stalled'); self.sup('tick')  # 6th → quarantine
        self.assertEqual(self.resumes(), 1)
        self.assertEqual(self.st()['status'], 'quarantined')

    def test_resume_by_command_lifts_quarantine_and_resets_the_counter(self):
        self.start()
        self.setmem(acts=[time.time() - 60 * i for i in range(1, 6)])
        self.patch(status='stalled'); self.sup('tick')
        self.assertEqual(self.st()['status'], 'quarantined')
        r = self.ap('resume'); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        st = self.st()
        self.assertEqual(st['status'], 'running'); self.assertNotIn('quarantined', st)
        self.assertIn('UNQUARANTINED by command', self.lane_log())
        self.patch(status='stalled'); self.sup('tick')
        self.assertIn('quarantine of NIGHTLANE-one.md lifted', self.suplog())
        self.assertEqual(self.resumes(), 2)  # the command + one supervisor resume
        self.assertEqual(self.st()['status'], 'running')

    def test_hooks_leave_a_quarantined_lane_alone_and_start_refuses_stop_finishes(self):
        self.start(); self.patch(status='quarantined', quarantined={'ts': 1, 'reason': 'x', 'from': 'stalled'})
        self.ap('hook-stop', stdin=json.dumps({'last_assistant_message': 'ok\nNIGHTLANE: CONTINUE'}))
        self.assertEqual(self.st()['status'], 'quarantined'); self.assertEqual(self.st()['cycle'], 1)
        r = self.ap('start', self.goal); self.assertEqual(r.returncode, 1)
        self.ap('stop'); self.assertEqual(self.st()['status'], 'finished')

    def test_budget_restarts_count_toward_quarantine(self):
        self.goal = self.mkgoal('NIGHTLANE-one.md', '- [x] a\n- [ ] b\n')
        self.sup('queue', 'LANE', self.mkgoal('NIGHTLANE-next.md', '- [ ] z\n'))
        self.start(self.goal, '--max-cycles', '1')
        self.finish('NIGHTLANE: CONTINUE')
        self.setmem(acts=[time.time() - 60 * i for i in range(1, 6)])
        self.sup('tick')
        self.assertNotIn('paste --surface LANE --submit Run:', self.calls())
        self.assertEqual(self.st()['status'], 'quarantined')
        self.assertEqual(self.st()['quarantined']['from'], 'finished')

    # ---- backoff
    def test_backoff_is_exponential_with_full_jitter_and_a_floor(self):
        # module globals and the global RNG are restored afterwards, so later tests see the real defaults
        for name in ('BACKOFF', 'BACKOFF_CAP'):
            mock.patch.object(sup, name, getattr(sup, name)).start()
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(random.setstate, random.getstate())
        sup.BACKOFF, sup.BACKOFF_CAP = 180, 3600
        random.seed(7)
        for n, ceil in ((1, 180), (2, 360), (3, 720), (5, 2880), (9, 3600)):
            ds = [sup.backoff_delay(n) for _ in range(400)]
            self.assertTrue(all(60 <= d <= ceil for d in ds), (n, min(ds), max(ds)))
            self.assertGreater(max(ds), ceil * 0.8)  # really spread over the whole range
        sup.BACKOFF = 0
        self.assertEqual(sup.backoff_delay(4), 0)

    def test_backoff_test_leaves_the_module_globals_alone(self):
        before = (sup.BACKOFF, sup.BACKOFF_CAP)
        r = unittest.TextTestRunner(stream=open(os.devnull, 'w'), verbosity=0)
        res = r.run(SupervisorU7('test_backoff_is_exponential_with_full_jitter_and_a_floor'))
        r.stream.stream.close()
        self.assertTrue(res.wasSuccessful())
        self.assertEqual((sup.BACKOFF, sup.BACKOFF_CAP), before)

    def test_next_resume_gate_holds_until_its_time(self):
        self.start()
        self.setmem(next_resume=time.time() + 600)
        self.patch(status='stalled'); self.sup('tick')
        self.assertEqual(self.resumes(), 0)
        self.setmem(next_resume=time.time() - 1)
        self.sup('tick')
        self.assertEqual(self.resumes(), 1)
        m = self.mem()
        self.assertIn('next_resume', m); self.assertEqual(len(m['acts']), 1)

    def test_old_mem_without_next_resume_uses_the_linear_gate(self):
        self.env['NIGHTLANE_SUP_BACKOFF'] = '1000'
        self.start(); self.setmem(last_resume=time.time() - 10)
        self.patch(status='stalled'); self.sup('tick')
        self.assertEqual(self.resumes(), 0)
        self.setmem(last_resume=time.time() - 2000); self.sup('tick')
        self.assertEqual(self.resumes(), 1)
        self.assertGreaterEqual(self.mem()['next_resume'] - time.time(), 59)  # floor min(BACKOFF, 60)

    # ---- dead-man switch
    def tick_window(self):
        """Run one tick; return (heartbeat, start, end). `ts` is the tick's start time, so the right check is that it
        lies inside this call's window — not within N s of the clock afterwards, which only measured how long the tick
        took (12 Dec: failed while a second suite loaded the machine, passed alone)."""
        t0 = time.time()
        self.sup('tick')
        t1 = time.time()
        return _rj(os.path.join(self.state, 'supervisor', 'heartbeat.json')), t0, t1

    def test_every_tick_writes_the_heartbeat(self):
        self.start()
        hb, t0, t1 = self.tick_window()
        self.assertTrue(written_during(hb, t0, t1), (hb.get('ts'), t0, t1))
        self.assertEqual(hb['lanes'], {'LANE': 'running'})
        self.assertEqual(hb['version'], sup.VERSION)
        self.assertIsInstance(hb['pid'], int)

    def test_heartbeat_written_with_no_lanes(self):
        hb, t0, t1 = self.tick_window()
        self.assertEqual(hb['lanes'], {})
        self.assertTrue(written_during(hb, t0, t1), (hb.get('ts'), t0, t1))

    # ---- launchd
    def test_install_launchd_writes_the_plist_and_does_not_load_it(self):
        d = os.path.join(self.tmp, 'LaunchAgents')
        r = subprocess.run([sys.executable, base.SUP, 'install-launchd', '--dir', d], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        path = os.path.join(d, 'dev.nightlane.supervisor.plist')
        with open(path, 'rb') as f:
            pl = plistlib.load(f)
        self.assertEqual(pl['Label'], 'dev.nightlane.supervisor')
        self.assertTrue(pl['KeepAlive']); self.assertTrue(pl['RunAtLoad']); self.assertEqual(pl['ThrottleInterval'], 30)
        self.assertEqual(pl['ProgramArguments'][-1], 'run')
        self.assertTrue(pl['ProgramArguments'][1].endswith(os.path.join('nightlane', 'supervisor.py')))
        self.assertEqual(pl['EnvironmentVariables']['NIGHTLANE_STATE_DIR'], self.state)
        self.assertEqual(pl['EnvironmentVariables']['NIGHTLANE_SUP_FOREVER'], '1')
        self.assertIn(f'launchctl bootstrap gui/{os.getuid()} {path}', r.stdout)
        self.assertNotIn('launchctl', self.calls())
        self.assertEqual([f for f in os.listdir(d)], ['dev.nightlane.supervisor.plist'])  # no temp left behind


if __name__ == '__main__':
    unittest.main()
