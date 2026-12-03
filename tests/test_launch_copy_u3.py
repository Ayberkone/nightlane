"""Launch copy U3: x-thread, show-hn, reddit-claudeai and blog-nights on the verify-first pitch, facts.md numbers,
each platform's norms (X posts <= 280 chars, HN title <= 80 chars and no marketing tone)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import _names  # noqa: E402
import os
import re
import unittest

from test_launch_copy_u1 import MARKER, numbers, missing_numbers  # helpers only (no TestCase imported)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCH = os.path.join(ROOT, 'docs', 'launch')
FILES = ('x-thread.md', 'show-hn.md', 'reddit-claudeai.md', 'blog-nights.md')
HYPE = ('revolution', 'game-changer', 'game changer', '10x', 'blazing', 'supercharge', 'unleash', '🚀', '🔥',
        'mind-blowing', 'insanely', 'magic')
# the real-use numbers every post should carry the same way (facts.md)
CORE = ('80', '458', '105.9', '38', '23', '26')


def read(name):
    with open(os.path.join(LAUNCH, name), encoding='utf-8') as f:
        return f.read()


def tweets():
    body = read('x-thread.md').split('## Posts\n', 1)[1]
    return [p.strip() for p in re.split(r'(?m)^---\s*$', body) if p.strip()]


def hn_title():
    return re.search(r'(?m)^> (Show HN: .+)$', read('show-hn.md')).group(1)


class AllFour(unittest.TestCase):
    def test_marker_and_numbers_from_facts(self):
        facts = read('facts.md')
        for name in FILES:
            text = read(name)
            self.assertIn(MARKER, text, name)
            self.assertEqual(missing_numbers(text.replace(MARKER, ''), facts), [], name)

    def test_real_numbers_and_the_catch(self):
        for name in FILES:
            text = read(name)
            got = numbers(text)
            for n in CORE:
                self.assertIn(n, got, f'{name} lacks {n}')
            low = text.lower()
            self.assertIn('empty commit', low, name)
            self.assertIn('nightlane verify', text, name)
            self.assertIn('GitHub Action', text, name)

    def test_verify_before_the_runner(self):
        for name in ('x-thread.md', 'show-hn.md', 'reddit-claudeai.md'):
            text = read(name)
            self.assertLess(text.index('nightlane verify'), text.lower().index('overnight' if name != 'show-hn.md'
                                                                                else 'runner'), name)

    def test_plain_words_and_draft_note(self):
        for name in FILES:
            text = read(name)
            low = text.lower()
            for word in HYPE:
                self.assertNotIn(word, low, name)
            self.assertRegex(low, r'nothing posted', name)
            self.assertNotIn('/Users/', text)
            self.assertNotRegex(low, _names.PRIVATE_RE)


class XThread(unittest.TestCase):
    def test_each_post_fits(self):
        posts = tweets()
        self.assertGreaterEqual(len(posts), 4)
        for p in posts:
            self.assertLessEqual(len(p), 280, p)

    def test_first_post_is_the_catch(self):
        first = tweets()[0]
        self.assertIn('2 of 2', first)
        self.assertIn('empty commit', first)
        self.assertIn('checks what any agent did', first)
        self.assertIn('demo.gif', first)

    def test_link_only_in_the_last_post(self):
        posts = tweets()
        for p in posts[:-1]:
            self.assertNotIn('http', p)
        self.assertIn('github.com/Ayberkone/nightlane', posts[-1])


class ShowHN(unittest.TestCase):
    def test_title(self):
        t = hn_title()
        self.assertLessEqual(len(t), 80, t)
        self.assertNotIn('!', t)
        self.assertNotRegex(t.lower(), r'\b(best|easy|powerful|ultimate|revolution)')

    def test_says_the_clean_number_honestly(self):
        text = read('show-hn.md')
        self.assertIn('352', text)
        self.assertIn('not that agents never over-claim', text)


class Reddit(unittest.TestCase):
    def test_title_tells_the_catch(self):
        title = re.search(r'(?m)^\*\*Title:\*\* (.+)$', read('reddit-claudeai.md')).group(1)
        self.assertLessEqual(len(title), 300)
        self.assertIn('2 of 2', title)
        self.assertIn('empty commit', title)


class Blog(unittest.TestCase):
    def test_table_is_the_facts_table(self):
        facts = read('facts.md')
        rows = re.findall(r'(?m)^\| .+ \| .+ \|$', read('blog-nights.md'))
        self.assertGreaterEqual(len(rows), 15)
        for row in rows:
            self.assertIn(row, facts)


if __name__ == '__main__':
    unittest.main()
