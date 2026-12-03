"""v3 U10: `nightlane demo` — the fake agent runs a real 3-unit headless lane in a temp repo with no API key: two
verified commits, a usage limit that is waited out, one claimed-but-unproven tick, the morning report and the
dashboard. Also the limit-jitter knob the demo relies on, and the report's verdict for unproven ticks."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, re, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import cli as apcli, demo, headless  # noqa: E402


@unittest.skipUnless(shutil.which('git'), 'needs git')
class DemoRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp())
        cls.root = os.path.join(cls.tmp, 'demo')
        # a parent lane's state dir must not be used: point it somewhere the test can check stays empty
        cls.outside = os.path.join(cls.tmp, 'outside-state')
        os.makedirs(cls.outside)
        out = io.StringIO()
        with mock.patch.dict(os.environ, NIGHTLANE_STATE_DIR=cls.outside, NIGHTLANE_LANE='someone-elses-lane'):
            cls.rc = demo.run(cls.root, out=out, pace=0)
        cls.out = out.getvalue()
        cls.repo = os.path.join(cls.root, 'repo')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def test_exit_ok(self):
        self.assertEqual(self.rc, 0, self.out)

    def test_two_real_commits_on_top_of_the_initial_one(self):
        log = subprocess.run(['git', '-C', self.repo, 'log', '--format=%s'], capture_output=True, text=True).stdout
        self.assertEqual(log.split('\n')[:3], ['test: U2 test for greet()', 'feat: U1 greet()', 'demo: initial commit'])

    def test_goal_ticks_real_sha_for_u1_u2_and_rejects_the_fake_one_for_u3(self):
        with open(os.path.join(self.repo, 'NIGHTLANE-demo.md')) as f:
            goal = f.read()
        ticks = dict(re.findall(r'^- \[x\] (U\d)\b.*done: ([0-9a-f]+)$', goal, re.M))
        self.assertEqual(sorted(ticks), ['U1', 'U2'])
        shas = subprocess.run(['git', '-C', self.repo, 'log', '--format=%H'], capture_output=True, text=True).stdout
        self.assertIn(ticks['U1'], shas)
        self.assertIn(ticks['U2'], shas)
        # W52 U3: the fake tick is unticked twice, then blocked for the owner
        self.assertRegex(goal, r'(?m)^- \[ \] U3 ')
        self.assertEqual(len(re.findall(r'REJECTED\(nightlane\): commit: U3 is ticked with done deadbee', goal)), 2)
        self.assertIn('- BLOCKED(nightlane): rejected twice, see above', goal)
        self.assertIn('U3 rejected by nightlane — commit:', self.out)
        self.assertIn('U3 blocked by nightlane — commit:', self.out)

    def test_limit_was_hit_and_waited_out(self):
        self.assertRegex(self.out, r'usage limit — waiting until .*re-running cycle 2')  # U12: not "legacy"
        with open(os.path.join(self.repo, '.git', 'nightlane-demo-agent.json')) as f:
            mem = json.load(f)
        self.assertTrue(mem['limited'])

    def test_report_separates_verified_from_claimed(self):
        self.assertIn('units proven by git: U1, U2', self.out)
        self.assertNotIn('unproven: U3', self.out)  # W52 U3: the fake tick never stays ticked
        self.assertNotIn('✅', self.out)

    def test_dashboard_written_inside_the_demo_dir(self):
        page = os.path.join(self.root, 'dashboard', 'index.html')
        self.assertTrue(os.path.isfile(page))
        # wave6 U3: short path in the step line, the full path once at the end
        self.assertIn(os.path.join(os.path.basename(self.root), 'dashboard', 'index.html'), self.out)
        body, _, tail = self.out.partition('\nDone in ')
        # the run itself shows short paths only, except copy-pastable commands (W81)
        noisy = [ln for ln in body.splitlines() if self.root in ln and not demo.COMMAND_LINE.match(ln)]  # U7: + nightlane <cmd> /…
        self.assertEqual(noisy, [], body)
        self.assertIn(f'cd {self.root}/repo', body)
        self.assertIn(f'Files are in: {self.root}', tail)

    def test_closing_lines_are_copy_pastable_and_point_at_the_one_command_start(self):
        # W78: the report's `cd nightlane-demo-…/repo` is short (relative to nowhere the user is), so the closing
        # block gives the full commands, and the next step is the one-command start, not init + run <goal.md>
        tail = self.out.partition('\nDone in ')[2]
        page = os.path.join(self.root, 'dashboard', 'index.html')
        self.assertIn(f'cd {self.root}/repo && python3 -m unittest discover', tail)
        self.assertIn(f'file://{page}', tail)
        self.assertIn('nightlane "<a small task>"', tail)
        self.assertNotIn('nightlane run <goal.md>', tail)

    def test_lane_state_inside_the_demo_dir_only(self):
        lanes = [f for f in os.listdir(os.path.join(self.root, 'state')) if f.endswith('.json')]
        self.assertTrue(any(f.startswith(headless.PREFIX) for f in lanes), lanes)
        self.assertEqual(os.listdir(self.outside), [])

    def test_summary_written(self):
        self.assertIn('Demo run summary', self.out)


class DemoCli(unittest.TestCase):
    def test_refuses_a_non_empty_dir(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        open(os.path.join(d, 'x'), 'w').close()
        err = io.StringIO()
        with mock.patch('sys.stderr', err):
            self.assertEqual(apcli.main(['demo', '--dir', d, '--no-open']), 2)
        self.assertIn('not empty', err.getvalue())

    def test_listed_in_help(self):
        out = io.StringIO()
        with mock.patch('sys.stdout', out):
            apcli.main(['help', 'all'])
        self.assertIn('demo [--fast]', out.getvalue())

    def test_help_points_at_docs_a_pipx_user_can_open(self):
        # W78: a pipx install has no README.md on disk
        out = io.StringIO()
        with mock.patch('sys.stdout', out):
            apcli.main(['help', 'all'])
        self.assertIn('Docs: https://github.com/Ayberkone/nightlane#readme', out.getvalue())
        self.assertNotIn('Docs: README.md', out.getvalue())

    def test_demo_env_isolates_config_and_notifier(self):
        with mock.patch.dict(os.environ, NIGHTLANE_CONFIG='/x/config.toml', TMUX='/tmp/t,1,0', NIGHTLANE_LANE='l'):
            env = demo.demo_env('/r', 0)
        self.assertEqual(env['NIGHTLANE_CONFIG'], os.devnull)
        self.assertEqual(env['NIGHTLANE_NO_NOTIFY'], '1')
        self.assertEqual(env['NIGHTLANE_STATE_DIR'], os.path.join('/r', 'state'))
        self.assertNotIn('TMUX', env)
        self.assertNotIn('NIGHTLANE_LANE', env)


class Jitter(unittest.TestCase):
    def test_default_and_override(self):
        with mock.patch.dict(os.environ, NIGHTLANE_CONFIG=os.devnull):
            os.environ.pop('NIGHTLANE_LIMIT_JITTER', None)
            self.assertEqual(headless.jitter(), (30.0, 120.0))
            os.environ['NIGHTLANE_LIMIT_JITTER'] = '0,1'
            self.assertEqual(headless.jitter(), (0.0, 1.0))
            for bad in ('x', '5', '9,1', '-1,2'):
                os.environ['NIGHTLANE_LIMIT_JITTER'] = bad
                self.assertEqual(headless.jitter(), (30.0, 120.0), bad)
            os.environ.pop('NIGHTLANE_LIMIT_JITTER', None)


if __name__ == '__main__':
    unittest.main()
