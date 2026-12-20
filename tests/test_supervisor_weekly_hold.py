"""The supervisor stops asking a manager to start work while the account's week is nearly used up (s87).

The evidence, 20 Dec: the 7-day usage window sat at 95–99 % from 01:38 until its 16:00 reset. All that time the
supervisor kept asking the manager to start work: "ended with work left: restart?" and the idle nudge ("nothing has
run … for 15/30/60/255 min. Start the next lane your plan allows now"), never a word about the week. Each reply spent
more of what was left.

Now, while `<state>/ratelimits.json` says the 7-day window is at or over NIGHTLANE_SUP_WEEKLY_HOLD (90 %) and its
`resets_at` is still ahead (a snapshot of any age: the figure never drops inside a window), the idle nudge types
nothing and `supervisor status` says why and until when; the end wake and the dated-wait wake still come but name the
figure and the reset and say that a restart now uses up the rest of the week. Running lanes are not touched.
Temp state dir, temp ratelimits.json, fake clock; no wall clock, no real tab."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import json, os, unittest
from unittest import mock

import test_handoff_only_new_ends as h1  # noqa: E402  module import: its test classes must not run twice
import test_supervisor_nudges_idle_manager as n1  # noqa: E402
from nightlane import core, decide, goalfile, headless, proctree, recover, supervisor  # noqa: E402
from nightlane.backends.cmux import CmuxBackend  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = h1.T0
AT = T0 + 3600
RESET = AT + 3 * 3600  # the window resets 3 h after AT
OLD = AT - 5 * 3600    # the snapshot was written 5 h before AT (no Claude session refreshed it since)
WEEK = 'uses up the rest of the week'


def hm(x):
    return dt.datetime.fromtimestamp(x).strftime('%H:%M')


class Week:
    """Writes the statusline tee's snapshot into the test's own state dir (core.STATE_DIR is patched to it), and keeps
    the test off the machine: every tab goes to a FakeBackend, and a real cmux call or `ps` read fails the test.
    20 Dec: the base class left supervisor.bk on the real cmux, so the idle nudge read real screens, the real cmux tree
    and the real process table, and the gate's run of these tests failed once on what the machine was doing."""
    def setUp(self):
        super().setUp()
        self.b = FakeBackend(ready={'MGR': 'idle'})
        for p in (mock.patch.object(supervisor, 'bk', lambda s=None: self.b),
                  mock.patch.object(CmuxBackend, 'run', side_effect=AssertionError('a real cmux call')),
                  mock.patch.object(proctree, 'table', side_effect=AssertionError('a real ps read'))):
            p.start(); self.addCleanup(p.stop)

    def week(self, used=96, resets_at=RESET, ts=OLD, raw=None):
        path = os.path.join(core.STATE_DIR, 'ratelimits.json')
        self.assertTrue(path.startswith(self.tmp), path)  # never the real ~/.nightlane/state/ratelimits.json
        seven = {'used_percentage': used}
        if resets_at is not None:
            seven['resets_at'] = resets_at
        with open(path, 'w') as f:
            f.write(raw if raw is not None else json.dumps({'ts': ts, 'seven_day': seven}))


class IdleNudge(Week, n1.Base):
    Q = {'manager_surface': 'MGR'}
    FINISHED = [('A', {'status': 'finished', 'goal': 'g'})]

    def setUp(self):
        super().setUp()
        self.mem = {}

    def run_for(self, start, minutes, lanes=None):
        for k in range(minutes):
            supervisor.nudge_idle_managers(self.Q, self.mem, start + 60 * k, self.FINISHED if lanes is None else lanes)

    def row(self, at):
        lines = supervisor.nudge_lines(self.mem, at)
        self.assertEqual(len(lines), 1, lines)
        return lines[0]

    def test_a_held_week_types_nothing_and_status_says_why_and_until_when(self):  # (a)
        self.week(96)
        self.run_for(AT, 40)
        self.assertEqual(self.nudges(), [], self.wakes)
        row = self.row(AT + 40 * 60)
        self.assertIn('held', row)
        self.assertIn('96 %', row)
        self.assertIn(hm(RESET), row)
        self.assertIn('NIGHTLANE_SUP_WEEKLY_HOLD', row)

    def test_a_reset_on_a_later_day_shows_its_day_in_next_and_the_time_once(self):  # R2
        later = AT + 2 * 86400
        self.week(96, resets_at=later)
        self.run_for(AT, 20)
        row = self.row(AT + 20 * 60)
        when = dt.datetime.fromtimestamp(later).strftime('%a %d %b %H:%M')
        self.assertIn(f'next {when} (held', row)  # not a bare "next 16:00" that reads as today
        self.assertEqual(row.count(hm(later)), 1, row)

    def test_a_reset_today_shows_next_hh_mm_once(self):  # R2
        today = AT + 30 * 60  # AT is on the hour, so its half past is the same day in every time zone (RESET is not)
        self.week(96, resets_at=today)
        self.run_for(AT, 20)
        row = self.row(AT + 20 * 60)
        self.assertIn(f'next {hm(today)} (held', row)
        self.assertEqual(row.count(hm(today)), 1, row)

    def test_the_docs_quote_the_held_status_line_as_the_code_prints_it(self):  # R6
        """CHANGELOG.md, configuration.md and cli.md quote the held `nudge` line; R2 changed its wording and two of
        them kept the old `held: … until 16:00`. Build the line from the code, write it with 16:00, and look for it."""
        today = AT + 30 * 60
        self.week(96, resets_at=today)
        self.run_for(AT, 20)
        row = self.row(AT + 20 * 60)
        quoted = row[row.index('next '):].replace(hm(today), '16:00')
        self.assertIn('(held: ', quoted)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for rel in ('CHANGELOG.md', 'docs/reference/configuration.md', 'docs/reference/cli.md'):
            with open(os.path.join(root, rel), encoding='utf-8') as f:
                text = f.read()
            self.assertTrue(quoted in text, f'{rel} should quote the held status line as printed: {quoted}')
            self.assertFalse('until 16:00`' in text, f'{rel} still quotes the old held wording')

    def test_a_hold_counts_no_nudge_step_and_the_first_nudge_comes_at_the_reset(self):  # (b) + the spell keeps its start
        self.week(96, resets_at=AT + 40 * 60)
        self.run_for(AT, 40)  # held all along, though the nudge was due at AT + 15 min
        self.assertEqual(self.nudges(), [], self.wakes)
        self.run_for(AT + 40 * 60, 1)  # the reset: due at once, not 15 min later
        self.assertEqual(len(self.nudges()), 1, self.wakes)
        self.assertIn('nothing has run for 40 min', self.nudges()[0])
        e = self.mem['~nudge']['MGR']
        self.assertEqual(e.get('step'), 1, e)  # the held time counted no step
        self.assertFalse(e.get('fruitless'), e)

    def test_one_log_line_when_the_hold_starts_and_one_when_it_ends(self):
        self.week(96, resets_at=AT + 40 * 60)
        self.run_for(AT, 45)
        self.assertEqual(self.log().count('weekly hold on'), 1, self.log())
        self.assertEqual(self.log().count('weekly hold off'), 1, self.log())

    def test_at_or_after_the_reset_the_nudge_is_typed_as_today(self):  # (b)
        self.week(96, resets_at=AT)
        self.run_for(AT, 20)
        self.assertEqual(len(self.nudges()), 1, self.wakes)

    def test_under_the_hold_level_the_nudge_is_typed_as_today(self):  # (c)
        self.week(89)
        self.run_for(AT, 20)
        self.assertEqual(len(self.nudges()), 1, self.wakes)
        self.assertNotIn('held', self.row(AT + 20 * 60))

    def test_no_file_typed_as_today(self):  # (d)
        self.run_for(AT, 20)
        self.assertEqual(len(self.nudges()), 1, self.wakes)

    def test_unreadable_file_typed_as_today(self):  # (d)
        self.week(raw='{"ts": 1, "seven_day": {"used_perc')
        self.run_for(AT, 20)
        self.assertEqual(len(self.nudges()), 1, self.wakes)

    def test_no_reset_time_typed_as_today(self):  # (d)
        self.week(99, resets_at=None)
        self.run_for(AT, 20)
        self.assertEqual(len(self.nudges()), 1, self.wakes)

    def test_hold_level_zero_turns_it_off(self):  # (e)
        self.week(99)
        with mock.patch.object(supervisor, 'WEEKLY_HOLD', 0, create=True):
            self.run_for(AT, 20)
        self.assertEqual(len(self.nudges()), 1, self.wakes)

    def test_the_hold_level_is_90_by_default(self):
        self.assertEqual(getattr(supervisor, 'WEEKLY_HOLD', None), 90)

    def test_a_running_lane_is_busy_not_held(self):  # (h)
        self.week(99)
        running = [('A', {'status': 'running', 'goal': 'g'})]
        self.run_for(AT, 20, running)
        self.assertEqual(self.nudges(), [])
        row = self.row(AT + 20 * 60)
        self.assertIn('busy', row)
        self.assertNotIn('held', row)
        self.assertEqual(running[0][1], {'status': 'running', 'goal': 'g'})


class EndWake(Week, h1.Base):
    Q = {'manager_surface': 'MGR'}

    def cut(self):
        st = self.lane('A', AT - 600, finished_reason='deadline 12:44 reached', no_progress=0)
        with open(st['goal'], 'w') as f:
            f.write('# g\n\n## Units\n\n- [x] U1 a\n- [ ] U2 b\n- [ ] U3 c\n')
        return st

    def wake(self, st):
        m = {}
        supervisor.end_alert('A', st, m, self.Q, AT)
        self.assertIn('wake', m, 'the end wake still goes')
        return m['wake']

    def test_a_cut_lane_at_96_still_wakes_and_names_the_week(self):  # (f)
        st = self.cut()
        self.week(96)
        text = self.wake(st)
        self.assertIn('ended with work left (2 units open): restart?', text)
        self.assertIn('96 %', text)
        self.assertIn(hm(RESET), text)
        self.assertIn(WEEK, text)

    def test_at_50_the_text_is_exactly_todays(self):  # (f)
        st = self.cut()
        today = self.wake(st)
        self.week(50)
        self.assertEqual(self.wake(st), today)
        self.assertNotIn(WEEK, today)

    def test_after_the_reset_the_text_is_todays(self):
        st = self.cut()
        today = self.wake(st)
        self.week(96, resets_at=AT - 1)
        self.assertEqual(self.wake(st), today)


class WaitsOver(Week, h1.Base):
    def setUp(self):
        super().setUp()
        self.day = dt.date.fromtimestamp(AT)
        p = mock.patch.object(goalfile, 'today', lambda: self.day)
        p.start(); self.addCleanup(p.stop)

    def wake(self):
        goal = os.path.join(self.tmp, 'NIGHTLANE-W.md')
        with open(goal, 'w') as f:
            f.write(f'# g\n\n## Units\n\n- [x] U1 a\n- [ ] U2 b\n  - BLOCKED(wait): until {self.day.isoformat()}\n')
        st = {'status': 'finished', 'goal': goal, 'finished_at': h1.iso(AT - 86400),
              'finished_reason': decide.PARKED + 'U2'}
        mem = {}
        supervisor.waits_over([('W', st)], mem, AT)
        self.assertIn('wake', mem.get('W') or {}, mem)
        return mem['W']['wake']

    def test_a_wait_over_at_96_names_the_week(self):  # (g)
        self.week(96)
        text = self.wake()
        self.assertIn('the date has come', text)
        self.assertIn('96 %', text)
        self.assertIn(hm(RESET), text)
        self.assertIn(WEEK, text)

    def test_at_50_it_does_not(self):  # (g)
        self.week(50)
        self.assertNotIn(WEEK, self.wake())


class ImpossibleReset(Week, h1.Base):
    """A `resets_at` no 7-day window can have (Infinity and NaN, which Python's json reads; 1e20; more than 8 days
    ahead) holds nothing. Review round 1: weekly_held took any future reset, week_when then raised on it, and end_alert
    had already marked the end handled, so the "ended with work left: restart?" wake was lost for good."""
    Q = EndWake.Q
    BAD = (float('inf'), float('nan'), 1e20, AT + 9 * 86400)

    def setUp(self):
        super().setUp()
        self.day = dt.date.fromtimestamp(AT)  # waits_over's date
        p = mock.patch.object(goalfile, 'today', lambda: self.day)
        p.start(); self.addCleanup(p.stop)

    def end_wake(self):
        st = EndWake.cut(self)
        m = {}
        supervisor.end_alert('A', st, m, self.Q, AT)
        self.assertIn('wake', m, 'the end wake still goes')
        return m['wake']

    def test_the_end_wake_still_comes_with_todays_text(self):
        today = self.end_wake()
        for bad in self.BAD:
            with self.subTest(resets_at=bad):
                self.week(99, resets_at=bad)
                self.assertEqual(self.end_wake(), today)
                self.assertIsNone(supervisor.week_held(AT))

    def test_waits_over_still_wakes_without_the_week(self):
        for bad in self.BAD:
            with self.subTest(resets_at=bad):
                self.week(99, resets_at=bad)
                self.assertNotIn(WEEK, WaitsOver.wake(self))

    def test_a_reset_six_days_ahead_still_holds(self):
        self.week(96, resets_at=AT + 6 * 86400)
        self.assertEqual(supervisor.week_held(AT), (96, AT + 6 * 86400))


class ImpossibleResetNudge(Week, n1.Base):
    def test_the_idle_nudge_is_typed_as_today(self):
        for bad in ImpossibleReset.BAD:
            with self.subTest(resets_at=bad):
                self.week(99, resets_at=bad)
                mem = {}
                for k in range(20):
                    supervisor.nudge_idle_managers(IdleNudge.Q, mem, AT + 60 * k, IdleNudge.FINISHED)
                self.assertNotIn('held', supervisor.nudge_lines(mem, AT + 20 * 60)[0])
        self.assertEqual(len(self.nudges()), len(ImpossibleReset.BAD), self.wakes)


class ImpossibleFigure(Week, h1.Base):
    """A weekly figure that is not a real number (NaN and Infinity, which Python's json reads) holds nothing, and the
    lane gate's weekly reader does not take it either. Review round 1: R1 kept such values out of `resets_at` but not
    out of `used_percentage`; NaN passed `used < level` (every NaN comparison is False) and Infinity is over any level,
    so a bad tee silenced the idle nudge and printed `nan %` in the end wake."""
    Q = EndWake.Q
    BAD = (float('nan'), float('inf'))

    def test_the_end_wake_comes_with_todays_text(self):
        today = ImpossibleReset.end_wake(self)
        for bad in self.BAD:
            with self.subTest(used=bad):
                self.week(bad)
                self.assertIsNone(supervisor.week_held(AT))
                self.assertEqual(ImpossibleReset.end_wake(self), today)

    def test_the_lane_gate_reads_no_figure(self):
        from nightlane import statusline
        for bad in self.BAD:
            with self.subTest(used=bad):
                self.week(bad, ts=AT)
                self.assertIsNone(statusline.weekly_used(core.STATE_DIR, at=AT))
        self.week(96, ts=AT)
        self.assertEqual(statusline.weekly_used(core.STATE_DIR, at=AT), 96)


class ImpossibleFigureNudge(Week, n1.Base):
    def test_the_idle_nudge_is_typed_as_today(self):
        for bad in ImpossibleFigure.BAD:
            with self.subTest(used=bad):
                self.week(bad)
                mem = {}
                for k in range(20):
                    supervisor.nudge_idle_managers(IdleNudge.Q, mem, AT + 60 * k, IdleNudge.FINISHED)
                self.assertNotIn('held', supervisor.nudge_lines(mem, AT + 20 * 60)[0])
        self.assertEqual(len(self.nudges()), len(ImpossibleFigure.BAD), self.wakes)


class ResetFormats(Week, h1.Base):
    """`resets_at` as the statusline tee or a newer Claude Code may write it: epoch seconds, epoch milliseconds, or an
    ISO string (UTC `Z`, an offset, or naive local time) all mean the same reset. Review round 1: nothing pinned the
    ms/ISO paths, and a wrong ms/s guess would quietly turn the hold off (ms read as seconds is centuries ahead) or
    hold on a wrong time."""
    Q = EndWake.Q
    utc = dt.datetime.fromtimestamp(RESET, dt.timezone.utc)
    FORMS = {'seconds': RESET, 'milliseconds': RESET * 1000, 'ms float': RESET * 1000.0,
             'iso Z': utc.strftime('%Y-%m-%dT%H:%M:%SZ'), 'iso offset': utc.isoformat(),
             'iso +02:00': utc.astimezone(dt.timezone(dt.timedelta(hours=2))).isoformat(),
             'iso naive local': dt.datetime.fromtimestamp(RESET).isoformat()}

    def test_every_form_holds_until_the_same_reset(self):
        for name, v in self.FORMS.items():
            with self.subTest(name, resets_at=v):
                self.week(96, resets_at=v)
                self.assertEqual(supervisor.week_held(AT), (96, RESET))

    def test_every_form_names_the_same_reset_time_in_the_end_wake(self):
        for name, v in self.FORMS.items():
            with self.subTest(name, resets_at=v):
                self.week(96, resets_at=v)
                text = EndWake.wake(self, EndWake.cut(self))
                self.assertIn(f'until {supervisor.week_when(RESET, AT)}: a restart now {WEEK}', text)

    def test_a_past_reset_in_ms_or_iso_holds_nothing(self):
        past = AT - 60
        for v in (past * 1000, dt.datetime.fromtimestamp(past, dt.timezone.utc).isoformat()):
            with self.subTest(resets_at=v):
                self.week(96, resets_at=v)
                self.assertIsNone(supervisor.week_held(AT))

    def test_a_string_that_is_no_time_holds_nothing(self):
        for v in ('soon', '', str(RESET), True):
            with self.subTest(resets_at=v):
                self.week(96, resets_at=v)
                self.assertIsNone(supervisor.week_held(AT))


class LaterDayReset(Week, h1.Base):
    """A reset that is not today puts its day in front of the time in the wake sentence (`Mon 21 Dec 16:00`), so a
    manager reading it late at night does not take a reset tomorrow for one in a few hours."""
    Q = EndWake.Q
    LATER = AT + 30 * 3600  # always another calendar day

    def setUp(self):
        super().setUp()
        self.day = dt.date.fromtimestamp(AT)  # waits_over's date
        p = mock.patch.object(goalfile, 'today', lambda: self.day)
        p.start(); self.addCleanup(p.stop)

    def test_the_end_wake_names_the_reset_day(self):
        self.week(96, resets_at=self.LATER)
        text = EndWake.wake(self, EndWake.cut(self))
        day = dt.datetime.fromtimestamp(self.LATER).strftime('%a %d %b %H:%M')
        self.assertIn(f'until {day}: a restart now {WEEK}', text)

    def test_the_dated_wait_wake_names_the_reset_day(self):
        self.week(96, resets_at=self.LATER)
        day = dt.datetime.fromtimestamp(self.LATER).strftime('%a %d %b %H:%M')
        self.assertIn(f'until {day}: a restart now {WEEK}', WaitsOver.wake(self))

    def test_a_reset_today_is_the_bare_time(self):
        self.assertEqual(supervisor.week_when(AT + 60, AT), hm(AT + 60))  # AT is on the hour: +1 min is the same day
        self.assertEqual(supervisor.week_when(self.LATER, AT),
                         dt.datetime.fromtimestamp(self.LATER).strftime('%a %d %b %H:%M'))


class RunningLanesUntouched(Week, h1.Base):
    def setUp(self):
        super().setUp()
        # the lane's runner is alive, as a running lane's is; the tick may not start one (it did: a dead-runner restart
        # spawned a real `python -m nightlane` that could write the lane file at any moment) or read the machine
        self.spawned = []
        for p in (mock.patch.object(headless, 'runner_state', lambda *a, **k: 'alive'),
                  mock.patch.object(headless, 'spawn', side_effect=lambda *a, **k: self.spawned.append(a) or 1 / 0),
                  mock.patch.object(recover, 'boot_time', lambda *a, **k: AT - 86400),
                  mock.patch.object(recover, 'app_pid', lambda *a, **k: None)):
            p.start(); self.addCleanup(p.stop)

    def test_a_running_lane_is_not_stopped_paused_or_held(self):  # (h)
        self.week(99)
        st = {'status': 'running', 'goal': os.path.join(self.tmp, 'NIGHTLANE-R.md'), 'backend': 'headless',
              'deadline': h1.iso(AT + 4 * 3600), 'cycle': 2}
        with open(st['goal'], 'w') as f:
            f.write('# g\n\n## Units\n\n- [ ] U1 a\n')
        path = os.path.join(self.state, 'R.json')
        with open(path, 'w') as f:
            json.dump(st, f)
        for k in range(20):
            supervisor.tick(at=AT + 60 * k)
        with open(path) as f:
            self.assertEqual(json.load(f), st)
        self.assertEqual(self.spawned, [])


class HowItWorksRow(unittest.TestCase):
    """R4: docs/how-it-works.md's Statusline tee row says the supervisor reads ratelimits.json to hold the idle
    nudge (it said only that the dashboard uses it for its meters), so a reader asking why the nudge stopped finds it."""

    def test_the_statusline_row_names_the_weekly_hold(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'docs', 'how-it-works.md')
        with open(path, encoding='utf-8') as f:
            row = next(ln for ln in f.read().splitlines() if ln.startswith('| Statusline tee |'))
        self.assertIn('ratelimits.json', row)
        self.assertIn('NIGHTLANE_SUP_WEEKLY_HOLD', row)
        self.assertIn('supervisor', row.lower())
        self.assertIn('nudge', row)


if __name__ == '__main__':
    unittest.main()
