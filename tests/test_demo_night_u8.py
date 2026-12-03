"""fix-demo-night U8: docs/index.md and the docs/launch pitch drafts say the README's pitch (W110: checking first),
make no product claim the README doesn't make, and say the measured demo time."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAGLINE = 'checks what any agent did'
# the pitch drafts (English); linkedin.md also has a Turkish half, checked on its own
PITCH = ['docs/index.md', 'docs/launch/show-hn.md', 'docs/launch/reddit-claudeai.md', 'docs/launch/x-thread.md',
         'docs/launch/linkedin.md']
# product claims an older draft made that the README does not: a draft may say one only once the README does
CLAIMS = ['jitter', 'quarantin', 'flapper', 'LifeOS', 'exit 1', 'zero-token', 'stdlib only', 'Run coding agents overnight']
SURVIVAL = ['usage limit', 'survives the night', 'stall', 'sleep']


def read(rel):
    with open(os.path.join(ROOT, rel), encoding='utf-8') as f:
        return f.read()


def english(rel):
    text = read(rel)
    return text.split('## Türkçe')[0] if rel.endswith('linkedin.md') else text


class SamePitch(unittest.TestCase):
    def test_readme_has_the_tagline(self):
        self.assertIn(TAGLINE, read('README.md'))

    def test_every_pitch_leads_with_checking(self):
        for rel in PITCH:
            text = english(rel).lower()
            self.assertIn(TAGLINE, text, rel)
            at = text.index(TAGLINE)
            for word in SURVIVAL:
                m = re.search(r'\b' + word, text)  # word start: 'pipx install' is not a stall
                if m:
                    self.assertLess(at, m.start(), f'{rel}: "{word}" comes before the checking pitch')

    def test_every_pitch_names_verify_and_the_action(self):
        for rel in PITCH:
            text = english(rel)
            self.assertIn('nightlane verify', text, rel)
            self.assertIn('GitHub Action', text, rel)

    def test_launch_posts_tell_the_catch(self):
        # the moment that earns trust: a tick whose test fails is rejected
        for rel in PITCH[1:]:
            self.assertRegex(english(rel).lower(), r'reject', rel)

    def test_turkish_half_says_the_same(self):
        tr = read('docs/launch/linkedin.md').split('## Türkçe')[1]
        self.assertIn('nightlane verify', tr)
        self.assertIn('GitHub Action', tr)
        self.assertRegex(tr.lower(), r'reddedil|reddeder')
        self.assertLess(tr.index('nightlane verify'), tr.index('kullanım limiti'))

    def test_awesome_herdr_row_starts_with_checking(self):
        row = [ln for ln in read('docs/launch/awesome-herdr.md').splitlines() if ln.startswith('| [**')][0]
        entry = row.rstrip(' |').rsplit(' | ', 1)[1]
        self.assertTrue(entry.startswith('Checks '), entry)
        self.assertIn('nightlane verify', entry)

    def test_no_claim_the_readme_does_not_make(self):
        readme = read('README.md')
        files = sorted(os.path.join('docs', 'launch', n) for n in os.listdir(os.path.join(ROOT, 'docs', 'launch'))
                       if n.endswith('.md') and n not in ('demo-story.md', 'README.md', 'blog-nights.md'))
        for rel in files + ['docs/index.md']:
            text = read(rel)
            for claim in CLAIMS:
                if claim in text:
                    self.assertIn(claim, readme, f'{rel} says "{claim}", the README does not')

    def test_demo_time_is_the_measured_one(self):
        for rel in PITCH + ['docs/launch/awesome-herdr.md']:
            text = read(rel)
            for n in re.findall(r'\babout (\d+) s\b|\b(\d+)-second demo', text):
                self.assertEqual([x for x in n if x], ['10'], rel)


if __name__ == '__main__':
    unittest.main()
