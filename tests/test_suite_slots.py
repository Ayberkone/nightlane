"""suite-speed U7: a machine-wide cap on full test-suite runs.

13 Dec 00:03: seven full suites ran at once (four lanes' agents plus nightlane's baselines and gates), load average
463 on 14 cores; every run took 35+ min and timing tests failed from load alone. Every full Verify-all nightlane runs
(baseline, tick gate, final run, land) and `nightlane verify <goal> --suite` (what the lane prompt tells the agent
to use) now takes one of max(1, ncpu // 6) slots from one folder for the whole machine; others wait in line and
say "waiting for a test slot, N ahead". All runs here are faked: no real suite starts."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402
from unittest import mock  # noqa: E402

import test_gate_tick_check as u1  # noqa: E402  (module alias: discover does not collect its tests here)
from nightlane import baseline, config, rules, slots, verify  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable


def dead_pid():
    p = subprocess.Popen([PY, '-c', 'pass'])
    p.wait()
    return p.pid


def ticket(d, stamp, pid):
    path = os.path.join(d, f'wait-{stamp:020d}-{pid}.json')
    _fsutil._wj(path, {'pid': pid, 'label': 'other lane', 'since': 0})
    return path


class Limit(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop('NIGHTLANE_SUITE_SLOTS', None)

    def test_default_is_one_slot_per_six_cores_and_at_least_one(self):
        for cpus, want in ((14, 2), (4, 1), (36, 6), (None, 1)):
            with mock.patch.object(slots.os, 'cpu_count', return_value=cpus):
                self.assertEqual(slots.limit(), want, cpus)

    def test_the_knob_sets_the_count_and_zero_or_off_removes_the_cap(self):
        for v, want in (('3', 3), ('1', 1), ('0', None), ('off', None)):
            os.environ['NIGHTLANE_SUITE_SLOTS'] = v
            self.assertEqual(slots.limit(), want, v)
        os.environ['NIGHTLANE_SUITE_SLOTS'] = 'lots'
        with mock.patch.object(slots.os, 'cpu_count', return_value=14):
            self.assertEqual(slots.limit(), 2)

    def test_the_folder_is_machine_wide_not_per_state_dir(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_STATE_DIR': '/elsewhere/state'}):
            os.environ.pop('NIGHTLANE_SUITE_SLOTS_DIR', None)
            d = slots.slot_dir()
        self.assertEqual(d, os.path.join(config.home(), 'slots', 'suite'))
        self.assertFalse(d.startswith('/elsewhere'))

    def test_the_suite_itself_uses_its_sandbox_folder(self):
        self.assertTrue(slots.slot_dir().startswith(_fsutil.SANDBOX))


class Waiting(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='nl-slots-')
        self.addCleanup(shutil.rmtree, self.d, True)
        self.said = []

    def slot(self, n, sleep=None):
        return slots.Slot('test', say=self.said.append, sleep=sleep or self.fail_sleep, n=n, where=self.d)

    def fail_sleep(self, _):
        self.fail('waited although a slot was free')

    def test_a_raised_cap_frees_a_waiter_that_started_under_the_old_one(self):
        """17 Dec: slots raised 2 -> 4 at night; the lanes already waiting kept counting 2 and waited on."""
        held = self.slot(1).__enter__()
        self.addCleanup(held.__exit__, None, None, None)
        sleeps = []

        def sleep(_):
            sleeps.append(1)
            if len(sleeps) > 3:
                self.fail('the raised cap was never read')
            os.environ['NIGHTLANE_SUITE_SLOTS'] = '2'

        with mock.patch.dict(os.environ, {'NIGHTLANE_SUITE_SLOTS': '1'}):
            w = slots.Slot('test', say=self.said.append, sleep=sleep, where=self.d)
            self.assertEqual(w.n, 1)
            with w:
                self.assertIsNotNone(w.fh)
                self.assertEqual(w.n, 2)
        self.assertEqual(len(sleeps), 1)

    def test_a_count_given_by_the_caller_is_kept(self):
        held = self.slot(1).__enter__()
        self.addCleanup(held.__exit__, None, None, None)
        sleeps = []

        def sleep(_):
            sleeps.append(1)
            if len(sleeps) == 2:
                held.__exit__(None, None, None)

        with mock.patch.dict(os.environ, {'NIGHTLANE_SUITE_SLOTS': '5'}), self.slot(1, sleep=sleep) as w:
            self.assertEqual(w.n, 1)
        self.assertEqual(len(sleeps), 2)

    def test_a_slot_folder_that_cannot_be_written_runs_without_waiting(self):
        with mock.patch.object(slots.os, 'replace', side_effect=PermissionError('read-only')), self.slot(2) as s:
            self.assertIsNone(s.fh)
        self.assertTrue(any('running without waiting' in m for m in self.said), self.said)

    def test_a_free_slot_is_taken_at_once_and_given_back(self):
        with self.slot(2) as s:
            self.assertIsNotNone(s.fh)
            self.assertEqual(slots.running(self.d, 2), 1)
        self.assertEqual(slots.running(self.d, 2), 0)
        self.assertEqual(self.said, [])
        self.assertEqual([n for n in os.listdir(self.d) if n.startswith('wait-')], [])
        with self.slot(1):  # the same slot again, no wait
            pass

    def test_a_run_past_the_cap_waits_says_so_and_starts_when_one_ends(self):
        a, b = self.slot(2).__enter__(), self.slot(2).__enter__()
        self.addCleanup(b.__exit__, None, None, None)
        waits = []

        def sleep(secs):
            waits.append(secs)
            a.__exit__(None, None, None)  # one of the two running suites ends

        with self.slot(2, sleep) as c:
            self.assertIsNotNone(c.fh)
        self.assertEqual(len(waits), 1)
        self.assertEqual(self.said[0], 'waiting for a test slot, 0 ahead (2 of 2 running)')
        self.assertTrue(self.said[1].startswith('got a test slot after '), self.said)

    def test_waiters_go_first_come_first_served(self):
        older = ticket(self.d, 1, os.getppid())  # a live process queued before us
        seen = []

        def sleep(_):
            seen.append(slots.running(self.d, 1))  # the free slot was left to the older waiter
            os.remove(older)  # it got its slot (and is done)

        with self.slot(1, sleep) as c:
            self.assertIsNotNone(c.fh)
        self.assertEqual(seen, [0])
        self.assertEqual(self.said[0], 'waiting for a test slot, 1 ahead (0 of 1 running)')

    def test_a_dead_waiter_does_not_hold_the_line(self):
        stale = ticket(self.d, 1, dead_pid())
        with self.slot(1) as c:
            self.assertIsNotNone(c.fh)
        self.assertFalse(os.path.exists(stale))
        self.assertEqual(self.said, [])

    def test_a_slot_held_by_another_process_blocks_until_that_process_ends(self):
        code = ('import sys; from nightlane import slots\n'
                f'with slots.Slot("child", n=1, where={self.d!r}):\n'
                '    print("held", flush=True); sys.stdin.read()\n')
        env = dict(os.environ, PYTHONPATH=ROOT)
        child = subprocess.Popen([PY, '-c', code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
        self.addCleanup(lambda: child.poll() is None and child.kill())
        self.assertEqual(child.stdout.readline().strip(), 'held')

        def sleep(_):
            child.stdin.close()
            child.wait(timeout=_fsutil.scaled(30))
            child.stdout.close()

        with self.slot(1, sleep) as c:
            self.assertIsNotNone(c.fh)
        self.assertEqual(self.said[0], 'waiting for a test slot, 0 ahead (1 of 1 running)')

    def test_no_cap_never_waits(self):
        for n in (0, None):
            with mock.patch.object(slots, 'limit', return_value=None):
                with slots.Slot('x', say=self.said.append, sleep=self.fail_sleep, n=n,
                                where=os.path.join(self.d, 'never')) as s:
                    self.assertIsNone(s.fh)
        self.assertFalse(os.path.exists(os.path.join(self.d, 'never')))


class LandInASlot(unittest.TestCase):
    """land-keeps-going U2: a held slot file says whose run holds it, as a waiter ticket does, so `lane_land` can tell
    a lane's land checking from one queued, and a dead land from both."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='nl-slots-')
        self.addCleanup(shutil.rmtree, self.d, True)
        self.st = {'branch': 'nightlane/a', 'status': 'landed'}

    def held(self, **kv):
        s = slots.Slot('land nightlane/a: tests', say=lambda m: None, n=1, where=self.d, cwd=self.d, **kv).__enter__()
        self.addCleanup(s.__exit__, None, None, None)
        return s

    def test_the_held_slot_file_names_lane_branch_kind_and_folder(self):
        self.held(lane='lane-a', branch='nightlane/a', kind='land')
        rec = slots._read(os.path.join(self.d, 'slot-0.lock'))
        self.assertEqual((rec['pid'], rec['lane'], rec['branch'], rec['kind'], rec['cwd']),
                         (os.getpid(), 'lane-a', 'nightlane/a', 'land', os.path.abspath(self.d)))
        self.assertEqual(rec['label'], 'land nightlane/a: tests')

    def test_a_land_holding_the_slot_is_checking_and_one_queued_is_waiting(self):
        self.assertIsNone(slots.lane_land('lane-a', self.st, d=self.d))
        self.held(branch='nightlane/a', kind='land')
        self.assertEqual(slots.lane_land('lane-a', self.st, d=self.d), ('checking', 'nightlane/a'))
        ws = [('wait-1.json', {'pid': os.getpid(), 'lane': 'lane-a', 'branch': 'nightlane/a', 'kind': 'land'})]
        self.assertEqual(slots.lane_land('lane-a', self.st, d=tempfile.mkdtemp(dir=self.d), ws=ws),
                         ('waiting for a test slot', 'nightlane/a'))

    def test_another_lanes_land_or_a_dead_one_is_no_land_of_this_lane(self):
        self.held(lane='lane-b', branch='nightlane/b', kind='land')
        self.assertIsNone(slots.lane_land('lane-a', self.st, d=self.d))
        _fsutil._wj(os.path.join(self.d, 'slot-1.lock'), {'pid': dead_pid(), 'branch': 'nightlane/a', 'lane': ''})
        self.assertIsNone(slots.lane_land('lane-a', self.st, d=self.d))

    def test_a_plain_suite_in_the_slot_is_no_land(self):
        self.held(lane='lane-a')
        self.assertIsNone(slots.lane_land('lane-a', dict(self.st, status='running'), d=self.d))


class Recorder:
    """Stands in for slots.Slot: notes each slot taken."""
    taken = []

    def __init__(self, label='', **kw):
        self.label = label

    def __enter__(self):
        Recorder.taken.append(self.label)
        return self

    def __exit__(self, *exc):
        return False


class WhoTakesASlot(unittest.TestCase):
    def setUp(self):
        Recorder.taken = []
        p = mock.patch.object(slots, 'Slot', Recorder)
        p.start()
        self.addCleanup(p.stop)
        self.dir = tempfile.mkdtemp(prefix='nl-slots-who-')
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_the_gate_whole_suite_takes_a_slot_and_a_picked_run_does_not(self):
        ok, _, _ = rules.check_verify_all(self.dir, f'{PY} -c "print(1)"', 'a' * 40, u1.CLEAN, 60)
        self.assertTrue(ok)
        self.assertEqual(len(Recorder.taken), 1)
        self.assertIn('print(1)', Recorder.taken[0])
        rules.check_verify_all(self.dir, f'{PY} -c "print(2)"', 'a' * 40, u1.CLEAN, 60, slot=False)
        self.assertEqual(len(Recorder.taken), 1)

    def test_the_start_baseline_takes_a_slot(self):
        out = os.path.join(self.dir, 'b.json')
        res = baseline.run(out, f'{PY} -c "print(3)"', None, None, self.dir, 60)
        self.assertEqual(res['exit'], 0)
        self.assertEqual(len(Recorder.taken), 1)

    def test_the_start_baseline_duration_leaves_the_slot_wait_out(self):
        # R2: the clock started before the slot was taken, so a baseline that queued 5 min reported a 5-min suite
        # in every cycle prompt, which says "not counting the wait for a test slot"
        clock = [1000.0]
        fake_time = mock.Mock(monotonic=lambda: clock[0], time=lambda: 1.7e9 + clock[0])

        class Queued(Recorder):
            def __enter__(self):
                clock[0] += 300  # five minutes in the queue
                return super().__enter__()

        out = os.path.join(self.dir, 'b.json')
        with mock.patch.object(slots, 'Slot', Queued), mock.patch.object(baseline, 'time', fake_time):
            res = baseline.run(out, f'{PY} -c "print(4)"', None, None, self.dir, 60)
        self.assertEqual(res['exit'], 0)
        self.assertEqual(len(Recorder.taken), 1)
        self.assertEqual(res['duration'], 0)
        self.assertNotIn('slept', res)
        self.assertNotIn('takes about', baseline.prompt_text(res))

    def test_verify_suite_runs_the_goal_verify_all_in_a_slot_with_its_exit_code(self):
        goal = os.path.join(self.dir, 'goal.md')
        _fsutil._w(goal, f'# g\n\nVerify-all: `{PY} -c "import sys; sys.exit(3)"`\n\n- [ ] U1 x\n')
        with mock.patch('sys.stderr'):
            self.assertEqual(verify.cli([goal, '--suite']), 3)
        self.assertEqual(len(Recorder.taken), 1)
        _fsutil._w(goal, '# g\n\n- [ ] U1 x\n')
        with mock.patch('sys.stderr'):
            self.assertEqual(verify.cli([goal, '--suite']), 2)
        self.assertEqual(len(Recorder.taken), 1)

    def test_the_lane_prompt_tells_the_agent_to_run_verify_all_through_the_slot(self):
        t = baseline.prompt_text({'status': 'done', 'duration': 600, 'exit': 0, 'failed': [], 'sha': 'abc'})
        self.assertIn('nightlane verify <goal file> --suite', t)

    def test_a_suite_run_through_the_slot_always_goes_to_the_background(self):
        # R1: a short suite once got "give it a timeout of at least 2n min"; the slot wait comes on top of that and
        # can be long on a busy machine, so a fixed tool limit lost the run exactly then
        for dur in (12, 272.0, 9 * 60, 40 * 60):
            t = baseline.prompt_text({'status': 'done', 'duration': dur, 'exit': 0, 'failed': [], 'sha': 'abc'})
            self.assertIn('nightlane verify <goal file> --suite', t)
            self.assertIn('always run it in the background and wait for it inside this cycle', t)
            self.assertNotIn('give it a timeout', t)
            self.assertNotIn('600000', t)
        t = baseline.prompt_text({'status': 'timeout', 'duration': 1200, 'sha': 'abc'})
        self.assertEqual(t.count('in the background'), 1)


if __name__ == '__main__':
    unittest.main()
