"""The supervisor never reads the text it typed into a tab as that tab's own answer.

The evidence, 19 Dec 13:10: `nightlane supervisor status` said `manager …: context 92K · NOT safe: <what exists` while
that manager was still reading its plan. The wake prompt the supervisor had just pasted ends "End your reply with one
line: `Safe to /clear`, or `NOT safe to /clear — <what exists only in this chat>`", and the verdict readers took the
last `… to /clear` of the last 40 screen lines: the ask's own `NOT safe` came last and its placeholder became the
reason. The same misread made the context backstop log "keeps its chat" right after its own prompt, and an ask worded
the other way round (NOT safe first, Safe last) would read as Safe and /clear a working manager. The "nothing can
start" instruction of the idle nudge, wrapped so its opening quote ends a screen line, read as the manager's reply.

Pinned here, with fake screens as a tab shows a pasted prompt (one line, word-wrapped with an indent, hard-wrapped at a
narrow width): (a) the ask and no reply verdict yet → no verdict in last_verdict, safe_to_clear and status; (b) a
reply verdict after the ask is read as written; (c) the context backstop after its own prompt, the screen moved but no
reply verdict → no "keeps its chat", no `said`, no /clear; (d) a reversed ask never reads as Safe; (e) the finished
lane close check and said_nothing_can_start skip nightlane's own typed text too. Fake backends, tabs and clocks: no
real tab is read or typed into, nothing sleeps."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, textwrap, unittest  # noqa: E402
from unittest import mock  # noqa: E402

import test_manager_context as mc  # noqa: E402  module import: its test classes must not run twice
import test_supervisor_busy_means_working as bm  # noqa: E402  same
import test_tabs_finished_close_themselves as tu  # noqa: E402  same
from nightlane import i18n, supervisor  # noqa: E402

T0 = mc.T0
WHY = 'lane x lands next'
REVERSED = ('End your reply with one line: `NOT safe to /clear — <what exists only in this chat>`, or `Safe to '
            '/clear`. A running lane, a finish/land note still to come or a pending land is no reason to keep this '
            'chat: lane state lives on disk and every SUPERVISOR EVENT is self-contained (it names the plan to read).')
# how a tab shows a pasted prompt: name → (width, hard). None: one long line; hard: cut every `width` columns
LAYOUTS = {'one line': (None, False), 'wrapped at 100': (100, False), 'wrapped at 41': (41, False),
           'hard-wrapped at 53': (53, True)}


def shown(prompt, width=None, hard=False):
    """`prompt` as the tab shows it once pasted: `> ` before the first line, a two-space indent before the others."""
    if not width:
        return '> ' + prompt
    lines = ([prompt[i:i + width - 2] for i in range(0, len(prompt), width - 2)] if hard
             else textwrap.wrap(prompt, width - 2))
    return '> ' + '\n  '.join(lines)


def tab_screen(prompt, reply, width=None, hard=False, before=''):
    """A manager tab: its earlier reply (`before`), nightlane's pasted prompt, the manager's reply so far, then its
    empty prompt box."""
    return mc.screen(f'{"⏺ " + before + chr(10) * 2 if before else ""}{shown(prompt, width, hard)}\n\n⏺ {reply}')


STALE = 'lane y in flight'
EARLIER = f'Two lanes run, nothing else to start.\nNOT safe to /clear — {STALE}'  # the reply before the prompt


def tr_of(prompt):
    """The same prompt with the Turkish verdict ask in place of the English one."""
    en, tr = i18n.t('sup.verdict_ask', lang_='en'), i18n.t('sup.verdict_ask', lang_='tr')
    assert en in prompt
    return prompt.replace(en, tr)


class Base(mc.Base):
    def wake_prompt(self):
        """The prompt wake_manager really types into TA (TA shows no verdict, so nothing is cleared first)."""
        self.fake.screens['TA'] = mc.NO_VERDICT
        with mock.patch('time.time', return_value=T0):
            self.assertTrue(supervisor.wake_manager('TA', 'lane x finished.', dict(self.q, handoff=self.plans['a'])))
        p = self.pastes()[-1]
        self.assertIn(i18n.t('sup.verdict_ask', lang_='en'), p)
        return p

    def prompts(self):
        """(language, prompt) of every ask nightlane types: the wake prompt in English and with the Turkish ask."""
        p = self.wake_prompt()
        return [('en', p), ('tr', tr_of(p))]

    def status(self):
        """`supervisor status`'s line for manager TA."""
        return [ln for ln in supervisor.context_lines(self.q) if 'TA' in ln][0]


class AskAloneIsNoVerdict(Base):
    """(a) the ask on screen and a reply without its verdict line yet: no verdict anywhere."""
    def test_last_verdict_safe_to_clear_and_status_see_no_verdict(self):
        for lang, p in self.prompts():
            for name, (w, hard) in LAYOUTS.items():
                with self.subTest(lang=lang, layout=name):
                    self.fake.screens['TA'] = tab_screen(p, 'Reading the plan.', w, hard)
                    self.assertEqual(supervisor.last_verdict(self.fake.screens['TA']), (None, None))
                    self.assertFalse(supervisor.safe_to_clear('TA'))
                    line = self.status()
                    self.assertIn('no verdict line', line)
                    self.assertNotIn('NOT safe', line)
                    self.assertNotIn('<what exists', line)

    def test_the_verdict_of_the_reply_before_the_prompt_is_stale(self):
        """Review round 1: the manager's previous reply ended NOT safe (Safe) above the new prompt; until it answers
        the new one, it has no verdict."""
        for lang, p in self.prompts():
            for earlier in (EARLIER, 'Wrote the open items to the plan.\nSafe to /clear'):
                for name, (w, hard) in LAYOUTS.items():
                    with self.subTest(lang=lang, layout=name, earlier=earlier[-14:]):
                        self.fake.screens['TA'] = tab_screen(p, 'Reading the plan.', w, hard, before=earlier)
                        self.assertEqual(supervisor.last_verdict(self.fake.screens['TA']), (None, None))
                        self.assertFalse(supervisor.safe_to_clear('TA'))
                        self.assertIn('no verdict line', self.status())

    def test_the_wake_closing_lines_are_no_reply(self):
        """The wake prompt goes on after its verdict ask (the suggest lines): they are nightlane's text too."""
        p = self.wake_prompt()
        self.assertTrue(p.endswith(supervisor.WAKE_TAIL), p[-200:])
        tail = supervisor.reply_tail(tab_screen(p, 'Reading the plan.', 41, before=EARLIER))
        self.assertNotIn('suggest', tail)
        self.assertIn('Reading the plan.', tail)

    def test_an_ask_cut_off_at_the_top_of_the_tail_is_no_verdict_either(self):
        """A long reply pushes the ask's start out of the last 40 lines; its end (the NOT safe part) stays."""
        p = self.wake_prompt()
        found = []
        for width in range(40, 101):  # a width and a reply length that cut the ask between its start and NOT safe
            for n in range(1, 40):
                scr = tab_screen(p, '\n'.join(f'step {i}: read the plan.' for i in range(n)), width)
                tail = '\n'.join(scr.splitlines()[-40:])
                if 'NOT safe to /clear —' in tail and 'End your reply' not in tail:
                    found.append(scr)
        self.assertTrue(found, 'no fixture cuts the ask between its start and its NOT safe part')
        for scr in found[:: max(1, len(found) // 12)]:
            self.fake.screens['TA'] = scr
            self.assertEqual(supervisor.last_verdict(scr), (None, None))
            self.assertNotIn('NOT safe', self.status())

    def test_the_placeholder_alone_is_never_a_reason(self):
        screen = mc.screen('two lanes run.\nNOT safe to /clear — <what exists only in this chat>')
        verdict, why = supervisor.last_verdict(screen)
        self.assertNotEqual(verdict, 'Safe')
        self.assertIsNone(why)

    def test_the_ask_placeholder_regex_has_its_own_name(self):
        """Review round 1: supervisor's ask-placeholder regex must not share backends.PLACEHOLDER_RE's name."""
        from nightlane import backends
        self.assertFalse(hasattr(supervisor, 'PLACEHOLDER_RE')
                         and supervisor.PLACEHOLDER_RE is not backends.PLACEHOLDER_RE)
        self.assertTrue(supervisor.is_ask_placeholder('<what exists only in this chat>`.'))
        self.assertFalse(supervisor.is_ask_placeholder('lane x lands next'))

    def test_a_real_reason_that_starts_with_a_bracket_stays_a_reason(self):
        """Review round 2: only the ask's own `<…>` slot (any language, whole or cut at a line end) is no reason."""
        for why in ('<lane x> lands next', '<draft of the plan only in this chat', '<what exists only in this chat> '
                    'and the lane x note', '<b>lane x</b> lands next', '<what I promised the owner'):
            with self.subTest(why=why):
                screen = mc.screen(f'two lanes run.\nNOT safe to /clear — {why}')
                self.assertEqual(supervisor.last_verdict(screen), ('NOT safe', why))
        slots = [supervisor.ASK_PLACEHOLDER_RE.search(i18n.t('sup.verdict_ask', lang_=lang)).group(1)
                 for lang in i18n.STRINGS]
        self.assertIn('<what exists only in this chat>', slots)
        for slot in slots:
            for why in (slot, slot + '`.', slot[:len(slot) // 2], slot[:9]):
                with self.subTest(slot=slot, why=why):
                    screen = mc.screen(f'two lanes run.\nNOT safe to /clear — {why}')
                    self.assertEqual(supervisor.last_verdict(screen), ('NOT safe', None))


class ReplyVerdictAfterTheAsk(Base):
    """(b) the manager's own verdict line after the ask reads as written."""
    def test_safe_reads_safe(self):
        for lang, p in self.prompts():
            for name, (w, hard) in LAYOUTS.items():
                with self.subTest(lang=lang, layout=name):
                    self.fake.screens['TA'] = tab_screen(p, 'Wrote the open items to the plan.\nSafe to /clear', w, hard)
                    self.assertEqual(supervisor.last_verdict(self.fake.screens['TA']), ('Safe', None))
                    self.assertTrue(supervisor.safe_to_clear('TA'))
                    self.assertIn('Safe to /clear', self.status())

    def test_not_safe_reads_not_safe_with_its_reason(self):
        for lang, p in self.prompts():
            for name, (w, hard) in LAYOUTS.items():
                with self.subTest(lang=lang, layout=name):
                    self.fake.screens['TA'] = tab_screen(p, f'Two lanes run.\nNOT safe to /clear — {WHY}', w, hard)
                    self.assertEqual(supervisor.last_verdict(self.fake.screens['TA']), ('NOT safe', WHY))
                    self.assertFalse(supervisor.safe_to_clear('TA'))
                    self.assertIn(f'NOT safe: {WHY}', self.status())


class PromptShownWithoutBackticks(Base):
    """22 Dec 00:08: the manager tab showed the wake prompt with its inline code as plain text (no backticks), and
    word-wrapped so "NOT safe" ended one line and "to /clear" began the next. `_own_asks()` kept the backticks, so no
    ask matched, nothing cut the prompt off, and VERDICT_RE read the ask's own "Safe to /clear" as the manager's
    verdict (`['Safe', 'Safe']`) while its reply was still running. Both clear paths wait for an idle tab, where the
    reply's own verdict line comes last, but a reply that ends without one would be cleared."""
    def plain(self, p):
        return p.replace('`', '')

    def layouts(self):
        """Widths that wrap at least one verdict ask between "NOT safe" and "to /clear", plus the usual layouts."""
        p = self.plain(self.wake_prompt())
        cut = [(w, False) for w in range(40, 121)
               if any(ln.rstrip().endswith('NOT safe') for ln in shown(p, w).splitlines())]
        self.assertTrue(cut, 'no width wraps the ask between "NOT safe" and "to /clear"')
        return list(LAYOUTS.values()) + cut[:4]

    def test_the_plain_ask_alone_is_no_verdict(self):
        for lang, p in self.prompts():
            for w, hard in self.layouts():
                with self.subTest(lang=lang, width=w, hard=hard):
                    self.fake.screens['TA'] = tab_screen(self.plain(p), 'Reading the plan.', w, hard, before=EARLIER)
                    self.assertEqual(supervisor.last_verdict(self.fake.screens['TA']), (None, None))
                    self.assertFalse(supervisor.safe_to_clear('TA'))
                    self.assertIn('no verdict line', self.status())

    def test_the_plain_closing_lines_are_no_reply(self):
        tail = supervisor.reply_tail(tab_screen(self.plain(self.wake_prompt()), 'Reading the plan.', 41))
        self.assertNotIn('suggest', tail)
        self.assertNotIn('/clear', tail)
        self.assertIn('Reading the plan.', tail)

    def test_the_reply_verdict_after_it_still_counts(self):
        for lang, p in self.prompts():
            for w, hard in self.layouts():
                with self.subTest(lang=lang, width=w, hard=hard):
                    done = 'Wrote the open items.\nSafe to /clear'
                    self.fake.screens['TA'] = tab_screen(self.plain(p), done, w, hard)
                    self.assertEqual(supervisor.last_verdict(self.fake.screens['TA']), ('Safe', None))
                    self.fake.screens['TA'] = tab_screen(self.plain(p), f'Two lanes run.\nNOT safe to /clear — {WHY}',
                                                         w, hard)
                    self.assertEqual(supervisor.last_verdict(self.fake.screens['TA']), ('NOT safe', WHY))
                    self.assertFalse(supervisor.safe_to_clear('TA'))

    def test_a_wrapped_not_safe_in_the_reply_reads_not_safe(self):
        """The reply's own verdict wrapped the same way ("NOT safe ⏎ to /clear") is NOT safe, never Safe."""
        screen = mc.screen(f'Two lanes run, and one more line of reply text here.\nNOT safe\n  to /clear — {WHY}')
        self.assertEqual(supervisor.last_verdict(screen)[0], 'NOT safe')
        self.assertEqual(supervisor.verdicts('Safe to\n /clear, then NOT\nsafe to /clear'), ['Safe', 'NOT safe'])


class BackstopAfterItsOwnPrompt(Base):
    """(c) the context prompt (`sup.ctx_prompt` + the ask; the first half itself says "end your reply with `Safe to
    /clear`") is on screen and the manager is still working: no "keeps its chat", no `said`, no /clear."""
    def check(self, width, hard):
        k = self.prompted_at(range(40))
        self.assertIsNotNone(k, self.fake.calls)
        asked = self.pastes()[0]
        for before in ('', EARLIER):  # review round 1: its earlier NOT safe reply above the prompt is stale
            with self.subTest(before=before):
                self.fake.screens['TA'] = tab_screen(asked, 'Writing the open items to the plan.', width, hard,
                                                     before=before)
                self.after_prompt(k)

    def after_prompt(self, k):
        self.run_ticks(range(k + 1, k + 40))
        self.assertEqual([ln for ln in self.log() if 'keeps its chat' in ln], [])
        self.assertNotIn('said', self.mem['~mctx']['TA']['ep'])
        self.assertEqual(self.clears(), [], 'its own prompt read as the manager\'s Safe')
        self.assertEqual(supervisor.last_verdict(self.fake.screens['TA']), (None, None))
        self.assertNotIn(STALE, '\n'.join(self.log()))

    def test_one_line(self):
        self.check(None, False)

    def test_wrapped(self):
        self.check(41, False)

    def test_hard_wrapped(self):
        self.check(53, True)

    def test_the_reply_verdict_after_it_still_counts(self):
        k = self.prompted_at(range(40))
        asked = self.pastes()[0]
        self.fake.screens['TA'] = tab_screen(asked, f'Wrote some of it.\nNOT safe to /clear — {WHY}', 41,
                                             before=EARLIER)
        self.run_ticks(range(k + 1, k + 40))
        said = [ln for ln in self.log() if 'keeps its chat' in ln]
        self.assertEqual(len(said), 1, self.log())
        self.assertIn(WHY, said[0])
        self.assertEqual(self.mem['~mctx']['TA']['ep'].get('said'), WHY)


class ReversedAskNeverReadsSafe(Base):
    """(d) an ask worded NOT safe first, Safe last: the manager working under it is never read as Safe."""
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(i18n.STRINGS['en'], {'sup.verdict_ask': REVERSED})
        p.start(); self.addCleanup(p.stop)

    def test_last_verdict_and_safe_to_clear(self):
        p = self.wake_prompt()
        self.assertIn(REVERSED, p)
        for name, (w, hard) in LAYOUTS.items():
            with self.subTest(layout=name):
                self.fake.screens['TA'] = tab_screen(p, 'Reading the plan.', w, hard)
                self.assertNotEqual(supervisor.last_verdict(self.fake.screens['TA'])[0], 'Safe')
                self.assertFalse(supervisor.safe_to_clear('TA'))

    def test_the_next_wake_does_not_clear_the_working_manager(self):
        p = self.wake_prompt()
        self.fake.screens['TA'] = tab_screen(p, 'Reading the plan.', 41)
        with mock.patch('time.time', return_value=T0 + 60):
            supervisor.wake_manager('TA', 'lane y finished.', dict(self.q, handoff=self.plans['a']))
        self.assertEqual(self.clears(), [], self.fake.calls)

    def test_the_idle_clear_leaves_it_alone(self):
        self.q = {'manager_surface': 'TB'}
        self.context('TB', 40_000)
        self.fake.screens['TA'] = mc.NO_VERDICT
        p = self.wake_prompt()
        self.fake.screens['TB'] = tab_screen(p, 'Reading the plan.', 41)
        self.run_ticks(range(40))
        self.assertEqual(self.clears('TB'), [], self.fake.calls)


class CloseCheckSkipsTypedText(tu.Base):
    """(e) the finished lane close check: a verdict phrase in text nightlane typed into the tab is no "NOT safe"."""
    def typed(self):
        return ('NIGHTLANE SUMMARY — nightlane finished (all units done, 4 cycles). Tell the owner what the run did. '
                + i18n.t('sup.verdict_ask', lang_='en'))

    def test_a_summary_without_a_verdict_closes(self):
        self.b.screens['A'] = shown(self.typed(), 41) + '\n\n⏺ Summary: U1 and U2 done, all tests pass.\n\n> \n'
        st = self.tab_lane()
        self.assertTrue(self.run_close(st, self.mem(st)), self.log())
        self.assertEqual(self.closes(), [('close_tab', 'A', 'WS1')])
        self.assertNotIn('NOT safe', self.log())

    def test_a_summary_that_says_not_safe_still_keeps_the_tab(self):
        self.b.screens['A'] = (shown(self.typed(), 41) + '\n\n⏺ Summary: U3 waits.\nNOT safe to /clear: U3 waits on '
                               'your key\n\n> \n')
        st = self.tab_lane()
        self.assertFalse(self.run_close(st, self.mem(st)))
        self.assertEqual(self.closes(), [])
        self.assertIn('stays open: needs you: its summary says "NOT safe to /clear"', self.log())


class NothingCanStartSkipsTheNudge(bm.Base):
    """(e) said_nothing_can_start: the idle nudge's own `Reply "nothing can start" only if …` is no reply, however
    the tab wraps it, also when its opening quote ends a screen line."""
    def nudge(self):
        self.run_for(T0, 25, self.running())
        self.assertEqual(len(self.wakes), 1, self.wakes)
        self.assertIn('"nothing can start"', self.wakes[0])
        return 'SUPERVISOR EVENT — ' + self.wakes[0]

    def test_the_quote_ending_a_line_is_no_reply(self):
        text = self.nudge()
        cut = text.index('"nothing can start"') + 1  # right after the opening quote
        self.tabs.screens['MGR'] = mc.screen(f'> {text[:cut]}\n  {text[cut:]}\n\n⏺ Reading the plan.')
        self.assertFalse(supervisor.said_nothing_can_start('MGR'))

    def test_no_layout_reads_as_a_reply(self):
        text = self.nudge()
        for width in (None, 41, 53, 77, 100):
            for hard in (False, True):
                with self.subTest(width=width, hard=hard):
                    self.tabs.screens['MGR'] = tab_screen(text, 'Reading the plan.', width, hard)
                    self.assertFalse(supervisor.said_nothing_can_start('MGR'))

    def test_a_reply_above_a_newer_prompt_is_stale(self):
        """Review round 1: "Nothing can start" answered an earlier nudge; a newer prompt is on screen since."""
        text = self.nudge()
        for width in (None, 41, 53):
            with self.subTest(width=width):
                self.tabs.screens['MGR'] = tab_screen(text, 'Reading the plan.', width,
                                                      before='Nothing can start: every item waits on the owner.')
                self.assertFalse(supervisor.said_nothing_can_start('MGR'))

    def test_the_reply_saying_it_still_counts(self):
        text = self.nudge()
        self.tabs.screens['MGR'] = tab_screen(text, 'Nothing can start: every item waits on the owner.', 41)
        self.assertTrue(supervisor.said_nothing_can_start('MGR'))

    def test_reply_tail_is_the_guard_not_the_lookbehind(self):
        """Review round 2: the NOTHING_RE comment and the docstring named the lookbehind and the 40-line tail. The
        nudge stays no reply with the lookbehind gone, and both texts now name reply_tail."""
        text = self.nudge()
        bare = supervisor.re.compile(r'\bnothing can start\b', supervisor.re.I)
        with mock.patch.object(supervisor, 'NOTHING_RE', bare):
            for width in (None, 41, 77):
                for hard in (False, True):
                    with self.subTest(width=width, hard=hard):
                        self.tabs.screens['MGR'] = tab_screen(text, 'Reading the plan.', width, hard)
                        self.assertFalse(supervisor.said_nothing_can_start('MGR'))
        doc = ' '.join(supervisor.said_nothing_can_start.__doc__.split())
        self.assertIn("after nightlane's last prompt (reply_tail", doc)
        self.assertNotIn('last 40 screen lines', doc)
        root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
        with open(_os.path.join(root, 'nightlane', 'supervisor.py'), encoding='utf-8') as f:
            src = f.read()
        above = src[:src.index('NOTHING_RE = re.compile(')].rsplit('\n\n', 1)[-1]
        self.assertIn('reply_tail already drops the nudge', above)


class CliPageSaysOnlyTheReplyAfterThePromptCounts(unittest.TestCase):
    """Review round 2: docs/reference/cli.md read as if the last verdict anywhere on screen counted, so `no verdict
    line` right after a wake would look like a bug to a user comparing the page with the status line."""

    def paragraph(self):
        root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
        with open(_os.path.join(root, 'docs', 'reference', 'cli.md'), encoding='utf-8') as f:
            paras = [p for p in f.read().split('\n\n') if 'A manager tab is cleared when it is idle' in p]
        self.assertEqual(len(paras), 1, paras)
        return paras[0]

    def test_it_says_only_the_reply_after_nightlanes_last_prompt_counts(self):
        p = self.paragraph()
        self.assertIn("reply after nightlane's last prompt in that tab", p)
        self.assertIn('a verdict from an earlier reply is stale once nightlane asks again', p)
        self.assertIn("The ask's own `Safe to /clear` / `NOT safe to /clear — <…>` is never read as the answer", p)

    def test_it_says_no_verdict_line_after_a_wake_is_expected(self):
        p = self.paragraph()
        no_verdict = i18n.t('sup.ctx_no_verdict', 'en')
        self.assertIn(f'right after a wake prompt the line says `{no_verdict}` until the manager answers', p)
        self.assertIn("only the ask's `<…>` placeholder counts as `NOT safe` with no reason", p)


if __name__ == '__main__':
    unittest.main()
