"""The herdr plugin (integrations/herdr) — manifest shape, the launcher's goal picking and argv, and a
real link + action + pane run against an isolated throwaway herdr server."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import importlib.util, io, json, os, re, shutil, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane.backends.herdr import HerdrBackend  # noqa: E402

PLUGIN = os.path.join(ROOT, 'integrations', 'herdr')
MANIFEST = os.path.join(PLUGIN, 'herdr-plugin.toml')
spec = importlib.util.spec_from_file_location('herdr_launcher', os.path.join(PLUGIN, 'launcher.py'))
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)

try:
    import tomllib
except ImportError:  # 3.9/3.10
    tomllib = None


def manifest():
    if tomllib:
        with open(MANIFEST, 'rb') as f:
            return tomllib.load(f)
    raise unittest.SkipTest('the manifest uses [[tables]]: parsing it needs tomllib (Python 3.11+)')


class Manifest(unittest.TestCase):
    def test_required_fields_and_ids(self):
        m = manifest()
        for k in ('id', 'name', 'version', 'min_herdr_version'):
            self.assertTrue(m.get(k), k)
        self.assertEqual(m['id'], L.PLUGIN_ID)
        self.assertRegex(m['id'], r'^[A-Za-z0-9.:_-]+$')
        self.assertEqual(sorted(m['platforms']), ['linux', 'macos'])
        for kind in ('actions', 'panes'):
            ids = [x['id'] for x in m[kind]]
            self.assertEqual(len(ids), len(set(ids)), kind)
            for i in ids:
                self.assertRegex(i, r'^[A-Za-z0-9:_-]+$')  # local ids: no dots

    def test_actions_open_their_popup_and_panes_run_the_launcher(self):
        m = manifest()
        panes = {p['id']: p for p in m['panes']}
        self.assertEqual(sorted(panes), sorted(L.ENTRIES))
        for a in m['actions']:
            self.assertEqual(a['command'], ['python3', 'launcher.py', 'open', a['id']])
            self.assertIn(a['id'], panes)
        for pid, p in panes.items():
            self.assertEqual(p['command'], ['python3', 'launcher.py', pid])
            self.assertEqual(p['placement'], 'popup')
            for k in ('width', 'height'):
                self.assertRegex(str(p[k]), r'^\d+%?$')

    def test_version_matches_the_claude_plugin(self):
        with open(os.path.join(ROOT, 'plugins', 'nightlane', '.claude-plugin', 'plugin.json')) as f:
            self.assertEqual(manifest()['version'], json.load(f)['version'])

    def test_launcher_is_stdlib_only(self):
        with open(os.path.join(PLUGIN, 'launcher.py')) as f:
            src = f.read()
        mods = set(re.findall(r'^import (.+)$', src, re.M)[0].replace(' ', '').split(','))
        self.assertLessEqual(mods, {'glob', 'json', 'os', 'shlex', 'shutil', 'subprocess', 'sys'})
        self.assertNotIn('from nightlane', src)  # the plugin dir is not the package: talk to the CLI only


class FakeRun:
    def __init__(self, rc=0, stdout='ok\n'):
        self.calls, self.rc, self.stdout = [], rc, stdout

    def __call__(self, cmd, **kw):
        if cmd[:2] == ['git', '-C']:
            return subprocess.run(cmd, **kw)
        self.calls.append((cmd, kw.get('cwd')))
        return subprocess.CompletedProcess(cmd, self.rc, self.stdout, '')


class Launcher(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = os.path.realpath(os.path.join(self.tmp, 'repo'))
        os.makedirs(os.path.join(self.repo, 'docs', 'sub'))
        subprocess.run(['git', 'init', '-q', self.repo], check=True)
        self.old = self.write('docs/NIGHTLANE-old.md', -100)
        self.new = self.write('.claude/plans/active/NIGHTLANE-new.md', 0)
        self.write('.claude/plans/active/NIGHTLANE-new-PROGRESS.md', 10)
        self.cfg = os.path.join(self.tmp, 'cfg')
        os.makedirs(self.cfg)
        self.env = {'NIGHTLANE_BIN': 'ap', 'HERDR_PLUGIN_CONFIG_DIR': self.cfg,
                    'HERDR_PLUGIN_CONTEXT_JSON': json.dumps({'focused_pane_cwd': os.path.join(self.repo, 'docs',
                                                                                              'sub'),
                                                             'workspace_cwd': '/nonexistent'})}

    def tearDown(self):
        shutil.rmtree(self.tmp, True)

    def write(self, rel, age):
        p = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w') as f:
            f.write('# goal\n')
        t = time.time() + age
        os.utime(p, (t, t))
        return p

    def go(self, name, keys='', env=None, runner=None):
        out, r = io.StringIO(), runner or FakeRun()
        rc = L.entry(name, env or self.env, io.StringIO(keys), out, runner=r)
        return rc, out.getvalue(), r.calls

    def test_nightlane_cmd(self):
        self.assertEqual(L.nightlane_cmd({'NIGHTLANE_BIN': 'python3 -m nightlane'}), ['python3', '-m', 'nightlane'])
        self.assertEqual(L.nightlane_cmd({}, which=lambda n: '/x/nightlane'), ['/x/nightlane'])
        old = os.environ.get('HOME')
        os.environ['HOME'] = self.tmp  # no ~/.local/bin/nightlane here
        try:
            got = L.nightlane_cmd({}, which=lambda n: None)
        finally:
            os.environ['HOME'] = old
        self.assertTrue(got is None or got[0] in ('/opt/homebrew/bin/nightlane', '/usr/local/bin/nightlane'))

    def test_repo_is_the_focused_panes_git_root(self):
        self.assertEqual(L.repo_dir(self.env), self.repo)
        ws = {'HERDR_PLUGIN_CONTEXT_JSON': json.dumps({'workspace_cwd': self.tmp})}
        self.assertEqual(L.repo_dir(ws), self.tmp)  # not a repo: the directory itself
        self.assertIsNone(L.repo_dir({'HERDR_PLUGIN_CONTEXT_JSON': 'not json'}))
        self.assertIsNone(L.repo_dir({}))

    def test_goals_newest_first_without_progress(self):
        self.assertEqual(L.goals(self.repo), [self.new, self.old])

    def test_run_default_goal_and_flags(self):
        rc, out, calls = self.go('run', '\n\n')
        self.assertEqual(rc, 0)
        [(cmd, cwd)] = calls
        self.assertEqual(cmd, ['ap', 'run', self.new, '--backend', 'herdr', '--cwd', self.repo,
                               '--for', '8h', '--permission-mode', 'auto'])
        self.assertEqual(cwd, self.repo)
        self.assertIn('1) .claude/plans/active/NIGHTLANE-new.md', out)
        self.assertIn('2) docs/NIGHTLANE-old.md', out)

    def test_run_pick_and_flags_from_config_and_keyboard(self):
        with open(os.path.join(self.cfg, 'run-args'), 'w') as f:
            f.write('# my defaults\n--until 07:00 --model sonnet\n')
        rc, out, calls = self.go('run', '2\n')  # EOF on the flags line: keep the config default
        self.assertEqual(calls[0][0][2:], [self.old, '--backend', 'herdr', '--cwd', self.repo,
                                           '--until', '07:00', '--model', 'sonnet'])
        rc, out, calls = self.go('run', '1\n--for 2h\n')
        self.assertEqual(calls[0][0][-2:], ['--for', '2h'])

    def test_run_by_path_and_bad_choice(self):
        rc, out, calls = self.go('run', 'docs/NIGHTLANE-old.md\n\n')
        self.assertEqual(calls[0][0][2], os.path.join(self.repo, 'docs/NIGHTLANE-old.md'))
        rc, out, calls = self.go('run', '9\n')
        self.assertEqual((rc, calls), (2, []))
        self.assertIn('not a goal: 9', out)

    def test_no_goal_points_at_init(self):
        empty = os.path.join(self.tmp, 'empty')
        os.makedirs(empty)
        env = dict(self.env, HERDR_PLUGIN_CONTEXT_JSON=json.dumps({'focused_pane_cwd': empty}))
        rc, out, calls = self.go('verify', env=env)
        self.assertEqual((rc, calls), (2, []))
        self.assertIn('nightlane init', out)

    def test_verify_status_report(self):
        rc, out, calls = self.go('verify', '\n', runner=FakeRun(rc=1, stdout='CLAIMED U3\n'))
        self.assertEqual(rc, 1)  # verify's exit code passes through
        self.assertEqual(calls[0][0], ['ap', 'verify', self.new, '--repo', self.repo])
        self.assertIn('CLAIMED U3', out)
        self.assertEqual(self.go('status')[2][0][0], ['ap', 'status', '--all'])
        self.assertEqual(self.go('report')[2][0][0], ['ap', 'report'])
        rc, out, calls = self.go('status', env={'NIGHTLANE_BIN': 'ap'})  # no pane dir: still fine
        self.assertEqual((rc, calls[0][1]), (0, None))

    def test_missing_cli_and_missing_cwd(self):
        env = dict(self.env)
        del env['NIGHTLANE_BIN']
        out = io.StringIO()
        old = os.environ.get('HOME')
        os.environ['HOME'] = self.tmp
        try:
            rc = L.entry('report', env, io.StringIO(), out, runner=FakeRun(), which=lambda n: None)
        finally:
            os.environ['HOME'] = old
        if rc != 0:  # a real /opt/homebrew or /usr/local nightlane would be found instead
            self.assertEqual(rc, 127)
            self.assertIn('pipx install', out.getvalue())
        rc, out, calls = self.go('run', env={'NIGHTLANE_BIN': 'ap'})
        self.assertEqual((rc, calls), (2, []))
        self.assertIn('no pane directory', out)

    def test_open_popup_and_main(self):
        r, out = FakeRun(), io.StringIO()
        env = {'HERDR_BIN_PATH': '/h/herdr', 'HERDR_PLUGIN_ID': 'nightlane'}
        self.assertEqual(L.main(['open', 'report'], env, io.StringIO(), out, runner=r), 0)
        self.assertEqual(r.calls[0][0], ['/h/herdr', 'plugin', 'pane', 'open', '--plugin', 'nightlane',
                                         '--entrypoint', 'report'])
        self.assertEqual(L.main(['open', 'nope'], env, io.StringIO(), out, runner=r), 2)
        self.assertEqual(L.main([], env, io.StringIO(), out, runner=r), 2)
        failing = FakeRun(rc=1, stdout='ui_busy\n')
        out = io.StringIO()
        self.assertEqual(L.main(['open', 'run'], env, io.StringIO(), out, runner=failing), 1)
        self.assertIn('ui_busy', out.getvalue())

    def test_popup_waits_for_enter(self):
        out = io.StringIO()
        env = dict(self.env, HERDR_PLUGIN_ENTRYPOINT_ID='status')
        old = L.entry
        L.entry = lambda *a, **k: 0
        try:
            self.assertEqual(L.main(['status'], env, io.StringIO(''), out), 0)
        finally:
            L.entry = old
        self.assertIn('press Enter to close', out.getvalue())


HERDR = shutil.which('herdr')


@unittest.skipUnless(HERDR and tomllib, 'herdr not installed (or Python < 3.11)')
class RealHerdrPlugin(unittest.TestCase):
    """Link the plugin into a throwaway herdr server (own HOME, config, socket) and run it for real."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='aph', dir='/tmp')  # AF_UNIX paths must stay short
        home, cfg = os.path.join(cls.tmp, 'home'), os.path.join(cls.tmp, 'cfg')
        cls.repo = os.path.realpath(os.path.join(cls.tmp, 'repo'))
        for d in (home, cfg, cls.repo):
            os.makedirs(d)
        subprocess.run(['git', 'init', '-q', cls.repo], check=True)
        with open(os.path.join(cls.repo, 'NIGHTLANE.md'), 'w') as f:
            f.write('# goal\n')
        fake = os.path.join(cls.tmp, 'fake-nightlane')
        with open(fake, 'w') as f:
            f.write('#!/bin/sh\necho "FAKE-NIGHTLANE $*"\n')
        os.chmod(fake, 0o755)
        cls.sock = os.path.join(cls.tmp, 'h.sock')
        cls.env = dict(os.environ, HOME=home, HERDR_HOME=cfg, HERDR_CONFIG_PATH=os.path.join(cfg, 'config.toml'),
                       HERDR_SOCKET_PATH=cls.sock, NIGHTLANE_BIN=fake)
        for k in ('HERDR_ENV', 'HERDR_PANE_ID', 'HERDR_SESSION', 'HERDR_WORKSPACE_ID', 'HERDR_TAB_ID'):
            cls.env.pop(k, None)
        assert not cls.sock.startswith(os.path.expanduser('~'))
        cls.proc = subprocess.Popen([HERDR, 'server'], env=cls.env, cwd=cls.tmp, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)
        for _ in range(100):
            if os.path.exists(cls.sock):
                break
            time.sleep(0.1)
        cls.b = HerdrBackend(socket=cls.sock)
        try:
            cls.b.request('workspace.create', {'cwd': cls.repo, 'focus': True})
        except Exception as e:  # pragma: no cover
            cls.tearDownClass()
            raise unittest.SkipTest(f'isolated herdr server did not come up: {e}')

    @classmethod
    def tearDownClass(cls):
        try:
            subprocess.run([HERDR, 'server', 'stop'], env=cls.env, capture_output=True, timeout=10)
        except Exception:
            pass
        try:
            cls.proc.wait(timeout=5)
        except Exception:
            cls.proc.kill()
        shutil.rmtree(cls.tmp, True)

    def herdr(self, *args):
        p = subprocess.run([HERDR, *args], env=self.env, capture_output=True, text=True, timeout=_fsutil.scaled(30))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout)['result']

    def test_link_list_invoke_and_pane(self):
        linked = self.herdr('plugin', 'link', PLUGIN)['plugin']
        self.assertEqual(linked['plugin_id'], 'nightlane')
        self.assertEqual(sorted(p['id'] for p in linked['panes']), sorted(L.ENTRIES))
        self.assertTrue(all(p['placement'] == 'popup' for p in linked['panes']))
        actions = self.herdr('plugin', 'action', 'list', '--plugin', 'nightlane')['actions']
        self.assertEqual(sorted(a['action_id'] for a in actions), sorted(L.ENTRIES))

        # the action runs `launcher.py open status`, which asks herdr for the popup (no client: herdr says ok)
        self.herdr('plugin', 'action', 'invoke', 'nightlane.status')
        for _ in range(50):
            logs = self.herdr('plugin', 'log', 'list', '--plugin', 'nightlane')['logs']
            if logs and logs[0].get('status') != 'running':
                break
            time.sleep(0.1)
        self.assertEqual((logs[0]['status'], logs[0]['exit_code']), ('succeeded', 0), logs[0])

        # the verify pane, as a split so it is a readable pane: picks the goal from the focused pane's repo
        pane = self.herdr('plugin', 'pane', 'open', '--plugin', 'nightlane', '--entrypoint', 'verify',
                          '--placement', 'split')['plugin_pane']['pane']['pane_id']
        want = f'FAKE-NIGHTLANE verify {self.repo}/NIGHTLANE.md --repo {self.repo}'
        screen = ''
        for step in ('goal [1-1', want):
            for _ in range(60):
                screen = re.sub(r'\s*\n\s*', '', self.b.read_screen(pane) or '')
                if step.replace(' ', '') in screen.replace(' ', ''):
                    break
                time.sleep(0.1)
            else:
                self.fail(f'{step!r} not on the pane: {screen!r}')
            if step.startswith('goal'):
                self.b.send_key(pane, 'Enter')
        self.b.send_key(pane, 'Enter')  # "press Enter to close"
