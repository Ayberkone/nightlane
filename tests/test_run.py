"""`nightlane run <goal.md>` — backend choice, the tab command and its first prompt, the queue record the
supervisor reads, the hooks warning, a detached headless runner, and a real tab in a throwaway tmux server."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shlex, shutil, subprocess, sys, tempfile, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import backends, cli as apcli, core, headless, run, supervisor  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

TERM_VARS = ('CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV',
             'NIGHTLANE_LANE', 'NIGHTLANE_BACKEND', 'NIGHTLANE_AGENT_CMD')
TMUX = shutil.which('tmux')


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home'); os.makedirs(self.home)
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'repo'); os.makedirs(self.repo)
        self.goal = os.path.join(self.repo, 'NIGHTLANE-demo.md')
        with open(self.goal, 'w') as f:
            f.write('# goal\n- [ ] U1 a\n')
        envp = mock.patch.dict(os.environ, HOME=self.home, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_PROTECTED_BRANCHES='none',
                               NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_SUP_NO_DAEMON='1', NIGHTLANE_CONFIG=os.devnull)
        envp.start(); self.addCleanup(envp.stop)
        for k in TERM_VARS + ('CLAUDE_CONFIG_DIR',):
            os.environ.pop(k, None)
        with open(os.path.join(self.home, '.claude.json'), 'w') as f:  # Claude Code trusts the test repo
            json.dump({'projects': {self.repo: {'hasTrustDialogAccepted': True}}}, f)
        sup = os.path.join(self.state, 'supervisor')
        for p in (mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log'))):
            p.start(); self.addCleanup(p.stop)
        self.addCleanup(backends.use, None)
        self.addCleanup(backends._cache.clear)

    def run_cli(self, *args):
        out = io.StringIO()
        rc = run.cli(list(args), out=out)
        return rc, out.getvalue()

    def queue(self):
        try:
            with open(supervisor.QUEUE) as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def wire_hooks(self):
        os.makedirs(os.path.join(self.repo, '.claude'))
        with open(os.path.join(self.repo, '.claude', 'settings.json'), 'w') as f:
            json.dump({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'nightlane hook-stop'}]}]}}, f)


class Pick(Base):
    def test_order(self):
        none = lambda exe: None  # noqa: E731
        self.assertEqual(run.pick_backend('herdr', env={}, which=none), 'herdr')
        self.assertEqual(run.pick_backend(None, env={'TMUX': '/s,1,0', 'TMUX_PANE': '%1'}, which=none), 'tmux')
        self.assertEqual(run.pick_backend(None, env={'CMUX_SURFACE_ID': 'x', 'TMUX': '/s', 'TMUX_PANE': '%1'},
                                          which=none), 'cmux')
        # U12: an installed but unused cmux/tmux is not picked from a plain shell (README: no terminal → headless)
        self.assertEqual(run.pick_backend(None, env={}, which=lambda e: '/bin/' + e if e == 'tmux' else None),
                         'headless')
        self.assertEqual(run.pick_backend(None, env={}, which=lambda e: '/bin/' + e), 'headless')
        self.assertEqual(run.pick_backend(None, env={}, which=none), 'headless')
        with mock.patch.dict(os.environ, NIGHTLANE_BACKEND='headless'):
            self.assertEqual(run.pick_backend(None, env={'TMUX': '/s', 'TMUX_PANE': '%1'}, which=none), 'headless')


class TabCommand(Base):
    def test_dry_run_prints_a_shell_line_that_starts_the_lane(self):
        rc, out = self.run_cli(self.goal, '--backend', 'tmux', '--for', '6h', '--max-cycles', '9', '--model', 'opus',
                               '--permission-mode', 'acceptEdits', '--cwd', self.repo, '--dry-run', '--verbose')
        self.assertEqual(rc, 0, out)
        cmd = out.split('command: ', 1)[1].strip()
        words = shlex.split(cmd)
        self.assertEqual(words[:2], ['cd', self.repo])
        self.assertIn('NIGHTLANE_BACKEND=tmux', words)
        self.assertIn('CLAUDE_CODE_RETRY_WATCHDOG=1', words)
        i = words.index('exec')
        self.assertEqual(words[i + 1:i + 6], ['claude', '--model', 'opus', '--permission-mode', 'acceptEdits'])
        prompt = words[i + 6]
        self.assertEqual(len(words), i + 7, 'the first prompt is one argument')
        self.assertIn(f'start {self.goal} --for 6h --max-cycles 9 --max-agents 3 --backend tmux`', prompt)
        self.assertIn('NIGHTLANE: CONTINUE or NIGHTLANE: DONE', prompt)
        self.assertEqual(self.queue(), {}, 'a dry run records nothing')

    def test_goal_paths_with_spaces_survive_both_quotings(self):
        goal = os.path.join(self.repo, 'my goal.md')
        shutil.copy(self.goal, goal)
        rc, out = self.run_cli(goal, '--backend', 'cmux', '--dry-run', '--verbose')
        prompt = shlex.split(out.split('command: ', 1)[1])[-1]
        start = prompt.split("`", 2)[1]
        self.assertIn(goal, shlex.split(start))

    def test_bad_input(self):
        self.assertEqual(self.run_cli(os.path.join(self.repo, 'nope.md'))[0], 2)
        self.assertEqual(self.run_cli(self.goal, '--for', 'soon', '--dry-run', '--verbose')[0], 2)
        self.assertEqual(self.run_cli(self.goal, '--backend', 'tmux', '--foreground')[0], 2)

    def test_cli_entry(self):
        out = io.StringIO()
        with mock.patch('sys.stdout', out):
            self.assertEqual(apcli.main(['run', self.goal, '--backend', 'headless', '--dry-run', '--verbose']), 0)
        self.assertIn('nightlane headless', out.getvalue().replace("'", ''))
        with mock.patch('sys.stdout', io.StringIO()) as o:
            apcli.main(['--help'])
        self.assertIn('run <goal.md>', o.getvalue())


class OpenTab(Base):
    def test_opens_a_tab_and_records_its_backend_for_the_supervisor(self):
        self.wire_hooks()
        fake = FakeBackend(); backends.use(fake)
        rc, out = self.run_cli(self.goal, '--backend', 'tmux', '--cwd', self.repo, '--permission-mode', 'acceptEdits')
        self.assertEqual(rc, 0, out)
        (_m, cwd, cmd, name), = [c for c in fake.calls if c[0] == 'new_tab']
        self.assertEqual((cwd, name), (self.repo, 'nightlane NIGHTLANE-demo'))
        self.assertEqual(shlex.split(cmd)[:2], ['exec', 'sh'])  # a short typed line; the launch is a script
        with open(shlex.split(cmd)[2]) as f:
            self.assertIn('--backend tmux', f.read())
        self.assertNotIn('warning', out)
        tab = out.split('tab ', 1)[1].split()[0]
        self.assertEqual(self.queue()['tabs'][tab]['backend'], 'tmux')
        self.assertEqual(self.queue()['tabs'][tab]['goal'], self.goal)

    def test_supervisor_reaches_a_recorded_tab_without_a_lane_file(self):
        with supervisor.queue_locked() as q:
            q['tabs'] = {'%7': {'backend': 'tmux', 'socket': '/tmp/sock-x'}}
        b = supervisor.bk('%7')
        self.assertEqual((b.name, b.socket), ('tmux', '/tmp/sock-x'))
        self.assertEqual(supervisor.bk('%8').name, 'cmux', 'unknown tabs keep the default selection')

    def test_manager_in_tmux_records_its_backend(self):
        with mock.patch.dict(os.environ, TMUX='/tmp/s-mgr,1,0', TMUX_PANE='%3'):
            self.assertEqual(supervisor.cli(['manager', '%3']), 0)
        q = self.queue()
        self.assertEqual(q['manager_surface'], '%3')
        self.assertEqual(q['tabs']['%3'], {'backend': 'tmux', 'socket': '/tmp/s-mgr', 'ts': q['tabs']['%3']['ts']})
        self.assertEqual(supervisor.bk('%3').name, 'tmux')

    def test_warns_when_hooks_are_not_wired(self):
        backends.use(FakeBackend())
        rc, out = self.run_cli(self.goal, '--backend', 'cmux', '--cwd', self.repo)
        self.assertEqual(rc, 0)
        self.assertIn('nightlane init', out)

    def test_a_tab_that_cannot_open_is_an_error(self):
        backends.use(FakeBackend(refuse=()))
        with mock.patch.object(FakeBackend, 'new_tab', return_value=None):
            rc, out = self.run_cli(self.goal, '--backend', 'herdr', '--cwd', self.repo)
        self.assertEqual(rc, 1)
        # the backend answers (its ping is fine): a real error, not an outage, so no headless advice (22 Dec)
        self.assertIn('answers but opened none', out)
        self.assertNotIn('--backend headless', out)
        self.assertEqual(self.queue(), {})


AGENT = r'''#!/usr/bin/env python3
import json, os, sys, time
open(os.environ["FAKE_LOG"], "a").write(json.dumps({"argv": sys.argv[1:], "lane": os.environ.get("NIGHTLANE_LANE"),
                                                     "ppid": os.getppid()}) + "\n")
print(json.dumps({"type": "result", "is_error": False, "result": "nothing left\nNIGHTLANE: DONE",
                  "session_id": "s1", "num_turns": 1, "total_cost_usd": 0.0, "usage": {}}))
'''


class Headless(Base):
    @staticmethod
    def read(p):
        if not os.path.exists(p):
            return ''
        with open(p) as f:
            return f.read()

    def test_detached_runner_survives_us_and_finishes_the_lane(self):
        agent = os.path.join(self.tmp, 'agent.py')
        with open(agent, 'w') as f:
            f.write(AGENT)
        alog = os.path.join(self.tmp, 'agent.jsonl')
        os.environ['FAKE_LOG'] = alog
        rc, out = self.run_cli(self.goal, '--backend', 'headless', '--for', '1h', '--cwd', self.repo,
                               '--agent-cmd', f'{sys.executable} {agent}')
        self.assertEqual(rc, 0, out)
        lane = headless.lane_id(self.goal)
        self.assertIn(f'NIGHTLANE_LANE={lane}', out)
        logp = os.path.join(self.state, f'{lane}.runner.log')
        end = time.time() + _fsutil.scaled(30)
        st = None
        while time.time() < end:
            st = core.load(lane)
            if st and st.get('status') == 'finished':
                break
            time.sleep(0.2)
        self.assertEqual((st or {}).get('status'), 'finished', self.read(logp))
        self.assertNotEqual(st['runner_pid'], os.getpid(), 'the runner is its own process')
        self.assertEqual(st['cwd'], self.repo)
        with open(alog) as f:
            call = json.loads(f.readline())
        self.assertEqual(call['lane'], lane)
        self.assertIn('-p', call['argv'])
        self.assertIn('nightlane headless', self.read(logp))

    def test_refuses_a_second_runner(self):
        lane = headless.lane_id(self.goal)
        core.save({'status': 'running', 'goal': self.goal, 'cycle': 2, 'runner_pid': os.getpid(),
                   'heartbeat': int(time.time())}, lane)  # U27: alive = pid + fresh beat
        rc, out = self.run_cli(self.goal, '--backend', 'headless')
        self.assertEqual(rc, 1)
        self.assertIn('already running', out)


@unittest.skipUnless(TMUX, 'tmux not installed')
class RealTmux(Base):
    """A real tab in a throwaway tmux server that does not run yet (`run` from a plain shell starts it)."""
    def test_run_starts_a_server_and_the_agent_gets_the_first_prompt(self):
        server = f'nightlane-test-run-{os.getpid()}'
        os.environ['NIGHTLANE_TMUX_SERVER'] = server
        self.addCleanup(subprocess.run, [TMUX, '-L', server, 'kill-server'], capture_output=True)
        agent, seen = os.path.join(self.tmp, 'agent.sh'), os.path.join(self.tmp, 'agent.out')
        with open(agent, 'w') as f:  # writes what it was started with to a file (a screen cuts long lines off the
            # top when the repo path is long), then stays like an agent would
            f.write(f'#!/bin/sh\n{{ echo "BACKEND=$NIGHTLANE_BACKEND CWD=$(pwd)"; for a in "$@"; do echo "ARG:$a"; done; }}'
                    f' > {shlex.quote(seen)}\necho started\nexec cat\n')
        os.chmod(agent, 0o755)
        self.wire_hooks()
        rc, out = self.run_cli(self.goal, '--backend', 'tmux', '--cwd', self.repo, '--agent-cmd', agent,
                               '--for', '2h')
        self.assertEqual(rc, 0, out)
        self.assertIn(f'tmux -L {server} attach', out)
        tab = out.split('tab ', 1)[1].split()[0]
        self.assertTrue(tab.startswith('%'), tab)
        b = backends.get('tmux')
        end, got = time.time() + 10, ''
        while time.time() < end and '--backend tmux' not in got:
            got = _fsutil._r(seen) if os.path.exists(seen) else ''
            time.sleep(0.1)
        self.assertIn(f'BACKEND=tmux CWD={self.repo}', got)
        self.assertIn('ARG:Run this command: `', got)
        self.assertIn('--backend tmux', got)
        self.assertIn('started', b.read_screen(tab) or '')
        self.assertEqual(self.queue()['tabs'][tab]['backend'], 'tmux')
        self.assertEqual(supervisor.bk(tab).name, 'tmux')


if __name__ == '__main__':
    unittest.main()
