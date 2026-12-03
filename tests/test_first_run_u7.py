"""fix-first-run U7: the demo tells the README's story and its advice works.

- the README's demo excerpt is a real `nightlane demo --fast --no-open` report (shas, time, token count aside), so the
  two never drift again (fix-demo-night U5: the excerpt is the three-lane night now, see test_demo_night_u5);
- "Land it" is offered only for a lane that is ready to merge (never for a blocked / partial one);
- the commands the demo prints name absolute (or `~/…`) paths, so they work from any folder;
- the length is the measured one in the help, README heading and demo text (U5: "about 10 s" for the night);
- the demo removes its temp folder on exit unless `--keep` (or `--dir`), and says where it was when kept."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, re, shlex, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import cli as apcli, demo, report  # noqa: E402
import test_demo_night_u5  # noqa: E402  the shared real night run

README = os.path.join(ROOT, 'README.md')


def readme():
    with open(README, encoding='utf-8') as f:
        return f.read()


def readme_excerpt():
    """The ```text block of README's "Watch a night" section."""
    sec = readme().split('## 2. ', 1)[1].split('\n## ', 1)[0]
    m = re.search(r'```text\n(.*?)\n```', sec, re.S)
    return m.group(1) if m else ''


def norm(text):
    """What changes run to run: shas, the report's date/time, the token count, the temp folder name."""
    text = re.sub(r'\b[0-9a-f]{7}\b', '<sha>', text)
    text = re.sub(r'· [A-Z][a-z]{2} \d{1,2} \d\d:\d\d ·', '· <time> ·', text)
    text = re.sub(r'\b\d+k tokens\b', '<n>k tokens', text)
    return text


class DemoStory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp())
        cls.root = os.path.join(cls.tmp, 'nightlane-demo-x1')
        out = io.StringIO()
        cls.rc = demo.run(cls.root, out=out, pace=0, keep=False)
        cls.out = out.getvalue()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def test_exit_ok(self):
        self.assertEqual(self.rc, 0, self.out)

    def test_readme_excerpt_is_the_real_report(self):
        excerpt = readme_excerpt()
        self.assertGreaterEqual(len(excerpt.splitlines()), 6, excerpt)
        rc, night = test_demo_night_u5.night_output()
        got = test_demo_night_u5.norm(night).splitlines()
        missing = [ln for ln in test_demo_night_u5.norm(excerpt).splitlines() if ln.strip() and ln not in got]
        self.assertEqual(missing, [], 'README demo excerpt drifted from `nightlane demo` — regenerate it:\n'
                         + night)

    def test_readme_tells_the_blocked_story(self):
        # U5: the README tells the night's story now: one tick rejected by the gate, then proven by git.
        excerpt = readme_excerpt()
        self.assertIn('rejected by nightlane', excerpt)
        self.assertIn('units proven by git: U1, U2', excerpt)
        self.assertNotIn('unproven: U3', excerpt)

    def test_land_is_not_offered_for_a_blocked_lane(self):
        self.assertIn('blocked by nightlane', self.out)
        self.assertNotIn('Land it', self.out)

    def test_printed_commands_name_absolute_paths(self):
        cmds = [ln.strip() for ln in self.out.splitlines()
                if re.match(r'\s*(cd |git -C |Throw it away: |Redo one unit: |try it: )', ln)]
        self.assertTrue(cmds, self.out)
        for ln in cmds:
            cmd = ln.split(': ', 1)[1] if re.match(r'[A-Z][a-z ]+: ', ln) else ln
            for word in shlex.split(cmd.replace('&&', ' ')):
                if '/' in word or word.endswith('.md'):
                    self.assertTrue(word.startswith(('/', '~/')), f'{word!r} in {ln!r}')

    def test_closing_says_the_folder_is_removed_and_how_to_keep_it(self):
        tail = self.out.partition('\nDone in ')[2]
        self.assertIn('--keep', tail)
        self.assertNotIn('Files are in:', tail)
        self.assertNotIn('try it:', tail)


class LandOnlyWhenReady(unittest.TestCase):
    def r(self, outcome):
        return {'outcome': outcome, 'outcome_args': {}, 'status': 'finished', 'try_dir': '/r',
                'verify_all': None, 'land': 'nightlane land /r/G.md', 'throw': 'git -C /r reset --hard abc1234',
                'redo': "nightlane reject /r/G.md U1 --note '<why>'"}

    def test_text(self):
        w = report.WORDS['en']
        self.assertIn('  Land it: nightlane land /r/G.md', report.result_tail(self.r('r_ready'), w, 'en', 200))
        for oc in ('r_partial', 'r_needs_held', 'r_needs_check', 'r_needs_tests', 'r_needs_q'):
            lines = report.result_tail(self.r(oc), w, 'en', 200)
            self.assertFalse([x for x in lines if 'Land it' in x], oc)
            self.assertIn('  Throw it away: git -C /r reset --hard abc1234', lines, oc)

    def test_pr_body(self):
        self.assertIn('- Land it: `nightlane land /r/G.md`', '\n'.join(report.pr_result_tail(self.r('r_ready'))))
        body = '\n'.join(report.pr_result_tail(self.r('r_needs_held')))
        self.assertNotIn('Land it', body)
        self.assertIn('- Throw it away: `git -C /r reset --hard abc1234`', body)


class Length(unittest.TestCase):
    def test_about_12_s_everywhere(self):
        # U5: the measured night is "about 10 s" (the name stays: renaming a test reads as removing it)
        out = io.StringIO()
        with mock.patch('sys.stdout', out):
            apcli.main(['help', 'all'])
        self.assertIn('about 10 s', out.getvalue())
        self.assertNotIn('~30 s', out.getvalue())
        out = io.StringIO()
        with mock.patch('sys.stdout', out), self.assertRaises(SystemExit):
            demo.cli(['--help'])
        self.assertIn('about 10 s', out.getvalue())
        text = readme()
        self.assertIn('## 2. Watch a night of three lanes in about 10 s (no API key)', text)
        sec = text.split('## 2. ', 1)[1].split('\n## ', 1)[0]
        self.assertNotRegex(sec, r'\b(30|5) s\b|seconds')


class KeepOrRemove(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, 'nightlane-demo-k')
        self.seen = {}

    def fake_run(self, root, out=None, pace=1.0, open_dash=False, keep=True, backend='headless', lanes=3):
        os.makedirs(os.path.join(root, 'repo'))
        self.seen.update(root=root, keep=keep)
        return 0

    def go(self, *argv):
        os.makedirs(self.root)
        with mock.patch.object(demo, 'run', self.fake_run), \
                mock.patch.object(demo.tempfile, 'mkdtemp', return_value=self.root), \
                mock.patch.object(demo.shutil, 'which', return_value='/usr/bin/git'):
            return demo.cli(['--fast', '--no-open', *argv], out=io.StringIO())

    def test_removed_by_default(self):
        self.assertEqual(self.go(), 0)
        self.assertFalse(self.seen['keep'])
        self.assertFalse(os.path.exists(self.root))

    def test_kept_with_keep(self):
        self.assertEqual(self.go('--keep'), 0)
        self.assertTrue(self.seen['keep'])
        self.assertTrue(os.path.isdir(os.path.join(self.root, 'repo')))

    def test_a_dir_you_named_is_kept(self):
        d = os.path.join(self.tmp, 'mine')
        with mock.patch.object(demo, 'run', self.fake_run):
            self.assertEqual(demo.cli(['--fast', '--no-open', '--dir', d], out=io.StringIO()), 0)
        self.assertTrue(self.seen['keep'])
        self.assertTrue(os.path.isdir(d))


class KeptClosing(unittest.TestCase):
    def test_kept_run_says_where_it_is(self):
        tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        root = os.path.join(tmp, 'nightlane-demo-k2')
        out = io.StringIO()
        demo.run(root, out=out, pace=0, keep=True)
        tail = out.getvalue().partition('\nDone in ')[2]
        self.assertIn(f'Files are in: {root}', tail)
        self.assertNotIn('--keep', tail)


if __name__ == '__main__':
    unittest.main()
