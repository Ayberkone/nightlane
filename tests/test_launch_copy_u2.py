"""Launch copy U2: docs/launch/linkedin.md on the verify-first pitch, EN + TR in step, facts.md numbers only."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os
import re
import unittest

from test_launch_copy_u1 import MARKER, numbers, missing_numbers  # helpers only (no TestCase imported)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(ROOT, 'docs', 'launch', 'linkedin.md')
LIMIT = 1300  # characters LinkedIn shows well; the hard cap is 3000, the "see more" fold comes after ~2 lines
HYPE = ('revolution', 'game-changer', 'game changer', '10x', 'blazing', 'supercharge', 'unleash', '🚀', '🔥',
        'mind-blowing', 'devrim')


def read():
    with open(PATH, encoding='utf-8') as f:
        return f.read()


def post(text, heading):
    """The post body under `## <heading>`: up to the next `---` rule or `##` heading."""
    part = text.split('## ' + heading + '\n', 1)[1]
    return re.split(r'(?m)^(?:---\s*$|## )', part, maxsplit=1)[0].strip()


class LinkedIn(unittest.TestCase):
    def setUp(self):
        self.text = read()
        self.en = post(self.text, 'English')
        self.tr = post(self.text, 'Türkçe')

    def test_uses_facts_md(self):
        self.assertIn(MARKER, self.text)
        self.assertEqual(missing_numbers(self.text.replace(MARKER, ''), _facts()), [])

    def test_each_post_fits(self):
        for body in (self.en, self.tr):
            self.assertLessEqual(len(body), LIMIT)
            self.assertGreater(len(body), 400)

    def test_strong_first_two_lines(self):
        for body in (self.en, self.tr):
            first = body.splitlines()[:2]
            self.assertEqual(len(first), 2)
            for line in first:
                self.assertTrue(line.strip(), body[:80])
                self.assertLessEqual(len(line), 110, line)  # whole line visible before "see more"
            # the hook is the catch itself: a claimed number and what git proved
            self.assertTrue(numbers(' '.join(first)), first)

    def test_one_concrete_catch(self):
        en = self.en.lower()
        self.assertIn('2 of 2', en)
        self.assertIn('empty commit', en)
        self.assertIn('2 görevin 2', self.tr)
        self.assertIn('boş bir commit', self.tr.lower())

    def test_verify_first_then_the_runner(self):
        for body, runner in ((self.en, 'overnight'), (self.tr, 'gece')):
            self.assertIn('nightlane verify', body)
            self.assertIn('GitHub Action', body)
            self.assertIn('nightlane demo', body)
            self.assertLess(body.index('nightlane verify'), body.lower().index(runner))

    def test_halves_say_the_same_numbers(self):
        self.assertEqual(numbers(self.en), numbers(self.tr))

    def test_link_in_first_comment_and_gif_note(self):
        for body in (self.en, self.tr):
            self.assertNotIn('http', body)
        self.assertRegex(self.text.lower(), r'first comment')
        self.assertIn('github.com/Ayberkone/nightlane', self.text)
        self.assertIn('docs/assets/demo.gif', self.text)

    def test_plain_words(self):
        for body in (self.en, self.tr):
            low = body.lower()
            for word in HYPE:
                self.assertNotIn(word, low)
            self.assertLessEqual(body.count('!'), 1)


def _facts():
    with open(os.path.join(ROOT, 'docs', 'launch', 'facts.md'), encoding='utf-8') as f:
        return f.read()


if __name__ == '__main__':
    unittest.main()
