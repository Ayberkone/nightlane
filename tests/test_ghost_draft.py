"""Claude Code's dim placeholder in an empty prompt is not the owner's unsent text.

The evidence, 16 Dec: manager tabs had "unsent text in its prompt" episodes that held every wake for hours. In one
manager tab each episode started 15-35 s after a reply ended (10:22:46 → 10:23:05, 12:31:30 → 12:32:04,
21:03:44 → 21:04:00). 2 s after each reply ended, Claude Code's prompt-suggestion fork stopped (a SubagentStop hook
event) with the suggested next prompt as its last message, e.g. "leave it, record option 1". Claude Code draws that
suggestion dim in the input's placeholder slot, the same slot as the `Try "…"` hint, and `cmux read-screen` returns
plain text: `❯ leave it, record option 1` reads exactly like words the owner typed. A tab idle since 11:40 still shows
such a line that no transcript ever received. Other fixed placeholders sit in the same slot, e.g. "Resend your
message to try again" after an API error.

Now: a SubagentStop hook records the tab's suggestion (a later untyped fork, such as the away recap ~3 min after a
reply, never pushes it out); a prompt holding exactly that text (wrapped or not) is an empty prompt; a sent prompt
ends the suggestion. A fixed placeholder is an empty prompt. Real owner text (typed
after the reply ended, the suggestion with more words, a part of it), a pasted block, another tab's suggestion and
an install without the hook all still hold every wake. The supervisor's own wake whose Enter was lost is its own:
one Enter, no owner episode, found only at the first look after the wake (a sent wake brought back into the
prompt later is the owner's text). A screen that cannot be read keeps an open episode open: no "gone; wakes go in now"
while nothing can go in. Fake backend, fake clock; no real tab is read or typed into."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, io, os, unittest
from unittest import mock

import test_handoff_only_new_ends as h1  # noqa: E402  module import: its test classes must not run twice
import test_tabs_finished_close_themselves as closing  # noqa: E402  module import, as above
from nightlane import backends, cli, core, init, launcher, supervisor  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = h1.T0
REAL_WAKE = supervisor.wake_manager  # before h1.Base fakes it
RULE = '─' * 60
SUGGESTION = 'land the finished lane, then start the next one'


def screen(*prompt):
    """A manager tab's screen as `cmux read-screen` gave it on 16 Dec (plain text, no colours), with `prompt` as the
    lines of its input box."""
    return ('⏺ Nothing can start until the lane lands; I will land it when its check passes.\n'
            '\n'
            '✻ Cogitated for 3s · done 11:40 AM\n'
            '                                                  new task? /clear to save 117.3k tokens\n'
            f'{RULE}\n' + '\n'.join(prompt) + f'\n{RULE}\n'
            '  Opus 5.5 · ctx 12% · 7d 10%\n'
            '  ⏵⏵ bypass permissions on (shift+tab to cycle)\n')


GHOST = screen(f'❯ {SUGGESTION}')
GHOST_WRAPPED = screen('❯ land the finished lane, then', '  start the next one')
OWNER = screen('❯ hold the landing until I read the diff')
OWNER_MORE = screen(f'❯ {SUGGESTION} after I read the diff')
OWNER_PART = screen('❯ land the finished lane')
PASTED = screen('❯ [Pasted text #1 +12 lines]')
RETRY = screen('❯ Resend your message to try again')
EMPTY = screen('❯ ')


class Base(h1.Base):
    def setUp(self):
        super().setUp()
        self.fake = FakeBackend(screens={'MGR': GHOST}, ready={'MGR': 'idle'})
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        for p in (mock.patch.object(supervisor, 'wake_manager', REAL_WAKE),  # h1.Base fakes it; these tests need it
                  mock.patch.object(supervisor, 'CLEAR_WAIT', 0), mock.patch.object(supervisor, 'MGR_NUDGE', 10**9),
                  mock.patch.object(supervisor.ap, 'notify', lambda *a, **k: None)):
            p.start(); self.addCleanup(p.stop)

    def suggest(self, text=SUGGESTION, tab='MGR'):
        """Claude Code's prompt-suggestion fork stops in tab `tab`: the SubagentStop hook gets its suggestion."""
        payload = {'hook_event_name': 'SubagentStop', 'session_id': 'sess-1', 'agent_id': 'a1', 'agent_type': '',
                   'stop_hook_active': False, 'agent_transcript_path': '', 'last_assistant_message': text}
        with mock.patch.dict(os.environ, CMUX_SURFACE_ID=tab), contextlib.redirect_stdout(io.StringIO()):
            core.hook_subagent(payload)

    def sent_prompt(self, text, tab='MGR'):
        """A prompt reaches the session in tab `tab` (the UserPromptSubmit hook)."""
        with mock.patch.dict(os.environ, CMUX_SURFACE_ID=tab), contextlib.redirect_stdout(io.StringIO()):
            core.hook_prompt({'hook_event_name': 'UserPromptSubmit', 'session_id': 'sess-1', 'prompt': text})

    def prompt(self, tab='MGR'):
        return backends.prompt_state(self.fake, tab)

    def log(self):
        if not os.path.exists(supervisor.LOG):
            return []
        with open(supervisor.LOG) as f:
            return f.read().splitlines()

    def held(self):
        return [ln for ln in self.log() if 'unsent text in its prompt' in ln]

    def at(self, when):
        return mock.patch('time.time', return_value=when)

    def lane_wakes(self, mem, when):
        with self.at(when):
            return supervisor.deliver_wakes(mem, {'manager_surface': 'MGR'})


class SuggestionIsAnEmptyPrompt(Base):
    def test_the_recorded_suggestion_on_screen_is_an_empty_prompt(self):
        self.suggest()
        self.assertEqual(self.prompt(), 'idle')

    def test_a_suggestion_wrapped_over_two_lines_is_an_empty_prompt(self):
        self.suggest()
        self.fake.screens['MGR'] = GHOST_WRAPPED
        self.assertEqual(self.prompt(), 'idle')

    def test_a_held_lane_wake_goes_in_over_the_suggestion_with_no_draft_episode(self):
        self.suggest()
        mem = {'A': {'wake': 'lane A finished'}}
        self.lane_wakes(mem, T0)
        self.assertNotIn('wake', mem['A'], self.log())
        self.assertEqual(len([c for c in self.fake.calls if c[0] == 'paste' and c[1] == 'MGR']), 1, self.fake.calls)
        self.assertEqual(self.held(), [], self.log())

    def test_the_resend_hint_after_an_api_error_is_an_empty_prompt(self):
        self.fake.screens['MGR'] = RETRY  # a fixed placeholder: no hook needed
        self.assertEqual(self.prompt(), 'idle')

    def test_the_subagent_stop_hook_is_wired(self):
        self.assertIn(('SubagentStop', None, 'hook-subagent', 'hook-subagent'), init.HOOKS)
        self.assertIn('hook-subagent', cli.HOOKS)


class WhatCountsAsASuggestion(Base):
    def test_a_real_subagents_last_message_is_not_a_suggestion(self):
        self.suggest()
        payload = {'hook_event_name': 'SubagentStop', 'session_id': 'sess-1', 'agent_id': 'a2',
                   'agent_type': 'general-purpose', 'last_assistant_message': 'hold the landing until I read the diff'}
        with mock.patch.dict(os.environ, CMUX_SURFACE_ID='MGR'), contextlib.redirect_stdout(io.StringIO()):
            core.hook_subagent(payload)
        self.assertEqual(core.last_suggestion('MGR'), SUGGESTION)  # kept: a typed subagent never replaces it
        self.fake.screens['MGR'] = OWNER
        self.assertEqual(self.prompt(), 'drafted')

    def test_a_message_of_several_lines_is_not_a_suggestion(self):
        self.suggest('hold the landing\nuntil I read the diff')
        self.assertIsNone(core.last_suggestion('MGR'))
        self.suggest('x' * (core.SUGGESTION_MAX + 1))
        self.assertIsNone(core.last_suggestion('MGR'))

    def test_the_other_fixed_placeholders_are_an_empty_prompt(self):
        for line in ('Run /rewind to go back', 'Press up to edit queued messages'):
            self.fake.screens['MGR'] = screen(f'❯ {line}')
            self.assertEqual(self.prompt(), 'idle', line)

    def test_owner_text_that_starts_like_a_fixed_placeholder_holds(self):
        self.fake.screens['MGR'] = screen('❯ Resend your message to try again, then land lane A')
        self.assertEqual(self.prompt(), 'drafted')

    def test_a_backend_that_reads_its_own_drafts_also_knows_the_suggestion(self):
        class PaneBackend(FakeBackend):  # tmux / herdr: has_draft reads the pane itself
            def has_draft(self, target):
                return backends.screen_draft(self.read_screen(target))
        self.fake = PaneBackend(screens={'MGR': GHOST}, ready={'MGR': 'idle'})
        self.assertEqual(self.prompt(), 'drafted')  # no suggestion recorded yet
        self.suggest()
        self.assertEqual(self.prompt(), 'idle')
        self.fake.screens['MGR'] = OWNER
        self.assertEqual(self.prompt(), 'drafted')


class OwnerTextStillHolds(Base):
    def test_owner_text_typed_after_the_reply_ended_holds_every_wake(self):
        self.suggest()
        self.fake.screens['MGR'] = OWNER
        self.assertEqual(self.prompt(), 'drafted')
        mem = {'A': {'wake': 'lane A finished'}}
        for k in range(30):
            self.lane_wakes(mem, T0 + 60 * k)
        self.assertEqual(self.fake.sent(), [], 'typed over the owner\'s text')
        self.assertEqual(mem['A'].get('wake'), 'lane A finished')
        self.assertEqual(len(self.held()), 1, self.log())

    def test_the_suggestion_with_more_words_typed_after_it_holds(self):
        self.suggest()
        self.fake.screens['MGR'] = OWNER_MORE
        self.assertEqual(self.prompt(), 'drafted')

    def test_a_part_of_the_suggestion_holds(self):
        self.suggest()
        self.fake.screens['MGR'] = OWNER_PART
        self.assertEqual(self.prompt(), 'drafted')

    def test_a_pasted_block_holds(self):
        self.suggest()
        self.fake.screens['MGR'] = PASTED
        self.assertEqual(self.prompt(), 'drafted')
        mem = {'A': {'wake': 'lane A finished'}}
        self.lane_wakes(mem, T0)
        self.assertEqual(self.fake.sent(), [])
        self.assertEqual(mem['A'].get('wake'), 'lane A finished')

    def test_another_tabs_suggestion_does_not_empty_this_prompt(self):
        self.suggest(tab='OTHER')
        self.assertEqual(self.prompt(), 'drafted')

    def test_with_no_suggestion_recorded_the_text_holds(self):
        self.assertEqual(self.prompt(), 'drafted')  # an install without the hook: today's safe answer

    def test_a_sent_prompt_ends_the_suggestion(self):
        self.suggest()
        self.sent_prompt('what is left for tonight?')
        self.assertEqual(self.prompt(), 'drafted')  # the same words typed later are the owner's


# Claude Code's "while you were away" recap is another untyped fork: on 16 Dec its SubagentStop came 182-357 s after a
# reply (the suggestion's at 1-3 s), with one line of 200-281 chars, in 8 tabs, the goal's manager tab among them.
RECAP = ('While you were away: lane A finished at 14:15 and its check passed, so it is ready to land into wave6; lane B '
         'is still running its full suite and lane C waits on your answer about the release notes. Next: land lane A, '
         'then look at lane B when its suite ends.')


class OtherForksDoNotReplaceTheSuggestion(Base):
    """R2: the suggestion stays on screen for hours; later untyped forks (the away recap, a turn's new suggestion)
    must not make it read as the owner's text again."""

    def test_the_away_recap_after_the_suggestion_leaves_the_prompt_empty(self):
        self.assertLessEqual(len(RECAP), core.SUGGESTION_MAX)  # one line it would have kept in place of the suggestion
        self.suggest()
        self.suggest(RECAP)  # ~3 min later, the suggestion still drawn in the prompt
        self.assertEqual(self.prompt(), 'idle')

    def test_a_lane_wake_an_hour_after_the_recap_goes_in(self):
        self.suggest()
        self.suggest(RECAP)
        mem = {'A': {'wake': 'lane A finished'}}
        self.lane_wakes(mem, T0 + 3600)
        self.assertNotIn('wake', mem['A'], self.log())
        self.assertEqual(self.held(), [], self.log())

    def test_a_turn_with_no_prompt_draws_a_suggestion_that_is_known_too(self):
        self.suggest()
        self.suggest(RECAP)
        self.suggest('look at lane B now')  # a background task's end started a turn: no UserPromptSubmit
        self.fake.screens['MGR'] = screen('❯ look at lane B now')
        self.assertEqual(self.prompt(), 'idle')

    def test_owner_text_after_the_recap_still_holds(self):
        self.suggest()
        self.suggest(RECAP)
        for shown in (OWNER, OWNER_MORE, OWNER_PART, PASTED):
            self.fake.screens['MGR'] = shown
            self.assertEqual(self.prompt(), 'drafted', shown)

    def test_a_sent_prompt_forgets_every_kept_line(self):
        self.suggest()
        self.suggest(RECAP)
        self.sent_prompt('what is left for tonight?')
        self.assertEqual(self.prompt(), 'drafted')
        self.fake.screens['MGR'] = screen(f'❯ {RECAP}')
        self.assertEqual(self.prompt(), 'drafted')

    def test_only_the_newest_lines_are_kept(self):
        self.suggest()
        for k in range(core.SUGGESTIONS_KEPT):
            self.suggest(f'fork line {k}')
        self.assertEqual(self.prompt(), 'drafted')  # pushed out: holds, the safe side
        self.assertEqual(len(core.suggestions('MGR')), core.SUGGESTIONS_KEPT)
        self.suggest('fork line 0')  # a repeat moves to the end, never a second copy
        self.assertEqual(core.suggestions('MGR').count('fork line 0'), 1)
        self.assertEqual(core.last_suggestion('MGR'), 'fork line 0')


class OwnWakeIsOwnText(Base):
    def own_screen(self):
        """The prompt holds the start of the last wake the supervisor pasted: its Enter was lost."""
        text = [c for c in self.fake.calls if c[0] == 'paste' and c[1] == 'MGR'][-1][2]
        return screen(f'❯ {text[:70]}', f'  {text[70:140]}')

    def enters(self):
        return [c for c in self.fake.calls if c[0] == 'send_key' and c[1] == 'MGR']

    def test_a_wake_whose_enter_was_lost_gets_one_enter_and_no_draft_episode(self):
        self.fake.screens['MGR'] = EMPTY
        q = {'manager_surface': 'MGR'}
        with self.at(T0):
            self.assertTrue(supervisor.wake_manager('MGR', 'lane A finished', q))
        self.fake.screens['MGR'] = self.own_screen()
        with self.at(T0 + 60):
            self.assertFalse(supervisor.wake_manager('MGR', 'lane B finished', q))  # B waits: the Enter sends A
        self.assertEqual(len(self.enters()), 1, self.fake.calls)
        self.fake.screens['MGR'] = EMPTY  # the Enter took
        with self.at(T0 + 120):
            self.assertTrue(supervisor.wake_manager('MGR', 'lane B finished', q))
        self.assertEqual(self.held(), [], self.log())

    def test_the_lost_enter_is_sent_once_per_wake(self):
        self.fake.screens['MGR'] = EMPTY
        q = {'manager_surface': 'MGR'}
        with self.at(T0):
            self.assertTrue(supervisor.wake_manager('MGR', 'lane A finished', q))
        self.fake.screens['MGR'] = self.own_screen()  # the Enter does not take either
        for k in range(1, 6):
            with self.at(T0 + 60 * k):
                self.assertFalse(supervisor.wake_manager('MGR', 'lane B finished', q))
        self.assertEqual(len(self.enters()), 1, self.fake.calls)  # never a loop of Enters

    def test_supervisor_words_it_never_typed_in_this_tab_hold(self):
        self.fake.screens['MGR'] = screen('❯ SUPERVISOR EVENT — lane A finished Read the manager handoff file, act',
                                          '  on it (start what the plan allows without an owner decision; before')
        q = {'manager_surface': 'MGR'}
        with self.at(T0):
            self.assertFalse(supervisor.wake_manager('MGR', 'lane B finished', q))
        self.assertEqual(self.fake.sent(), [])
        self.assertEqual(len(self.held()), 1, self.log())

    def test_a_sent_wake_brought_back_into_the_prompt_is_the_owners_text(self):
        # 17 Dec review: the wake went in; later the owner brings it back (Up-arrow history, the text an Esc puts
        # back). The next tick must not send it for them.
        self.fake.screens['MGR'] = EMPTY
        q, mem = {'manager_surface': 'MGR'}, {}
        with self.at(T0):
            self.assertTrue(supervisor.wake_manager('MGR', 'lane A finished', q))
        with self.at(T0 + 60):
            supervisor.tidy_manager(q, mem, T0 + 60)  # the next tick: an empty prompt, the wake went in
        self.fake.screens['MGR'] = self.own_screen()
        with self.at(T0 + 90):
            supervisor.tidy_manager(q, mem, T0 + 90)
            self.assertFalse(supervisor.wake_manager('MGR', 'lane B finished', q))
        self.assertEqual(self.enters(), [], self.fake.calls)
        self.assertEqual(len(self.held()), 1, self.log())

    def test_a_wake_first_seen_unsent_long_after_it_was_typed_is_the_owners_text(self):
        # no look in between (the Mac slept): too late to call the text a lost Enter
        self.fake.screens['MGR'] = EMPTY
        q = {'manager_surface': 'MGR'}
        with self.at(T0):
            self.assertTrue(supervisor.wake_manager('MGR', 'lane A finished', q))
        self.fake.screens['MGR'] = self.own_screen()
        with self.at(T0 + 3600):
            self.assertFalse(supervisor.wake_manager('MGR', 'lane B finished', q))
        self.assertEqual(self.enters(), [], self.fake.calls)
        self.assertEqual(len(self.held()), 1, self.log())

    def test_an_unreadable_screen_right_after_the_wake_keeps_its_lost_enter(self):
        self.fake.screens['MGR'] = EMPTY
        q = {'manager_surface': 'MGR'}
        with self.at(T0):
            self.assertTrue(supervisor.wake_manager('MGR', 'lane A finished', q))
        self.fake.screens['MGR'] = None  # the terminal app blinks: nothing can be told
        with self.at(T0 + 60):
            supervisor.draft_watch('MGR', T0 + 60)
        self.fake.screens['MGR'] = self.own_screen()
        with self.at(T0 + 120):
            self.assertFalse(supervisor.wake_manager('MGR', 'lane B finished', q))  # the Enter sends A
        self.assertEqual(len(self.enters()), 1, self.fake.calls)
        self.assertEqual(self.held(), [], self.log())


class UnreadableScreenKeepsTheEpisode(Base):
    def test_a_screen_that_cannot_be_read_does_not_end_the_episode(self):
        self.fake.screens['MGR'] = OWNER
        mem = {'A': {'wake': 'lane A finished'}}
        self.lane_wakes(mem, T0)
        self.fake.screens['MGR'] = None  # the terminal app restarts: read-screen fails, typing is refused
        self.fake.refuse = {'paste', 'send_text', 'send_key'}
        self.lane_wakes(mem, T0 + 60)
        self.assertEqual([ln for ln in self.log() if 'unsent text is gone' in ln], [], self.log())
        self.fake.screens['MGR'] = OWNER
        self.fake.refuse = set()
        self.lane_wakes(mem, T0 + 120)
        self.assertEqual(len(self.held()), 1, self.log())  # still the first episode, its clock not restarted
        self.assertEqual(mem['A'].get('wake'), 'lane A finished')

    def test_a_lane_tabs_unreadable_screen_still_ends_its_episode(self):
        self.fake.screens['LANE'] = OWNER  # a lane tab's resume has its own tries and alerts: unchanged
        self.fake.ready['LANE'] = 'idle'
        with self.at(T0):
            self.assertTrue(supervisor.draft_watch('LANE', T0, 'resume', lane='lane-a'))
        self.fake.screens['LANE'] = None
        with self.at(T0 + 60):
            self.assertFalse(supervisor.draft_watch('LANE', T0 + 60, 'resume', lane='lane-a'))


LONG = ('hold the landing until I read the diff, then land it and start the next lane from the plan '
        'with the same base')


class TheHoldSaysWhatHeldIt(Base):
    """16 Dec the hold was visible only as "unsent text in its prompt": nobody could see that the text was a
    suggestion. The episode keeps the draft's first 60 chars; the log, `supervisor status` and the alert show them."""
    def setUp(self):
        super().setUp()
        self.notes = []
        p = mock.patch.object(supervisor.ap, 'notify', lambda *a, **k: self.notes.append(' '.join(map(str, a))))
        p.start(); self.addCleanup(p.stop)

    def episode(self, tab='MGR'):
        return supervisor.jload(supervisor._drafts_path(), {}).get(tab) or {}

    def test_the_episode_keeps_the_drafts_first_60_chars(self):
        self.fake.screens['MGR'] = screen(f'❯ {LONG[:70]}', f'  {LONG[70:]}')
        self.lane_wakes({'A': {'wake': 'lane A finished'}}, T0)
        self.assertEqual(self.episode().get('text'), LONG[:60] + '…')

    def test_a_short_draft_is_kept_whole_and_named_in_the_log(self):
        self.fake.screens['MGR'] = OWNER
        self.lane_wakes({'A': {'wake': 'lane A finished'}}, T0)
        self.assertEqual(self.episode().get('text'), 'hold the landing until I read the diff')
        self.assertEqual(len(self.held()), 1, self.log())
        self.assertIn('"hold the landing until I read the diff"', self.held()[0])

    def test_supervisor_status_shows_the_text(self):
        self.fake.screens['MGR'] = OWNER
        self.lane_wakes({'A': {'wake': 'lane A finished'}}, T0)
        lines = supervisor.draft_lines(T0 + 60)
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].endswith(': "hold the landing until I read the diff"'), lines)

    def test_the_alert_says_what_the_text_is(self):
        self.fake.screens['MGR'] = OWNER
        mem = {'A': {'wake': 'lane A finished'}}
        for k in range(int(supervisor.DRAFT_ALERT // 60) + 2):
            self.lane_wakes(mem, T0 + 60 * k)
        self.assertEqual(len(self.notes), 1, self.notes)
        self.assertIn('"hold the landing until I read the diff"', self.notes[0])
        alerts = [ln for ln in self.log() if 'ALERT manager tab MGR' in ln]
        self.assertEqual(len(alerts), 1, self.log())
        self.assertIn('"hold the landing until I read the diff"', alerts[0])

    def test_the_owners_words_are_shown_as_typed(self):
        self.fake.screens['MGR'] = screen('❯ say why 1 files are left')  # t()'s English singular rule must not touch it
        mem = {'A': {'wake': 'lane A finished'}}
        for k in range(int(supervisor.DRAFT_ALERT // 60) + 2):
            self.lane_wakes(mem, T0 + 60 * k)
        self.assertEqual(len(self.notes), 1, self.notes)
        self.assertIn('"say why 1 files are left"', self.notes[0])
        self.assertIn('"say why 1 files are left"', supervisor.draft_lines(T0 + 60 * 16)[0])

    def test_an_edited_draft_shows_its_latest_words(self):
        self.fake.screens['MGR'] = OWNER
        mem = {'A': {'wake': 'lane A finished'}}
        self.lane_wakes(mem, T0)
        self.fake.screens['MGR'] = screen('❯ hold the landing until I read the diff and the log')
        self.lane_wakes(mem, T0 + 60)
        self.assertEqual(self.episode().get('text'), 'hold the landing until I read the diff and the log')
        self.assertEqual(len(self.held()), 1, self.log())  # still one episode

    def test_an_unreadable_screen_keeps_the_last_text(self):
        self.fake.screens['MGR'] = OWNER
        mem = {'A': {'wake': 'lane A finished'}}
        self.lane_wakes(mem, T0)
        self.fake.screens['MGR'] = None
        self.fake.refuse = {'paste', 'send_text', 'send_key'}
        self.lane_wakes(mem, T0 + 60)
        self.assertEqual(self.episode().get('text'), 'hold the landing until I read the diff')

    def test_the_end_line_names_what_ended(self):
        self.fake.screens['MGR'] = OWNER
        mem = {'A': {'wake': 'lane A finished'}}
        self.lane_wakes(mem, T0)
        self.fake.screens['MGR'] = EMPTY
        self.lane_wakes(mem, T0 + 60)
        gone = [ln for ln in self.log() if 'unsent text is gone' in ln]
        self.assertEqual(len(gone), 1, self.log())
        self.assertIn('"hold the landing until I read the diff"', gone[0])


def lane_screen(*prompt):
    """A finished lane tab's screen: its summary, then `prompt` as the lines of its input box."""
    return ('⏺ Summary: all units done; the hand-off is in the plan.\n'
            'Safe to /clear\n'
            '\n'
            '✻ Worked for 2m · done 2:15 PM\n'
            f'{RULE}\n' + '\n'.join(prompt) + f'\n{RULE}\n'
            '  ⏵⏵ bypass permissions on (shift+tab to cycle)\n')


class EveryPromptReaderKnowsTheSuggestion(closing.Base):
    """The suggestion check sat in prompt_state only. Six readers still asked has_draft (or the screen) and took the
    suggestion for the owner's text: a finished lane tab whose summary left one stayed open "draft in the prompt"
    (close_finished, close_superseded); the launching tab's note waited, then went to the owner instead
    (launcher.deliver); `stop` left the tab (core._keep_tab); tmux and herdr refused the paste of a wake that
    prompt_state had let through. Each now asks backends.unsent. The owner's text still holds in each."""
    suggest = Base.suggest

    def setUp(self):
        super().setUp()
        self.b.has_draft = lambda s: None  # as cmux: the screen decides
        self.b.screens['A'] = lane_screen(f'❯ {SUGGESTION}')
        self.suggest(tab='A')

    def test_a_finished_tab_showing_only_its_suggestion_closes(self):
        st = self.tab_lane()
        self.assertTrue(self.run_close(st, self.mem(st)))
        self.assertEqual(self.closes(), [('close_tab', 'A', 'WS1')])

    def test_a_finished_tab_with_the_owners_text_stays_open(self):
        self.b.screens['A'] = lane_screen('❯ wait, one more thing about U3')
        st = self.tab_lane()
        self.assertFalse(self.run_close(st, self.mem(st)))
        self.assertEqual(self.closes(), [])
        self.assertIn('stays open: draft in the prompt', self.log())

    def test_a_superseded_tab_showing_only_its_suggestion_closes(self):
        st = self.tab_lane()
        m, q = self.mem(st), {'manager_surface': 'MGR'}
        self.assertFalse(supervisor.close_finished('A', st, m, q, T0 + 600, newer='B'))
        self.assertTrue(supervisor.close_finished('A', st, m, q, T0 + 600 + closing.GRACE, newer='B'))
        self.assertEqual(self.closes(), [('close_tab', 'A', 'WS1')])

    def test_the_launchers_note_is_typed_over_the_suggestion_not_over_the_owner(self):
        self.suggest(tab='L')
        self.b.screens['L'], self.b.ready['L'], self.b.agents['L'] = screen(f'❯ {SUGGESTION}'), 'idle', 'agent'
        self.b.tabs.add('L')
        self.assertEqual(launcher.deliver(self.b, 'L', 'lane A finished'), 'typed')
        self.assertEqual([c for c in self.b.calls if c[0] == 'paste'], [('paste', 'L', 'lane A finished', True)])
        self.b.screens['L'] = OWNER
        self.assertEqual(launcher.deliver(self.b, 'L', 'lane A landed'), 'wait')
        self.assertEqual(len([c for c in self.b.calls if c[0] == 'paste']), 1)

    def test_stop_closes_a_tab_showing_only_its_suggestion(self):
        backends.use(self.b)
        self.addCleanup(backends.use, None)
        st = {'goal': os.path.join(self.tmp, 'g.md'), 'launcher': 'run', 'backend': 'cmux'}
        self.assertEqual(core._keep_tab(st, 'A'), '')
        self.b.screens['A'] = lane_screen('❯ keep this tab, I am reading it')
        self.assertEqual(core._keep_tab(st, 'A'), 'text sits unsent in its prompt')

    def test_tmux_and_herdr_type_over_the_suggestion_but_not_over_the_owner(self):
        from nightlane.backends.herdr import HerdrBackend
        from nightlane.backends.tmux import TmuxBackend
        self.suggest(tab='%1')
        shown, typed = {'screen': screen(f'❯ {SUGGESTION}')}, []
        tmux = TmuxBackend(socket=os.path.join(self.tmp, 'no-socket'))
        tmux.submit_delay = 0
        tmux.read_screen = lambda target: shown['screen']
        tmux.ok = lambda *a, **k: typed.append(a) or True  # no tmux runs

        def herdr_call(method, params=None, timeout=None):  # no herdr runs
            if method == 'pane.get':
                return {'pane': {'agent_status': 'idle'}}
            if method == 'pane.read':
                return {'read': {'text': shown['screen']}}
            typed.append((method, params))
            return {}
        herdr = HerdrBackend(socket=os.path.join(self.tmp, 'no-socket'))
        herdr.call = herdr_call
        for b in (tmux, herdr):
            self.assertTrue(b.paste('%1', 'lane A finished'), b.name)
        self.assertEqual(len(typed), 5)  # tmux: load, paste, Enter; herdr: text, Enter
        shown['screen'], typed[:] = OWNER, []
        for b in (tmux, herdr):
            self.assertFalse(b.paste('%1', 'lane A finished'), b.name)
        self.assertEqual(typed, [])


class TheDocsSayIt(unittest.TestCase):
    """U4: the new hook and the suggestion rule are where a user looks for them."""
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def read(self, rel):
        with open(os.path.join(self.ROOT, rel)) as f:
            return f.read()

    def test_every_wired_hook_is_in_the_hooks_reference(self):
        hooks, cli_md = self.read('docs/reference/hooks.md'), self.read('docs/reference/cli.md')
        listed = cli_md.split('The hook entry points', 1)[1].split('\n', 1)[0]
        rows = [ln for ln in hooks.splitlines() if ln.startswith('| `')]
        for event, _matcher, cmd, _key in init.HOOKS:
            self.assertTrue([r for r in rows if r.startswith(f'| `{event}`') and f'| `{cmd}` |' in r], (event, cmd))
            if cmd.startswith('hook-'):
                self.assertIn(f'`{cmd}`', listed, cmd)

    def test_changelog_and_config_say_a_suggestion_is_not_a_draft(self):
        self.assertIn('hook-subagent', self.read('CHANGELOG.md'))
        row = next(ln for ln in self.read('docs/reference/configuration.md').splitlines()
                   if ln.startswith('| `NIGHTLANE_SUP_DRAFT_ALERT`'))
        self.assertIn('suggested next prompt', row)
        self.assertIn('60 characters', row)


if __name__ == '__main__':
    unittest.main()
