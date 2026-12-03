"""fix-claude-bg U4: a claude-bg lane shows its background session and `claude attach <id>` in `nightlane status`,
`status --all`, the dashboard and the `run` output; `nightlane demo --backend claude-bg` runs the demo lane on a
fake `claude` (nightlane.demo_claude), never the real one."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, io, json, os, re, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import core, dashboard_page, demo, demo_claude, run  # noqa: E402


def lane_state(**kw):
    st = {'status': 'running', 'goal': '/x/NIGHTLANE-demo.md', 'progress': '/x/NIGHTLANE-demo-PROGRESS.md',
          'cycle': 2, 'max_cycles': 6, 'backend': 'headless', 'via': 'claude-bg', 'bg_session': '0a1b2c3d'}
    st.update(kw)
    return st


class Watch(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {'NIGHTLANE_CLAUDE_BIN': '/opt/bin/claude'})
        p.start()
        self.addCleanup(p.stop)

    def test_live_claude_bg_lane_names_attach(self):
        self.assertEqual(core.bg_watch(lane_state()), 'claude attach 0a1b2c3d')
        self.assertEqual(core.bg_watch(lane_state(status='paused')), 'claude attach 0a1b2c3d')

    def test_nothing_for_other_lanes_or_ended_ones(self):
        self.assertEqual(core.bg_watch(lane_state(via=None)), '')
        self.assertEqual(core.bg_watch(lane_state(bg_session=None)), '')
        self.assertEqual(core.bg_watch(lane_state(status='done')), '')


class Status(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, True)
        for p in (mock.patch.object(core, 'STATE_DIR', self.state),
                  mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'headless-demo-1', 'NIGHTLANE_CLAUDE_BIN': 'claude'})):
            p.start()
            self.addCleanup(p.stop)

    def status(self, *argv, **kw):
        with open(os.path.join(self.state, 'headless-demo-1.json'), 'w') as f:
            json.dump(lane_state(**kw), f)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            core.cli(['status', *argv])
        return out.getvalue()

    def test_status_shows_the_session_and_attach(self):
        out = self.status()
        self.assertIn('watch: claude attach 0a1b2c3d', out)
        self.assertIn('background session 0a1b2c3d', out)

    def test_status_all_row_carries_attach(self):
        self.assertRegex(self.status('--all'), r'running .*NIGHTLANE-demo\.md.*claude attach 0a1b2c3d')

    def test_headless_lane_has_no_watch_line(self):
        self.assertNotIn('attach', self.status(via=None))

    def test_turkish_line(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANG': 'tr'}):
            from nightlane import i18n
            self.assertIn('izle: claude attach 1', i18n.t('lane.bg_watch', 'tr', sid='1', cmd='claude attach 1'))


class Dashboard(unittest.TestCase):
    def test_live_card_has_a_copyable_attach_command(self):
        lane = {'surface': 'headless-demo-1', 'goal_name': 'demo', 'state': 'running', 'cycle': 2,
                'bg_watch': 'claude attach 0a1b2c3d'}
        html = dashboard_page.now_card({'attention': []}, lane, 1_000_000)
        self.assertIn('data-copy="claude attach 0a1b2c3d"', html)
        self.assertNotIn('claude attach', dashboard_page.now_card({'attention': []}, dict(lane, bg_watch=None),
                                                                  1_000_000))


class RunHints(unittest.TestCase):
    def test_started_line_says_claude_bg_and_how_to_watch(self):
        a = mock.Mock(foreground=False, claude_bg=True)
        out = io.StringIO()
        p = mock.Mock(pid=42)
        p.poll.return_value = None
        with mock.patch.object(core, 'load', return_value=None), \
                mock.patch('nightlane.headless.spawn', return_value=(p, '/s/x.runner.log')), \
                mock.patch.object(run, 'headless_argv', return_value=['x']), \
                mock.patch.object(run, 'adopt_manager', lambda *a, **k: None), mock.patch.object(run.time, 'sleep'):
            self.assertEqual(run.run_headless(a, '/x/NIGHTLANE-demo.md', '/x', out), 0)
        text = out.getvalue()
        self.assertIn('claude-bg lane', text)
        self.assertIn('claude attach <id>', text)


class FakeClaude(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        p = mock.patch.dict(os.environ, {'NIGHTLANE_DEMO_CLAUDE_DIR': self.d, 'NIGHTLANE_DEMO_PACE': '0'})
        p.start()
        self.addCleanup(p.stop)

    def call(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = demo_claude.main(list(argv))
        return rc, out.getvalue()

    def test_bg_session_is_listed_done_with_its_log(self):
        rc, out = self.call('--bg', '--name', 'nl-x-c1', '--', 'a follow-up turn')
        self.assertEqual(rc, 0)
        sid = re.search(r'backgrounded · (\w+) · nl-x-c1', out).group(1)
        rows = json.loads(self.call('agents', '--json', '--all')[1])
        self.assertEqual([(r['id'], r['state']) for r in rows], [(sid, 'done')])
        self.assertIn('NIGHTLANE: CONTINUE', self.call('logs', sid)[1])
        self.assertEqual(self.call('stop', sid)[0], 0)
        self.assertEqual(json.loads(self.call('agents', '--json')[1])[0]['state'], 'stopped')
        self.assertEqual(self.call('agents', '--help')[0], 0)
        self.assertEqual(self.call('logs', 'nope')[0], 1)


@unittest.skipUnless(shutil.which('git'), 'needs git')
class DemoClaudeBg(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp())
        cls.root = os.path.join(cls.tmp, 'demo')
        cls.outside = os.path.join(cls.tmp, 'outside-state')
        os.makedirs(cls.outside)
        out = io.StringIO()
        with mock.patch.dict(os.environ, NIGHTLANE_STATE_DIR=cls.outside, NIGHTLANE_CLAUDE_BIN='/nonexistent/claude'):
            cls.rc = demo.run(cls.root, out=out, pace=0, backend='claude-bg')
        cls.out = out.getvalue()
        cls.repo = os.path.join(cls.root, 'repo')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def test_exit_ok_and_said_claude_bg(self):
        self.assertEqual(self.rc, 0, self.out)
        self.assertIn('claude-bg lane', self.out)
        self.assertRegex(self.out, r'cycle 1: background session \w+ — watch it with `.*claude attach \w+`')

    def test_same_outcome_as_the_headless_demo(self):
        log = subprocess.run(['git', '-C', self.repo, 'log', '--format=%s'], capture_output=True, text=True).stdout
        self.assertEqual(log.split('\n')[:3], ['test: U2 test for greet()', 'feat: U1 greet()', 'demo: initial commit'])
        self.assertRegex(self.out, r'usage limit — waiting until .*re-running cycle 2')
        self.assertIn('U3 blocked by nightlane', self.out)

    def test_every_run_was_a_fake_background_session(self):
        with open(os.path.join(self.root, 'claude-bg', 'sessions.json')) as f:
            sessions = json.load(f)
        self.assertGreaterEqual(len(sessions), 5)  # 4 cycles + the limit retry (+ summary)
        self.assertTrue(all(s['state'] == 'done' for s in sessions.values()))
        self.assertEqual(os.listdir(self.outside), [])

    def test_cli_flag(self):
        with mock.patch.object(demo, 'run', return_value=0) as r:
            self.assertEqual(demo.cli(['--backend', 'claude-bg', '--fast', '--no-open', '--dir', self.tmp + '/x']), 0)
        self.assertEqual(r.call_args.kwargs['backend'], 'claude-bg')


if __name__ == '__main__':
    unittest.main()
