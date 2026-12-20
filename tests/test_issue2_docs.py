"""The docs say what GitHub issue #2 changed: a DONE over owner questions never asked is held once (cli.md's review
paragraph, how-it-works' failure table), and land's fast-forward only needs no uncommitted changes in the files the
merge touches, with the hand-off file's appends set aside (how-it-works' land steps)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os, unittest  # noqa: E401

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding='utf-8') as f:
        return f.read()


def line(text, start):
    for ln in text.splitlines():
        if ln.startswith(start):
            return ln
    raise AssertionError(f'no line starting {start!r}')


class HowItWorks(unittest.TestCase):
    def setUp(self):
        self.t = read('docs', 'how-it-works.md')

    def test_review_row_says_an_unasked_owner_question_holds_done_once(self):
        row = line(self.t, '| Nobody read the code before "done" |')
        self.assertIn('owner questions that were never asked is held once', row)
        self.assertIn('never `none`', row)

    def test_decision_row_names_prose_questions(self):
        row = line(self.t, '| It needs a decision from you |')
        self.assertIn('one push to ask them', row)

    def test_land_step_names_the_hand_off_exception(self):
        step = line(self.t, "4. **It runs the goal's `Verify-all:`**")
        self.assertNotIn('(if that checkout has no uncommitted changes)', step)
        self.assertIn('no uncommitted changes in files the merge touches', step)
        self.assertIn("hand-off file are set aside and appended again", step)


class CliReference(unittest.TestCase):
    def test_review_paragraph_lists_the_owner_push(self):
        para = next(p for p in read('docs', 'reference', 'cli.md').split('\n\n')
                    if p.startswith('When every unit is ticked, one review runs'))
        self.assertIn('is held once per lane', para)
        self.assertIn('`Owner questions: none`', para)
        self.assertIn('the next DONE ends the lane `model reported DONE`', para)


class Changelog(unittest.TestCase):
    def test_it_does_not_say_the_same_mentions_are_needed(self):
        # R1: any second DONE goes through, however it is worded
        t = read('CHANGELOG.md')
        self.assertNotIn('second DONE over the same mentions', t)
        self.assertIn('The next DONE goes through, however it is worded', t)

    def test_the_code_pushes_once(self):
        from nightlane import review
        st = {'owner_push': {'said': ['an old mention']}}
        import unittest.mock as mock
        with mock.patch('nightlane.handoff.unasked_mentions', return_value=['a reworded mention']):
            self.assertEqual(review.owner_push(st, None, reply='x'), 'DONE')


if __name__ == '__main__':
    unittest.main()
