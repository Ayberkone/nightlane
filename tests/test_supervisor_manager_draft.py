"""Text left in the manager's prompt box never silently blocks the manager.

The evidence, 12 Dec: the supervisor log had ~2,300 lines a day of `manager tab /clear (refused: draft in prompt)`,
two a minute for hours. The same draft blocks every wake (a lane event, the idle nudge, an error alert): cmux
refuses to type over it, so the manager never heard of finished lanes and every tab looked idle to the owner.

Now: one log line per draft episode; a wake that cannot be typed is kept (never typed over the draft, never dropped)
and delivered once the prompt is empty; after DRAFT_ALERT s of a draft holding a wake the owner gets ONE
notification naming the manager tab and what waits, and `supervisor status` shows it. Fake backend, fake clock."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import _changelog  # noqa: E402  reads Unreleased before a release cut, the sections after it
import contextlib, io, os, unittest
from unittest import mock

import test_handoff_only_new_ends as h1  # noqa: E402  module import: its test classes must not run twice
from nightlane import backends, supervisor  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = h1.T0
RULE = '─' * 40
DRAFTED = f'the reply\nSafe to /clear\n{RULE}\n> half typed note to the manager\n{RULE}\n'
REAL_WAKE = supervisor.wake_manager  # before any test fakes it
EMPTY = f'the reply\nSafe to /clear\n{RULE}\n> \n{RULE}\n'


class Base(h1.Base):
    def setUp(self):
        super().setUp()
        self.fake = FakeBackend(screens={'MGR': DRAFTED}, ready={'MGR': 'idle'}, refuse={'send_text', 'paste'})
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.notes = []
        for p in (mock.patch.object(supervisor, 'wake_manager', REAL_WAKE),  # h1.Base fakes it; this test needs it
                  mock.patch.object(supervisor, 'CLEAR_WAIT', 0), mock.patch.object(supervisor, 'MGR_NUDGE', 10**9),
                  mock.patch.object(supervisor.ap, 'notify', lambda *a, **k: self.notes.append(' '.join(map(str, a))))):
            p.start(); self.addCleanup(p.stop)

    def draft(self, on):
        """The owner types (on) or sends/clears (off) the text in the manager's prompt; cmux refuses over a draft."""
        self.fake.screens['MGR'] = DRAFTED if on else EMPTY
        self.fake.refuse = {'send_text', 'paste'} if on else set()

    def log(self):
        if not os.path.exists(supervisor.LOG):
            return []
        with open(supervisor.LOG) as f:
            return f.read().splitlines()

    def draft_lines(self):
        return [ln for ln in self.log() if 'draft' in ln.lower() or 'unsent text' in ln.lower()]

    def pastes(self):
        return [c for c in self.fake.calls if c[0] == 'paste']

    def at(self, when):
        return mock.patch('time.time', return_value=when)

    def lane_wakes(self, mem, when):
        with self.at(when):
            return supervisor.deliver_wakes(mem, {'manager_surface': 'MGR'})


class OneLinePerEpisode(Base):
    def test_tidy_over_two_hours_of_draft_logs_one_line_not_one_per_tick(self):
        q, mem = {'manager_surface': 'MGR'}, {}
        for k in range(120):
            with self.at(T0 + 60 * k):
                supervisor.tidy_manager(q, mem, T0 + 60 * k)
        self.assertLessEqual(len(self.draft_lines()), 1, self.log())

    def test_wake_attempts_over_a_draft_log_one_line(self):
        mem = {'A': {'wake': 'lane A finished'}}
        for k in range(60):
            self.lane_wakes(mem, T0 + 60 * k)
        self.assertLessEqual(len(self.draft_lines()), 1, self.log())

    def test_a_new_draft_after_an_empty_prompt_is_a_new_episode(self):
        q, mem = {'manager_surface': 'MGR'}, {}
        for k in range(40):
            self.draft(k < 20 or k >= 30)  # drafted, cleared for 10 min, drafted again
            with self.at(T0 + 60 * k):
                supervisor.tidy_manager(q, mem, T0 + 60 * k)
                supervisor.deliver_wakes({'A': {'wake': f'lane A event {k}'}} if k in (5, 35) else {},
                                         {'manager_surface': 'MGR'})
        n = len(self.draft_lines())
        self.assertGreaterEqual(n, 2, self.log())  # each episode is logged ...
        self.assertLessEqual(n, 4, self.log())  # ... at most at its start and end, never per tick


class WakeKept(Base):
    def test_lane_wake_waits_for_the_draft_then_is_delivered_once(self):
        mem = {'A': {'wake': 'lane A finished'}}
        for k in range(30):
            self.lane_wakes(mem, T0 + 60 * k)
        self.assertEqual(mem['A'].get('wake'), 'lane A finished')  # kept, not dropped
        self.draft(False)
        for k in range(30, 33):
            self.lane_wakes(mem, T0 + 60 * k)
        self.assertNotIn('wake', mem['A'])
        self.assertEqual(len([ln for ln in self.log() if 'manager woken: lane A finished' in ln]), 1, self.log())

    def test_nothing_is_typed_over_a_draft_even_when_the_backend_would_take_it(self):
        self.fake.refuse = set()  # tmux types anywhere: the draft must be seen on screen, not by a refusal
        mem = {'A': {'wake': 'lane A finished'}}
        q = {'manager_surface': 'MGR'}
        for k in range(30):
            with self.at(T0 + 60 * k):
                supervisor.deliver_wakes(mem, q)
                supervisor.tidy_manager(q, {}, T0 + 60 * k)
        self.assertEqual(self.fake.sent(), [], 'typed into the owner\'s draft')
        self.assertEqual(mem['A'].get('wake'), 'lane A finished')

    def test_error_alert_is_not_sent_away_while_a_draft_blocks_it_and_reaches_the_manager_after(self):
        q = {'manager_surface': 'MGR'}
        supervisor.jsave(supervisor._errors_path(), {'wake': 'the supervisor\'s probe keeps failing', 'wake_at': T0})
        for k in range(40):  # past ERR_WAKE_WAIT (15 min)
            supervisor.deliver_error_wake(q, at=T0 + 60 * k)
        state = supervisor.jload(supervisor._errors_path(), {})
        self.assertEqual(state.get('wake'), 'the supervisor\'s probe keeps failing')
        self.draft(False)
        supervisor.deliver_error_wake(q, at=T0 + 60 * 41)
        self.assertEqual(len([ln for ln in self.log() if 'manager woken: the supervisor' in ln]), 1, self.log())
        self.assertNotIn('wake', supervisor.jload(supervisor._errors_path(), {}))

    def test_idle_nudge_over_a_draft_is_delivered_once_the_prompt_is_empty(self):
        q = {'manager_surface': 'MGR'}
        mem = {}
        with mock.patch.object(supervisor, 'MGR_NUDGE', 900):
            for k in range(40):
                with self.at(T0 + 60 * k):
                    supervisor.nudge_idle_managers(q, mem, T0 + 60 * k, [])
            self.draft(False)
            for k in range(40, 43):
                with self.at(T0 + 60 * k):
                    supervisor.nudge_idle_managers(q, mem, T0 + 60 * k, [])
        self.assertEqual(len([ln for ln in self.log() if 'manager woken: nothing has run' in ln]), 1, self.log())


class OwnerTold(Base):
    def two_events(self, minutes):
        mem = {'A': {'wake': 'lane A finished'}, 'B': {'wake': 'lane B finished'}}
        for k in range(minutes):
            self.lane_wakes(mem, T0 + 60 * k)
        return mem

    def test_one_notification_after_15_min_naming_the_tab_and_what_waits(self):
        self.two_events(14)
        self.assertEqual(self.notes, [])
        self.two_events(120)
        mine = [n for n in self.notes if 'MGR' in n]
        self.assertEqual(len(mine), 1, self.notes)
        self.assertIn('unsent text', mine[0])
        self.assertIn('2 lane events', mine[0])

    def test_a_draft_holding_no_wake_tells_nobody(self):
        q = {'manager_surface': 'MGR'}
        for k in range(60):
            with self.at(T0 + 60 * k):
                supervisor.tidy_manager(q, {}, T0 + 60 * k)
        self.assertEqual(self.notes, [])

    def test_status_shows_the_blocked_manager(self):
        mem = self.two_events(20)
        supervisor.save_mem(mem)
        out = io.StringIO()
        with self.at(T0 + 60 * 20), contextlib.redirect_stdout(out):
            supervisor.cli(['status'])
        lines = [ln for ln in out.getvalue().splitlines() if 'unsent text in its prompt since' in ln]
        self.assertEqual(len(lines), 1, out.getvalue())
        self.assertIn('manager tab MGR', lines[0])
        self.assertIn('2 wakes waiting', lines[0])


# ---- U2: one question before typing — backends.prompt_state(b, tab) → drafted / idle / busy / unknown
PASTED = f'the reply\n{RULE}\n> [Pasted text #1 +12 lines]\n{RULE}\n  ? for shortcuts\n'
MULTI_BLANK_FIRST = f'the reply\n{RULE}\n> \n  second line the owner typed\n{RULE}\n  ? for shortcuts\n'
BOXED_MULTI = '╭────────────╮\n│ >          │\n│   more     │\n╰────────────╯\n'
BOXED_EMPTY = '╭────────────╮\n│ >          │\n╰────────────╯\n'
EMPTY_FOOTER = f'the reply\n{RULE}\n> \n{RULE}\n  ? for shortcuts\n'
BUSY_EMPTY = f'working\n✻ Thinking… (12s · esc to interrupt)\n{RULE}\n> \n{RULE}\n'


class PromptState(unittest.TestCase):
    def cmux_like(self, screen, ready='idle'):
        """cmux has no has_draft (the base class says None): the screen decides."""
        return FakeBackend(screens={'T': screen}, ready={'T': ready})

    def tmux(self, screen, ready='idle'):
        from nightlane.backends.tmux import TmuxBackend
        b = TmuxBackend()
        b.read_screen = lambda t: screen
        b.readiness = lambda t, workspace=None: ready
        return b

    def test_empty_prompt_is_idle_on_cmux_and_tmux(self):
        for scr in (EMPTY, EMPTY_FOOTER, BOXED_EMPTY):
            self.assertEqual(backends.prompt_state(self.cmux_like(scr), 'T'), 'idle', scr)
            self.assertEqual(backends.prompt_state(self.tmux(scr), 'T'), 'idle', scr)

    def test_text_in_the_prompt_is_drafted(self):
        self.assertEqual(backends.prompt_state(self.cmux_like(DRAFTED), 'T'), 'drafted')
        self.assertEqual(backends.prompt_state(self.tmux(DRAFTED), 'T'), 'drafted')

    def test_a_pasted_block_is_drafted(self):
        self.assertEqual(backends.prompt_state(self.cmux_like(PASTED), 'T'), 'drafted')
        self.assertEqual(backends.prompt_state(self.tmux(PASTED), 'T'), 'drafted')

    def test_a_multi_line_draft_with_a_blank_first_line_is_drafted(self):
        for scr in (MULTI_BLANK_FIRST, BOXED_MULTI):
            self.assertEqual(backends.prompt_state(self.cmux_like(scr), 'T'), 'drafted', scr)
            self.assertEqual(backends.prompt_state(self.tmux(scr), 'T'), 'drafted', scr)

    def test_a_draft_wins_over_busy(self):
        self.assertEqual(backends.prompt_state(self.cmux_like(DRAFTED, ready='busy'), 'T'), 'drafted')

    def test_busy_and_dialog_are_busy(self):
        self.assertEqual(backends.prompt_state(self.cmux_like(BUSY_EMPTY, ready='busy'), 'T'), 'busy')
        self.assertEqual(backends.prompt_state(self.tmux(EMPTY, ready='input'), 'T'), 'busy')

    def test_unreadable_or_no_prompt_is_unknown_never_idle(self):
        self.assertEqual(backends.prompt_state(self.cmux_like(None), 'T'), 'unknown')
        self.assertEqual(backends.prompt_state(self.cmux_like('just some output\n'), 'T'), 'unknown')
        self.assertEqual(backends.prompt_state(self.cmux_like(EMPTY, ready=None), 'T'), 'unknown')

    def test_a_backend_that_raises_is_unknown(self):
        b = self.cmux_like(EMPTY)
        b.read_screen = mock.Mock(side_effect=RuntimeError('boom'))
        self.assertEqual(backends.prompt_state(b, 'T'), 'unknown')

    def test_old_import_path_still_works(self):
        from nightlane.backends.tmux import screen_draft as old
        self.assertIs(old, backends.screen_draft)


# ---- U3: details of the episode
class EpisodeDetails(Base):
    def test_a_backend_that_answers_with_mocks_is_unknown_not_drafted(self):
        """A has_draft/read_screen that returns no real yes/no or screen cannot block the manager."""
        self.assertEqual(backends.prompt_state(mock.Mock(), 'MGR'), 'unknown')

    def test_one_lane_event_reads_singular_in_the_status_line(self):
        mem = {'A': {'wake': 'lane A finished'}}
        for k in range(3):
            self.lane_wakes(mem, T0 + 60 * k)
        lines = supervisor.draft_lines(T0 + 60 * 3)
        self.assertEqual(len(lines), 1, lines)
        self.assertIn('1 wake waiting (1 lane event)', lines[0])

    def test_a_wake_no_longer_retried_is_not_counted(self):
        mem = {'A': {'wake': 'lane A finished'}}
        self.lane_wakes(mem, T0)
        self.assertEqual(supervisor.draft_lines(T0 + supervisor.DRAFT_FRESH + 1), [])


# ---- U4: a lane tab whose prompt holds a draft is never resumed over
LANE_DRAFTED = f'the reply ended\n{RULE}\n> my note to this lane, not sent yet\n{RULE}\n'
LANE_EMPTY = f'the reply ended\n{RULE}\n> \n{RULE}\n'


class LaneDraft(Base):
    """The supervisor resumes a quiet lane by typing /clear + the resume prompt; a draft refused every try (cmux) and
    each try's spawn script sent its own stalled/gave-up notice, MAX_RESUMES times, ending in a vague
    "draft or dialog?" alert. Now the draft is an episode like the manager's: nothing typed, no try spent."""

    def setUp(self):
        super().setUp()
        self.fake.screens['LANE'] = LANE_DRAFTED
        self.fake.ready['LANE'] = 'idle'  # cmux signals call a prompt with text in it idle
        self.fake.refuse = {'send_text', 'paste'}
        self.resumed = []
        for p in (mock.patch.object(supervisor, 'run_resume', side_effect=lambda *a, **k: self.resumed.append(a)),
                  mock.patch.object(supervisor, 'last_activity', return_value=T0)):
            p.start(); self.addCleanup(p.stop)
        self.st = {'status': 'running', 'goal': '/r/NIGHTLANE-a.md', 'cycle': 3, 'cycle_started': T0,
                   'heartbeat': int(T0), 'deadline': '2099-01-01T00:00:00'}
        self.m = {}

    def tick(self, mins):
        when = T0 + supervisor.SILENT + 60 * mins
        with self.at(when):
            supervisor.act('LANE', self.st, self.m, {}, when)
        return when

    def lane_lines(self):
        return [ln for ln in self.log() if 'lane NIGHTLANE-a.md' in ln]

    def test_a_drafted_lane_is_not_resumed_and_spends_no_try(self):
        for k in range(120):
            self.tick(k)
        self.assertEqual(self.resumed, [])
        self.assertFalse((self.m.get('resumes') or {}).get('3'))
        self.assertNotIn(('send_text', 'LANE', '/clear', True), self.fake.calls)

    def test_two_hours_of_lane_draft_log_one_line_and_alert_once(self):
        for k in range(120):
            self.tick(k)
        opened = [ln for ln in self.lane_lines() if 'unsent text in its prompt' in ln]
        self.assertEqual(len(opened), 1, self.log())
        self.assertEqual(len(self.notes), 1, self.notes)
        self.assertIn('NIGHTLANE-a.md', self.notes[0])
        self.assertIn('LANE', self.notes[0])
        self.assertIn('unsent text', self.notes[0])
        self.assertFalse(any('did not resume' in n for n in self.notes))

    def test_no_alert_before_draft_alert(self):
        for k in range(int(supervisor.DRAFT_ALERT // 60) - 1):
            self.tick(k)
        self.assertEqual(self.notes, [])

    def test_status_shows_the_lane_draft(self):
        when = self.tick(0)
        lines = supervisor.draft_lines(when + 60)
        self.assertEqual(len(lines), 1, lines)
        self.assertIn('lane NIGHTLANE-a.md (tab LANE): unsent text in its prompt since', lines[0])
        self.assertIn('its resume waiting', lines[0])

    def test_resumed_once_the_draft_is_gone(self):
        for k in range(5):
            self.tick(k)
        self.fake.screens['LANE'] = LANE_EMPTY
        self.fake.refuse = set()
        self.tick(6)
        self.assertEqual(len(self.resumed), 1)
        self.assertTrue(any('the unsent text is gone' in ln for ln in self.lane_lines()), self.log())

    def test_a_draft_seen_again_after_a_gap_is_a_new_episode(self):
        """A lane tab is looked at only while the lane is quiet: an old episode not seen for DRAFT_FRESH is over."""
        self.tick(0)
        self.tick(int(supervisor.DRAFT_FRESH // 60) + 30)
        opened = [ln for ln in self.lane_lines() if 'unsent text in its prompt' in ln]
        self.assertEqual(len(opened), 2, self.log())

    def test_a_dialog_on_a_lane_tab_is_not_a_draft(self):
        """A permission dialog's option list (`❯ 1. Yes` over `  2. …`) is no text in the prompt: the old resume path
        (tries, then the "draft or dialog?" alert) stays for it."""
        dialog = ('Do you want to make this edit?\n❯ 1. Yes\n  2. Yes, and don\'t ask again\n  3. No (esc)\n')
        self.assertIsNone(backends.screen_draft(dialog))
        self.fake.screens['LANE'] = dialog
        self.fake.refuse = set()
        self.tick(0)
        self.assertEqual(len(self.resumed), 1)
        self.assertTrue(backends.screen_draft(f'{RULE}\n> 1. fix the thing\n{RULE}\n'))  # a numbered draft still is one


class Changelog(unittest.TestCase):
    def test_unreleased_names_the_draft_episode(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, 'CHANGELOG.md'), encoding='utf-8') as f:
            text = f.read()
        unreleased = _changelog.current(text)
        for words in ('unsent text', 'NIGHTLANE_SUP_DRAFT_ALERT', 'supervisor status', 'lane tab'):
            self.assertIn(words, unreleased)


class ConfigDoc(unittest.TestCase):
    """R2: the alert delay the CHANGELOG points to is in the configuration table, with its default."""
    def test_draft_alert_is_in_the_configuration_table(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, 'docs', 'reference', 'configuration.md'), encoding='utf-8') as f:
            rows = [ln for ln in f if ln.startswith('| `NIGHTLANE_SUP_DRAFT_ALERT`')]
        self.assertEqual(len(rows), 1)
        self.assertIn('`%d`' % supervisor.DRAFT_ALERT, rows[0])
        self.assertIn('unsent text', rows[0])


# ---- R1: cmux refuses to type over a draft its screen does not show (the 12 Dec log: "/clear (refused: draft in
# prompt)" with an empty-looking prompt). The refusal keeps the episode open while the screen reads empty: one line
# in, one line out, the alert still fires, and the episode ends when cmux takes the text again.
class HiddenDraft(Base):
    def setUp(self):
        super().setUp()
        self.fake.screens['MGR'] = EMPTY  # the screen check sees no draft ...
        self.fake.refuse = {'send_text', 'paste'}  # ... but cmux refuses every send

    def test_two_hours_of_refused_clear_log_one_line_not_two_per_tick(self):
        q, mem = {'manager_surface': 'MGR'}, {}
        for k in range(120):
            with self.at(T0 + 60 * k):
                supervisor.tidy_manager(q, mem, T0 + 60 * k)
        self.assertEqual(len(self.draft_lines()), 1, self.log())

    def test_refused_lane_wakes_alert_once_after_15_min_and_show_in_status(self):
        mem = {'A': {'wake': 'lane A finished'}, 'B': {'wake': 'lane B finished'}}
        for k in range(14):
            self.lane_wakes(mem, T0 + 60 * k)
        self.assertEqual(self.notes, [])
        for k in range(14, 120):
            self.lane_wakes(mem, T0 + 60 * k)
        mine = [n for n in self.notes if 'MGR' in n]
        self.assertEqual(len(mine), 1, self.notes)
        self.assertIn('2 lane events', mine[0])
        self.assertEqual(len(self.draft_lines()), 1, self.log())
        self.assertEqual(mem['A'].get('wake'), 'lane A finished')
        self.assertEqual(supervisor.draft_lines(T0 + 60 * 119)[0].count('2 wakes waiting'), 1)

    def test_episode_ends_when_cmux_takes_the_text_and_the_wakes_go_in(self):
        mem = {'A': {'wake': 'lane A finished'}}
        for k in range(30):
            self.lane_wakes(mem, T0 + 60 * k)
        self.fake.refuse = set()  # the owner sent or cleared the hidden text
        for k in range(30, 33):
            self.lane_wakes(mem, T0 + 60 * k)
        self.assertNotIn('wake', mem['A'])
        self.assertEqual(len([ln for ln in self.log() if 'unsent text is gone' in ln]), 1, self.log())
        self.assertEqual(len(self.draft_lines()), 2, self.log())
        self.assertEqual(supervisor.jload(supervisor._drafts_path(), {}), {})

    def test_a_paste_that_fails_with_no_episode_opens_none(self):
        self.fake.refuse = {'paste'}  # /clear goes through, the paste fails (tab gone, not a draft)
        mem = {'A': {'wake': 'lane A finished'}}
        self.lane_wakes(mem, T0)
        self.assertEqual(supervisor.jload(supervisor._drafts_path(), {}), {})


if __name__ == '__main__':
    unittest.main()
