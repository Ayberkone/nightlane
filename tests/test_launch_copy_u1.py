"""Launch copy U1: docs/launch/facts.md is the one source of every number the posts use."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import _names  # noqa: E402
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCH = os.path.join(ROOT, 'docs', 'launch')
POSTS = ('linkedin.md', 'x-thread.md', 'show-hn.md', 'reddit-claudeai.md', 'blog-nights.md')
MARKER = '<!-- facts: docs/launch/facts.md -->'
NUM = re.compile(r'(?<![\w.])\d[\d,]*(?:\.\d+)?')


def _read(name):
    with open(os.path.join(LAUNCH, name), encoding='utf-8') as f:
        return f.read()


def numbers(text):
    """Every number in text, commas dropped and a trailing comma/dot left out ("7,119,268" -> "7119268")."""
    out = set()
    for m in NUM.findall(text):
        out.add(m.rstrip(',.').replace(',', ''))
    return out


def missing_numbers(post_text, facts_text):
    return sorted(numbers(post_text) - numbers(facts_text), key=lambda s: (len(s), s))


class NumbersHelper(unittest.TestCase):
    def test_numbers_drop_commas_and_keep_decimals(self):
        self.assertEqual(numbers('7,119,268 tokens over 105.9 hours, 3 nights.'), {'7119268', '105.9', '3'})

    def test_a_number_not_in_facts_is_reported(self):
        self.assertEqual(missing_numbers('caught 4 of 9', 'caught 4'), ['9'])


class FactsSheet(unittest.TestCase):
    def setUp(self):
        self.facts = _read('facts.md')

    def test_dated_and_says_how_it_was_made(self):
        self.assertRegex(self.facts, r'\*\*20\d\d-\d\d-\d\d\*\*')
        self.assertIn('night_stats.py', self.facts)
        self.assertIn('temp dir', self.facts)

    def test_every_stats_row_has_a_number(self):
        rows = re.findall(r'(?m)^\| ([^|]+) \| ([^|]+) \|$', self.facts.split('## Numbers from the 1-minute')[0])
        rows = [(k.strip(), v.strip()) for k, v in rows if k.strip() not in ('What', '---')]
        self.assertGreaterEqual(len(rows), 15)
        for k, v in rows:
            self.assertTrue(numbers(v), f'{k}: {v}')

    def test_lists_todays_features(self):
        for word in ('nightlane verify', 'GitHub Action', 'nightlane demo', 'nightlane ask', 'nightlane land'):
            self.assertIn(word, self.facts)

    def test_no_names_or_paths(self):
        self.assertNotIn('/Users/', self.facts)
        self.assertNotIn('/private/', self.facts)
        self.assertNotRegex(self.facts.lower(), _names.PRIVATE_RE)


class PostsUseOnlyFacts(unittest.TestCase):
    def test_every_number_in_a_checked_post_is_in_facts(self):
        facts = _read('facts.md')
        for name in POSTS:
            text = _read(name)
            if MARKER not in text:
                continue  # not rewritten on facts.md yet (U2/U3); U4 requires the marker on every post
            body = text.replace(MARKER, '')
            self.assertEqual(missing_numbers(body, facts), [], f'{name}: numbers not in facts.md')


if __name__ == '__main__':
    unittest.main()
