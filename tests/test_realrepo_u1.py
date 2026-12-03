"""W63 (realrepo U1): a tab lane's typed line stays short whatever the paths are.

1 Dec, a real TypeScript repo: cmux typed `cd … && exec claude … '<prompt>'` with a pipx path under "Application Support" and a
long worktree path; macOS cut the line at 1024 bytes, zsh waited for the closing quote, no lane file, no alert.
Now `run` writes the launch to a script in the state dir and types `exec sh '<script>'`; a tab that has no lane file
60 s after its launch is a failed start: one alert, and a `nightlane status --all` row."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import io, json, os, shlex, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import backends, core, run, supervisor  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

PIPX = ("PYTHONPATH='/Users/someone/Library/Application Support/pipx/venvs/nightlane/lib/python3.12/site-packages' "
        "'/Users/someone/Library/Application Support/pipx/venvs/nightlane/bin/python' -I -m nightlane")
TERM_VARS = ('CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV',
             'NIGHTLANE_LANE', 'NIGHTLANE_BACKEND', 'NIGHTLANE_AGENT_CMD')
DUMP = r'''import json, os, sys
with open(os.environ["DUMP_TO"], "w") as f:
    json.dump({"argv": sys.argv[1:], "cwd": os.getcwd(), "backend": os.environ.get("NIGHTLANE_BACKEND"),
               "run": os.environ.get("NIGHTLANE_RUN")}, f)
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home'); os.makedirs(self.home)
        self.state = os.path.join(self.tmp, 'state dir'); os.makedirs(self.state)
        # a 120-char worktree path, like <state>/worktrees/<repo>-<goal> on a real machine
        self.repo = os.path.join(self.tmp, 'worktrees', 'app-be-nightlane-fix-generateslug-circumflex')
        self.repo += 'x' * (120 - len(self.repo))
        os.makedirs(self.repo)
        self.goal = os.path.join(self.repo, '.claude', 'plans', 'active', 'NIGHTLANE-fix-generateslug-circumflex.md')
        os.makedirs(os.path.dirname(self.goal))
        _fsutil._w(self.goal, '# goal\n- [ ] U1 a\n')
        env = mock.patch.dict(os.environ, HOME=self.home, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_NO_NOTIFY='1',
                              NIGHTLANE_PROTECTED_BRANCHES='none', NIGHTLANE_DRY_SPAWN='1',
                              NIGHTLANE_SUP_NO_DAEMON='1', NIGHTLANE_CONFIG=os.devnull)
        env.start(); self.addCleanup(env.stop)
        for k in TERM_VARS + ('CLAUDE_CONFIG_DIR',):
            os.environ.pop(k, None)
        _fsutil._wj(os.path.join(self.home, '.claude.json'), {'projects': {self.repo: {'hasTrustDialogAccepted': True}}})
        sup = os.path.join(self.state, 'supervisor')
        for p in (mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'MEM', os.path.join(sup, 'mem.json')),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')),
                  mock.patch.object(supervisor, 'HEARTBEAT', os.path.join(sup, 'heartbeat.json')),
                  mock.patch.object(run, 'base_command', return_value=PIPX)):
            p.start(); self.addCleanup(p.stop)
        os.makedirs(sup, exist_ok=True)
        self.addCleanup(backends.use, None)
        self.addCleanup(backends._cache.clear)

    def run_cli(self, *args):
        out = io.StringIO()
        rc = run.cli(list(args), out=out)
        return rc, out.getvalue()

    def queue(self):
        try:
            return _fsutil._rj(supervisor.QUEUE)
        except FileNotFoundError:
            return {}

    def start_tab(self, backend, *extra):
        fake = FakeBackend(); backends.use(fake)
        rc, out = self.run_cli(self.goal, '--backend', backend, '--cwd', self.repo, '--permission-mode', 'auto',
                               '--max-cycles', '25', '--for', '6h', *extra)
        self.assertEqual(rc, 0, out)
        (_m, _cwd, typed, _name), = [c for c in fake.calls if c[0] == 'new_tab']
        return typed, out


class ShortLine(Base):
    def test_the_full_line_would_not_fit_but_the_typed_one_does(self):
        ns = argparse_ns()
        full = run.tab_command(ns, self.goal, 'cmux', self.repo, PIPX)
        self.assertGreater(len(full.encode()), 1024, 'the fixture reproduces the 1 Dec cut')
        for backend in ('cmux', 'tmux', 'herdr'):
            with self.subTest(backend=backend):
                typed, out = self.start_tab(backend)
                self.assertLess(len(typed.encode()), 1000, typed)
                words = shlex.split(typed)
                self.assertEqual(words[:2], ['exec', 'sh'])
                script = words[2]
                self.assertTrue(script.startswith(os.path.join(self.state, 'launch') + os.sep), script)
                body = _fsutil._r(script)
                self.assertIn(f'--backend {backend}', body)
                self.assertIn(shlex.quote(self.repo), body)
                tab = out.split('tab ', 1)[1].split()[0]
                self.assertEqual(self.queue()['tabs'][tab]['launch'], script)

    def test_each_backend_sends_only_the_short_line(self):
        typed = run.launch_line(run.write_launch(self.goal, run.tab_command(
            argparse_ns(), self.goal, 'cmux', self.repo, PIPX)))
        from nightlane.backends.cmux import CmuxBackend
        from nightlane.backends.tmux import TmuxBackend
        from nightlane.backends.herdr import HerdrBackend
        ok = subprocess.CompletedProcess([], 0, 'OK surface:1\n', '')
        sent = []
        c = CmuxBackend()
        with mock.patch.object(c, 'run', side_effect=lambda *a, **k: sent.append(a) or ok), \
                mock.patch('nightlane.backends.cmux_group.enabled', return_value=False):
            self.assertTrue(c.new_tab(cwd=self.repo, command=typed, name='n'))
        tm = TmuxBackend(socket=os.path.join(self.tmp, 'sock'))
        with mock.patch.object(tm, 'run', side_effect=lambda *a, **k: sent.append(a) or
                               subprocess.CompletedProcess([], 0, '%5\n', '')):
            self.assertEqual(tm.new_tab(cwd=self.repo, command=typed, name='n'), '%5')
        h = HerdrBackend(socket=os.path.join(self.tmp, 'h.sock'))

        def call(method, params=None, timeout=None):
            sent.append((method, params))
            return {'root_pane': {'pane_id': 'p1'}} if method == 'tab.create' else {}
        with mock.patch.object(h, 'call', side_effect=call), mock.patch.object(h, '_enter', return_value=True), \
                mock.patch('time.sleep'):
            self.assertEqual(h.new_tab(cwd=self.repo, command=typed, name='n'), 'p1')
        texts = [x for a in sent for x in (a if isinstance(a, tuple) else ()) if isinstance(x, str)]
        texts += [p.get('text') for m, p in (a for a in sent if len(a) == 2 and isinstance(a[1], dict))
                  if p and p.get('text')]
        self.assertIn(typed, texts)
        for x in texts:
            self.assertLess(len(x.encode()), 1000, x)

    def test_the_script_runs_the_same_argv_as_the_old_line(self):
        dump = os.path.join(self.tmp, 'dump.py')
        _fsutil._w(dump, DUMP)
        agent = f'{shlex.quote(sys.executable)} {shlex.quote(dump)}'
        ns = argparse_ns(agent_cmd=agent)
        full = run.tab_command(ns, self.goal, 'cmux', self.repo, PIPX)
        typed = run.launch_line(run.write_launch(self.goal, full))
        outs = []
        for line in (full, typed):
            to = os.path.join(self.tmp, f'out{len(outs)}.json')
            subprocess.run(['sh', '-c', line], env=dict(os.environ, DUMP_TO=to), check=True, timeout=30,
                           stdin=subprocess.DEVNULL, cwd=self.tmp)
            outs.append(_fsutil._rj(to))
        self.assertEqual(outs[0], outs[1])
        self.assertEqual(outs[1]['cwd'], self.repo)
        self.assertEqual((outs[1]['backend'], outs[1]['run']), ('cmux', '1'))
        self.assertIn(f'start {self.goal}', outs[1]['argv'][-1])

    def test_dry_run_shows_both_and_writes_nothing(self):
        backends.use(FakeBackend())
        rc, out = self.run_cli(self.goal, '--backend', 'cmux', '--cwd', self.repo, '--dry-run', '--verbose')
        self.assertEqual(rc, 0, out)
        self.assertIn('command: cd ', out)
        typed = out.split('typed:   ', 1)[1].splitlines()[0]
        self.assertLess(len(typed.encode()), 1000)
        self.assertFalse(os.path.exists(os.path.join(self.state, 'launch')))


class FailedStart(Base):
    def tick(self, at):
        with mock.patch.object(core, 'notify') as n:
            supervisor.tick(at)
        return n

    def entry(self):
        typed, out = self.start_tab('cmux')
        tab = out.split('tab ', 1)[1].split()[0]
        return tab, self.queue()['tabs'][tab]

    def status_all(self):
        o = io.StringIO()
        with mock.patch('sys.stdout', o):
            core.cli(["status", "--all"])
        return o.getvalue()

    def test_no_lane_file_after_a_minute_alerts_once_and_status_says_so(self):
        tab, e = self.entry()
        self.assertFalse(self.tick(e['ts'] + 30).called, 'too early')
        n = self.tick(e['ts'] + 61)
        self.assertEqual(n.call_count, 1)
        msg = n.call_args[0][0]
        self.assertIn('did not start', msg)
        self.assertIn(os.path.basename(self.goal), msg)
        self.assertFalse(self.tick(e['ts'] + 200).called, 'one alert, not one per tick')
        st = self.status_all()
        self.assertIn('not started', st)
        self.assertIn(os.path.basename(self.goal), st)
        self.assertIn(tab, st)

    def test_a_lane_that_started_is_not_an_alert(self):
        tab, e = self.entry()
        _fsutil._wj(os.path.join(self.state, f'{tab}.json'), {
            'status': 'running', 'goal': self.goal, 'deadline': '2099-01-01T00:00:00', 'cycle': 1,
            'max_cycles': 25, 'backend': 'cmux'})
        n = self.tick(e['ts'] + 61)
        self.assertFalse([c for c in n.call_args_list if 'did not start' in c[0][0]])
        self.assertNotIn('not started', self.status_all())

    def test_tabs_without_a_launch_record_are_ignored(self):
        with supervisor.queue_locked() as q:
            q['tabs'] = {'%3': {'backend': 'tmux', 'socket': None, 'ts': 1}}  # the manager tab
        self.assertFalse(self.tick(10_000).called)


def argparse_ns(**kw):
    d = dict(for_='6h', until=None, max_cycles=25, max_agents=3, allow_push=False, agent_cmd=None, model=None,
             permission_mode='auto')
    d.update(kw)
    return run.argparse.Namespace(**d)


if __name__ == '__main__':
    unittest.main()
