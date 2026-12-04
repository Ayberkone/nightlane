"""launch-check U3: linkedin.md is ready to paste (plain text, under 1,300 characters, the hook before "see more",
no link in the post, the gif named as the attachment), the Turkish half is in step, the first comment carries the
one link and the install line, and launch-check.md opens with a 5-line posting checklist."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os
import re
import unittest

from test_launch_copy_u1 import numbers  # helper only (no TestCase imported)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCH = os.path.join(ROOT, 'docs', 'launch')
URL = re.compile(r'https?://\S+')
FOLD = 210  # LinkedIn's "see more" fold comes after about this many characters (or 3 lines)


def _read(name):
    with open(os.path.join(LAUNCH, name), encoding='utf-8') as f:
        return f.read()


def post(text, heading):
    part = text.split('## ' + heading + '\n', 1)[1]
    return re.split(r'(?m)^(?:---\s*$|## )', part, maxsplit=1)[0].strip()


class ReadyToPaste(unittest.TestCase):
    def setUp(self):
        self.text = _read('linkedin.md')
        self.head = self.text.split('\n---\n', 1)[0]
        self.en = post(self.text, 'English')
        self.tr = post(self.text, 'Türkçe')

    def test_plain_text_no_markdown(self):
        for body in (self.en, self.tr):
            for mark in ('`', '**', '](', '<!--'):
                self.assertNotIn(mark, body)
            self.assertIsNone(URL.search(body))

    def test_length_and_hook_before_the_fold(self):
        for body in (self.en, self.tr):
            self.assertLess(len(body), 1300)
            hook = body.split('\n\n', 1)[0]
            self.assertLessEqual(len(hook), FOLD, hook)
            self.assertLessEqual(len(hook.splitlines()), 2)
            self.assertTrue(numbers(hook))

    def test_turkish_in_step(self):
        self.assertEqual(numbers(self.en), numbers(self.tr))
        self.assertEqual(self.en.count('•'), self.tr.count('•'))
        self.assertEqual(len(self.en.split('\n\n')), len(self.tr.split('\n\n')))
        self.assertEqual(len(re.findall(r'#\w+', self.en)), len(re.findall(r'#\w+', self.tr)))
        self.assertIn('#ClaudeCode', self.tr)

    def test_gif_attachment_and_evening(self):
        self.assertIn('attach `docs/assets/demo.gif`', self.head)
        self.assertTrue(os.path.exists(os.path.join(ROOT, 'docs', 'assets', 'demo.gif')))
        self.assertIn('Post in the evening', self.head)
        self.assertNotIn('morning', self.head)

    def test_first_comment_has_the_one_link_and_the_install_line(self):
        comment = self.head.split('**First comment', 1)[1]
        quoted = [ln[2:] for ln in comment.splitlines() if ln.startswith('> ')]
        self.assertEqual(URL.findall('\n'.join(quoted)), ['https://github.com/Ayberkone/nightlane'])
        self.assertTrue(any('pipx install nightlane && nightlane demo' in ln for ln in quoted))
        for ln in quoted:
            self.assertNotIn('`', ln)  # pasted into a comment as plain text


class PostingChecklist(unittest.TestCase):
    def test_five_lines_at_the_top(self):
        text = _read('launch-check.md')
        first = re.search(r'(?m)^## .*$', text).group(0)
        self.assertIn('Posting checklist', first)
        section = text.split(first, 1)[1].split('\n## ', 1)[0]
        items = re.findall(r'(?m)^\d\. .+$', section)
        self.assertEqual(len(items), 5)
        joined = '\n'.join(items)
        for must in ('v3', 'night_stats.py', 'docs/assets/demo.gif', 'linkedin.md', 'first comment'):
            self.assertIn(must, joined)


if __name__ == '__main__':
    unittest.main()
