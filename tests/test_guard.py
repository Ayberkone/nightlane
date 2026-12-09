"""The never-push guard (`guard.pushes`, the `hook-bash` PreToolUse hook, `--allow-push`), its wiring in
`nightlane init` / the plugin, `run`'s permission-mode warning, and doctor's safety check."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shlex, shutil, subprocess, sys, tempfile, unittest
from datetime import datetime, timedelta
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import core, doctor, guard, init, run, supervisor  # noqa: E402

CORE = os.path.join(ROOT, 'nightlane', 'core.py')


class Pushes(unittest.TestCase):
    def test_push_spellings_are_caught(self):
        for cmd in ('git push', 'git push origin main', 'git push -u origin HEAD', '  git   push  ',
                    'cd repo && git push', 'git add -A; git commit -m x; git push --force',
                    'git -C /tmp/repo push', 'git -c core.sshCommand=ssh push', 'git --git-dir=.git push',
                    '/usr/bin/git push', 'GIT_TRACE=1 git push', 'env FOO=1 git push', 'sudo git push',
                    'nohup git push &', 'echo hi | git push', 'true || git push', '(cd x; git push)',
                    'echo $(git push)', 'bash -c "git push origin main"', "sh -c 'cd x && git push'",
                    'git commit -m "unterminated && git push'):
            self.assertTrue(guard.pushes(cmd), cmd)

    def test_other_commands_pass(self):
        for cmd in ('git status', 'git commit -m "never git push from a lane"', 'git log --grep push',
                    'echo git push', 'grep -rn "git push" docs', 'git stash push -m wip', 'pushd /tmp',
                    'npm run push-docs', 'git pull', '', None, 'ls # git push in a comment',
                    'python3 -c "print(1)"'):
            self.assertFalse(guard.pushes(cmd), cmd)


class Hook(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp, CMUX_SURFACE_ID='SURF-G', NIGHTLANE_DRY_SPAWN='1',
                        NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_CONFIG=os.devnull)
        for k in ('NIGHTLANE_LANE', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV', 'NIGHTLANE_BACKEND',
                  'NIGHTLANE_RUN', 'NIGHTLANE_PERMISSION_MODE'):
            self.env.pop(k, None)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-g.md')
        with open(self.goal, 'w') as f:
            f.write('# goal\n')

    def run_(self, *args, stdin='', env=None):
        return subprocess.run([sys.executable, CORE, *args], input=stdin, capture_output=True, text=True,
                              env=env or self.env)

    def bash(self, command, tool='Bash'):
        r = self.run_('hook-bash', stdin=json.dumps({'tool_name': tool, 'tool_input': {'command': command}}))
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def state(self):
        with open(os.path.join(self.tmp, 'SURF-G.json')) as f:
            return json.load(f)

    def test_no_lane_means_no_guard(self):
        self.assertEqual(self.bash('git push'), '')

    def test_live_lane_denies_push_and_logs_it(self):
        self.assertEqual(self.run_('start', self.goal, '--for', '1h').returncode, 0)
        out = json.loads(self.bash('git add -A && git push origin main'))
        hso = out['hookSpecificOutput']
        self.assertEqual((hso['hookEventName'], hso['permissionDecision']), ('PreToolUse', 'deny'))
        self.assertIn('--allow-push', hso['permissionDecisionReason'])
        self.assertEqual(self.bash('git commit -m wip'), '')
        self.assertEqual(self.bash('git push', tool='Read'), '')
        with open(os.path.join(self.tmp, 'SURF-G.log')) as f:
            self.assertIn('PUSH BLOCKED: git add -A && git push origin main', f.read())
        with open(os.path.join(self.tmp, 'SURF-G.events.jsonl')) as f:
            self.assertIn('push_blocked', f.read())
        self.assertNotIn('allow_push', self.state())

    def test_paused_lane_still_guarded_finished_lane_not(self):
        self.run_('start', self.goal, '--for', '1h')
        self.run_('pause')
        self.assertIn('deny', self.bash('git push'))
        self.run_('stop')
        self.assertEqual(self.bash('git push'), '')

    def test_allow_push_lets_it_through(self):
        self.assertEqual(self.run_('start', self.goal, '--for', '1h', '--allow-push').returncode, 0)
        self.assertTrue(self.state()['allow_push'])
        self.assertEqual(self.bash('git push'), '')

    def test_headless_lane_via_nightlane_lane_env(self):
        lane = 'headless-g-000001'
        with open(os.path.join(self.tmp, f'{lane}.json'), 'w') as f:
            json.dump({'status': 'running', 'goal': self.goal, 'cycle': 1, 'max_agents': 3}, f)
        env = dict(self.env, NIGHTLANE_LANE=lane)
        env.pop('CMUX_SURFACE_ID')
        r = self.run_('hook-bash', stdin=json.dumps({'tool_name': 'Bash', 'tool_input': {'command': 'git push'}}),
                      env=env)
        self.assertIn('"deny"', r.stdout)

    def test_bad_payloads_exit_0(self):
        self.run_('start', self.goal, '--for', '1h')
        for stdin in ('', 'not json', '[]', '{"tool_name": "Bash"}', '{"tool_name": "Bash", "tool_input": 3}'):
            r = self.run_('hook-bash', stdin=stdin)
            self.assertEqual((r.returncode, r.stdout), (0, ''), stdin)

    def test_run_env_records_launcher_and_mode(self):
        env = dict(self.env, NIGHTLANE_RUN='1', NIGHTLANE_PERMISSION_MODE='acceptEdits')
        self.assertEqual(self.run_('start', self.goal, '--for', '1h', env=env).returncode, 0)
        st = self.state()
        self.assertEqual((st['launcher'], st['permission_mode']), ('run', 'acceptEdits'))


class Wiring(unittest.TestCase):
    def test_init_adds_a_separate_bash_group(self):
        new, changes = init.merge({}, 'nightlane')
        pre = new['hooks']['PreToolUse']
        self.assertEqual([(g['matcher'], [h['command'] for h in g['hooks']]) for g in pre],
                         [('Agent|Task|Workflow', ['nightlane hook-agent']), ('Bash', ['nightlane hook-bash']),
                          ('SendMessage', ['nightlane hook-message'])])
        self.assertIn('+ hooks.PreToolUse: hook-bash', changes)

    def test_upgrade_from_settings_without_hook_bash(self):
        old, _ = init.merge({}, 'nightlane')
        old['hooks']['PreToolUse'] = [g for g in old['hooks']['PreToolUse'] if g['matcher'] != 'Bash']
        old['hooks']['PreToolUse'].insert(0, {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'mine'}]})
        self.assertFalse(init.wired(old)['hook-bash'])
        new, changes = init.merge(old, 'nightlane')
        self.assertEqual([c for c in changes if c.startswith('+ hooks')], ['+ hooks.PreToolUse: hook-bash'])
        pre = new['hooks']['PreToolUse']
        self.assertEqual(pre[0], {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'mine'}]})  # theirs kept
        self.assertEqual(pre[-1], {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'nightlane hook-bash'}]})
        self.assertTrue(all(init.wired(new).values()))

    def test_plugin_and_cli_know_hook_bash(self):
        with open(os.path.join(ROOT, 'plugins', 'nightlane', 'hooks', 'hooks.json')) as f:
            self.assertIn('hook-bash', f.read())
        from nightlane import cli as apcli
        self.assertIn('hook-bash', apcli.HOOKS)


class RunFlags(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-r.md')
        with open(self.goal, 'w') as f:
            f.write('# goal\n- [ ] U1 x\n')
        p = mock.patch.dict(os.environ, NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_STATE_DIR=self.tmp)
        p.start(); self.addCleanup(p.stop)
        for k in ('NIGHTLANE_BACKEND', 'NIGHTLANE_AGENT_CMD'):
            os.environ.pop(k, None)

    def cli(self, *args):
        out = io.StringIO()
        return run.cli(list(args), out=out), out.getvalue()

    def test_tab_dry_run_carries_allow_push_and_mode(self):
        rc, out = self.cli(self.goal, '--backend', 'tmux', '--permission-mode', 'acceptEdits', '--allow-push',
                           '--cwd', self.tmp, '--dry-run', '--verbose')
        self.assertEqual(rc, 0, out)
        words = shlex.split(out.split('command: ', 1)[1])
        self.assertIn('NIGHTLANE_RUN=1', words)
        self.assertIn('NIGHTLANE_PERMISSION_MODE=acceptEdits', words)
        self.assertIn('--backend tmux --allow-push`', words[-1])

    def test_headless_dry_run_carries_allow_push(self):
        rc, out = self.cli(self.goal, '--backend', 'headless', '--allow-push', '--cwd', self.tmp, '--dry-run', '--verbose')
        self.assertEqual(rc, 0, out)
        self.assertTrue(out.strip().endswith('--allow-push'), out)
        self.assertNotIn('NIGHTLANE_PERMISSION_MODE', run.tab_command(
            run.argparse.Namespace(for_=None, until=None, max_cycles=1, max_agents=1, allow_push=False,
                                   agent_cmd=None, model=None, permission_mode=None), self.goal, 'tmux', self.tmp, 'ap'))

    def test_warns_without_permission_mode(self):
        with mock.patch.object(run, 'run_headless', return_value=0):
            _rc, out = self.cli(self.goal, '--backend', 'headless', '--cwd', self.tmp)
            self.assertIn('no --permission-mode', out)
            _rc, out = self.cli(self.goal, '--backend', 'headless', '--cwd', self.tmp,
                                '--permission-mode', 'acceptEdits')
            self.assertNotIn('no --permission-mode', out)
            _rc, out = self.cli(self.goal, '--backend', 'headless', '--cwd', self.tmp, '--agent', 'codex')
            self.assertNotIn('no --permission-mode', out)  # the flag is Claude Code's


class Doctor(unittest.TestCase):
    def setUp(self):
        self.state = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state, True)
        p = mock.patch.object(core, 'STATE_DIR', self.state)
        p.start(); self.addCleanup(p.stop)

    def lane(self, lane, **kw):
        st = {'status': 'running', 'goal': '/x/NIGHTLANE-a.md', 'cycle': 1,
              'deadline': (datetime.now() + timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%S')}
        st.update(kw)
        with open(os.path.join(self.state, f'{lane}.json'), 'w') as f:
            json.dump(st, f)

    def test_safety_check(self):
        self.assertEqual(doctor.c_safety()['status'], doctor.OK)
        self.lane('surf-hand')  # a hand-started tab lane: its flags are unknown, not flagged
        self.lane('headless-ok', backend='headless', permission_mode='acceptEdits')
        self.lane('headless-codex', backend='headless', agent='codex')
        self.lane('headless-old', backend='headless', status='finished')
        self.assertEqual(doctor.c_safety()['status'], doctor.OK)
        self.lane('headless-bad', backend='headless')
        self.lane('surf-run', launcher='run', permission_mode=None, allow_push=True)
        rs = doctor.c_safety()
        self.assertEqual([r['status'] for r in rs], [doctor.WARN, doctor.WARN])
        self.assertIn('headless-bad', rs[0]['detail'])
        self.assertIn('surf-run', rs[0]['detail'])
        self.assertNotIn('surf-hand', rs[0]['detail'])
        self.assertIn('--permission-mode auto', rs[0]['fix'])
        self.assertIn('surf-run', rs[1]['detail'])
        self.assertIn('safety', [r['name'] for r in doctor.diagnose(self.state)])


if __name__ == '__main__':
    unittest.main()
