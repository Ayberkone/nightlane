"""The reference page for the review says what the lane does after an answer in no format — it asks once
more, then works the plan's Review unit itself; it never says the lane just ends after such an answer."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os, re, unittest  # noqa: E401
import _changelog  # noqa: E402  reads Unreleased before a release cut, the sections after it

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


def page(*parts):
    with open(os.path.join(ROOT, *parts), encoding='utf-8') as f:
        return f.read()


class EveryFindingDoc(unittest.TestCase):
    """The docs say what the code does since 17 Dec: a nit is a unit to fix, not a note for the report."""

    def test_the_review_paragraph_says_a_nit_becomes_a_unit(self):
        p = review_paragraph()
        self.assertNotIn('nits are recorded for the report', p)
        self.assertIn('`Review nit: …`', p)
        self.assertIn('`Review finding: …`', p)
        self.assertIn('a round with only nits is not clean', p)
        self.assertIn('a finding from round 2, a nit too', p)

    def test_the_titles_in_the_docs_are_the_ones_the_code_writes(self):
        from nightlane import review
        src = page('nightlane', 'review.py')
        self.assertIn('Review nit:', src)
        self.assertIn('Review finding:', src)
        self.assertIn('every finding is fixed before the', src)
        self.assertEqual(review.MAX_ROUNDS, 2)

    def test_the_config_row_says_every_finding(self):
        row = [l for l in page('docs', 'reference', 'configuration.md').splitlines()
               if l.startswith('| `NIGHTLANE_LANE_REVIEW` ')]
        self.assertEqual(len(row), 1)
        self.assertNotIn('must-fix findings become', row[0])
        self.assertIn('every finding, a nit too, becomes an `R<n>` unit', row[0])

    def test_the_hand_off_paragraph_says_own_commits(self):
        para = [x for x in page('docs', 'reference', 'cli.md').split('\n\n')
                if x.startswith('When a lane finishes (for any reason except')]
        self.assertEqual(len(para), 1)
        self.assertIn("the lane's own commits", para[0])
        self.assertIn('without merge commits', para[0])
        self.assertIn('the review findings still open (nits too)', para[0])

    def test_the_tabs_guide_and_backends_say_checking(self):
        from nightlane import core
        self.assertIn('checking', core.SIDEBAR_LOOK)
        self.assertIn('· 5/8 · checking`', page('docs', 'guides', 'tabs.md'))
        self.assertIn('`checking · final check`', page('docs', 'reference', 'backends.md'))
        for short in ('ticks', 'final check', 'review round'):
            self.assertTrue(any(short in c for c in core.CHECKING), short)

    def test_the_how_it_works_row_says_every_finding(self):
        row = [l for l in page('docs', 'how-it-works.md').splitlines()
               if l.startswith('| Nobody read the code before "done" ')]
        self.assertEqual(len(row), 1)
        self.assertNotIn('Must-fix findings become', row[0])
        self.assertIn('Every finding, a nit too, becomes an `R<n>` unit', row[0])
        self.assertIn('a round with only nits is not clean', row[0])

    def test_no_public_page_says_only_must_fix_findings_become_units(self):
        found = []
        for base, dirs, files in os.walk(os.path.join(ROOT, 'docs')):
            dirs[:] = [d for d in dirs if d != 'private']
            found += [os.path.join(base, f) for f in files if f.endswith('.md')]
        found.append(os.path.join(ROOT, 'README.md'))
        self.assertGreater(len(found), 5)
        for path in found:
            with open(path, encoding='utf-8') as f:
                text = f.read().lower()
            self.assertNotIn('must-fix findings become', text, path)
            self.assertNotIn('nits are recorded for the report', text, path)

    def test_the_changelog_has_the_three_lines(self):
        text = page('CHANGELOG.md')  # under Unreleased before the cut, in the release's section after it
        for words in ('review finding left open, nits included', "only the lane's own commits",
                      'nightlane itself is checking a lane'):
            self.assertTrue(_changelog.has(text, words), words)


if __name__ == '__main__':
    unittest.main()
