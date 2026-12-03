"""v3 U9c: `nightlane doctor` — each check's ok / warn / fail with a fix hint, read-only, exit code, CLI + JSON."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shutil, subprocess, sys, tempfile, time, unittest
from datetime import datetime, timedelta
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import cli as apcli, core, doctor, init, supervisor  # noqa: E402

TERM_VARS = ('CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV',
             'NIGHTLANE_LANE', 'NIGHTLANE_BACKEND', 'NIGHTLANE_AGENT_CMD', 'NIGHTLANE_TELEGRAM_ENV', 'HERDR_SOCKET_PATH',
             'NIGHTLANE_NOTIFY_NTFY', 'NIGHTLANE_NOTIFY_WEBHOOK', 'NIGHTLANE_NOTIFY_DESKTOP',
             'NIGHTLANE_NOTIFY_TELEGRAM_ENV')


def snapshot(root):
    out = {}
    for d, _dirs, files in os.walk(root):
        for f in files:
            p = os.path.join(d, f)
            with open(p, 'rb') as fh:
                out[p] = fh.read()
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home'); os.makedirs(self.home)
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'repo'); os.makedirs(self.repo)
        self.bin = os.path.join(self.tmp, 'bin'); os.makedirs(self.bin)
        envp = mock.patch.dict(os.environ, HOME=self.home, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_DRY_SPAWN='1',
                               NIGHTLANE_SUP_NO_DAEMON='1', NIGHTLANE_CONFIG=os.devnull)
        envp.start(); self.addCleanup(envp.stop)
        for k in TERM_VARS + ('NIGHTLANE_NO_NOTIFY',):
            os.environ.pop(k, None)
        sup = os.path.join(self.state, 'supervisor')
        for p in (mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'MEM', os.path.join(sup, 'mem.json')),
                  mock.patch.object(supervisor, 'PID', os.path.join(sup, 'pid')),
                  mock.patch.object(supervisor, 'HEARTBEAT', os.path.join(sup, 'heartbeat.json'))):
            p.start(); self.addCleanup(p.stop)

    def which(self, *have):
        return lambda exe: f'/fake/bin/{exe}' if exe in have else None

    def wire(self, subs=None, prefix='nightlane', where=None):
        subs = subs or [sub for _e, _m, sub, _t in init.HOOKS]
        evs = {sub: ev for ev, _m, sub, _t in init.HOOKS}
        hooks = {}
        for sub in subs:
            hooks.setdefault(evs[sub], []).append({'hooks': [{'type': 'command', 'command': f'{prefix} {sub}'}]})
        path = where or os.path.join(self.repo, '.claude', 'settings.json')
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            json.dump({'hooks': hooks}, f)

    def lane(self, lane, **kw):
        st = {'status': 'running', 'goal': os.path.join(self.repo, 'NIGHTLANE-x.md'), 'cycle': 3,
              'deadline': (datetime.now() + timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%S')}
        st.update(kw)
        with open(os.path.join(self.state, f'{lane}.json'), 'w') as f:
            json.dump(st, f)

    def by(self, results, name):
        return [r for r in results if r['name'] == name]


class Checks(Base):
    def test_python(self):
        self.assertEqual(doctor.c_python((3, 8, 10))['status'], doctor.FAIL)
        self.assertEqual(doctor.c_python((3, 9, 0))['status'], doctor.OK)

    def test_git(self):
        self.assertEqual(doctor.c_git(self.repo, which=self.which())['status'], doctor.FAIL)
        r = doctor.c_git(self.repo)
        self.assertEqual(r['status'], doctor.WARN)
        self.assertIn('git init', r['fix'])
        subprocess.run(['git', 'init', '-q', self.repo], check=True)
        self.assertEqual(doctor.c_git(self.repo)['status'], doctor.OK)

    def test_agent(self):
        r = doctor.c_agent(self.which())
        self.assertEqual(r['status'], doctor.FAIL)
        self.assertIn('NIGHTLANE_AGENT_CMD', r['fix'])
        r = doctor.c_agent(self.which('claude', 'codex'))
        self.assertEqual(r['status'], doctor.OK)
        self.assertIn('codex', r['detail'])
        os.environ['NIGHTLANE_AGENT_CMD'] = 'my-agent --flag'
        r = doctor.c_agent(self.which('claude'))
        self.assertEqual(r['status'], doctor.FAIL)
        self.assertIn("'my-agent'", r['fix'])
        self.assertEqual(doctor.c_agent(self.which('my-agent'))['status'], doctor.OK)

    def test_backend(self):
        self.assertIn('headless', doctor.c_backend({}, self.which())['detail'])
        self.assertEqual(doctor.c_backend({}, self.which('tmux'))['status'], doctor.OK)
        os.environ['NIGHTLANE_BACKEND'] = 'herdr'
        r = doctor.c_backend({}, self.which('tmux'))
        self.assertEqual(r['status'], doctor.FAIL)
        self.assertIn('--backend headless', r['fix'])
        os.environ['HERDR_SOCKET_PATH'] = os.path.join(self.tmp, 'no.sock')
        self.assertEqual(doctor.c_backend({}, self.which('herdr'))['status'], doctor.WARN)
        r = doctor.c_backend({'TMUX': '/x,1,0', 'TMUX_PANE': '%1'}, self.which('herdr', 'tmux'))
        self.assertIn('inside tmux', r['detail'])  # NIGHTLANE_BACKEND=herdr still wins the pick

    def test_config(self):
        p = os.path.join(self.tmp, 'c.toml')
        os.environ['NIGHTLANE_CONFIG'] = p
        self.assertEqual(doctor.c_config()['status'], doctor.OK)
        with open(p, 'w') as f:
            f.write('lang = "tr"\n')
        self.assertEqual(doctor.c_config()['status'], doctor.OK)
        with open(p, 'w') as f:
            f.write('lang = \n')
        self.assertEqual(doctor.c_config()['status'], doctor.FAIL)

    def test_state(self):
        self.assertEqual(doctor.c_state()['status'], doctor.OK)
        with mock.patch.object(core, 'STATE_DIR', os.path.join(self.state, 'a', 'b')):
            self.assertIn('created on the first lane', doctor.c_state()['detail'])


class Hooks(Base):
    def test_none_wired(self):
        [r] = doctor.c_hooks(self.repo, self.which('nightlane'))
        self.assertEqual(r['status'], doctor.FAIL)
        self.assertIn('nightlane init', r['fix'])

    def test_all_wired_any_scope(self):
        subs = [sub for _e, _m, sub, _t in init.HOOKS]
        self.wire(subs[:3])
        self.wire(subs[3:], where=os.path.join(self.home, '.claude', 'settings.json'))
        [r] = doctor.c_hooks(self.repo, self.which('nightlane'))
        self.assertEqual(r['status'], doctor.OK, r)
        self.assertIn('project, user', r['detail'])

    def test_partial(self):
        self.wire(['hook-stop', 'hook-prompt'])
        [r] = doctor.c_hooks(self.repo, self.which('nightlane'))
        self.assertEqual(r['status'], doctor.WARN)
        self.assertIn('hook-tool', r['detail'])
        self.wire(['hook-prompt'])
        [r] = doctor.c_hooks(self.repo, self.which('nightlane'))
        self.assertEqual(r['status'], doctor.FAIL)  # no Stop hook = the lane ends after cycle 1

    def test_stale_program(self):
        self.wire(prefix=os.path.join(self.tmp, 'gone', 'nightlane'))
        rs = doctor.c_hooks(self.repo, self.which('nightlane'))
        self.assertEqual([r['status'] for r in rs], [doctor.OK, doctor.FAIL])
        self.assertIn('gone', rs[1]['detail'])
        self.wire(prefix='nightlane')
        self.assertEqual(len(doctor.c_hooks(self.repo, self.which())), 2)  # bare `nightlane` not on PATH
        py = f'PYTHONPATH={ROOT} {sys.executable} -m nightlane'
        self.wire(prefix=py)
        self.assertEqual(len(doctor.c_hooks(self.repo, self.which())), 1)  # env prefix skipped, python exists

    def test_bad_json(self):
        os.makedirs(os.path.join(self.repo, '.claude'))
        with open(os.path.join(self.repo, '.claude', 'settings.json'), 'w') as f:
            f.write('{ // comment\n}')
        rs = doctor.c_hooks(self.repo, self.which('nightlane'))
        self.assertEqual(rs[0]['status'], doctor.FAIL)
        self.assertIn('strict JSON', rs[0]['fix'])

    def test_after_init(self):
        rc, _ = init.init_settings(os.path.join(self.repo, '.claude', 'settings.json'), 'nightlane')
        self.assertEqual(rc, 0)
        [r] = doctor.c_hooks(self.repo, self.which('nightlane'))
        self.assertEqual(r['status'], doctor.OK)


class Notifier(Base):
    def test_states(self):
        os.environ['NIGHTLANE_NO_NOTIFY'] = '1'
        self.assertEqual(doctor.c_notifier()[0]['status'], doctor.WARN)
        del os.environ['NIGHTLANE_NO_NOTIFY']
        env = os.path.join(self.tmp, 'tg.env')
        os.environ['NIGHTLANE_TELEGRAM_ENV'] = env
        self.assertEqual(doctor.c_notifier()[0]['status'], doctor.WARN)
        with open(env, 'w') as f:
            f.write('TG_BOT_TOKEN=secret-value\n')
        [r] = doctor.c_notifier()
        self.assertEqual(r['status'], doctor.FAIL)
        self.assertIn('TG_CHAT_ID', r['detail'])
        with open(env, 'a') as f:
            f.write('TG_CHAT_ID=42\n')
        [r] = doctor.c_notifier()
        self.assertIn(r['status'], (doctor.OK, doctor.FAIL))  # FAIL only where curl/zsh are missing
        self.assertNotIn('secret-value', json.dumps(r))


class Supervisor(Base):
    def test_not_running_nothing_to_watch(self):
        r = doctor.c_supervisor()
        self.assertEqual(r['status'], doctor.OK)
        self.assertFalse(os.path.exists(supervisor.SUP_DIR))  # read-only: no pid file created

    def test_needed_but_down(self):
        self.lane('surf-1')
        r = doctor.c_supervisor()
        self.assertEqual(r['status'], doctor.FAIL)
        self.assertIn('supervisor ensure', r['fix'])

    def test_running_and_stale(self):
        now = time.time()
        with mock.patch.object(doctor, '_pid_running', return_value=4242):
            self.assertEqual(doctor.c_supervisor(now)['status'], doctor.WARN)  # no heartbeat yet
            os.makedirs(supervisor.SUP_DIR)
            supervisor.jsave(supervisor.HEARTBEAT, {'ts': int(now - 30)})
            r = doctor.c_supervisor(now)
            self.assertEqual(r['status'], doctor.OK)
            self.assertIn('4242', r['detail'])
            supervisor.jsave(supervisor.HEARTBEAT, {'ts': int(now - 3600)})
            r = doctor.c_supervisor(now)
            self.assertEqual(r['status'], doctor.WARN)
            self.assertIn('60 min ago', r['detail'])

    def test_real_lock(self):
        import fcntl
        os.makedirs(supervisor.SUP_DIR)
        with open(supervisor.PID, 'a+') as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.write(str(os.getpid())); f.flush()
            # flock is per open file description, so a second open from this process is refused like another's
            self.assertEqual(doctor._pid_running(), os.getpid())
        self.assertIsNone(doctor._pid_running())


class Headless(Base):
    def test_dead_runner(self):
        self.assertIn('no live', doctor.c_headless()['detail'])
        self.lane('headless-x-abc123', runner_pid=os.getpid(), heartbeat=int(time.time()))  # U27: alive = pid + fresh beat
        self.assertEqual(doctor.c_headless()['status'], doctor.OK)
        p = subprocess.Popen([sys.executable, '-c', 'pass']); p.wait()
        self.lane('headless-y-def456', runner_pid=p.pid, status='paused')
        self.lane('headless-z-000000', runner_pid=p.pid, status='finished')  # finished: not flagged
        self.lane('surf-1', runner_pid=p.pid)  # a tab lane: not a headless runner
        r = doctor.c_headless()
        self.assertEqual(r['status'], doctor.FAIL)
        self.assertIn('headless-y-def456', r['detail'])
        self.assertNotIn('headless-z', r['detail'])
        self.assertNotIn('surf-1', r['detail'])
        self.assertIn('--backend headless', r['fix'])
        self.assertIn('NIGHTLANE_LANE=headless-y-def456 nightlane stop', r['fix'])


class Whole(Base):
    def test_cli_read_only_and_exit_code(self):
        subprocess.run(['git', 'init', '-q', self.repo], check=True)
        before = snapshot(self.tmp)
        out = io.StringIO()
        with mock.patch.object(doctor.shutil, 'which', self.which('git', 'claude', 'nightlane')):
            rc = doctor.cli([self.repo], out=out)
        self.assertEqual(rc, 1)  # no hooks wired
        text = out.getvalue()
        self.assertIn('✗ hooks', text)
        self.assertIn('fix: run `nightlane init', text)
        self.assertEqual(snapshot(self.tmp), before)
        self.wire()
        with open(os.path.join(self.home, '.claude.json'), 'w') as f:  # fix-first-run U2: doctor checks the login
            json.dump({'oauthAccount': {'emailAddress': 'a@b'}}, f)
        out = io.StringIO()
        os.environ['NIGHTLANE_NO_NOTIFY'] = '1'
        with mock.patch.object(doctor.shutil, 'which', self.which('git', 'claude', 'nightlane')):
            rc = doctor.cli([self.repo, '--json'], out=out)
        self.assertEqual(rc, 0, out.getvalue())
        data = json.loads(out.getvalue())
        self.assertEqual({r['name'] for r in data} >= {'python', 'git', 'agent', 'backend', 'config', 'state',
                                                        'hooks', 'notifier', 'login', 'lanes'}, True)  # no lane yet: one `lanes` line

    def test_crashing_check_is_contained(self):
        with mock.patch.object(doctor, 'c_config', side_effect=RuntimeError('boom')):
            rs = doctor.diagnose(self.repo)
        [r] = self.by(rs, 'config')
        self.assertEqual(r['status'], doctor.WARN)
        self.assertIn('boom', r['detail'])

    def test_entry_point(self):
        with mock.patch.object(doctor, 'cli', return_value=0) as m:
            self.assertEqual(apcli.main(['doctor', '--json']), 0)
        m.assert_called_once_with(['--json'])
        buf = io.StringIO()
        with mock.patch('sys.stdout', buf):
            apcli.main(['help', 'all'])
        self.assertIn('doctor [dir]', buf.getvalue())


if __name__ == '__main__':
    unittest.main()
