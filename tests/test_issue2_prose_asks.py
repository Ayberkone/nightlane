"""GitHub issue #2, item 2 (14 Dec): a lane's final reply said "two owner questions above (price, menu label)" and its
evidence file listed them as "Owner inbox" rows, yet its hand-off said `Questions for the owner: none`: it never ran
`nightlane ask` nor wrote `**Ask:**` / BLOCKED(owner), so nothing reached the owner.

Now: a DONE whose last reply or newest progress block mentions owner questions with nothing asked gets one push
(CONTINUE, an event, and the next prompt says to run `nightlane ask` for each, or to write that there are none). A
second DONE goes through as `model reported DONE` (never `stopped`), and the hand-off quotes the unasked mention
instead of saying `none`. Replies that say there are none, or name a question that was asked, finish as before."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from _fsutil import _w  # noqa: E402

from nightlane import core, decide, handoff  # noqa: E402

UNITS = '- [x] U1 build it done: abc1234\n- [x] U2 docs done: def5678\n'
PROGRESS = '# progress\n\n## cycle 4 — 2026-12-14\nU2 docs written, Verify-all passed.\n**Next:** none\n'
REPLY = ('All units are ticked and Verify-all passed on the last commit.\n\n'
         'Two owner questions above (price, label) are still open; the defaults are in place.\n\n'
         'NIGHTLANE: DONE')
MENTION = 'Two owner questions above (price, label)'


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


class Lane(unittest.TestCase):
    """A lane whose units are all ticked, ending its cycles through core.end_cycle with the outside world faked."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q')
        git(self.repo, 'config', 'user.email', 't@example.invalid'); git(self.repo, 'config', 'user.name', 'T')
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'base')
        state = os.path.join(self.tmp, 'state')
        os.makedirs(state)
        self.goal = os.path.join(self.repo, 'NIGHTLANE-x.md')
        _w(self.goal, f'# goal\n\n## Units\n\n{UNITS}')
        self.progress = self.goal[:-3] + '-PROGRESS.md'
        _w(self.progress, PROGRESS)
        self.reply = REPLY
        self.events, self.finished = [], []

        def finish(st, s, why, **k):
            self.finished.append(why)
            st.update(status='finished', finished_reason=why, finished_at='2026-12-14T18:00:00')

        for p in (mock.patch.object(core, 'STATE_DIR', state),
                  mock.patch.object(core, 'event', side_effect=lambda kind, st=None, s=None, detail='':
                                    self.events.append((kind, str(detail)))),
                  mock.patch.object(core, 'log', side_effect=lambda *a, **k: None),
                  mock.patch.object(core, 'notify'),
                  mock.patch.object(core, 'last_reply', side_effect=lambda s: self.reply),
                  mock.patch.object(core, 'finish', side_effect=finish),
                  mock.patch.object(core, 'save'),
                  mock.patch.object(core, 'spawn_next_cycle'),
                  mock.patch.object(core, 'budget_left', return_value=None),
                  mock.patch.object(decide, 'end_of_cycle', return_value=None)):
            p.start()
            self.addCleanup(p.stop)
        self.st = {'goal': self.goal, 'repo': self.repo, 'progress': self.progress, 'cycle': 4, 'max_cycles': 12,
                   'status': 'running', 'no_review': True}

    def done(self):
        """End one cycle with `NIGHTLANE: DONE`."""
        core.end_cycle(self.st, 'lane', 'DONE', 1)
        if not self.finished:
            self.st['cycle'] += 1

    def owner_lines(self):
        block = handoff.block('lane', self.st)
        return block, block.split('- Questions for the owner')[1].split('\n- ')[0]

    def assert_pushed_once(self):
        """The first DONE becomes CONTINUE with an event, and the next prompt says how to settle it."""
        self.done()
        self.assertEqual(self.finished, [], 'the first DONE over unasked owner questions must not finish the lane')
        self.assertTrue(any('owner question' in d.casefold() for _, d in self.events), self.events)
        p = core.resume_prompt(self.st)
        self.assertIn('`nightlane ask`', p)
        self.assertIn('that there are none', p)

    def assert_finishes_first_time(self):
        self.done()
        self.assertEqual(self.finished, ['model reported DONE'])


class Pushed(Lane):
    def test_a_reply_naming_owner_questions_with_no_ask_gets_one_push(self):
        self.assert_pushed_once()

    def test_an_owner_inbox_heading_in_the_newest_progress_block_gets_one_push(self):
        self.reply = 'All units ticked, Verify-all passed.\n\nNIGHTLANE: DONE'
        _w(self.progress, PROGRESS + '\n### Owner inbox\n| # | question | default |\n|---|---|---|\n'
                                     '| 1 | Price per seat? | 9 |\n| 2 | Menu label? | "Plans" |\n')
        self.assert_pushed_once()

    def test_owner_inbox_rows_in_the_newest_progress_block_get_one_push(self):
        self.reply = 'All units ticked, Verify-all passed.\n\nNIGHTLANE: DONE'
        _w(self.progress, PROGRESS + '| Owner inbox | price per seat | default 9 |\n'
                                     '| Owner inbox | menu label | default "Plans" |\n')
        self.assert_pushed_once()

    def test_a_question_in_an_older_progress_block_does_not_count(self):
        self.reply = 'All units ticked, Verify-all passed.\n\nNIGHTLANE: DONE'
        _w(self.progress, '# progress\n\n## cycle 2\n### Owner inbox\n| 1 | Price? | 9 |\n\n' + PROGRESS[11:])
        self.assert_finishes_first_time()


class SecondDone(Lane):
    def test_the_second_done_finishes_as_done_and_the_handoff_quotes_the_unasked_mention(self):
        self.assert_pushed_once()
        self.done()
        self.assertEqual(self.finished, ['model reported DONE'])  # never `stopped: …`
        block, owner = self.owner_lines()
        self.assertNotIn('Questions for the owner: none', block)
        self.assertIn(MENTION, owner)
        self.assertIn('never asked', owner)

    def test_a_reworded_second_done_still_finishes_as_done(self):
        """Review R1: after the push the agent rewords its reply; that must not hold the lane again (one push per lane)."""
        self.assert_pushed_once()
        self.reply = 'Everything is ticked. The two owner questions (price, label) still wait; defaults stand.\n\nNIGHTLANE: DONE'
        self.done()
        self.assertEqual(self.finished, ['model reported DONE'])
        _, owner = self.owner_lines()
        self.assertIn('The two owner questions (price, label) still wait', owner)
        self.assertIn('never asked', owner)
        pushes = [d for k, d in self.events if k == 'rules' and 'owner question' in d.casefold()]
        self.assertEqual(len(pushes), 1, pushes)

    def test_a_second_done_that_drops_the_mention_still_quotes_it(self):
        """U6 review: after the push the agent's next DONE reply leaves the mention out, with no ask and no "none"
        written: the questions were still never asked, so the hand-off must not say `none` over them."""
        self.assert_pushed_once()
        self.reply = 'All units are ticked and Verify-all passed.\n\nNIGHTLANE: DONE'
        self.done()
        self.assertEqual(self.finished, ['model reported DONE'])
        block, owner = self.owner_lines()
        self.assertNotIn('Questions for the owner: none', block)
        self.assertIn(MENTION, owner)
        self.assertIn('never asked', owner)

    def test_a_second_done_reply_saying_none_settles_the_dropped_mention(self):
        self.assert_pushed_once()
        self.reply = 'All units are ticked.\n\nOwner questions: none (the defaults stand).\n\nNIGHTLANE: DONE'
        self.done()
        self.assertEqual(self.finished, ['model reported DONE'])
        self.assertIn('- Questions for the owner: none', handoff.block('lane', self.st))

    def test_a_second_done_after_asking_lists_the_ask_not_the_mention(self):
        self.assert_pushed_once()
        self.st['questions'] = [{'id': 'q9', 'question': 'Which price per seat?', 'options': ['9', '12'],
                                 'recommended': 1, 'since': '2026-12-14T19:00:00'}]
        self.reply = 'Asked the owner (q9).\n\nNIGHTLANE: DONE'
        self.done()
        self.assertEqual(self.finished, ['model reported DONE'])
        block, owner = self.owner_lines()
        self.assertIn('q9: Which price per seat?', owner)
        self.assertNotIn('never asked', block)

    def test_a_second_done_after_an_ask_already_answered_does_not_quote_the_mention(self):
        self.assert_pushed_once()
        self.st['questions'] = [{'id': 'q9', 'question': 'Which price per seat?', 'options': [], 'recommended': None,
                                 'since': '2026-12-14T19:00:00', 'answered': '2026-12-14T19:05:00', 'answer': '9'}]
        self.reply = 'The owner answered; price set to 9.\n\nNIGHTLANE: DONE'
        self.done()
        self.assertEqual(self.finished, ['model reported DONE'])
        self.assertNotIn('never asked', handoff.block('lane', self.st))

    def test_a_long_mention_is_cut_to_about_160_characters(self):
        self.reply = 'Owner questions: ' + 'which price tier and which label wording, ' * 10 + '\n\nNIGHTLANE: DONE'
        self.done()
        self.done()
        self.assertEqual(self.finished, ['model reported DONE'])
        _, owner = self.owner_lines()
        self.assertIn('Owner questions: which price tier', owner)
        prefix = 'never asked (no `nightlane ask`, no **Ask:**): "'
        self.assertIn(prefix, owner)
        quoted = owner.split(prefix, 1)[1].split('"', 1)[0]  # the mention itself, between the fixed prefix and its quote
        self.assertTrue(quoted.startswith('Owner questions: which price tier'), quoted)
        self.assertLessEqual(len(quoted), handoff.MENTION_MAX, quoted)
        self.assertGreater(len(quoted), handoff.MENTION_MAX - 45, quoted)  # cut near the limit, not dropped short
        self.assertTrue(quoted.endswith('…'), quoted)


class NoFalseHits(Lane):
    def test_questions_for_the_owner_none_finishes_first_time(self):
        self.reply = 'All units ticked.\n\n- Questions for the owner: none\n\nNIGHTLANE: DONE'
        self.assert_finishes_first_time()
        self.assertIn('- Questions for the owner: none', handoff.block('lane', self.st))

    def test_no_owner_questions_finishes_first_time(self):
        for text in ('There are no owner questions.', 'Zero owner questions left.', 'Owner questions: none.'):
            with self.subTest(text=text):
                self.finished.clear()
                self.st.update(status='running', cycle=4)
                self.st.pop('finished_reason', None)
                self.reply = f'All units ticked.\n\n{text}\n\nNIGHTLANE: DONE'
                self.assert_finishes_first_time()

    def test_an_owner_question_that_was_asked_and_is_open_finishes_first_time(self):
        self.st['questions'] = [{'id': 'q7', 'question': 'Price per seat?', 'options': ['9', '12'],
                                 'recommended': 1, 'since': '2026-12-14T17:00:00'}]
        self.reply = 'All units ticked.\n\nOne owner question open: q7 (price per seat).\n\nNIGHTLANE: DONE'
        self.assert_finishes_first_time()
        block, owner = self.owner_lines()
        self.assertIn('q7: Price per seat?', owner)
        self.assertNotIn('never asked', block)

    def test_an_owner_question_that_was_asked_and_answered_finishes_first_time(self):
        self.st['questions'] = [{'id': 'q7', 'question': 'Price per seat?', 'options': [], 'recommended': None,
                                 'since': '2026-12-14T17:00:00', 'answered': '2026-12-14T17:30:00', 'answer': '9'}]
        self.reply = 'All units ticked.\n\nThe owner question q7 (price) was answered: 9.\n\nNIGHTLANE: DONE'
        self.assert_finishes_first_time()
        self.assertIn('- Questions for the owner: none', handoff.block('lane', self.st))

    def test_a_reply_with_no_mention_finishes_first_time(self):
        self.reply = 'All units ticked, Verify-all passed.\n\nNIGHTLANE: DONE'
        self.assert_finishes_first_time()
        self.assertIn('- Questions for the owner: none', handoff.block('lane', self.st))

    def test_owner_questions_none_in_the_newest_progress_block_settles_a_reworded_mention(self):
        self.assert_pushed_once()
        _w(self.progress, PROGRESS + '\n## cycle 5\nOwner questions: none (the defaults stand).\n')
        self.reply = 'Done. The owner questions above were only defaults, all in place.\n\nNIGHTLANE: DONE'
        self.done()
        self.assertEqual(self.finished, ['model reported DONE'])
        self.assertIn('- Questions for the owner: none', handoff.block('lane', self.st))


class NoneOnlyWhenNothingElse(Lane):
    """Review R2: "none" settles a line or block only when it names no other owner question."""

    def test_a_line_saying_none_and_naming_questions_still_gets_a_push(self):
        self.reply = ('All units ticked.\n\nNo owner questions from the review; the owner inbox above has two '
                      '(price, label).\n\nNIGHTLANE: DONE')
        self.assert_pushed_once()

    def test_a_newest_block_saying_none_and_holding_an_owner_inbox_still_gets_a_push(self):
        self.reply = 'All units ticked, Verify-all passed.\n\nNIGHTLANE: DONE'
        _w(self.progress, PROGRESS + '\n### Owner inbox\n| 1 | Price per seat? | 9 |\n'
                                     '\nQuestions for the owner: none from the code review.\n')
        self.assert_pushed_once()
        self.done()
        _, owner = self.owner_lines()
        self.assertIn('Owner inbox / 1 | Price per seat? | 9', owner)
        self.assertIn('never asked', owner)


class NoneWithDashes(Lane):
    """Review R11: "none" after a dash, a bold phrase or in brackets settles it as ":" does."""
    NONES = ('Owner questions \u2014 none', 'Owner questions - none.', 'Owner questions \u2013 none (defaults stand).',
             '**Owner questions** \u2014 none', '**Owner questions:** none', '**Owner questions**: none',
             'Questions for the owner \u2014 none', 'Owner questions (none).', 'Owner inbox \u2014 nothing')

    def test_live_reads_each_dash_form_as_none(self):
        for text in self.NONES:
            with self.subTest(text=text):
                self.assertFalse(handoff._live(text))
        self.assertTrue(handoff._live('Owner questions \u2014 two (price, label)'))

    def test_a_dash_none_finishes_first_time_and_the_handoff_says_none(self):
        for text in self.NONES:
            with self.subTest(text=text):
                self.finished.clear()
                self.st.update(status='running', cycle=4)
                self.st.pop('finished_reason', None)
                self.reply = f'All units ticked.\n\n{text}\n\nNIGHTLANE: DONE'
                self.assert_finishes_first_time()
                self.assertIn('- Questions for the owner: none', handoff.block('lane', self.st))


class NewestCycleSections(Lane):
    """Review R10: the newest progress block is the last `## ` cycle with all its `###` sections."""

    def test_an_owner_inbox_section_above_an_evidence_section_gets_a_push(self):
        self.reply = 'All units ticked, Verify-all passed.\n\nNIGHTLANE: DONE'
        _w(self.progress, PROGRESS + '\n## cycle 14 — 2026-12-14\nU5 done.\n\n### Owner inbox\n'
                                     '| 1 | Price per seat? | 9 |\n| 2 | Menu label? | "Plans" |\n\n'
                                     '### Evidence\nVerify-all: passed\n')
        self.assert_pushed_once()
        self.done()
        _, owner = self.owner_lines()
        self.assertIn('Owner inbox / 1 | Price per seat? | 9', owner)
        self.assertIn('never asked', owner)

    def test_an_owner_inbox_section_of_an_older_cycle_still_does_not_count(self):
        self.reply = 'All units ticked, Verify-all passed.\n\nNIGHTLANE: DONE'
        _w(self.progress, PROGRESS + '\n### Owner inbox\n| 1 | Price per seat? | 9 |\n\n'
                                     '## cycle 5 — 2026-12-15\nU6 done.\n\n### Evidence\nVerify-all: passed\n')
        self.assert_finishes_first_time()


class AskedByText(Lane):
    """Review R3: a line that names an asked question by its words, not its id, counts as asked."""

    def setUp(self):
        super().setUp()
        self.st['questions'] = [{'id': 'q7', 'question': 'Which price per seat should the starter plan use?',
                                 'options': [], 'recommended': None, 'since': '2026-12-14T17:00:00',
                                 'answered': '2026-12-14T17:30:00', 'answer': '9'}]

    def test_an_answered_question_named_by_its_words_finishes_first_time(self):
        for text in ('The owner question about price was answered.',
                     'Owner question (which price per seat should the starter plan use?) answered: 9.'):
            with self.subTest(text=text):
                self.finished.clear()
                self.st.update(status='running', cycle=4)
                self.st.pop('finished_reason', None)
                self.reply = f'All units ticked.\n\n{text}\n\nNIGHTLANE: DONE'
                self.assert_finishes_first_time()
        self.assertIn('- Questions for the owner: none', handoff.block('lane', self.st))

    def test_a_line_naming_more_than_the_asked_question_still_gets_a_push(self):
        self.reply = 'All units ticked.\n\nTwo owner questions above (price, menu label).\n\nNIGHTLANE: DONE'
        self.assert_pushed_once()


class Headless(Lane):
    def test_hold_done_reads_the_reply_it_is_given(self):
        """The headless runner has no tab transcript: it hands hold_done the reply text itself."""
        from nightlane import review
        self.reply = None  # core.last_reply finds nothing
        self.assertEqual(review.hold_done(self.st, 'lane', 'DONE', reply=REPLY), 'CONTINUE')
        self.assertIn(MENTION, review.owner_note(self.st))
        self.assertEqual(review.hold_done(self.st, 'lane', 'DONE', reply=REPLY), 'DONE')
        self.assertEqual(review.owner_note(self.st), '')  # shown for one cycle only
        self.assertEqual(review.hold_done(dict(self.st, owner_push=None), 'lane', 'DONE', reply='All done.'), 'DONE')


class ReviewOn(Lane):
    """Review R9: with the review on (the default) the agent's DONE schedules a fresh review cycle, and the DONE that
    ends the lane is the reviewer's "REVIEW: CLEAN" reply. The agent's own reply must still be the one checked."""
    CLEAN = 'REVIEW: CLEAN\n\nNIGHTLANE: DONE'

    def setUp(self):
        super().setUp()
        self.st.pop('no_review')
        for p in (mock.patch.dict(os.environ, {'NIGHTLANE_LANE_REVIEW': 'on'}),
                  mock.patch.object(core, 'head_sha', return_value='a' * 40)):
            p.start()
            self.addCleanup(p.stop)

    def review_round(self):
        """The agent says DONE → a review is scheduled; the reviewer's clean answer ends that cycle, as core does."""
        from nightlane import review
        core.end_cycle(self.st, 'lane', 'DONE', 1)
        self.assertTrue(self.st.get('review_pending'), self.events)
        self.st.pop('review_pending')
        agent_reply, self.reply = self.reply, self.CLEAN  # the reviewer's reply is now the tab's last reply
        core.end_cycle(self.st, 'lane', review.record(self.st, 'lane', self.CLEAN), 1)
        self.reply = agent_reply

    def test_the_agents_done_reply_is_checked_after_a_clean_review(self):
        self.review_round()
        self.assertEqual(self.finished, [], 'the reviewer\'s clean DONE hid the agent\'s unasked owner questions')
        self.assertTrue(any('owner question' in d.casefold() for k, d in self.events if k == 'rules'), self.events)
        self.assertIn(MENTION, core.resume_prompt(self.st))
        self.st['cycle'] += 1
        self.done()  # the agent says DONE again, still without asking
        self.assertEqual(self.finished, ['model reported DONE'])
        _, owner = self.owner_lines()
        self.assertIn(MENTION, owner)
        self.assertIn('never asked', owner)

    def test_a_clean_agent_reply_still_finishes_after_the_review(self):
        self.reply = 'All units ticked, Verify-all passed.\n\nNIGHTLANE: DONE'
        self.review_round()
        self.assertEqual(self.finished, ['model reported DONE'])

    def test_a_later_work_cycle_reads_its_own_reply_not_the_saved_one(self):
        """The saved reply stands in only for the review cycle it was kept for."""
        from nightlane import review
        core.end_cycle(self.st, 'lane', 'DONE', 1)  # the agent's DONE names owner questions; the review is scheduled
        self.st.pop('review_pending')
        self.st['cycle'] += 1  # a nudge took the review cycle instead: a work cycle with its own clean reply
        self.reply = 'All units ticked, Verify-all passed.\n\nNIGHTLANE: DONE'
        self.assertEqual(review.owner_push(self.st, 'lane'), 'DONE')


if __name__ == '__main__':
    unittest.main()
