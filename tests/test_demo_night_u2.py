"""fix-demo-night U2: `nightlane demo` runs a night of three lanes on one toy repo (docs/launch/demo-story.md).

The fake agent drives three real headless lanes at once — fix-rounding, add-discount, docs-tests — each in its own
worktree and branch off `main` of `tinyshop`, with no network and no API key. The outcome is the same on every run:
2/2 and 3/3 units VERIFIED by real commits, and docs-tests 2/3 with U3 waiting on an owner question. `--lanes 1`
keeps the old single-lane demo."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import glob, io, json, os, re, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import demo, demo_agent  # noqa: E402

LANES = ('fix-rounding', 'add-discount', 'docs-tests')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True).stdout.strip()


class Night(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp())
        cls.root = os.path.join(cls.tmp, 'demo')
        cls.outside = os.path.join(cls.tmp, 'outside-state')
        os.makedirs(cls.outside)
        out = io.StringIO()
        with mock.patch.dict(os.environ, NIGHTLANE_STATE_DIR=cls.outside, NIGHTLANE_LANE='someone-elses-lane'):
            cls.rc = demo.run(cls.root, out=out, pace=0, lanes=3)
        cls.out = out.getvalue()
        cls.repo = os.path.join(cls.root, 'tinyshop')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def wt(self, lane):
        return os.path.join(self.root, 'lanes', lane)

    def goal(self, lane):
        with open(os.path.join(self.wt(lane), f'NIGHTLANE-{lane}.md')) as f:
            return f.read()

    def test_exit_ok(self):
        self.assertEqual(self.rc, 0, self.out)

    def test_one_toy_repo_three_worktrees_on_own_branches(self):
        self.assertTrue(os.path.isfile(os.path.join(self.repo, 'shop.py')))
        listing = git(self.repo, 'worktree', 'list', '--porcelain')
        for lane in LANES:
            self.assertIn(f'worktree {self.wt(lane)}', listing)
            self.assertIn(f'branch refs/heads/nightlane/{lane}', listing)
            self.assertEqual(git(self.wt(lane), 'rev-parse', '--abbrev-ref', 'HEAD'), f'nightlane/{lane}')
        # main is the evening's repo: the night's work is on the lane branches only
        self.assertEqual(git(self.repo, 'log', '--format=%s', 'main').splitlines(), ['tinyshop: initial commit'])

    def ticks(self, lane):
        return dict(re.findall(r'^- \[x\] (U\d)\b.*done: ([0-9a-f]{7,40})\s*$', self.goal(lane), re.M))

    def assert_real(self, lane, ticks):
        shas = git(self.wt(lane), 'log', '--format=%H', 'main..HEAD')
        for uid, sha in ticks.items():
            self.assertTrue(any(h.startswith(sha) for h in shas.split()), f'{lane} {uid} {sha} not on its branch')

    def test_fix_rounding_both_units_verified_by_real_commits(self):
        t = self.ticks('fix-rounding')
        self.assertEqual(sorted(t), ['U1', 'U2'])
        self.assert_real('fix-rounding', t)
        with open(os.path.join(self.wt('fix-rounding'), 'shop.py')) as f:
            self.assertIn('round(', f.read())

    def test_add_discount_three_units_verified(self):
        t = self.ticks('add-discount')
        self.assertEqual(sorted(t), ['U1', 'U2', 'U3'])
        self.assert_real('add-discount', t)
        r = subprocess.run([sys.executable, 'cli.py', '--discount', '10', '4', '6'], cwd=self.wt('add-discount'),
                           capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), '9.0', r.stderr)

    def test_docs_tests_two_verified_and_one_question(self):
        t = self.ticks('docs-tests')
        self.assertEqual(sorted(t), ['U1', 'U2'])
        self.assert_real('docs-tests', t)
        g = self.goal('docs-tests')
        self.assertRegex(g, r'(?m)^- \[ \] U3 ')
        self.assertRegex(g, r'(?m)^\s+- BLOCKED\(owner\): publish to PyPI as tinyshop or tinyshop-demo\?')

    def test_no_tick_was_rejected(self):  # U3: fix-rounding has the night's one bad tick (test_demo_night_u3.py)
        for lane in ('add-discount', 'docs-tests'):
            self.assertNotIn('REJECTED(nightlane)', self.goal(lane), lane)

    def test_each_lane_tests_pass_on_its_branch(self):
        for lane in LANES:
            r = subprocess.run([sys.executable, '-m', 'unittest', 'discover'], cwd=self.wt(lane),
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f'{lane}: {r.stderr}')

    def states(self):
        out = {}
        for f in glob.glob(os.path.join(self.root, 'state', '*.json')):
            with open(f) as fh:
                st = json.load(fh)
            if isinstance(st, dict) and st.get('goal'):
                out[os.path.basename(st['goal'])] = (os.path.basename(f)[:-5], st)
        return out

    def test_three_lanes_finished_in_the_demo_state_dir_only(self):
        st = self.states()
        self.assertEqual(sorted(st), sorted(f'NIGHTLANE-{x}.md' for x in LANES))
        for name, (_, s) in st.items():
            self.assertEqual(s['status'], 'finished', name)
        self.assertEqual(os.listdir(self.outside), [])

    def test_lanes_ran_in_parallel(self):
        # every lane started before any lane finished
        starts, ends = [], []
        for sid, _ in self.states().values():
            with open(os.path.join(self.root, 'state', f'{sid}.events.jsonl')) as f:
                ev = [json.loads(x) for x in f if x.strip()]
            starts.append(min(e['ts'] for e in ev if e['kind'] == 'start'))
            ends.append(max(e['ts'] for e in ev if e['kind'] == 'finish'))
        self.assertLess(max(starts), min(ends))

    def test_live_lines_name_their_lane(self):
        for lane in LANES:
            self.assertRegex(self.out, rf'(?m)^{re.escape(lane)}\s+.*cycle 1/')

    def test_says_it_is_three_lanes_with_a_fake_agent(self):
        self.assertIn('3 lanes on tinyshop', self.out)
        self.assertIn('no API key', self.out)


class NightAgent(unittest.TestCase):
    def test_knows_each_lane_by_its_goal_file(self):
        for lane in LANES:
            self.assertEqual(demo_agent.night_lane(f'/x/lanes/{lane}/NIGHTLANE-{lane}.md'), lane)
        self.assertIsNone(demo_agent.night_lane('/x/repo/NIGHTLANE-demo.md'))

    def test_every_goal_unit_has_a_script(self):
        for lane in LANES:
            ids = re.findall(r'^- \[ \] (U\d)\b', demo.NIGHT_GOALS[lane], re.M)
            self.assertEqual(sorted(ids), sorted(demo_agent.NIGHT[lane]), lane)


class LanesFlag(unittest.TestCase):
    def call(self, *argv):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(demo, 'run', return_value=0) as r:
            self.assertEqual(demo.cli(['--fast', '--no-open', '--dir', os.path.join(tmp, 'x'), *argv]), 0)
        return r.call_args.kwargs

    def test_default_is_the_three_lane_night(self):
        self.assertEqual(self.call()['lanes'], 3)

    def test_lanes_1_is_the_old_demo(self):
        self.assertEqual(self.call('--lanes', '1')['lanes'], 1)

    def test_other_counts_refused(self):
        with self.assertRaises(SystemExit), mock.patch('sys.stderr', io.StringIO()):
            demo.cli(['--lanes', '2'])


if __name__ == '__main__':
    unittest.main()
