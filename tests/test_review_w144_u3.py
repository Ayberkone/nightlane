"""W144 U3: a walk-through of a headless lane run by the demo agent (`nightlane.demo_agent`, no model) whose fresh
review answers off-format, clean, or with a must-fix finding (NIGHTLANE_DEMO_REVIEW). Each lane ends in the right
state — DONE only with every unit ticked — and the report says plainly what the review did."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, re, shutil, subprocess, sys, tempfile, unittest  # noqa: E401
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import core, headless, report  # noqa: E402

GOAL = ('# goal\n\nVerify-all: `true`\n\n## Units\n\n- [ ] U4 add the first file\n- [ ] U5 add the second file\n'
        '- [ ] U6 Review: self-review the whole diff against the task after:U4,U5\n')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def read(p):
    with open(p, encoding='utf-8') as f:
        return f.read()


class Walk(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-w144-u3-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q', '-b', 'work')
        self.goal = os.path.join(self.repo, 'NIGHTLANE-walk.md')
        with open(self.goal, 'w') as f:
            f.write(GOAL)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'goal')
        env = {'HOME': os.path.join(self.tmp, 'home'), 'NIGHTLANE_STATE_DIR': self.state,
               'NIGHTLANE_DASHBOARD_DIR': os.path.join(self.tmp, 'dash'), 'NIGHTLANE_CONFIG': os.devnull,
               'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_DRY_SPAWN': '1', 'NIGHTLANE_NO_CAFFEINATE': '1',
               'NIGHTLANE_DEMO_PACE': '0', 'NIGHTLANE_AGENT_CMD': f'"{sys.executable}" -m nightlane.demo_agent',
               'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
               'GIT_COMMITTER_EMAIL': 't@t',
               'PYTHONPATH': os.pathsep.join(p for p in (ROOT, os.environ.get('PYTHONPATH')) if p)}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop('NIGHTLANE_LANE_REVIEW', None)  # the sandbox turns the review off for older tests
        for k in ('CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV', 'NIGHTLANE_LANE'):
            os.environ.pop(k, None)
        for pt in (mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(headless, 'POLL', 0.2)):
            pt.start()
            self.addCleanup(pt.stop)
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)

    def walk(self, how):
        os.environ['NIGHTLANE_DEMO_REVIEW'] = how
        out = io.StringIO()
        rc = headless.cli([self.goal, '--for', '2h', '--no-baseline', '--max-cycles', '12'], out=out)
        self.text = out.getvalue()
        self.assertEqual(rc, 0, self.text)
        self.s = headless.lane_id(self.goal)
        self.st = core.load(self.s)
        ev = [json.loads(line) for line in read(os.path.join(self.state, f'{self.s}.events.jsonl')).splitlines()]
        self.reviews = [e['detail'] for e in ev if e['kind'] == 'review'
                        and 'a fresh review of the whole diff' not in e['detail']]  # the round's start line
        self.open = re.findall(r'(?m)^- \[ \] ([UR]\d+)', read(self.goal))
        return self.st

    def review_line(self):
        """What `nightlane report` shows on the lane's Review line (the last `review` event)."""
        r = report.lane_report(self.s, self.st, self.state)
        self.assertEqual(r['review'], self.reviews[-1])
        return r['review']

    def test_off_format_the_lane_works_the_review_unit_and_ends_with_all_ticked(self):
        st = self.walk('off')
        self.assertEqual(st['finished_reason'], 'model reported DONE', self.text)
        self.assertEqual(self.open, [], read(self.goal))
        self.assertRegex(read(self.goal), r'(?m)^- \[x\] U6 Review: .* done: [0-9a-f]{7}$')
        self.assertEqual([(r['round'], r['readable']) for r in st['review']['rounds']], [(1, False), (2, False)])
        self.assertIn('asking once more with the format', self.reviews[0])
        self.assertIn('U6 stays open, the lane works it as a normal unit', self.reviews[1])
        # said plainly at the end: the fresh review could not be read, the lane itself reviewed and ticked U6
        self.assertEqual(self.review_line(), "the reviewer's answer could not be read in 2 rounds — U6 was worked "
                                             "by the lane as a normal unit and is ticked")
        self.assertNotIn('ends without a review', '\n'.join(self.reviews))

    def test_clean_review_ticks_the_review_unit(self):
        st = self.walk('clean')
        self.assertEqual(st['finished_reason'], 'model reported DONE', self.text)
        self.assertEqual(self.open, [])
        self.assertIn('reviewed by nightlane: round 1, clean', read(self.goal))
        self.assertEqual(self.review_line(), 'round 1: clean, 1 nit recorded; U6 done')
        self.assertTrue(st['review']['done'])

    def test_must_fix_adds_r1_the_lane_fixes_it_and_round_2_is_clean(self):
        st = self.walk('must-fix')
        self.assertEqual(st['finished_reason'], 'model reported DONE', self.text)
        self.assertEqual(self.open, [], read(self.goal))
        self.assertRegex(read(self.goal), r'(?m)^- \[x\] R1 Review finding: greet\(\) has no usage example '
                                          r'\(README.md:1\) done: [0-9a-f]{7}$')
        self.assertTrue(self.reviews[0].startswith('round 1: 1 must-fix → R1 added'), self.reviews)
        self.assertEqual(self.review_line(), 'round 2: clean, 1 nit recorded; U6 done')
        self.assertEqual(st['review']['open'], [])


if __name__ == '__main__':
    unittest.main()
