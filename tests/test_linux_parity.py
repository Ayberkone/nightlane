"""Linux parity — `supervisor install-systemd` (the launchd twin), `systemd-inhibit` in place of
`caffeinate`, and the supervisor's watchdog that restarts a live headless lane whose runner process died."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, subprocess, sys, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_headless import Base, git, write  # noqa: E402
from nightlane import core, headless, supervisor  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
from _fsutil import _r  # noqa: E402


def dead_pid():
    p = subprocess.Popen([sys.executable, '-c', 'pass'])
    p.wait()
    return p.pid


class Awake(unittest.TestCase):
    def test_macos_uses_caffeinate(self):
        self.assertEqual(core.awake_argv(600, 'darwin', lambda c: None), ['caffeinate', '-i', '-t', '600'])

    def test_linux_uses_systemd_inhibit_when_present(self):
        argv = core.awake_argv(600, 'linux', lambda c: f'/usr/bin/{c}')
        self.assertEqual(argv[0], 'systemd-inhibit')
        self.assertIn('--what=idle:sleep', argv)
        self.assertIn('--mode=block', argv)
        self.assertEqual(argv[-2:], ['sleep', '600'])

    def test_no_systemd_or_other_os_does_nothing(self):
        self.assertIsNone(core.awake_argv(600, 'linux', lambda c: None))
        self.assertIsNone(core.awake_argv(600, 'win32', lambda c: 'x'))

    def test_keep_awake_spawns_the_inhibitor_and_release_kills_it(self):
        st = {'deadline': (core.now().replace(microsecond=0) + core.dt.timedelta(hours=1)).isoformat()}
        env = {k: v for k, v in os.environ.items() if k not in ('NIGHTLANE_DRY_SPAWN', 'NIGHTLANE_NO_CAFFEINATE')}
        fake = mock.Mock(pid=4242)
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(core, 'awake_argv', return_value=['systemd-inhibit', 'sleep', '3600']) as aw, \
                mock.patch.object(core.subprocess, 'Popen', return_value=fake) as po, \
                mock.patch.object(core.os, 'kill') as kill:
            core.keep_awake(st)
            self.assertEqual(st['caffeinate_pid'], 4242)
            self.assertEqual(po.call_args[0][0][0], 'systemd-inhibit')
            self.assertTrue(3500 < aw.call_args[0][0] <= 3600)
            core.release_awake(st)
            kill.assert_called_once_with(4242, 15)
        self.assertNotIn('caffeinate_pid', st)

    def test_keep_awake_survives_a_missing_binary(self):
        st = {'deadline': (core.now() + core.dt.timedelta(hours=1)).isoformat(timespec='seconds')}
        env = {k: v for k, v in os.environ.items() if k not in ('NIGHTLANE_DRY_SPAWN', 'NIGHTLANE_NO_CAFFEINATE')}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(core, 'awake_argv', return_value=['no-such-inhibitor-xyz']):
            core.keep_awake(st)
        self.assertNotIn('caffeinate_pid', st)


class Systemd(unittest.TestCase):
    def test_unit_runs_the_supervisor_forever_with_restart(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_STATE_DIR': '/srv/ap state', 'PATH': '/usr/bin:/bin'}):
            unit = supervisor.systemd_unit()
        lines = unit.splitlines()
        self.assertIn('[Service]', lines)
        self.assertIn('Restart=always', lines)
        self.assertIn('WantedBy=default.target', lines)
        exec_line = next(l for l in lines if l.startswith('ExecStart='))
        self.assertTrue(exec_line.endswith('supervisor.py" "run"'), exec_line)
        self.assertIn('Environment="NIGHTLANE_STATE_DIR=/srv/ap state"', lines)
        self.assertIn('Environment="NIGHTLANE_SUP_FOREVER=1"', lines)
        self.assertIn('Environment="PATH=/usr/bin:/bin"', lines)

    def test_quoting_escapes_specifiers_quotes_and_dollars(self):
        self.assertEqual(supervisor._sd_quote('a"b%c\\d'), '"a\\"b%%c\\\\d"')
        self.assertEqual(supervisor._sd_quote('$HOME', True), '"$$HOME"')
        self.assertEqual(supervisor._sd_quote('$HOME'), '"$HOME"')

    def test_install_writes_the_unit_and_does_not_enable_it(self):
        import tempfile
        d = os.path.join(tempfile.mkdtemp(), 'systemd', 'user')
        sup = os.path.join(tempfile.mkdtemp(), 'supervisor')
        out = io.StringIO()
        with mock.patch.object(supervisor, 'SUP_DIR', sup), mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')), \
                mock.patch('sys.stdout', out), mock.patch.object(supervisor.subprocess, 'run') as run:
            rc = supervisor.cli(['install-systemd', '--dir', d])
        self.assertEqual(rc, 0)
        run.assert_not_called()
        self.assertEqual(os.listdir(d), ['nightlane-supervisor.service'])  # no temp file left
        with open(os.path.join(d, 'nightlane-supervisor.service')) as f:
            self.assertIn(f'StandardOutput=append:{os.path.join(sup, "log")}', f.read())
        self.assertIn('systemctl --user enable --now nightlane-supervisor.service', out.getvalue())
        self.assertIn('loginctl enable-linger', out.getvalue())
        self.assertTrue(os.path.isdir(sup))

    def test_default_dir_follows_xdg_config_home(self):
        import tempfile
        x = tempfile.mkdtemp()
        sup = os.path.join(x, 'sup')
        with mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': x}), mock.patch.object(supervisor, 'SUP_DIR', sup), \
                mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')), mock.patch('sys.stdout', io.StringIO()):
            os.environ.pop('NIGHTLANE_SYSTEMD_DIR', None)
            supervisor.install_systemd([])
        self.assertTrue(os.path.exists(os.path.join(x, 'systemd', 'user', 'nightlane-supervisor.service')))


class WatchdogBase(Base):
    """The watchdog fixtures (no tests): a lane in a temp state dir, a patched supervisor, `slog()`."""
    def setUp(self):
        super().setUp()
        sup = os.path.join(self.state, 'supervisor')
        self.sup_patches = [mock.patch.object(supervisor, 'SUP_DIR', sup),
                            mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')),
                            mock.patch.object(supervisor.ap, 'STATE_DIR', self.state),
                            mock.patch.object(supervisor.random, 'uniform', return_value=0),
                            mock.patch.object(supervisor, 'BACKOFF', 180), mock.patch.object(supervisor, 'QUAR_MAX', 4),
                            mock.patch.object(supervisor, 'QUAR_WINDOW', 7200),
                            mock.patch.object(supervisor, 'WATCHDOG_GRACE', 120)]
        for p in self.sup_patches:
            p.start()
        self.s = headless.lane_id(self.goal)
        self.at = time.time()

    def tearDown(self):
        for p in self.sup_patches:
            p.stop()
        super().tearDown()

    def lane(self, **kw):
        st = {'status': 'running', 'backend': 'headless', 'goal': self.goal, 'cwd': self.repo, 'cycle': 2,
              'max_cycles': 7, 'max_agents': 2, 'runner_pid': dead_pid(), 'heartbeat': int(self.at - 600),
              'deadline': (core.now() + core.dt.timedelta(hours=2)).isoformat(timespec='seconds'),
              'progress': self.goal[:-3] + '-PROGRESS.md', 'surface': self.s, 'workspace': None}
        st.update(kw)
        core.save(st, self.s)
        return core.load(self.s)

    def slog(self):
        p = os.path.join(self.state, 'supervisor', 'log')
        return _r(p) if os.path.exists(p) else ''


class Watchdog(WatchdogBase):

    def test_respawn_argv_carries_the_lane_flags(self):
        st = self.lane(model='sonnet', permission_mode='acceptEdits', agent='codex', allow_push=True)
        argv = headless.respawn_argv(st)
        from nightlane import SAFE_PATH  # `-P` on 3.11+
        n = len(SAFE_PATH)
        self.assertEqual(argv[1:5 + n], SAFE_PATH + ['-m', 'nightlane', 'headless', self.goal])
        for pair in (['--max-cycles', '7'], ['--max-agents', '2'], ['--cwd', self.repo], ['--model', 'sonnet'],
                     ['--permission-mode', 'acceptEdits'], ['--agent', 'codex']):
            i = argv.index(pair[0])
            self.assertEqual(argv[i:i + 2], pair)
        self.assertIn('--allow-push', argv)
        self.assertNotIn('--for', argv)  # the deadline lives in the state; `start` keeps it

    def test_dead_runner_is_restarted(self):
        st = self.lane()
        self.assertEqual(supervisor.watchdog(self.s, st, {}, self.at), 'restart')
        self.assertIn(f'DRY watchdog restart {self.s}', self.slog())

    def test_skips(self):
        m = {}
        self.assertIsNone(supervisor.watchdog(self.s, self.lane(runner_pid=os.getpid(), heartbeat=int(self.at)),
                                              m, self.at))  # alive (U27: a live pid with a fresh beat)
        self.assertIsNone(supervisor.watchdog(self.s, self.lane(interrupted=1), m, self.at))  # ctrl-c
        self.assertIsNone(supervisor.watchdog(self.s, self.lane(status='finished'), m, self.at))
        self.assertIsNone(supervisor.watchdog(self.s, self.lane(status='blocked'), m, self.at))
        past = (core.now() - core.dt.timedelta(minutes=1)).isoformat(timespec='seconds')
        self.assertIsNone(supervisor.watchdog(self.s, self.lane(deadline=past), m, self.at))
        self.assertEqual(supervisor.watchdog(self.s, self.lane(heartbeat=int(self.at) - 5), m, self.at), 'wait')
        self.assertEqual(supervisor.watchdog(self.s, self.lane(), m, self.at, hold='slept'), 'wait')
        with mock.patch.dict(os.environ, {'NIGHTLANE_SUP_WATCHDOG': '0'}):
            self.assertIsNone(supervisor.watchdog(self.s, self.lane(), m, self.at))
        self.assertNotIn('watchdog restart', self.slog())

    def test_backoff_then_quarantine_when_it_keeps_dying(self):
        m, at, acts = {}, self.at, []
        for _ in range(supervisor.QUAR_MAX + 1):
            acts.append(supervisor.watchdog(self.s, self.lane(), m, at))
            self.assertEqual(supervisor.watchdog(self.s, self.lane(), m, at + 1), 'backoff')
            at = m['next_restart'] + 1
        self.assertEqual(acts, ['restart'] * (supervisor.QUAR_MAX + 1))
        self.assertEqual(supervisor.watchdog(self.s, self.lane(), m, at), 'quarantined')
        self.assertEqual(core.load(self.s)['status'], 'quarantined')

    def test_tick_runs_the_watchdog_for_headless_lanes(self):
        self.lane()
        with mock.patch.object(supervisor, 'QUEUE', os.path.join(self.state, 'q.json')), \
                mock.patch.object(supervisor, 'MEM', os.path.join(self.state, 'm.json')), \
                mock.patch.object(supervisor, 'refresh_sidebar'), mock.patch.object(supervisor, 'morning_report'), \
                mock.patch.object(supervisor, 'tidy_manager'):
            supervisor.tick()
        self.assertIn(f'DRY watchdog restart {self.s}', self.slog())

    def test_ctrl_c_marks_the_lane_interrupted_and_a_rerun_clears_it(self):
        self.steps({'result': 'x\nNIGHTLANE: CONTINUE'})
        with mock.patch.object(headless.Runner, 'run', side_effect=KeyboardInterrupt):
            rc, _out, st = self.run_lane()
        self.assertEqual(rc, 130)
        self.assertTrue(st['interrupted'])
        self.assertIsNone(supervisor.watchdog(self.s, dict(st, runner_pid=dead_pid(), heartbeat=0), {}, self.at))
        with mock.patch.object(headless.Runner, 'run', return_value=0):
            _rc, _out, st = self.run_lane()
        self.assertNotIn('interrupted', st)

    def test_real_restart_continues_the_lane_at_its_cycle(self):
        """End to end: a lane whose runner is gone at cycle 2 → the watchdog starts a real detached runner, which
        picks the lane up at cycle 2 with the fake agent, finishes it, and logs to <lane>.runner.log."""
        write(self.goal, '# goal\n- [ ] U1 a\n')  # one unit: its DONE is a real one
        self.steps({'commit': True, 'tick': True, 'next': 'U2', 'result': 'did U1\nNIGHTLANE: DONE'})
        self.lane(start_sha=git(self.repo, 'rev-parse', 'HEAD'), start_units=0, started=core.now().isoformat(),
                  cycle_started=time.time(), agents_this_cycle=0)
        env = {'NIGHTLANE_STATE_DIR': self.state, 'NIGHTLANE_NO_CAFFEINATE': '1'}
        procs, real_spawn = [], headless.spawn

        def spawn(*a, **kw):  # keep the detached runner so the test reaps it (no 'still running' ResourceWarning)
            p, logp = real_spawn(*a, **kw)
            procs.append(p)
            return p, logp

        def reap():
            for p in procs:
                try:
                    p.wait(timeout=_fsutil.scaled(30))
                except subprocess.TimeoutExpired:
                    p.kill(); p.wait()
        self.addCleanup(reap)
        with mock.patch.dict(os.environ, env), mock.patch.object(headless, 'spawn', spawn):
            os.environ.pop('NIGHTLANE_DRY_SPAWN', None)
            self.assertEqual(supervisor.watchdog(self.s, core.load(self.s), {}, self.at), 'restart')
        self.assertEqual(len(procs), 1)
        deadline = time.time() + _fsutil.scaled(60)
        while time.time() < deadline and (core.load(self.s) or {}).get('status') != 'finished':
            time.sleep(0.2)
        st = core.load(self.s)
        self.assertEqual(st['status'], 'finished', _r(os.path.join(self.state, f'{self.s}.runner.log')))
        self.assertEqual(st['cycle'], 2)
        self.assertIn('continuing lane', _r(os.path.join(self.state, f'{self.s}.runner.log')))
        self.assertIn('WATCHDOG restarted', self.slog())
        self.assertIn('restart', _r(os.path.join(self.state, f'{self.s}.log')).lower())


if __name__ == '__main__':
    unittest.main()
