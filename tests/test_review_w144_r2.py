"""W144 R2: the reference page for the review says what the lane does after an answer in no format — it asks once
more, then works the plan's Review unit itself; it never says the lane just ends after such an answer."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os, re, unittest  # noqa: E401

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))


def review_paragraph():
    with open(os.path.join(ROOT, 'docs', 'reference', 'cli.md'), encoding='utf-8') as f:
        for para in f.read().split('\n\n'):
            if para.startswith('When every unit is ticked, one review runs'):
                return para
    raise AssertionError('review paragraph not found in docs/reference/cli.md')


class ReviewDoc(unittest.TestCase):
    def setUp(self):
        self.p = review_paragraph()

    def test_no_format_answer_is_not_said_to_end_the_lane(self):
        self.assertNotIn('or an answer in no format, are recorded as open', self.p)
        for sentence in re.split(r'(?<=[.:])\s+', self.p):
            if 'no format' in sentence:
                self.assertNotIn('the lane ends', sentence, sentence)

    def test_it_says_what_happens_instead(self):
        self.assertIn('asked once more with a one-line reminder of the format', self.p)
        self.assertIn("works the plan's `Review: …` unit itself as a normal unit", self.p)
        self.assertIn('only finish DONE once every unit is ticked', self.p)

    def test_a_review_unit_with_its_own_check_is_worked(self):
        self.assertIn('a check of its own', self.p)
        self.assertIn('worked and ticked by the lane like any other unit', self.p)

    def test_the_wording_matches_the_code(self):
        from nightlane import review
        self.assertEqual(review.MAX_ROUNDS, 2)  # "that is round 2"
        self.assertTrue(review.REMINDER.strip())  # the one-line reminder exists


if __name__ == '__main__':
    unittest.main()
