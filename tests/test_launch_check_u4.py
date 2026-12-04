"""launch-check U4: a skeptic's read. Every sentence of the English LinkedIn post has a row in launch-check.md's U4
table saying what shows it; the sentences nothing showed stay cut in all four posts; the four posts tell the
failures the same way; the Ask(manager) list names each code bug with a command that shows it."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCH = os.path.join(ROOT, 'docs', 'launch')
POSTS = ['linkedin.md', 'x-thread.md', 'show-hn.md', 'reddit-claudeai.md']
# said once, shown by nothing the 3.1.0 install or facts.md has (U4): they must not come back
CUT = ["don't end the night", 'geceyi bitiriyor', 'Most of what broke', 'Bozulanların çoğu', 'waits out usage limits',
       'mostly plumbing']
VERDICTS = ('shown', 'kept', 'rewritten', 'new, shown')


def _read(name):
    with open(os.path.join(LAUNCH, name), encoding='utf-8') as f:
        return f.read()


def post(text, heading):
    part = text.split('## ' + heading + '\n', 1)[1]
    return re.split(r'(?m)^(?:---\s*$|## )', part, maxsplit=1)[0].strip()


def sentences(body):
    out = []
    for line in body.splitlines():
        line = line.strip().lstrip('• ')
        if line and not line.startswith('#'):
            out += re.split(r'(?<=[.!?"])\s+(?=[A-Z0-9])', line)
    return out


def u4():
    return _read('launch-check.md').split('## U4 ', 1)[1]


class SkepticsRead(unittest.TestCase):
    def test_every_sentence_has_a_row(self):
        rows = {}
        for ln in u4().split('\n### ', 1)[0].splitlines():
            cells = [c.strip() for c in ln.strip().strip('|').split(' | ')]
            if ln.startswith('| ') and len(cells) == 3:
                rows[cells[0]] = cells
        en = post(_read('linkedin.md'), 'English')
        for s in sentences(en):
            self.assertIn(s, rows, f'no U4 row for: {s}')
            what, verdict = rows[s][1], rows[s][2]
            self.assertTrue(what, s)
            self.assertTrue(verdict.startswith(VERDICTS), (s, verdict))

    def test_cut_sentences_stay_cut(self):
        for name in POSTS:
            text = _read(name)
            for phrase in CUT:
                self.assertNotIn(phrase, text, f'{name} says "{phrase}" again (cut in U4)')

    def test_the_posts_tell_the_failures_the_same_way(self):
        for name in POSTS:
            text = _read(name)
            self.assertRegex(text, r'The failures I counted (?:were|weren)', name)
            self.assertRegex(text, r'never hit a usage limit|No usage limit hit', name)
        tr = post(_read('linkedin.md'), 'Türkçe')
        self.assertIn('Saydığım arızalar', tr)
        self.assertIn('kullanım limitine takılmadım', tr)

    def test_ask_manager_list_has_a_command_each(self):
        ask = u4().split('### Ask(manager)', 1)[1]
        items = re.split(r'(?m)^\d\. ', ask)[1:]
        self.assertGreaterEqual(len(items), 3)
        for item in items:
            self.assertIn('Shown by', item, item[:60])
            self.assertIn('Fix', item, item[:60])
        self.assertIn('git ls-remote', items[0])
        self.assertIn('nightlane verify GOAL.md', items[1])
        self.assertIn('nightlane accept', items[2])


if __name__ == '__main__':
    unittest.main()
