"""The idle-manager nudge counts a repo busy only when one of its lanes is really working, and asks again.

The evidence, 12 Dec: a lane's turn died on an API error and its tab sat idle at the prompt for 30+ min while its
record still said "running". nudge_idle_managers counted every running/stalled lane as busy, so the manager of that
repo was never nudged, and the owner had to type "keep managing please, every tab looks idle". And a manager is
nudged only ONCE per quiet spell: one that answers and idles again is never asked again.

Busy now means working: a reply running (working footer, background wait, the API retry loop, a command using CPU),
a recent sign of life (quieter than MGR_NUDGE), a resume just sent, or a start pending. A manager nudged while
nothing runs is asked again after 15 min, then 30, 60, capped at 2 h; a lane that runs resets that. A manager that
replied "nothing can start" rests until a lane ends, a plan/goal file of its repo changes, or 4 h pass.
Fake clock, fake tabs, fake transcript; no wall clock, no real tab."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, unittest
from unittest import mock

import test_handoff_only_new_ends as h1  # noqa: E402  module import: its test classes must not run twice
from nightlane import supervisor  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = h1.T0
REAL_WAKE = supervisor.wake_manager  # before any test patches it
NUDGE = 900
RUNNING_GOAL = {'status': 'running', 'goal': 'NIGHTLANE-a.md', 'cycle': 4, 'cycle_started': T0}


class Tabs(FakeBackend):
    """Scripted tabs: `ready` as FakeBackend, `turns` = what turn_state says (False: no reply running)."""

    def __init__(self, **kv):
        self.turns = kv.pop('turns', {})
        super().__init__(**kv)

    def turn_state(self, target):
        return self.turns.get(target)


class Base(h1.Base):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(supervisor, 'MGR_NUDGE', NUDGE),
                  mock.patch.object(supervisor, 'busy_command', lambda *a, **k: self.cmd),
                  mock.patch.object(supervisor.turnlog, 'read', lambda st, at: self.tl),
                  mock.patch.object(supervisor, 'last_activity', lambda s, st, woke=0: self.seen.get(s, 0)),
                  mock.patch.object(supervisor, 'bk', lambda s=None: self.tabs)):
            p.start(); self.addCleanup(p.stop)
        self.tabs = Tabs(ready={'A': 'idle', 'MGR': 'idle'}, turns={'A': False}, screens={'MGR': '❯ '})
        self.cmd, self.tl, self.seen = None, None, {'A': T0}  # lane A: last sign of life at T0
        self.at = []  # when each nudge went out
        supervisor.wake_manager.side_effect = lambda mgr, text, q: self.wakes.append(text) or self.at.append(self.now) or True
        self.q, self.mem = {'manager_surface': 'MGR'}, {}

    def run_for(self, start, minutes, lanes):
        for k in range(minutes):
            self.now = start + 60 * k
            supervisor.nudge_idle_managers(self.q, self.mem, self.now, lanes(self.now) if callable(lanes) else lanes)

    def running(self, **kv):
        return [('A', dict(RUNNING_GOAL, **kv))]


class QuietRunningLane(Base):
    """(a) "running" in the record is not working: a quiet lane at an idle prompt leaves its manager idle too."""

    def test_a_running_lane_quiet_past_mgr_nudge_at_an_idle_prompt_does_not_count_busy(self):
        self.run_for(T0, 25, self.running())  # before the 30-min re-nudge (Backoff)
        self.assertEqual(len(self.wakes), 1, self.wakes)
        self.assertLessEqual(self.at[0], T0 + NUDGE + 60)

    def test_a_turn_killed_by_an_api_error_leaves_the_manager_nudged_12_dec(self):
        dead = self.running(stopfail={'ts': T0 + 30, 'cycle_started': T0})
        self.run_for(T0, 25, dead)
        self.assertEqual(len(self.wakes), 1, self.wakes)

    def test_a_recent_sign_of_life_keeps_the_repo_busy(self):
        self.run_for(T0, 40, lambda at: self.seen.update(A=at - 120) or self.running())
        self.assertEqual(self.wakes, [])

    def _doing(self, short, start):
        import datetime as dt
        return {'what': short, 'short': short, 'since': dt.datetime.fromtimestamp(start).isoformat(timespec='seconds')}

    def test_nightlanes_own_final_check_keeps_the_repo_busy_13_dec(self):
        # 13 Dec: a lane in its final full Verify-all since 05:16 got its manager nudged at 05:44
        self.run_for(T0, 40, self.running(doing=self._doing('final check', T0)))
        self.assertEqual(self.wakes, [])

    def test_tick_checks_and_a_review_round_keep_the_repo_busy(self):
        for short in ('checking ticks', 'review round 2'):
            self.wakes.clear(); self.mem = {}
            self.run_for(T0, 40, self.running(doing=self._doing(short, T0)))
            self.assertEqual(self.wakes, [], short)

    def test_a_check_older_than_the_cap_no_longer_keeps_the_repo_busy(self):
        with mock.patch.object(supervisor, 'DOING_CAP', 600):
            self.run_for(T0, 25, self.running(doing=self._doing('final check', T0)))
        self.assertEqual(len(self.wakes), 1, self.wakes)

    def test_the_agents_own_cycle_label_is_no_sign_of_work(self):
        self.run_for(T0, 25, self.running(doing=self._doing('agent at work', T0)))
        self.assertEqual(len(self.wakes), 1, self.wakes)

    def test_a_resume_just_sent_keeps_the_repo_busy(self):
        def lanes(at):
            self.mem.setdefault('A', {})['last_resume'] = at - 120
            return self.running()
        self.run_for(T0, 40, lanes)
        self.assertEqual(self.wakes, [])

    def test_a_tab_that_cannot_be_read_keeps_the_repo_busy(self):
        self.tabs.ready['A'], self.tabs.turns['A'] = None, None  # never guessed idle: the old rule holds
        self.run_for(T0, 40, self.running())
        self.assertEqual(self.wakes, [])


class ReplyRunning(Base):
    """(b) a lane whose reply is still running keeps its repo busy, however long it has been quiet."""

    def test_a_long_turn_with_the_working_footer_keeps_the_repo_busy(self):
        self.tabs.ready['A'], self.tabs.turns['A'] = 'busy', 'busy'
        self.run_for(T0, 120, self.running())
        self.assertEqual(self.wakes, [])

    def test_a_reply_retrying_the_api_keeps_the_repo_busy(self):
        self.tl = {'retrying_since': T0 + 60, 'retries': 7, 'queued': 0}  # the screen looks idle in the retry loop
        self.run_for(T0, 120, self.running())
        self.assertEqual(self.wakes, [])

    def test_a_busy_command_keeps_the_repo_busy(self):
        self.cmd = 'tests'
        self.run_for(T0, 120, self.running())
        self.assertEqual(self.wakes, [])

    def test_a_stalled_lane_with_a_reply_running_keeps_the_repo_busy(self):
        self.tabs.ready['A'], self.tabs.turns['A'] = 'busy', 'background'
        self.run_for(T0, 120, self.running(status='stalled'))
        self.assertEqual(self.wakes, [])


FINISHED = [('A', {'status': 'finished', 'goal': 'NIGHTLANE-a.md'})]


class Backoff(Base):
    """(c) a manager nudged once that does nothing is asked again: 15 min, 30, 60, then every 2 h."""

    def test_an_idle_manager_is_nudged_again_with_backoff_capped_at_two_hours(self):
        self.run_for(T0, 6 * 60 + 1, FINISHED)  # through minute 360, when the 6th nudge is due
        gaps = [b - a for a, b in zip(self.at, self.at[1:])]
        self.assertEqual(self.at[0], T0 + NUDGE)
        self.assertEqual(gaps, [900, 1800, 3600, 7200, 7200], self.at)

    def test_a_lane_that_runs_resets_the_backoff(self):
        self.run_for(T0, 60, FINISHED)  # nudges at 15 and 30 min, the next one due at 60
        self.assertEqual(len(self.at), 2, self.at)
        self.tabs.ready['A'], self.tabs.turns['A'] = 'busy', 'busy'
        self.run_for(T0 + 3660, 10, self.running())  # the manager started a lane
        del self.at[:]
        self.run_for(T0 + 4260, 31, FINISHED)
        self.assertEqual([a - (T0 + 4260) for a in self.at], [NUDGE, 2 * NUDGE], self.at)

    def test_the_nudges_own_quoted_instruction_is_no_reply(self):
        self.tabs.screens['MGR'] = ('❯ SUPERVISOR EVENT — nothing has run for 15 min. … Reply "nothing can start" only '
                                    'if no plan or backlog item has code left …\n\n❯ ')
        self.run_for(T0, 31, FINISHED)
        self.assertEqual([a - T0 for a in self.at], [NUDGE, 2 * NUDGE], self.at)

    def test_an_old_one_nudge_record_counts_as_the_first_step(self):
        self.mem['~nudge'] = {'MGR': {'since': T0 - NUDGE, 'done': T0}}  # written before the backoff
        self.run_for(T0, 16, FINISHED)
        self.assertEqual([a - T0 for a in self.at], [NUDGE], self.at)

    def test_never_more_than_one_prompt_per_backoff_step(self):
        self.run_for(T0, 6 * 60, FINISHED)
        gaps = [b - a for a, b in zip(self.at, self.at[1:])]
        self.assertTrue(all(g >= NUDGE for g in gaps), self.at)

    def test_a_working_manager_tab_is_never_typed_into(self):
        with mock.patch.object(supervisor, 'wake_manager', wraps=REAL_WAKE) as w:
            self.tabs.ready['MGR'] = 'busy'
            self.run_for(T0, 3 * 60, FINISHED)
        self.assertTrue(w.called)
        self.assertEqual(self.tabs.sent(), [])


SAID_NOTHING = ('❯ SUPERVISOR EVENT — nothing has run for 15 min …\n\n⏺ Nothing can start: every plan item waits '
                'on the owner.\n  - pricing\n\n❯ ')


class NothingCanStart(Base):
    """(d) "nothing can start" rests the manager until something changes: a lane ends, a plan file changes, or 4 h."""

    def setUp(self):
        super().setUp()
        self.repo = os.path.join(self.tmp, 'proj')  # no git repo: its manager takes every lane
        self.plan = os.path.join(self.repo, '.claude', 'plans', 'active', 'NIGHTLANE-b.md')
        os.makedirs(os.path.dirname(self.plan))
        with open(self.plan, 'w') as f:
            f.write('# b\n\n## Units\n\n- [ ] U1 b\n')
        os.utime(self.plan, (T0 - 3600, T0 - 3600))
        self.q = {'managers': {self.repo: {'surface': 'MGR'}}}

        def wake(mgr, text, q):
            self.wakes.append(text)
            self.at.append(self.now)
            self.tabs.screens['MGR'] = SAID_NOTHING  # it answered and idled
            return True
        supervisor.wake_manager.side_effect = wake

    def test_not_nudged_again_while_nothing_changes(self):
        self.run_for(T0, 3 * 60, FINISHED)
        self.assertEqual(len(self.at), 1, self.at)

    def test_nudged_again_after_four_hours(self):
        self.run_for(T0, 5 * 60, FINISHED)
        self.assertEqual(len(self.at), 2, self.at)
        self.assertGreaterEqual(self.at[1] - self.at[0], 4 * 3600)

    def test_a_lane_that_ends_lifts_the_rest(self):
        self.run_for(T0, 40, self.running())  # nudged at 15 min: the quiet lane does not count busy (U2)
        self.assertEqual(len(self.at), 1, self.at)
        end = T0 + 2400
        ended = [('A', dict(RUNNING_GOAL, status='finished', finished_at=h1.iso(end)))]
        self.run_for(end, 20, ended)
        self.assertEqual(len(self.at), 2, self.at)
        self.assertLessEqual(self.at[1] - end, NUDGE + 60)

    def test_a_manager_busy_when_the_step_comes_due_then_saying_nothing_can_start_rests(self):
        """Review 13 Dec: read mid-reply, the screen has no "nothing can start" yet; that must not count as no rest."""
        def wake(mgr, text, q):
            if self.tabs.ready['MGR'] != 'idle':
                return False  # wake_manager types only into an idle tab
            self.wakes.append(text)
            self.at.append(self.now)
            self.tabs.ready['MGR'], self.tabs.screens['MGR'] = 'busy', '✻ Thinking…'  # still answering
            return True
        supervisor.wake_manager.side_effect = wake
        self.run_for(T0, 50, FINISHED)  # nudged at 15 min; step 2 due at 45 min while it is mid-reply
        self.assertEqual(len(self.at), 1, self.at)
        self.tabs.ready['MGR'], self.tabs.screens['MGR'] = 'idle', SAID_NOTHING  # answers, then idles
        self.run_for(T0 + 50 * 60, 120, FINISHED)
        self.assertEqual(len(self.at), 1, self.at)

    def test_a_plan_file_written_by_the_reply_to_the_nudge_does_not_lift_the_rest(self):
        """Review 13 Dec: the manager's own answer to the nudge (a progress or plan edit, then "nothing can start")
        changed a plan file after the nudge went out; that is no change since its reply, so it keeps resting."""
        def wake(mgr, text, q):
            self.wakes.append(text)
            self.at.append(self.now)
            os.utime(self.plan, (self.now + 60, self.now + 60))  # its reply touches the plan, then it says so
            self.tabs.screens['MGR'] = SAID_NOTHING
            return True
        supervisor.wake_manager.side_effect = wake
        self.run_for(T0, 3 * 60, FINISHED)
        self.assertEqual(len(self.at), 1, self.at)

    def test_a_changed_plan_file_lifts_the_rest(self):
        self.run_for(T0, 40, FINISHED)
        self.assertEqual(len(self.at), 1, self.at)
        edit = T0 + 2400
        os.utime(self.plan, (edit, edit))
        self.run_for(edit, 20, FINISHED)
        self.assertEqual(len(self.at), 2, self.at)
        self.assertGreater(self.at[1], edit)


class StatusShowsTheNudge(Base):
    """U4: `supervisor status` shows per manager its last nudge, the next one due, and why its repo counts busy."""

    def hm(self, x):
        return supervisor.dt.datetime.fromtimestamp(x).strftime('%H:%M')

    def lines(self):
        return supervisor.nudge_lines(self.mem, self.now)

    def test_a_busy_repo_names_the_lane_and_its_sign(self):
        self.tabs.ready['A'], self.tabs.turns['A'] = 'busy', 'busy'
        self.run_for(T0, 30, self.running())
        self.assertEqual(len(self.lines()), 1, self.lines())
        self.assertIn('busy: lane A (reply running)', self.lines()[0])
        self.assertIn('last nudge -', self.lines()[0])

    def test_each_sign_has_its_own_name(self):
        for setup, name in ((lambda: setattr(self, 'cmd', 'tests'), 'busy command'),
                            (lambda: setattr(self, 'tl', {'retrying_since': T0}), 'API retry'),
                            (lambda: self.seen.update(A=T0 + 1700), 'sign of life')):
            self.cmd, self.tl, self.mem = None, None, {}
            setup()
            self.run_for(T0 + 1740, 1, self.running())
            self.assertIn(f'busy: lane A ({name})', self.lines()[0])

    def test_an_idle_repo_shows_the_last_nudge_and_the_next_one_due(self):
        self.run_for(T0, 20, FINISHED)  # nudged at T0 + 15 min; next after 15 more
        line = self.lines()[0]
        self.assertIn('nothing working for 19 min', line)
        self.assertIn(f'last nudge {self.hm(self.at[0])}', line)
        self.assertIn(f'next {self.hm(self.at[0] + NUDGE)}', line)

    def test_a_resting_manager_says_so(self):
        self.tabs.screens['MGR'] = SAID_NOTHING
        self.run_for(T0, 40, FINISHED)
        self.assertEqual(len(self.at), 1, self.at)
        self.assertIn('resting', self.lines()[0])
        self.assertIn(f'next {self.hm(self.at[0] + 4 * 3600)}', self.lines()[0])

    def test_the_last_nudge_is_kept_while_the_repo_is_busy(self):
        self.run_for(T0, 20, FINISHED)
        self.tabs.ready['A'], self.tabs.turns['A'] = 'busy', 'busy'
        self.run_for(T0 + 1200, 5, self.running())
        self.assertIn(f'last nudge {self.hm(self.at[0])}', self.lines()[0])
        self.assertIn('none while busy', self.lines()[0])

    def test_a_manager_no_longer_registered_drops_out(self):
        self.run_for(T0, 2, FINISHED)
        self.q = {'manager_surface': 'MGR2'}
        self.run_for(T0 + 120, 1, FINISHED)
        self.assertEqual([ln.split(' · ')[0] for ln in self.lines()], ['  nudge MGR2'])

    def test_the_status_command_prints_the_lines(self):
        self.run_for(T0, 20, FINISHED)
        with mock.patch.object(supervisor, 'jload', lambda p, d=None: self.mem if p == supervisor.MEM else {}), \
                mock.patch.object(supervisor, 'running_pid', lambda: None), \
                mock.patch('sys.stdout', new_callable=__import__('io').StringIO) as out:
            supervisor.cli(['status'])
        self.assertIn('  nudge MGR · nothing working for', out.getvalue())


if __name__ == '__main__':
    unittest.main()
