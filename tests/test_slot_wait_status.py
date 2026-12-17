"""slot-wait-status U1: a lane whose run waits for a machine-wide test slot says so, and is never called stuck for it.

16 Dec: a lane's agent sat 10+ minutes in `nightlane verify --suite` behind three other suites; `nightlane status`
showed it as plain running, and the stall watcher called it a stall at 60 min without a commit. Overnight, lanes
waited 30-85 min for a slot the same way. slots.py printed "waiting for a test slot, 2 ahead" only into the agent's
own output, where nothing outside the tab sees it.

Here every run really queues through slots.Slot (all slots are held by this process, so no suite ever starts) from
the real entry points: the agent's `nightlane verify --suite` in its worktree, the start baseline and the tick gate
run from the lane's tab, and the land check. While it waits, `nightlane status`, `status --all`, the dashboard
and `supervisor status` say "waiting for a test slot, N ahead", and the supervisor's long-turn watcher neither
alerts nor counts the wait as part of the reply. Fake screens and backends, injected supervisor clock, temp dirs."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
from datetime import datetime  # noqa: E402
from unittest import mock  # noqa: E402

import test_gate_tick_check as u1  # noqa: E402  (module aliases: discover does not collect their tests here)
import test_land_merge as lm  # noqa: E402
from nightlane import (backends, baseline, core, dashboard_data, dashboard_page, rules, slots,  # noqa: E402
                       supervisor as sup, verify)
from nightlane.backends.fake import FakeBackend  # noqa: E402

PY = sys.executable
MIN = 60
WAIT = 'waiting for a test slot'
FOOTER = '✻ Running… (31m 4s · ↑ 2.1k tokens · esc to interrupt)\n'
GOAL = '# mail\n\nVerify-all: `true`\n\n## Units\n\n- [ ] U1 send mail\n  - verify: `true`\n'


def ticket(d, stamp, pid):
    """An older waiter of another lane, in the ticket format slots.py wrote before this goal (no lane key)."""
    path = os.path.join(d, f'wait-{stamp:020d}-{pid}.json')
    _fsutil._wj(path, {'pid': pid, 'label': 'another lane: suite', 'since': int(time.time()) - 300})
    return path


class SlotQueue:
    """Mixin: a machine whose every test slot is taken by another run, with `ahead` older waiters in line."""

    def queue_setup(self, n=2, ahead=2):
        self.slot_dir = tempfile.mkdtemp(prefix='nl-slotwait-')
        self.addCleanup(shutil.rmtree, self.slot_dir, True)
        env = mock.patch.dict(os.environ, {'NIGHTLANE_SUITE_SLOTS_DIR': self.slot_dir, 'NIGHTLANE_SUITE_SLOTS': str(n)})
        env.start()
        self.addCleanup(env.stop)
        self.holders = []
        for _ in range(n):
            h = slots.Slot('another lane: suite', n=n, where=self.slot_dir, say=lambda m: None).__enter__()
            self.addCleanup(h.__exit__, None, None, None)
            self.holders.append(h)
        self.ahead = [ticket(self.slot_dir, i + 1, os.getpid()) for i in range(ahead)]

    def free_all(self):
        for p in self.ahead:
            if os.path.exists(p):
                os.remove(p)
        for h in self.holders:
            h.__exit__(None, None, None)

    def while_queued(self, start, during, env=None):
        """start() is a real entry point that takes a test slot; during() runs once while it waits in line. Then
        the line clears and start() finishes; its result is returned."""
        calls = []

        def sleep(_):
            calls.append(1)
            if len(calls) > 1:
                raise AssertionError('the queued run never got its slot once the line was clear')
            try:
                during()
            finally:
                self.free_all()

        real = slots.Slot

        class Watched(real):
            def __init__(self, *a, **k):
                k['sleep'] = sleep
                k.setdefault('say', lambda m: None)
                super().__init__(*a, **k)

        with mock.patch.object(slots, 'Slot', Watched), mock.patch.dict(os.environ, env or {}):
            out = start()
        self.assertEqual(len(calls), 1, 'the run did not wait for a slot')
        return out


class LaneSetup(SlotQueue):
    """Mixin: a temp state dir with one running lane `LANE` working in its own worktree."""

    def lane_setup(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-slotwait-lane-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        sd = os.path.join(self.state, 'supervisor')
        os.makedirs(sd)
        for obj, name, val in ((core, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sd), (sup, 'LOG', os.path.join(sd, 'log')),
                               (sup, 'MEM', os.path.join(sd, 'mem.json')), (sup, 'QUEUE', os.path.join(sd, 'queue.json'))):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {'NIGHTLANE_LONG_TURN_MIN': '', 'NIGHTLANE_LONG_TURN_CAP_MIN': '',
                                           'NIGHTLANE_LANG': 'en'})
        env.start()
        self.addCleanup(env.stop)
        self.wt = self.worktree('mail')
        self.t0 = float(int(time.time()))
        self.st = self.lane_state('LANE', self.wt, 'mail')
        self.goal = self.st['goal']

    def worktree(self, name):
        wt = os.path.join(self.tmp, 'wt-' + name)
        os.makedirs(os.path.join(wt, 'sub'))
        _fsutil._w(os.path.join(wt, f'NIGHTLANE-{name}.md'), GOAL)
        return wt

    def lane_state(self, s, wt, name):
        st = {'status': 'running', 'goal': os.path.join(wt, f'NIGHTLANE-{name}.md'), 'cycle': 3, 'max_cycles': 12,
              'cycle_started': self.t0, 'heartbeat': int(self.t0), 'deadline': '2099-01-01T00:00:00',
              'started': '2026-12-16T09:00:00', 'backend': 'cmux', 'worktree': wt, 'repo': wt,
              'branch': f'nightlane/{name}'}
        _fsutil._wj(os.path.join(self.state, f'{s}.json'), st)
        return st

    def status_text(self, *args, lane='LANE'):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.dict(os.environ, {'NIGHTLANE_LANE': lane}):
            core.cli(['status', *args])
        return out.getvalue()

    def row(self, text, name='NIGHTLANE-mail.md'):
        return next((ln for ln in text.splitlines() if name in ln), '')

    def suite_in_worktree(self):
        """The agent's `nightlane verify <goal> --suite`, run in a folder of its worktree."""
        with mock.patch('sys.stderr', io.StringIO()):
            return verify.run_suite([self.goal], cwd=os.path.join(self.wt, 'sub'))


class StatusAndDashboard(LaneSetup, unittest.TestCase):
    def setUp(self):
        self.lane_setup()
        self.queue_setup(n=2, ahead=2)

    def test_status_says_the_agents_suite_waits_for_a_slot(self):
        seen = {}

        def during():
            seen['one'], seen['all'] = self.status_text(), self.status_text('--all')

        self.assertEqual(self.while_queued(self.suite_in_worktree, during), 0)
        self.assertIn(f'{WAIT}, 2 ahead', seen['one'])
        self.assertIn(f'{WAIT}, 2 ahead', self.row(seen['all']))
        self.assertNotIn('stuck in one reply', seen['one'])
        # once it has its slot the words are gone
        self.assertNotIn(WAIT, self.status_text())
        self.assertNotIn(WAIT, self.row(self.status_text('--all')))

    def test_dashboard_data_and_card_say_it_and_it_is_not_a_needs_you_item(self):
        seen = {}

        def during():
            at = time.time()
            seen['model'] = model = dashboard_data.build(self.state, at=at)
            seen['lane'] = lane = next(x for x in model['lanes'] if x['surface'] == 'LANE')
            seen['html'] = dashboard_page.now_card(model, lane, at)

        self.while_queued(self.suite_in_worktree, during)
        lane = seen['lane']
        self.assertEqual(lane['slot_wait']['ahead'], 2)
        en = dashboard_data.slot_wait_words(lane['slot_wait'], 'en')
        tr = dashboard_data.slot_wait_words(lane['slot_wait'], 'tr')
        self.assertTrue(en.startswith(f'{WAIT}, 2 ahead'), en)
        self.assertNotEqual(tr, en)  # said in both languages, like every other phrase on the page
        self.assertIn(en, seen['html'])
        self.assertIn(tr, seen['html'])
        self.assertFalse([a for a in seen['model']['attention'] if a['lane'] == 'LANE'])
        after = dashboard_data.build(self.state, at=time.time())
        self.assertIsNone(next(x for x in after['lanes'] if x['surface'] == 'LANE')['slot_wait'])

    def test_a_baseline_or_gate_run_queued_from_the_lane_tab_is_its_wait(self):
        """The start baseline and the tick gate run in a temporary checkout, outside the worktree: the waiter
        is matched by the lane's own tab id ($CMUX_SURFACE_ID of the hook that started it)."""
        elsewhere = tempfile.mkdtemp(prefix='nl-slotwait-checkout-')
        self.addCleanup(shutil.rmtree, elsewhere, True)
        starts = (
            lambda: baseline.run(os.path.join(elsewhere, 'b.json'), f'{PY} -c "print(1)"', None, None, elsewhere, 60),
            lambda: rules.check_verify_all(elsewhere, f'{PY} -c "print(2)"', 'a' * 40, u1.CLEAN, 60),
        )
        for i, start in enumerate(starts):
            if i:
                self.queue_setup(n=2, ahead=2)
            seen = {}
            self.while_queued(start, lambda: seen.update(all=self.status_text('--all')),
                              env={'CMUX_SURFACE_ID': 'LANE'})
            self.assertIn(f'{WAIT}, 2 ahead', self.row(seen['all']), i)

    def test_another_lanes_wait_is_shown_on_that_lane_only(self):
        other_wt = self.worktree('docs')
        self.lane_state('OTHER', other_wt, 'docs')
        seen = {}

        def start():
            with mock.patch('sys.stderr', io.StringIO()):
                return verify.run_suite([os.path.join(other_wt, 'NIGHTLANE-docs.md')], cwd=other_wt)

        def during():
            seen['all'], seen['one'] = self.status_text('--all'), self.status_text()

        self.while_queued(start, during, env={'CMUX_SURFACE_ID': 'OTHER'})
        self.assertIn(f'{WAIT}, 2 ahead', self.row(seen['all'], 'NIGHTLANE-docs.md'))
        self.assertNotIn(WAIT, self.row(seen['all']))
        self.assertNotIn(WAIT, seen['one'])

    def test_a_finished_lane_on_the_same_worktree_and_branch_does_not_wait(self):
        """Review R5: worktree paths and branches are reused by later lanes. A finished lane that once worked in
        this worktree on this branch is not 'waiting for a test slot' when the later lane's suite queues."""
        old = dict(self.st, status='finished', goal=os.path.join(self.wt, 'NIGHTLANE-old.md'),
                   finished_at=datetime.now().isoformat(timespec='seconds'), finished_reason='all units done')
        _fsutil._w(old['goal'], GOAL)
        _fsutil._wj(os.path.join(self.state, 'OLD.json'), old)
        seen = {}

        def during():
            seen['all'] = self.status_text('--all')
            model = dashboard_data.build(self.state, at=time.time())
            seen['lanes'] = {x['surface']: x for x in model['lanes']}

        self.while_queued(self.suite_in_worktree, during, env={'CMUX_SURFACE_ID': 'LANE'})
        self.assertIn(f'{WAIT}, 2 ahead', self.row(seen['all']))
        self.assertTrue(self.row(seen['all'], 'NIGHTLANE-old.md'))
        self.assertNotIn(WAIT, self.row(seen['all'], 'NIGHTLANE-old.md'))
        self.assertEqual(seen['lanes']['LANE']['slot_wait']['ahead'], 2)
        self.assertIsNone(seen['lanes']['OLD']['slot_wait'])

    def test_a_managers_suite_in_the_main_checkout_is_not_a_no_worktree_lanes_wait(self):
        """R10: a live lane without a worktree of its own works in the repo's main checkout. A manager's
        `nightlane verify --suite` queued there names the manager's tab: it is not that lane's wait, so the lane's
        status says nothing and the supervisor's watchers (reply=True) stay on for it."""
        main = os.path.join(self.tmp, 'main')
        os.makedirs(main)
        _fsutil._w(os.path.join(main, 'NIGHTLANE-nowt.md'), GOAL)
        nowt = dict(self.lane_state('NOWT', main, 'nowt'), worktree=None)
        _fsutil._wj(os.path.join(self.state, 'NOWT.json'), nowt)
        seen = {}

        def start():
            with mock.patch('sys.stderr', io.StringIO()):
                return verify.run_suite([os.path.join(main, 'NIGHTLANE-nowt.md')], cwd=main)

        def during():
            seen['reply'] = slots.lane_wait('NOWT', nowt, reply=True)
            seen['all'] = self.status_text('--all')

        self.while_queued(start, during, env={'CMUX_SURFACE_ID': 'MANAGER'})
        self.assertIsNone(seen['reply'])
        self.assertTrue(self.row(seen['all'], 'NIGHTLANE-nowt.md'))
        self.assertNotIn(WAIT, self.row(seen['all'], 'NIGHTLANE-nowt.md'))
        # the lane's own run there (its tab's id on the ticket) is still its wait
        self.queue_setup(n=2, ahead=2)
        self.while_queued(start, lambda: seen.update(own=slots.lane_wait('NOWT', nowt, reply=True)),
                          env={'CMUX_SURFACE_ID': 'NOWT'})
        self.assertEqual(seen['own']['ahead'], 2)

    def test_an_old_finished_lane_whose_land_check_waits_is_not_folded(self):
        """R7: `status --all` folds finished lanes older than 48 h into the "+N older" line. A lane that finished days
        ago and is being landed now waits for a slot: its row stays listed, as a parked row does."""
        old = dict(self.st, status='finished', goal=os.path.join(self.wt, 'NIGHTLANE-old.md'), branch='nightlane/old',
                   finished_at='2026-12-10T09:00:00', finished_reason='all units done')
        _fsutil._w(old['goal'], GOAL)
        path = os.path.join(self.state, 'OLD.json')
        _fsutil._wj(path, old)
        three_days = time.time() - 3 * 86400
        os.utime(path, (three_days, three_days))
        _fsutil._wj(os.path.join(self.slot_dir, f'wait-{9:020d}-{os.getpid()}.json'),
                    {'pid': os.getpid(), 'label': 'land nightlane/old: suite', 'since': int(time.time()),
                     'lane': 'OLD', 'cwd': self.tmp, 'branch': 'nightlane/old'})
        text = self.status_text('--all')
        self.assertIn(f'{WAIT}, 2 ahead', self.row(text, 'NIGHTLANE-old.md'))
        self.assertNotIn('older finished lane', text)
        self.free_all()
        os.remove(os.path.join(self.slot_dir, f'wait-{9:020d}-{os.getpid()}.json'))
        text = self.status_text('--all')  # once the check has its slot, the old row folds again
        self.assertFalse(self.row(text, 'NIGHTLANE-old.md'))
        self.assertIn('+1 older finished lane', text)

    def test_no_queued_run_says_nothing(self):
        self.free_all()
        self.assertNotIn(WAIT, self.status_text())
        self.assertNotIn(WAIT, self.status_text('--all'))
        model = dashboard_data.build(self.state, at=time.time())
        self.assertIsNone(model['lanes'][0]['slot_wait'])


class CmuxFake(FakeBackend):
    name = 'cmux'


class Watchers(LaneSetup, unittest.TestCase):
    """The supervisor's long-turn and stall watchers. The queued `nightlane verify` sleeps in its poll, so it gains
    no CPU time: busy_command finds nothing, which before this goal read as a stuck reply."""

    def setUp(self):
        self.lane_setup()
        self.queue_setup(n=2, ahead=2)
        self.fake = CmuxFake(ready={'LANE': 'busy'})
        self.fake.screens['LANE'] = FOOTER
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.resumed, self.notified = [], []
        for obj, name, rec in ((sup, 'run_resume', self.resumed), (sup.ap, 'notify', self.notified)):
            p = mock.patch.object(obj, name, side_effect=lambda *a, rec=rec, **k: rec.append(a))
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(sup, 'busy_command', return_value=None)
        p.start()
        self.addCleanup(p.stop)
        self.m = {}

    def tick(self, mins):
        with mock.patch.object(sup, 'last_activity', return_value=self.t0):
            sup.act('LANE', self.st, self.m, {}, self.t0 + mins * MIN)
        _fsutil._wj(sup.MEM, {'LANE': self.m})

    def sup_log(self):
        try:
            with open(sup.LOG) as f:
                return f.read()
        except OSError:
            return ''

    def test_a_reply_waiting_for_a_slot_is_no_long_turn_and_says_so(self):
        seen = {}

        def during():
            for mins in (31, 45, 70, 95, 130):  # past the 30-min limit, the 90-min cap and the stall silence
                self.tick(mins)
            seen['one'] = self.status_text()
            seen['running'] = sup.running_lines(at=self.t0 + 130 * MIN)
            seen['model'] = dashboard_data.build(self.state, at=self.t0 + 130 * MIN)

        self.while_queued(self.suite_in_worktree, during)
        self.assertEqual(self.notified, [])
        self.assertEqual(self.resumed, [])  # a running reply: never typed into
        self.assertIn(f'{WAIT}, 2 ahead', seen['one'])
        self.assertNotIn('stuck in one reply', seen['one'])
        self.assertTrue([ln for ln in seen['running'] if WAIT in ln and 'NIGHTLANE-mail.md' in ln], seen['running'])
        self.assertFalse([a for a in seen['model']['attention'] if a['kind'] in ('long_turn', 'stalled')])
        log = self.sup_log()
        self.assertIn(WAIT, log)
        self.assertNotIn('has been inside one reply', log)

    def test_the_slot_wait_is_left_out_of_the_reply_length(self):
        """Waiting from the reply's start to minute 40, then running: at minute 55 the reply has worked about
        15 min, under the 30-min limit. The watcher still works once the wait is over."""
        self.while_queued(self.suite_in_worktree, lambda: [self.tick(mins) for mins in (5, 15, 25, 40)])
        self.assertEqual(self.notified, [])
        self.tick(55)
        self.assertEqual(self.notified, [])
        self.assertNotIn('has been inside one reply', self.sup_log())
        self.tick(95)
        self.assertEqual(len(self.notified), 1)
        self.assertIn('inside one reply for 55 min', self.notified[0][0])  # 95 min less the 40-min wait
        lt = dashboard_data.long_turn(self.state, 'LANE', self.st, self.t0 + 95 * MIN)
        self.assertEqual(lt['min'], 55)

    def test_the_wait_over_line_says_whether_a_slot_was_taken_and_this_waits_length(self):
        """R9: the log said `got its test slot after N min of waiting` whenever the ticket went, also when the
        waiter was killed (Esc, a hook timeout), and N was the reply's total wait. Now it says "got its test slot"
        only when the waiter holds a slot, and N is this wait's minutes."""
        waits = {5: (0, 111), 15: (0, 111), 20: None, 30: (30, 222), 40: (30, 222), 50: None}
        holding = {111: False, 222: True}  # the first waiter was killed; the second took its slot

        def lane_wait(s, st, at, reply=False):
            w = waits.get(round((at - self.t0) / MIN))
            return None if w is None else {'ahead': 1, 'running': 2, 'n': 2, 'since': self.t0 + w[0] * MIN,
                                           'min': 0, 'label': 'wt-mail: suite', 'kind': '', 'pid': w[1]}
        with mock.patch.object(slots, 'lane_wait', side_effect=lane_wait), \
                mock.patch.object(slots, 'holds', side_effect=lambda pid, *a, **k: holding.get(pid, False)):
            for mins in sorted(waits):
                sup.slot_wait_step('LANE', self.st, self.m, self.t0 + mins * MIN)
        over = [ln for ln in self.sup_log().splitlines() if 'SLOT WAIT over' in ln]
        self.assertEqual(len(over), 2, over)
        self.assertIn('stopped waiting after 15 min', over[0])
        self.assertNotIn('got its test slot', over[0])
        self.assertIn('got its test slot after 10 min', over[1])  # this wait's 10 min, not the reply's 25
        self.assertEqual(self.m['slot_wait']['secs'], 25 * MIN)  # the reply's length still leaves out both waits

    def retime(self, mins):
        """The queued ticket's start on the supervisor's injected clock (its real clock is the test's own start)."""
        mine = [n for n, rec in slots.waiters(self.slot_dir) if slots.owns('LANE', self.st, rec)]
        self.assertEqual(len(mine), 1)
        path = os.path.join(self.slot_dir, mine[0])
        with open(path) as f:
            rec = json.load(f)
        _fsutil._wj(path, dict(rec, since=int(self.t0 + mins * MIN)))

    def test_a_long_turn_said_before_the_wait_is_dropped_meanwhile_and_not_said_again(self):
        self.tick(31)
        self.assertEqual(len(self.notified), 1)
        seen = {}

        def during():
            self.retime(35)
            self.tick(40)
            seen['one'] = self.status_text()
            seen['lt'] = dashboard_data.long_turn(self.state, 'LANE', self.st, self.t0 + 40 * MIN)
            self.tick(50)

        self.while_queued(self.suite_in_worktree, during)
        self.assertIn(f'{WAIT}, 2 ahead', seen['one'])
        self.assertNotIn('stuck in one reply', seen['one'])
        self.assertIsNone(seen['lt'])
        self.tick(60)  # 45 min of work (15 min waited): a long turn again, already said for this reply
        self.assertEqual(len(self.notified), 1)
        self.assertEqual(dashboard_data.long_turn(self.state, 'LANE', self.st, self.t0 + 60 * MIN)['min'], 45)

    def test_a_wait_behind_an_idle_looking_screen_is_no_stall(self):
        """The tick gate waits inside the Stop hook, where the tab may look idle: past the 50-min silence the
        stall rescue would /clear and resume over it."""
        self.fake.ready['LANE'] = 'idle'
        self.fake.screens['LANE'] = '> \n'
        self.while_queued(self.suite_in_worktree, lambda: [self.tick(mins) for mins in (55, 70, 120)])
        self.assertEqual(self.resumed, [])
        self.assertEqual(self.notified, [])
        self.assertIn(WAIT, self.sup_log())

    def test_a_failed_reply_is_told_and_resumed_while_its_background_suite_waits(self):
        """Review R2: the agent ran `verify --suite` in the background and its reply then ended on an API error.
        The waiter stays queued while the tab sits idle at its prompt: the reply is over, so the failed-reply alert
        and its resume after STALL_GRACE still go, instead of nothing until the slot comes (30-85 min overnight)."""
        self.fake.ready['LANE'] = 'idle'
        self.fake.screens['LANE'] = '> \n'
        self.st['stopfail'] = {'error': 'server_error', 'raw': 'API Error: 502 Bad Gateway', 'ts': int(self.t0 + 10 * MIN),
                               'n': 2, 'since': int(self.t0 + 10 * MIN), 'cycle_started': self.t0}
        seen = {}

        def during():
            self.tick(11)  # inside the grace: told (2 in a row), not resumed yet
            seen['told'] = list(self.notified)
            seen['early'] = list(self.resumed)
            self.tick(13)
            seen['one'] = self.status_text()

        with mock.patch.object(sup.netcheck, 'probe', return_value=('ok', 'answers')), \
                mock.patch.object(sup, 'gone_or_unreadable', return_value=False):
            self.while_queued(self.suite_in_worktree, during)
        self.assertEqual(len(seen['told']), 1, seen['told'])
        self.assertIn('server_error', seen['told'][0][0])
        self.assertEqual(seen['early'], [])
        self.assertEqual(len(self.resumed), 1)
        self.assertIn('after reply failure 2: server_error', self.resumed[0][2])
        self.assertIn(f'{WAIT}, 2 ahead', seen['one'])  # its run still waits, and status still says so
        self.assertNotIn('not a long turn or a stall', self.sup_log())


    def baseline_start(self):
        """The start baseline as begin()'s background job runs it: in a temporary checkout, from any shell."""
        elsewhere = tempfile.mkdtemp(prefix='nl-slotwait-baseline-')
        self.addCleanup(shutil.rmtree, elsewhere, True)
        return lambda: baseline.run(os.path.join(elsewhere, 'b.json'), f'{PY} -c "print(1)"', None, None, elsewhere,
                                    60, lane='LANE')

    def test_the_start_baselines_wait_leaves_the_stall_rescue_on(self):
        """Review R4: the start baseline is a detached background process, no part of the agent's reply. While it
        waits for a slot (baselines start with a batch of lanes, when every slot is busy), a tab idle and silent
        for 55 min is still resumed, as it is with nothing queued; status names the baseline's wait."""
        self.fake.ready['LANE'] = 'idle'
        self.fake.screens['LANE'] = '> \n'
        seen = {}

        def during():
            self.tick(55)
            seen['resumed'] = len(self.resumed)
            seen['one'] = self.status_text()
            seen['running'] = sup.running_lines(at=self.t0 + 55 * MIN)

        with mock.patch.object(sup, 'gone_or_unreadable', return_value=False):
            self.while_queued(self.baseline_start(), during)
        self.assertEqual(seen['resumed'], 1)
        self.assertIn(f'start baseline {WAIT}, 2 ahead', seen['one'])
        self.assertFalse([ln for ln in seen['running'] if WAIT in ln], seen['running'])
        self.assertNotIn('not a long turn or a stall', self.sup_log())
        self.assertNotIn('slot_wait', self.m)

    def test_the_start_baselines_wait_is_no_part_of_the_reply(self):
        """Review R4: a reply busy for 31 min while the baseline waits is a long turn of 31 min, alerted once."""
        self.while_queued(self.baseline_start(), lambda: self.tick(31))
        self.assertEqual(len(self.notified), 1)
        self.assertIn('inside one reply for 31 min', self.notified[0][0])
        self.assertIn('has been inside one reply', self.sup_log())

class LandCheck(SlotQueue, lm.LandCase):
    """`nightlane land` checks the merge with the goal's Verify-all inside a test slot, in a temporary worktree
    and usually from another tab (the manager's): its wait shows on the landed lane."""

    def setUp(self):
        super().setUp()
        self.queue_setup(n=1, ahead=0)

    def test_the_land_checks_wait_shows_on_the_landed_lane(self):
        wt = self.lane()
        os.makedirs(self.state, exist_ok=True)
        _fsutil._wj(os.path.join(self.state, 'DEMO.json'), {
            'status': 'finished', 'goal': os.path.join(wt, 'NIGHTLANE-demo.md'), 'branch': 'nightlane/demo',
            'worktree': wt, 'repo': wt, 'base': 'base', 'cycle': 3, 'max_cycles': 9,
            'started': '2026-12-16T09:00:00', 'finished_at': datetime.now().isoformat(timespec='seconds'),
            'finished_reason': 'all units done'})
        seen = {}

        def during():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                core.cli(['status', '--all'])
            seen['all'] = out.getvalue()
            model = dashboard_data.build(self.state, at=time.time())
            seen['lane'] = next(x for x in model['lanes'] if x['surface'] == 'DEMO')
            seen['page'] = dashboard_page.page(model)

        rc, out = self.while_queued(lambda: self.land('nightlane/demo'), during)
        self.assertEqual(rc, 0, out)
        self.assertIn(WAIT, out)  # the land's own output says it, as before
        row = next((ln for ln in seen['all'].splitlines() if 'NIGHTLANE-demo.md' in ln), '')
        self.assertIn(f'{WAIT}, 0 ahead', row)
        lane = seen['lane']
        self.assertEqual(lane['slot_wait']['ahead'], 0)
        # the page says it too: a lane being landed is finished, so its Done row (not a running card) carries it
        self.assertNotEqual(dashboard_page.phase(lane), 'now')
        for lang in ('en', 'tr'):
            words = dashboard_data.slot_wait_words(lane['slot_wait'], lang)
            self.assertIn(words, dashboard_page.done_row(lane, time.time()))
            self.assertIn(words, seen['page'])

    def test_a_lane_in_the_folder_land_was_typed_in_does_not_wait_for_the_land(self):
        """`land` is usually typed in the main checkout, where a lane without a worktree of its own may be running.
        The check runs in a temp worktree: its ticket names that folder, so the other lane is not 'waiting for a test
        slot' (status, dashboard) and the supervisor does not switch off its long-turn alert and stall resume."""
        wt = self.lane()
        os.makedirs(self.state, exist_ok=True)
        _fsutil._wj(os.path.join(self.state, 'DEMO.json'), {
            'status': 'finished', 'goal': os.path.join(wt, 'NIGHTLANE-demo.md'), 'branch': 'nightlane/demo',
            'worktree': wt, 'repo': wt, 'base': 'base', 'cycle': 3, 'max_cycles': 9,
            'started': '2026-12-16T09:00:00', 'finished_at': datetime.now().isoformat(timespec='seconds'),
            'finished_reason': 'all units done'})
        other = {'status': 'running', 'goal': os.path.join(self.repo, 'NIGHTLANE-other.md'), 'branch': 'base',
                 'worktree': None, 'repo': self.repo, 'cycle': 2, 'max_cycles': 9}
        here = os.getcwd()
        os.chdir(self.repo)  # typed in the main checkout
        self.addCleanup(os.chdir, here)
        seen = {}

        def during():
            seen['other'] = slots.lane_wait('OTHER', other)
            seen['other_text'] = core.slot_wait_text('OTHER', other)
            with open(os.path.join(self.state, 'DEMO.json')) as f:
                seen['demo'] = slots.lane_wait('DEMO', json.load(f))
            seen['cwd'] = [r.get('cwd') for _, r in slots.waiters(self.slot_dir) if str(r.get('label')).startswith('land ')]

        rc, out = self.while_queued(lambda: self.land('nightlane/demo'), during)
        self.assertEqual(rc, 0, out)
        self.assertIsNone(seen['other'])
        self.assertEqual(seen['other_text'], '')
        self.assertEqual(seen['demo']['ahead'], 0)  # the landed lane still says it
        self.assertEqual(len(seen['cwd']), 1)
        self.assertIn('nightlane-land-', seen['cwd'][0])  # the temp worktree, not the folder land was typed in

    def test_an_older_lane_on_the_landed_branch_does_not_wait_for_the_land(self):
        """Review R5: an older finished lane that had the same branch and worktree does not say the land's wait;
        the land ticket names the lane land found, and only that lane says it."""
        wt = self.lane()
        os.makedirs(self.state, exist_ok=True)
        rec = {'status': 'finished', 'goal': os.path.join(wt, 'NIGHTLANE-demo.md'), 'branch': 'nightlane/demo',
               'worktree': wt, 'repo': wt, 'base': 'base', 'cycle': 3, 'max_cycles': 9,
               'started': '2026-12-16T09:00:00', 'finished_at': datetime.now().isoformat(timespec='seconds'),
               'finished_reason': 'all units done'}
        _fsutil._wj(os.path.join(self.state, 'DEMO.json'), rec)
        old_goal = os.path.join(wt, 'NIGHTLANE-old.md')
        _fsutil._w(old_goal, GOAL)
        _fsutil._wj(os.path.join(self.state, 'A-OLD.json'), dict(rec, goal=old_goal, started='2026-12-10T09:00:00'))
        seen = {}

        def during():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                core.cli(['status', '--all'])
            seen['all'] = out.getvalue()
            model = dashboard_data.build(self.state, at=time.time())
            seen['lanes'] = {x['surface']: x for x in model['lanes']}

        rc, out = self.while_queued(lambda: self.land('nightlane/demo'), during)
        self.assertEqual(rc, 0, out)
        rows = {name: next((ln for ln in seen['all'].splitlines() if name in ln), '')
                for name in ('NIGHTLANE-demo.md', 'NIGHTLANE-old.md')}
        self.assertIn(f'{WAIT}, 0 ahead', rows['NIGHTLANE-demo.md'])
        self.assertTrue(rows['NIGHTLANE-old.md'])
        self.assertNotIn(WAIT, rows['NIGHTLANE-old.md'])
        self.assertEqual(seen['lanes']['DEMO']['slot_wait']['ahead'], 0)
        self.assertIsNone(seen['lanes']['A-OLD']['slot_wait'])


class LandResolve(lm.LandCase):
    """R11: `land <branch>` (or its goal file) with several lane records on that branch picked the last state file in
    name order, so an older lane's record was the one land recorded, archived and showed its check on. It picks a live
    or held record first, then the latest started."""

    def rec(self, sid, wt, name, started, status='finished'):
        os.makedirs(self.state, exist_ok=True)
        goal = os.path.join(wt, f'NIGHTLANE-{name}.md')
        if not os.path.exists(goal):
            _fsutil._w(goal, GOAL)
        _fsutil._wj(os.path.join(self.state, f'{sid}.json'), {
            'status': status, 'goal': goal, 'branch': 'nightlane/demo', 'worktree': wt, 'repo': wt,
            'base': 'base', 'cycle': 3, 'max_cycles': 9, 'started': started})

    def test_the_newest_record_on_the_branch_or_goal_is_the_lane(self):
        from nightlane import land
        wt = self.lane()
        self.rec('DEMO', wt, 'demo', '2026-12-16T09:00:00')
        self.rec('Z-OLD', wt, 'old', '2026-12-10T09:00:00')  # sorts last by name, started first
        self.assertEqual(land.resolve('nightlane/demo', self.repo)['lane'], 'DEMO')
        self.assertEqual(land.resolve('demo', self.repo)['lane'], 'DEMO')
        self.rec('Z-SAME-GOAL', wt, 'demo', '2026-12-12T09:00:00')  # an older run of the same goal file
        self.assertEqual(land.resolve(os.path.join(wt, 'NIGHTLANE-demo.md'), self.repo)['lane'], 'DEMO')
        self.assertEqual(land.resolve('Z-OLD', self.repo)['lane'], 'Z-OLD')  # a lane id named is that lane

    def test_a_live_or_held_record_comes_before_a_newer_finished_one(self):
        from nightlane import land
        wt = self.lane()
        self.rec('A-HELD', wt, 'demo', '2026-12-12T09:00:00', status='paused')
        self.rec('B-NEW', wt, 'demo', '2026-12-17T09:00:00')  # sorts last by name, started last, but finished
        self.assertEqual(land.resolve('nightlane/demo', self.repo)['lane'], 'A-HELD')


class HowItWorks(unittest.TestCase):
    """R8: docs/how-it-works.md's Supervisor row and its failure table say that a lane waiting for a test slot is
    never a stall or a long turn (cli.md and configuration.md said so; this page did not)."""

    def test_the_supervisor_row_and_the_failure_table_name_the_slot_wait(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'docs', 'how-it-works.md')
        with open(path, encoding='utf-8') as f:
            rows = [ln for ln in f.read().splitlines() if ln.startswith('|')]
        sup_row = next(ln for ln in rows if ln.startswith('| Supervisor |'))
        self.assertIn('test slot', sup_row)
        self.assertTrue([ln for ln in rows if 'test slot' in ln.split('|')[1] and 'stall' in ln], rows)


class TicketOwner(unittest.TestCase):
    """slots.owns: which lane a waiter ticket belongs to."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-slotwait-own-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.wt = os.path.join(self.tmp, 'wt-mail')
        self.st = {'status': 'running', 'worktree': self.wt, 'repo': self.wt, 'branch': 'nightlane/mail'}

    def test_an_old_ticket_a_lookalike_folder_or_a_finished_lanes_tab_is_no_lanes_wait(self):
        self.assertFalse(slots.owns('LANE', self.st, {'pid': 1, 'label': 'wt-mail: suite', 'since': 0}))
        self.assertFalse(slots.owns('LANE', self.st, {'lane': '', 'cwd': self.wt + '2'}))
        self.assertFalse(slots.owns('LANE', self.st, {'lane': '', 'cwd': os.path.join(self.wt + '2', 'sub')}))
        self.assertFalse(slots.owns('LANE', self.st, {'lane': 'OTHER', 'cwd': self.tmp}))
        done = dict(self.st, status='finished')
        self.assertFalse(slots.owns('LANE', done, {'lane': 'LANE', 'cwd': self.tmp}))  # the tab now runs other work
        self.assertTrue(slots.owns('LANE', self.st, {'lane': 'LANE', 'cwd': self.tmp}))
        self.assertTrue(slots.owns('LANE', self.st, {'lane': '', 'cwd': self.wt}))
        self.assertTrue(slots.owns('LANE', done, {'lane': '', 'cwd': self.tmp, 'branch': 'nightlane/mail'}))

    def test_a_finished_lane_on_the_same_worktree_or_branch_owns_no_later_run(self):
        """Review R5: only a live or held lane owns a run by its tab or folder; a land ticket names its lane, and
        falls back to the branch only when land found no lane record."""
        old = dict(self.st, status='finished')
        suite = {'lane': 'LANE', 'cwd': os.path.join(self.wt, 'sub')}
        self.assertTrue(slots.owns('LANE', self.st, suite))
        self.assertFalse(slots.owns('OLD', old, suite))
        self.assertFalse(slots.owns('OLD', old, {'lane': '', 'cwd': self.wt}))
        self.assertTrue(slots.owns('OLD', dict(self.st, status='blocked'), {'lane': '', 'cwd': self.wt}))
        land = {'lane': 'LANE', 'cwd': self.tmp, 'branch': 'nightlane/mail'}
        self.assertTrue(slots.owns('LANE', dict(self.st, status='finished'), land))
        self.assertFalse(slots.owns('OLD', old, land))
        self.assertTrue(slots.owns('OLD', old, dict(land, lane='')))

    def test_a_ticket_that_names_a_lane_belongs_to_that_lane_only(self):
        """R10: the folder match is for tickets that name no lane (a run from a plain shell). A ticket with another
        tab's lane id in this lane's folder (a manager's suite in the main checkout) is not this lane's wait."""
        main = os.path.join(self.tmp, 'main')
        nowt = {'status': 'running', 'worktree': None, 'repo': main, 'branch': 'base'}
        self.assertFalse(slots.owns('NOWT', nowt, {'lane': 'MANAGER', 'cwd': main}))
        self.assertFalse(slots.owns('NOWT', nowt, {'lane': 'MANAGER', 'cwd': os.path.join(main, 'sub')}))
        self.assertFalse(slots.owns('LANE', self.st, {'lane': 'OTHER', 'cwd': self.wt}))
        self.assertTrue(slots.owns('NOWT', nowt, {'lane': '', 'cwd': main}))
        self.assertTrue(slots.owns('NOWT', nowt, {'lane': 'NOWT', 'cwd': self.tmp}))
        self.assertTrue(slots.owns('LANE', self.st, {'cwd': os.path.join(self.wt, 'sub')}))  # no lane key at all

    def test_the_lanes_reply_wait_comes_before_its_baseline_wait(self):
        """Review R4: lane_wait names the agent's own queued run before the older start baseline; the watchers
        (reply=True) never see the baseline's wait."""
        d = os.path.join(self.tmp, 'slots')
        os.makedirs(d)
        base = ('wait-1', {'pid': os.getpid(), 'label': 'b: suite', 'since': 100, 'lane': 'LANE', 'cwd': self.tmp,
                           'kind': 'baseline'})
        suite = ('wait-2', {'pid': os.getpid(), 'label': 'wt-mail: suite', 'since': 200, 'lane': '', 'cwd': self.wt})
        with mock.patch.dict(os.environ, {'NIGHTLANE_SUITE_SLOTS': '2'}):
            both = slots.lane_wait('LANE', self.st, 300, [base, suite], d)
            alone = slots.lane_wait('LANE', self.st, 300, [base], d)
            hidden = slots.lane_wait('LANE', self.st, 300, [base], d, reply=True)
        self.assertEqual((both['ahead'], both['kind']), (1, ''))
        self.assertEqual((alone['ahead'], alone['kind']), (0, 'baseline'))
        self.assertTrue(dashboard_data.slot_wait_words(alone, 'en').startswith(f'start baseline {WAIT}, 0 ahead'))
        self.assertIsNone(hidden)

    def test_the_start_baseline_job_names_its_lane(self):
        """The baseline runs in a background process of the starting shell, maybe not the lane's own tab."""
        goal = os.path.join(self.tmp, 'NIGHTLANE-mail.md')
        _fsutil._w(goal, GOAL)
        jobs = []
        st = {'goal': goal, 'cwd': self.tmp}
        with mock.patch.dict(os.environ, {'NIGHTLANE_BASELINE': 'on'}):
            baseline.begin(st, 'LANE', os.path.join(self.tmp, 'state'),
                           spawner=lambda job, sd, lane: jobs.append(job) or 1)
        self.assertEqual(jobs[0]['lane'], 'LANE')


if __name__ == '__main__':
    unittest.main()
