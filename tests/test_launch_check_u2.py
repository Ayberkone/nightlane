"""launch-check U2: every link in the posts and README is in launch-check.md's U2 table (checked with curl), every
repo link points at a file and heading this repo has, and every number in the posts is on facts.md, next to the
right word."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCH = os.path.join(ROOT, 'docs', 'launch')
POSTS = ('linkedin.md', 'x-thread.md', 'show-hn.md', 'reddit-claudeai.md')
MARKER = '<!-- facts: docs/launch/facts.md -->'
URL = re.compile(r'https?://[^\s)>"`]+')
NUM = re.compile(r'(?<![\w.])\d[\d,]*(?:\.\d+)?')
BLOB = 'https://github.com/Ayberkone/nightlane/blob/main/'
RAW = 'https://raw.githubusercontent.com/Ayberkone/nightlane/main/'
# a real-use number in a post (EN or TR) -> the facts.md row it must equal
PAIRS = [
    (r'(\d[\d,.]*) (?:lanes|hat)\b', 'Lanes (one goal file each)'),
    (r'(\d[\d,.]*) (?:cycles|döngü)\b', 'Cycles (one /clear + resume each)'),
    (r'(\d[\d,.]*) (?:lane-)?(?:hours|saat)\b', 'Lane-hours of unattended run'),
    (r'(\d+) (?:times the resume|resume prompts|kez devam)', 'Stalls (resume prompt never reached the session)'),
    (r'\((\d+)(?: recovered|\'ü)', '…recovered without the owner'),
    (r'(?:slept (\d+) times|(\d+) kez uykuya)', 'Machine sleeps detected'),
]


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding='utf-8') as f:
        return f.read()


def numbers(text):
    return {m.rstrip(',.').replace(',', '') for m in NUM.findall(text)}


def missing_numbers(post, facts):
    return sorted(numbers(post) - numbers(facts))


def facts_rows():
    table = _read('docs', 'launch', 'facts.md').split('## Numbers from real use', 1)[1].split('\n## ', 1)[0]
    return {k.strip(): v.strip().replace(',', '') for k, v in re.findall(r'(?m)^\| ([^|]+) \| ([^|]+) \|$', table)}


def wrong_pairs(post, rows):
    out = []
    for pat, row in PAIRS:
        for m in re.finditer(pat, post):
            got = next(g for g in m.groups() if g).replace(',', '')
            if got != rows[row]:
                out.append(f'{m.group(0)!r} but facts.md {row} = {rows[row]}')
    return out


def u2_section():
    return _read('docs', 'launch', 'launch-check.md').split('## U2', 1)[1].split('\n## ', 1)[0]


def heading_slugs(md):
    slugs = set()
    for h in re.findall(r'(?m)^#+ (.+)$', md):
        s = re.sub(r'[^\w\- ]', '', h.strip().lower())
        slugs.add(s.replace(' ', '-'))
    return slugs


class Helpers(unittest.TestCase):
    def test_a_number_not_in_facts_is_reported(self):
        self.assertEqual(missing_numbers('80 lanes and 9 nights', '80 lanes'), ['9'])

    def test_a_number_next_to_the_wrong_word_is_reported(self):
        rows = {r: '1' for _, r in PAIRS}
        rows['Lanes (one goal file each)'] = '80'
        self.assertEqual(wrong_pairs('80 lanes, 1 cycles', rows), [])
        self.assertTrue(wrong_pairs('81 lanes', rows))
        self.assertTrue(wrong_pairs('80 hat, 2 döngü', rows))

    def test_github_slugs(self):
        self.assertIn('codex-cli---agent-codex', heading_slugs('### Codex CLI (`--agent codex`)'))
        self.assertIn('verify', heading_slugs('## Verify'))


class NumbersInThePosts(unittest.TestCase):
    def test_every_post_carries_the_facts_marker(self):
        for name in POSTS:
            self.assertIn(MARKER, _read('docs', 'launch', name), name)

    def test_every_number_is_on_facts_md(self):
        facts = _read('docs', 'launch', 'facts.md')
        for name in POSTS:
            body = _read('docs', 'launch', name).replace(MARKER, '')
            self.assertEqual(missing_numbers(body, facts), [], f'{name}: numbers not in facts.md')

    def test_each_real_use_number_matches_its_own_row(self):
        rows = facts_rows()
        for name in POSTS:
            post = _read('docs', 'launch', name)
            self.assertEqual(wrong_pairs(post, rows), [], name)
            for pat, row in PAIRS[:3]:  # lanes, cycles, hours: every post names them
                self.assertRegex(post, pat, f'{name}: no {row}')


class LinksTable(unittest.TestCase):
    def test_every_link_of_the_posts_and_readme_has_a_row(self):
        section = u2_section()
        rows = {ln.split('|')[1].strip() for ln in section.splitlines() if ln.startswith('| http')}
        for name in ('README.md',) + tuple(os.path.join('docs', 'launch', p) for p in POSTS):
            for url in URL.findall(_read(name)):
                self.assertIn(url, rows, f'{name}: {url} not checked in launch-check.md U2')

    def test_every_row_says_ok_or_fix(self):
        for ln in u2_section().splitlines():
            if ln.startswith('| http'):
                self.assertRegex(ln.rstrip(), r'\| (OK|FIX[^|]*) \|$', ln)

    def test_the_pypi_page_and_the_action_tag_were_checked(self):
        section = u2_section()
        self.assertIn('https://pypi.org/project/nightlane/', section)
        self.assertIn('Ayberkone/nightlane@v3', section)

    def test_repo_links_point_at_files_and_headings_this_repo_has(self):
        for url in URL.findall(_read('README.md')):
            for prefix in (BLOB, RAW):
                if url.startswith(prefix):
                    path, _, anchor = url[len(prefix):].partition('#')
                    self.assertTrue(os.path.isfile(os.path.join(ROOT, path)), url)
                    if anchor:
                        self.assertIn(anchor, heading_slugs(_read(path)), url)


if __name__ == '__main__':
    unittest.main()
