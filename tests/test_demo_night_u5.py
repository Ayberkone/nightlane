"""fix-demo-night U5: the README excerpt is a real `nightlane demo --fast --no-open` night, and the time is the same
everywhere.

- the ```text block in README's "Watch a night" section is lines of a real three-lane night (shas, time, token
  counts, the temp folder name and lane ids aside): the rules-gate catch, the morning headline, Land it, status;
- the night's length, measured with the default pace (10 s on the dev machine, three runs), is "about 10 s" in
  `nightlane help`, `nightlane demo --help`, the README heading and docs/launch; the single-lane demo (13-14 s
  measured) is "about 14 s" wherever it is named; "about 12 s" is gone."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import glob, io, os, re, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import cli as apcli, demo  # noqa: E402

README = os.path.join(ROOT, 'README.md')
NIGHT = 'about 10 s'
ONE_LANE = 'about 14 s'

_night = {}


def night_output():
    """One real `demo --fast --no-open` night (three lanes), run once per test process."""
    if 'out' not in _night:
        tmp = os.path.realpath(tempfile.mkdtemp())
        try:
            out = io.StringIO()
            _night['rc'] = demo.run(os.path.join(tmp, 'nightlane-demo-n5'), out=out, pace=0, keep=False, lanes=3)
            _night['out'] = out.getvalue()
        finally:
            shutil.rmtree(tmp, True)
    return _night['rc'], _night['out']


def readme():
    with open(README, encoding='utf-8') as f:
        return f.read()


def section():
    return readme().split('## 2. ', 1)[1].split('\n## ', 1)[0]


def excerpt():
    m = re.search(r'```text\n(.*?)\n```', section(), re.S)
    return m.group(1) if m else ''


def norm(text):
    """What changes run to run: shas, lane ids, the report's date/time, token counts, the temp folder name."""
    text = re.sub(r'nightlane-demo-[A-Za-z0-9_]+', 'nightlane-demo-<dir>', text)
    text = re.sub(r'\b[0-9a-f]{6,7}\b', '<sha>', text)
    text = re.sub(r'· [A-Z][a-z]{2} \d{1,2} \d\d:\d\d ·', '· <time> ·', text)
    text = re.sub(r'\b\d+k tokens\b', '<n>k tokens', text)
    text = re.sub(r'\b\d+ min ago\b', '<n> min ago', text)
    return text


class ReadmeExcerptIsTheNight(unittest.TestCase):
    def test_night_runs(self):
        rc, out = night_output()
        self.assertEqual(rc, 0, out)

    def test_every_excerpt_line_is_in_the_real_night(self):
        ex = excerpt()
        self.assertGreaterEqual(len(ex.splitlines()), 10, ex)
        got = norm(night_output()[1]).splitlines()
        missing = [ln for ln in norm(ex).splitlines() if ln.strip() and ln not in got]
        self.assertEqual(missing, [], 'README demo excerpt drifted from `nightlane demo --fast --no-open` — '
                         'regenerate it:\n' + night_output()[1])

    def test_excerpt_tells_the_story(self):
        ex = excerpt()
        self.assertIn('3 lanes, 1 needs you: NIGHTLANE-docs-tests.md · 7 of 8 units VERIFIED by git · 2 ready to land',
                      ex)
        self.assertIn("rejected by nightlane — verify: U2's verify command fails", ex)
        self.assertIn('rules: U2 rejected — verify', ex)
        self.assertIn('Land it: nightlane land fix-rounding', ex)
        self.assertIn('needs you: U3: publish to PyPI as tinyshop or tinyshop-demo?', ex)

    def test_excerpt_names_no_machine_path(self):
        ex = excerpt()
        self.assertNotRegex(ex, r'/(private|var|tmp|Users|home)/')
        self.assertNotIn('nightlane-demo-', ex)

    def test_text_around_the_excerpt_says_three_lanes(self):
        sec = section()
        self.assertIn('three lanes', sec)
        self.assertIn('--lanes 1', sec)


class OneTimeEverywhere(unittest.TestCase):
    def help_all(self):
        out = io.StringIO()
        with mock.patch('sys.stdout', out):
            apcli.main(['help', 'all'])
        return out.getvalue()

    def demo_help(self):
        out = io.StringIO()
        with mock.patch('sys.stdout', out), self.assertRaises(SystemExit):
            demo.cli(['--help'])
        return ' '.join(out.getvalue().split())

    def test_help(self):
        text = self.help_all()
        self.assertIn(NIGHT, text)
        self.assertNotIn('about 12 s', text)

    def test_demo_help(self):
        text = self.demo_help()
        self.assertIn(NIGHT, text)
        self.assertIn(ONE_LANE, text)
        self.assertNotIn('about 12 s', text)

    def test_readme(self):
        text = readme()
        self.assertIn(f'## 2. Watch a night of three lanes in {NIGHT} (no API key)', text)
        self.assertNotIn('about 12 s', text)
        self.assertNotRegex(section(), r'\b(30|5) s\b|seconds')

    def test_launch_docs(self):
        files = glob.glob(os.path.join(ROOT, 'docs', 'launch', '*.md')) + [os.path.join(ROOT, 'docs', 'index.md')]
        said = {}
        for path in files:
            with open(path, encoding='utf-8') as f:
                text = f.read()
            self.assertNotIn('about 12 s', text, path)
            self.assertNotRegex(text, r'[Tt]ry it in \d+ seconds', path)
            self.assertNotRegex(text, r'\b30-second demo\b', path)
            if NIGHT in text:
                said[os.path.basename(path)] = True
        self.assertIn('reddit-claudeai.md', said)
        self.assertIn('linkedin.md', said)

    def test_demo_module_doc(self):
        self.assertNotIn('about 12 s', demo.__doc__)
        self.assertIn(ONE_LANE, demo.__doc__)


if __name__ == '__main__':
    unittest.main()
