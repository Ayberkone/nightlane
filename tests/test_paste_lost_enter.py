"""A cycle prompt pasted without its Enter gets its Enter instead of stalling (suggestion s57).

14 Dec 23:22: a lane's cycle paste landed in the tab without its Enter. The prompt sat there as a draft and every
retry was refused for 'draft in prompt' (cmux refuses to paste over a draft; backends.prompt_state says 'drafted')
until the typer gave up. When the draft on screen is nightlane's own just-pasted text (all of it, or its start,
wrapped over several lines), `core.py type … paste` sends the lost Enter once instead. The owner's own draft stays
untouched (still refused, as before), and an Enter that does not take is never repeated.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import time, unittest  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import backends, core  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

PROMPT = ('NIGHTLANE RESUME cycle 3/25 — goal: /w/.claude/plans/active/NIGHTLANE-x.md — progress: '
          '/w/.claude/plans/active/NIGHTLANE-x-PROGRESS.md. Read both files, do the NEXT ONE unit, append what you did '
          'to the progress file, then end your reply with `NIGHTLANE: CONTINUE` (more units left) or '
          '`NIGHTLANE: DONE` (every unit ticked, or every open unit marked BLOCKED).')
RULE = '─' * 60
FOOTER = '  ? for shortcuts'
TOKEN = 'S1:3:running:111'


def screen(*prompt_lines):
    """A Claude Code screen whose input box holds `prompt_lines` (the first one carries the `> `)."""
    body = ['● Done with cycle 2.', '', RULE, f'> {prompt_lines[0]}', *[f'  {ln}' for ln in prompt_lines[1:]],
            RULE, FOOTER]
    return '\n'.join(body) + '\n'


def wrapped(text, width=70):
    """`text` as the terminal wraps it: cut into lines of `width` characters (mid-word, as a terminal does)."""
    return [text[i:i + width] for i in range(0, len(text), width)]


class LostEnter(unittest.TestCase):
    def setUp(self):
        self.st = {'goal': '/w/.claude/plans/active/NIGHTLANE-x.md', 'cycle': 3, 'status': 'running',
                   'spawn': TOKEN}
        self.logs = []

    def tearDown(self):
        backends.use(None)

    def _type(self, f, text=PROMPT, token=TOKEN):
        backends.use(f)
        with mock.patch.object(core, 'load', return_value=self.st), mock.patch.object(core, 'save'), \
                mock.patch.object(core, 'log', side_effect=lambda msg, *a, **k: self.logs.append(msg)), \
                mock.patch.object(core, 'event'), \
                mock.patch.dict(_os.environ, {'NIGHTLANE_SPAWN': token}):
            return core.type_cmd(['fake', 'S1', 'paste', text])

    def enters(self, f):
        return [c for c in f.sent() if c[0] == 'send_key' and c[2] == 'enter']

    # (a) the paste landed, its Enter did not: the prompt reads our text → one Enter, the cycle goes on
    def test_own_pasted_prompt_without_its_enter_gets_one_enter(self):
        f = FakeBackend(screens={'S1': screen(PROMPT[:90])}, ready={'S1': 'idle'}, tabs={'S1'}, refuse={'paste'})
        self.assertEqual(self._type(f), 0)
        self.assertEqual(self.enters(f), [('send_key', 'S1', 'enter')])
        self.assertFalse([c for c in f.sent() if c[0] == 'paste'], 'never paste a second copy over our own draft')
        self.assertTrue(any("sent the lost Enter of nightlane's own prompt" in m for m in self.logs), self.logs)

    # (b) the owner is typing: a draft that is not our text is never sent, the paste is refused as today
    def test_owner_draft_is_never_sent(self):
        f = FakeBackend(screens={'S1': screen('fix the login bug, then')}, ready={'S1': 'idle'}, tabs={'S1'},
                        refuse={'paste'})
        self.assertEqual(self._type(f), 1)
        self.assertEqual(self.enters(f), [])
        self.assertFalse([c for c in f.sent() if c[0] == 'send_text'], 'never type over or clear the owner draft')

    def test_owner_draft_that_merely_starts_like_ours_is_not_ours(self):
        f = FakeBackend(screens={'S1': screen('NIGHTLANE RESUME cycle 3/25 — but first look at the failing test')},
                        ready={'S1': 'idle'}, tabs={'S1'}, refuse={'paste'})
        self.assertEqual(self._type(f), 1)
        self.assertEqual(self.enters(f), [])

    def test_too_short_a_start_is_not_proof(self):
        f = FakeBackend(screens={'S1': screen('NIGHT')}, ready={'S1': 'idle'}, tabs={'S1'}, refuse={'paste'})
        self.assertEqual(self._type(f), 1)
        self.assertEqual(self.enters(f), [])

    # (c) our text wrapped over several lines, cut off at the bottom of the box, still counts as ours
    def test_wrapped_and_truncated_start_of_our_text_counts_as_ours(self):
        lines = wrapped(PROMPT)[:3]
        f = FakeBackend(screens={'S1': screen(*lines)}, ready={'S1': 'idle'}, tabs={'S1'}, refuse={'paste'})
        self.assertEqual(self._type(f), 0)
        self.assertEqual(self.enters(f), [('send_key', 'S1', 'enter')])

    def test_whole_wrapped_text_in_a_boxed_prompt_counts_as_ours(self):
        lines = wrapped(PROMPT, 60)
        box = ['╭' + '─' * 64 + '╮', f'│ > {lines[0]} │', *[f'│   {ln} │' for ln in lines[1:]], '╰' + '─' * 64 + '╯']
        f = FakeBackend(screens={'S1': '\n'.join(['● ok', *box, FOOTER]) + '\n'}, ready={'S1': 'idle'},
                        tabs={'S1'}, refuse={'paste'})
        self.assertEqual(self._type(f), 0)
        self.assertEqual(self.enters(f), [('send_key', 'S1', 'enter')])

    def test_a_pasted_text_marker_right_after_our_paste_counts_as_ours(self):
        self.st['pasted'] = {'text': PROMPT, 'at': time.time() - 30, 'spawn': TOKEN}
        f = FakeBackend(screens={'S1': screen('[Pasted text #1]')}, ready={'S1': 'idle'}, tabs={'S1'},
                        refuse={'paste'})
        self.assertEqual(self._type(f), 0)
        self.assertEqual(self.enters(f), [('send_key', 'S1', 'enter')])

    def test_a_pasted_text_marker_without_a_paste_of_ours_is_the_owners(self):
        f = FakeBackend(screens={'S1': screen('[Pasted text #1 +40 lines]')}, ready={'S1': 'idle'}, tabs={'S1'},
                        refuse={'paste'})
        self.assertEqual(self._type(f), 1)
        self.assertEqual(self.enters(f), [])

    def test_a_marker_whose_line_count_is_not_our_texts_is_the_owners(self):
        self.st['pasted'] = {'text': PROMPT, 'at': time.time() - 30, 'spawn': TOKEN}  # one line; marker: 40 more
        f = FakeBackend(screens={'S1': screen('[Pasted text #2 +40 lines]')}, ready={'S1': 'idle'}, tabs={'S1'},
                        refuse={'paste'})
        self.assertEqual(self._type(f), 1)
        self.assertEqual(self.enters(f), [])

    # R3: a marker is never proof by itself — an older spawn's paste, or our own paste already acked (it went
    # through), leaves the owner's later paste looking like ours; those stay the owner's
    def test_a_marker_after_an_older_spawns_paste_is_the_owners(self):
        self.st['pasted'] = {'text': PROMPT, 'at': time.time() - 30, 'spawn': 'S1:2:running:000'}
        f = FakeBackend(screens={'S1': screen('[Pasted text #3]')}, ready={'S1': 'idle'}, tabs={'S1'},
                        refuse={'paste'})
        self.assertEqual(self._type(f), 1)
        self.assertEqual(self.enters(f), [])

    def test_a_marker_after_our_acked_paste_is_the_owners(self):
        self.st['pasted'] = {'text': PROMPT, 'at': time.time() - 30, 'spawn': TOKEN}
        self.st['ack'] = 'S1:3:running'  # the hook acked our paste: it was submitted, this marker is a new paste
        f = FakeBackend(screens={'S1': screen('[Pasted text #3]')}, ready={'S1': 'idle'}, tabs={'S1'},
                        refuse={'paste'})
        self.assertEqual(self._type(f), 1)
        self.assertEqual(self.enters(f), [])

    def test_a_marker_after_a_paste_from_before_r3_is_the_owners(self):
        self.st['pasted'] = {'text': PROMPT, 'at': time.time() - 30}  # no spawn recorded: cannot tell → the owner's
        f = FakeBackend(screens={'S1': screen('[Pasted text #1]')}, ready={'S1': 'idle'}, tabs={'S1'},
                        refuse={'paste'})
        self.assertEqual(self._type(f), 1)
        self.assertEqual(self.enters(f), [])

    def test_a_paste_records_its_spawn(self):
        f = FakeBackend(screens={'S1': screen('')}, ready={'S1': 'idle'}, tabs={'S1'})
        self.assertEqual(self._type(f), 0)
        self.assertEqual((self.st.get('pasted') or {}).get('spawn'), TOKEN)

    # (d) Enter sent, the draft still there → no loop of Enters: one try, then the old refusal with a clear line
    def test_enter_that_does_not_take_is_not_repeated(self):
        f = FakeBackend(screens={'S1': screen(PROMPT[:90])}, ready={'S1': 'idle'}, tabs={'S1'}, refuse={'paste'})
        self.assertEqual(self._type(f), 0)
        for _ in range(3):  # the typer's later attempts in the same spawn
            self.assertEqual(self._type(f), 1)
        self.assertEqual(len(self.enters(f)), 1, f.sent())
        self.assertTrue(any('lost Enter' in m and 'did not take' in m for m in self.logs), self.logs)

    def test_a_new_cycle_may_send_its_own_lost_enter(self):
        f = FakeBackend(screens={'S1': screen(PROMPT[:90])}, ready={'S1': 'idle'}, tabs={'S1'}, refuse={'paste'})
        self.assertEqual(self._type(f), 0)
        self.st['spawn'] = 'S1:4:running:222'
        self.assertEqual(self._type(f, token='S1:4:running:222'), 0)
        self.assertEqual(len(self.enters(f)), 2)

    # nothing in the prompt: the paste goes as before, and nightlane remembers what it pasted
    def test_empty_prompt_pastes_and_remembers_the_text(self):
        f = FakeBackend(screens={'S1': screen('')}, ready={'S1': 'idle'}, tabs={'S1'})
        self.assertEqual(self._type(f), 0)
        self.assertEqual([c[0] for c in f.sent()], ['paste'])
        self.assertEqual((self.st.get('pasted') or {}).get('text'), PROMPT)


class AckSurvives(unittest.TestCase):
    """Review R1/R2: the paste (or the lost Enter) submits the prompt and the UserPromptSubmit hook acks it in the
    lane state while `type` still runs. `type` then saved its copy from before the keystroke and wiped the ack, so
    the spawn script's ack check failed and it pasted the prompt a second time or marked the lane stalled."""

    ACK = 'S9:3:running'

    def setUp(self):
        self.target = 'S9-ack-survives'
        core.save({'goal': '/w/.claude/plans/active/NIGHTLANE-x.md', 'cycle': 3, 'status': 'running',
                   'spawn': TOKEN, 'attention': {'kind': 'backend', 'text': 'cmux did not answer'}}, self.target)

    def tearDown(self):
        backends.use(None)
        try:
            _os.unlink(core.state_path(self.target))
        except OSError:
            pass

    def _acking_backend(self, method, **kw):
        test = self

        class Acking(FakeBackend):  # the keystroke fires the prompt hook, which writes the ack meanwhile
            def _rec(self, m, *args):
                ok = super()._rec(m, *args)
                if ok and m == method:
                    st = core.load(test.target)
                    st['ack'] = test.ACK
                    core.save(st, test.target)
                return ok

        return Acking(**kw)

    def _type(self, f):
        backends.use(f)
        with mock.patch.object(core, 'log'), mock.patch.object(core, 'event'), \
                mock.patch.dict(_os.environ, {'NIGHTLANE_SPAWN': TOKEN}):
            return core.type_cmd(['fake', self.target, 'paste', PROMPT])

    def test_a_normal_paste_keeps_the_hooks_ack(self):
        f = self._acking_backend('paste', screens={self.target: screen('')}, ready={self.target: 'idle'},
                                 tabs={self.target})
        self.assertEqual(self._type(f), 0)
        st = core.load(self.target)
        self.assertEqual(st.get('ack'), self.ACK, 'the ack written during the paste must survive')
        self.assertEqual((st.get('pasted') or {}).get('text'), PROMPT)
        self.assertNotIn('attention', st, 'the backend answered again')

    def test_the_lost_enter_keeps_the_hooks_ack(self):
        f = self._acking_backend('send_key', screens={self.target: screen(PROMPT[:90])},
                                 ready={self.target: 'idle'}, tabs={self.target}, refuse={'paste'})
        self.assertEqual(self._type(f), 0)
        st = core.load(self.target)
        self.assertEqual(st.get('ack'), self.ACK, 'the ack written after the lost Enter must survive')
        self.assertEqual(st.get('lost_enter'), TOKEN)


class DraftText(unittest.TestCase):
    """The screen reader the decision rests on: the draft's text, joined across wrapped lines."""

    def test_reads_a_multi_line_draft(self):
        self.assertEqual(backends.screen_draft_text(screen('abc', 'def')), 'abc def')

    def test_empty_prompt_and_no_prompt(self):
        self.assertEqual(backends.screen_draft_text(screen('')), '')
        self.assertIsNone(backends.screen_draft_text('just output\n'))
        self.assertIsNone(backends.screen_draft_text(None))

    def test_start_of_text_ignores_wrapping_and_needs_enough_of_it(self):
        self.assertTrue(backends.draft_is_start_of('NIGHTLANE RESU ME cycle 3/25 — go', PROMPT))
        self.assertFalse(backends.draft_is_start_of('NIGHTLANE', PROMPT))
        self.assertTrue(backends.draft_is_start_of('go on', 'go on'))  # a short text must be there whole
        self.assertFalse(backends.draft_is_start_of('go', 'go on'))
        self.assertFalse(backends.draft_is_start_of('', ''))


if __name__ == '__main__':
    unittest.main()
