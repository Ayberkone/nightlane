"""cmux sidebar integration — status pill, progress bar, log lines, clear on finish.
A fake cmux records every argv (tab-separated) so the exact sidebar calls can be asserted."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, stat, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, '..', 'nightlane', 'core.py')
SUP = os.path.join(HERE, '..', 'nightlane', 'supervisor.py')
sys.path.insert(0, os.path.join(HERE, '..'))
from nightlane import core as ap  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
from _fsutil import _r, _rj, _w, _wj  # noqa: E402

FAKE = '''#!/bin/sh
for a in "$@"; do printf '%s\\t' "$a" >> "$FAKE_DIR/calls"; done; echo >> "$FAKE_DIR/calls"
[ -f "$FAKE_DIR/refuse" ] && exit 1
exit 0
'''


class Sidebar(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.fake = os.path.join(self.tmp, 'fake'); os.makedirs(self.fake)
        self.exe = os.path.join(self.fake, 'cmux'); _w(self.exe, FAKE)
        os.chmod(self.exe, os.stat(self.exe).st_mode | stat.S_IEXEC)
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, CMUX_BUNDLED_CLI_PATH=self.exe, FAKE_DIR=self.fake,
                        NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_NO_CAFFEINATE='1',
                        NIGHTLANE_SUP_NO_DAEMON='1', NIGHTLANE_CMUX_SIDEBAR='1', CMUX_WORKSPACE_ID='WS1',
                        NIGHTLANE_SUP_SILENT='3000', NIGHTLANE_SUP_START_WAIT='0')
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md')
        _w(self.goal, '# g\n- [x] U1 a\n- [ ] U2 b\n- [ ] U3 c\n')

    # ---- helpers
    def ap(self, *args, stdin='', **env):
        r = subprocess.run([sys.executable, HOOK, *args], input=stdin, capture_output=True, text=True,
                           env=dict(self.env, CMUX_SURFACE_ID='LANE', **env))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr); return r

    def sup(self, *args):
        env = dict(self.env); env.pop('CMUX_SURFACE_ID', None); env.pop('TMUX_PANE', None); env.pop('TMUX', None); env.pop('HERDR_PANE_ID', None); env.pop('CMUX_WORKSPACE_ID', None)
        r = subprocess.run([sys.executable, SUP, *args], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def calls(self):
        p = os.path.join(self.fake, 'calls')
        if not os.path.exists(p):
            return []
        return [l.rstrip('\t').split('\t') for l in _r(p).splitlines() if l]

    def reset_calls(self):
        p = os.path.join(self.fake, 'calls')
        if os.path.exists(p):
            os.remove(p)

    def sidebar_calls(self, sub=None):
        keep = ('set-status', 'set-progress', 'log', 'clear-status', 'clear-progress')
        return [c for c in self.calls() if c and c[0] in keep and (sub is None or c[0] == sub)]

    def pill(self):
        last = self.sidebar_calls('set-status')[-1]
        return last[2], last[last.index('--icon') + 1], last[last.index('--color') + 1], last[last.index('--workspace') + 1]

    def st(self):
        return _rj(os.path.join(self.state, 'LANE.json'))

    def patch(self, **kv):
        d = self.st(); d.update(kv); _wj(os.path.join(self.state, 'LANE.json'), d)

    def start(self):
        self.ap('start', self.goal)

    # ---- hooks paint on transitions
    def test_start_sets_status_progress_and_a_log_line(self):
        self.start()
        text, icon, color, ws = self.pill()
        self.assertEqual(text, f"running · NIGHTLANE-x · U 1/3 · c 1/{self.st()['max_cycles']}")
        self.assertEqual((icon, color, ws), ('bolt.fill', '#34C759', 'WS1'))
        prog = self.sidebar_calls('set-progress')[-1]
        self.assertEqual(prog[:4], ['set-progress', '0.333', '--label', '1/3 units'])
        self.assertIn('WS1', prog)
        log = self.sidebar_calls('log')[-1]
        self.assertEqual(log[:7], ['log', '--level', 'info', '--source', 'nightlane', '--workspace', 'WS1'])
        self.assertEqual(log[7], '--')
        self.assertTrue(log[8].startswith('NIGHTLANE-x: start:'), log)

    def test_finish_clears_status_and_progress(self):
        self.start(); self.reset_calls()
        _w(self.goal, '# g\n- [x] U1 a\n- [x] U2 b\n- [x] U3 c\n')  # a DONE with units open is refused; ticked
        self.patch(ticked_before=['U1', 'U2', 'U3'])  # before this cycle, so no tick check holds the finish
        time.sleep(0.01); _w(self.st()['progress'], '- unit\n', 'a')
        self.ap('hook-stop', stdin=json.dumps({'last_assistant_message': 'NIGHTLANE: DONE'}))
        self.assertEqual(self.st()['status'], 'finished')
        subs = [c[0] for c in self.sidebar_calls()]
        self.assertIn(['clear-status', 'nightlane', '--workspace', 'WS1'], self.sidebar_calls('clear-status'))
        self.assertIn(['clear-progress', '--workspace', 'WS1'], self.sidebar_calls('clear-progress'))
        self.assertGreater(subs.index('clear-status'), max(i for i, x in enumerate(subs) if x == 'set-status')
                           if 'set-status' in subs else -1)
        self.assertTrue(any(c[8].startswith('NIGHTLANE-x: finish: model reported DONE') and c[2] == 'success'
                            for c in self.sidebar_calls('log')))

    def test_cycle_end_logs_progress_level(self):
        self.start(); self.reset_calls()
        time.sleep(0.01); _w(self.st()['progress'], '- unit\n', 'a')
        self.ap('hook-stop', stdin=json.dumps({'last_assistant_message': 'NIGHTLANE: CONTINUE'}))
        self.assertTrue(any(c[2] == 'progress' and 'cycle_end: CONTINUE' in c[8] for c in self.sidebar_calls('log')))

    def test_attention_then_tool_use_repaints(self):
        self.start(); self.reset_calls()
        self.ap('hook-notify', stdin=json.dumps({'notification_type': 'permission_prompt', 'message': 'Bash?'}))
        text, icon, color, _ = self.pill()
        self.assertTrue(text.startswith('needs you · NIGHTLANE-x'), text)
        self.assertEqual((icon, color), ('hand.raised.fill', '#FF3B30'))
        self.assertTrue(any(c[2] == 'warning' and 'attention: permission_prompt' in c[8] for c in self.sidebar_calls('log')))
        self.reset_calls()
        self.ap('hook-tool', stdin=json.dumps({'tool_name': 'Bash'}))
        self.assertTrue(self.pill()[0].startswith('running · '), self.pill())

    def test_rate_limit_shows_limit_pill(self):
        self.start(); self.reset_calls()
        self.ap('hook-stopfail', stdin=json.dumps({'error': 'rate_limit',
                                                   'last_assistant_message': "You've hit your session limit · resets 3:45pm"}))
        text, icon, color, _ = self.pill()
        self.assertTrue(text.startswith('limit · '), text)
        self.assertEqual((icon, color), ('hourglass', '#AF52DE'))

    def test_pause_shows_paused_pill(self):
        self.start(); self.reset_calls()
        self.ap('pause')
        text, icon, _, _ = self.pill()
        self.assertTrue(text.startswith('paused · '), text)
        self.assertEqual(icon, 'pause.fill')

    # ---- switches and failure tolerance
    def test_sidebar_off_makes_no_sidebar_calls(self):
        self.ap('start', self.goal, NIGHTLANE_CMUX_SIDEBAR='0')
        self.assertEqual(self.sidebar_calls(), [])

    def test_dry_spawn_without_the_switch_stays_off(self):
        env = dict(self.env); env.pop('NIGHTLANE_CMUX_SIDEBAR')
        r = subprocess.run([sys.executable, HOOK, 'start', self.goal], capture_output=True, text=True,
                           env=dict(env, CMUX_SURFACE_ID='LANE'))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.sidebar_calls(), [])

    def test_no_workspace_no_calls(self):
        self.ap('start', self.goal, CMUX_WORKSPACE_ID='')
        self.assertEqual(self.sidebar_calls(), [])

    def test_failing_or_missing_cmux_never_breaks_a_hook(self):
        open(os.path.join(self.fake, 'refuse'), 'w').close()
        self.start()
        self.assertEqual(self.st()['status'], 'running')
        self.ap('hook-notify', stdin=json.dumps({'notification_type': 'permission_prompt', 'message': 'x'}))
        self.assertEqual(self.st()['attention']['kind'], 'permission_prompt')
        self.ap('pause', CMUX_BUNDLED_CLI_PATH=os.path.join(self.tmp, 'no-such-cmux'))
        self.assertEqual(self.st()['status'], 'paused')

    # ---- supervisor keeps it painted
    def test_supervisor_repaints_live_lane_every_tick(self):
        self.start(); self.reset_calls()
        self.sup('tick'); self.sup('tick')
        pills = self.sidebar_calls('set-status')
        self.assertEqual(len(pills), 2)
        self.assertEqual(pills[-1][pills[-1].index('--workspace') + 1], 'WS1')

    def test_supervisor_shows_quarantine(self):
        self.start(); self.patch(status='quarantined', quarantined={'ts': 1, 'reason': 'x'}); self.reset_calls()
        self.sup('tick')
        text, icon, color, _ = self.pill()
        self.assertTrue(text.startswith('quarantined · '), text)
        self.assertEqual((icon, color), ('xmark.octagon.fill', '#FF3B30'))

    def test_supervisor_clears_a_finished_lane_once(self):
        self.start(); self.patch(status='finished', finished_at='2026-11-27T05:00:00'); self.reset_calls()
        self.sup('tick'); self.sup('tick'); self.sup('tick')
        self.assertEqual(len(self.sidebar_calls('clear-status')), 1)
        self.assertEqual(self.sidebar_calls('set-status'), [])

    # ---- pure helpers
    def test_state_priority(self):
        fut = '2999-01-01T00:00:00'
        self.assertEqual(ap.sidebar_state({'status': 'running', 'attention': {'kind': 'k'}, 'limit': {'until': fut}}), 'attention')
        self.assertEqual(ap.sidebar_state({'status': 'stalled', 'limit': {'until': fut}}), 'limit')
        self.assertEqual(ap.sidebar_state({'status': 'running', 'limit': {'until': '2000-01-01T00:00:00'}}), 'running')
        self.assertEqual(ap.sidebar_state({'status': 'running', 'limit': {'until': 'garbage'}}), 'running')
        self.assertEqual(ap.sidebar_state({'status': 'quarantined', 'attention': {'kind': 'k'}}), 'quarantined')
        self.assertEqual(ap.sidebar_state({'status': 'finished'}), 'finished')

    def test_units_count(self):
        self.assertEqual(ap.units_count(self.goal), (1, 3))
        self.assertEqual(ap.units_count(os.path.join(self.tmp, 'missing.md')), (None, None))


if __name__ == '__main__':
    unittest.main()
