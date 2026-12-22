"""The README as a stranger reads it, and the CHANGELOG's Unreleased section as a user reads it.

The first screen (README up to its first `## `) says what nightlane is, who it is for and the 1-minute try, with
checking first (`nightlane verify`, the GitHub Action) and the overnight runner second; it defines unit, tick and lane
before the reader needs them, and keeps the deeper jargon (Verify-all, supervisor, …) for later sections.
"""
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import _changelog  # noqa: E402

# words a newcomer cannot parse on the first screen; each is explained further down (Words, How it works)
JARGON = ('Verify-all', 'supervisor', 'rules gate', 'manager', 'cmux', 'herdr', 'PROGRESS', 'headless')


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding='utf-8') as f:
        return f.read()


def first_screen():
    return read('README.md').split('\n## ', 1)[0]


def prose(text):
    """The text outside fenced code blocks (sample output may say what it likes)."""
    return re.sub(r'```.*?```', '', text, flags=re.S)


def unreleased():
    return _changelog.newest(read('CHANGELOG.md'))


class FirstScreen(unittest.TestCase):
    def test_says_who_it_is_for(self):
        self.assertRegex(prose(first_screen()), r'(?i)\bfor developers who\b')

    def test_defines_unit_tick_and_lane(self):
        top = prose(first_screen())
        for word in ('**unit**', '**ticks**', '**lane**'):
            self.assertIn(word, top, word)

    def test_checking_comes_before_the_overnight_runner(self):
        top = first_screen()
        verify = top.find('nightlane verify ')
        action = top.find('docs/reference/github-action.md')
        runner = top.find('nightlane "')
        self.assertTrue(min(verify, action, runner) >= 0, (verify, action, runner))
        self.assertLess(verify, runner)
        self.assertLess(action, runner)

    def test_the_one_minute_try_needs_no_api_key(self):
        block = re.findall(r'```sh\n(.*?)```', first_screen(), re.S)[0]
        self.assertIn('pipx install nightlane', block)
        self.assertIn('nightlane demo', block)
        self.assertIn('nightlane verify', block)
        self.assertNotIn('nightlane "', block)

    def test_no_deep_jargon_in_the_first_screen_prose(self):
        top = prose(first_screen())
        self.assertEqual([w for w in JARGON if w in top], [])


class Words(unittest.TestCase):
    def test_tick_is_in_the_words_list(self):
        words = read('README.md').split('\n## Words\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('**ticks**', words)


class Changelog(unittest.TestCase):
    def test_unreleased_is_public_safe(self):
        text = unreleased()
        # client names are checked over the whole CHANGELOG by test_release_version.Changelog.test_public_safe
        self.assertNotRegex(text, r'/Users/|/home/\w|docs/private')

    def test_unreleased_names_no_commits(self):
        # a squashed public history would orphan them
        self.assertNotRegex(unreleased(), r'\b[0-9a-f]{7,40}\b')


if __name__ == '__main__':
    unittest.main()
