"""fix-disaster-recovery U1 (W115): record what recovery needs. `start` stores `launch` = {cwd, env (the keys
nightlane set), permission_mode, agent}; every hook on a live lane stores the agent's `session_id` as
`agent_session` (a /clear gives a new id, so the newest wins); a hook in the registered manager tab stores
`manager_session` in the supervisor queue. An old state without either still loads and works."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from _fsutil import _rj, _w, _wj  # noqa: E402

HOOK = os.path.join(HERE, '..', 'nightlane', 'core.py')


class RecordWhatRecoveryNeeds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home')
        os.makedirs(self.home)
        self.env = dict(os.environ, HOME=self.home, NIGHTLANE_STATE_DIR=os.path.join(self.tmp, 'state'),
                        NIGHTLANE_DASHBOARD_DIR=os.path.join(self.tmp, 'dash'), CMUX_SURFACE_ID='SURF-REC',
                        NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_NO_CAFFEINATE='1',
                        NIGHTLANE_SUP_NO_DAEMON='1', NIGHTLANE_CONFIG=os.devnull)
        for k in ('TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV', 'NIGHTLANE_BACKEND', 'CMUX_WORKSPACE_ID',
                  'CLAUDE_CODE_RETRY_WATCHDOG', 'NIGHTLANE_RUN', 'NIGHTLANE_PERMISSION_MODE', 'VIRTUAL_ENV'):
            self.env.pop(k, None)
        self.work = os.path.join(self.tmp, 'work')
        os.makedirs(self.work)
        self.goal = os.path.join(self.work, 'NIGHTLANE-x.md')
        _w(self.goal, '# goal\n- [ ] U1 a\n')
        self.state_file = os.path.join(self.env['NIGHTLANE_STATE_DIR'], 'SURF-REC.json')

    def run_(self, *args, stdin='', **env):
        e = dict(self.env, **env)
        return subprocess.run([sys.executable, HOOK, *args], input=stdin, capture_output=True, text=True, env=e,
                              cwd=self.work)

    def start(self, **env):
        r = self.run_('start', self.goal, '--no-baseline', **env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return _rj(self.state_file)

    def test_start_records_the_launch(self):
        st = self.start(NIGHTLANE_RUN='1', NIGHTLANE_PERMISSION_MODE='auto', NIGHTLANE_BACKEND='cmux',
                        CLAUDE_CODE_RETRY_WATCHDOG='1', VIRTUAL_ENV='/v/env', UNRELATED_SECRET='x')
        launch = st['launch']
        self.assertEqual(os.path.realpath(launch['cwd']), os.path.realpath(self.work))
        self.assertEqual(launch['permission_mode'], 'auto')
        self.assertEqual(launch['agent'], 'claude')
        self.assertEqual(launch['env'], {'NIGHTLANE_BACKEND': 'cmux', 'CLAUDE_CODE_RETRY_WATCHDOG': '1',
                                         'NIGHTLANE_RUN': '1', 'NIGHTLANE_PERMISSION_MODE': 'auto',
                                         'VIRTUAL_ENV': '/v/env'})
        self.assertNotIn('UNRELATED_SECRET', json.dumps(st))

    def test_start_by_hand_records_no_mode(self):
        launch = self.start()['launch']
        self.assertIsNone(launch['permission_mode'])
        self.assertEqual(launch['env'], {})

    def test_agent_from_the_configured_command(self):
        self.assertEqual(self.start(NIGHTLANE_AGENT_CMD='codex --full-auto')['launch']['agent'], 'codex')

    def test_a_hook_records_the_session_and_the_newest_wins(self):
        self.start()
        r = self.run_('hook-tool', stdin=json.dumps({'session_id': 'sess-1', 'cwd': self.work}))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(_rj(self.state_file)['agent_session'], 'sess-1')
        self.run_('hook-prompt', stdin=json.dumps({'session_id': 'sess-2', 'prompt': 'hi'}))
        self.assertEqual(_rj(self.state_file)['agent_session'], 'sess-2')
        self.run_('hook-tool', stdin=json.dumps({'cwd': self.work}))  # no id → the recorded one stays
        self.assertEqual(_rj(self.state_file)['agent_session'], 'sess-2')

    def test_a_finished_lane_is_not_rewritten(self):
        st = self.start()
        st['status'] = 'finished'
        _wj(self.state_file, st)
        self.run_('hook-tool', stdin=json.dumps({'session_id': 'late'}))
        self.assertNotIn('agent_session', _rj(self.state_file))

    def test_an_old_state_without_the_records_still_loads(self):
        os.makedirs(self.env['NIGHTLANE_STATE_DIR'])
        _wj(self.state_file, {'status': 'running', 'goal': self.goal, 'progress': self.goal[:-3] + '-PROGRESS.md',
                              'cycle': 2, 'max_cycles': 5, 'max_agents': 3, 'agents_this_cycle': 0,
                              'deadline': '2099-01-01T00:00:00', 'surface': 'SURF-REC', 'cycle_started': 1})
        r = self.run_('status')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.run_('hook-tool', stdin=json.dumps({'session_id': 'sess-9'}))
        st = _rj(self.state_file)
        self.assertEqual(st['agent_session'], 'sess-9')
        self.assertNotIn('launch', st)

    def test_the_registered_manager_records_its_session(self):
        sup = os.path.join(self.env['NIGHTLANE_STATE_DIR'], 'supervisor')
        os.makedirs(sup)
        _wj(os.path.join(sup, 'queue.json'), {'chains': {}, 'manager_surface': 'SURF-MGR'})
        r = self.run_('hook-prompt', stdin=json.dumps({'session_id': 'mgr-1', 'prompt': 'hello'}),
                      CMUX_SURFACE_ID='SURF-MGR')
        self.assertEqual(r.returncode, 0, r.stderr)
        q = _rj(os.path.join(sup, 'queue.json'))
        self.assertEqual(q['manager_session'], 'mgr-1')
        self.assertEqual(q['manager_surface'], 'SURF-MGR')
        # another tab's hook never writes the manager's id
        self.run_('hook-prompt', stdin=json.dumps({'session_id': 'other', 'prompt': 'x'}), CMUX_SURFACE_ID='SURF-X')
        self.assertEqual(_rj(os.path.join(sup, 'queue.json'))['manager_session'], 'mgr-1')


if __name__ == '__main__':
    unittest.main()
