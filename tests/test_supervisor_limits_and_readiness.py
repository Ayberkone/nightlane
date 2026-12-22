"""supervisor limits, attention, sleep, readiness (cmux workspace signals), closed-tab detection.
Same harness as test_nightlane_supervisor.py; the fake cmux also answers `workspace status` and `tree`."""
import datetime as dt, json, os, stat, sys, tempfile, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_nightlane_supervisor as base  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _rj, _w, _wj  # noqa: E402

FAKE_U6 = '''#!/bin/sh
if [ "$1" = workspace ]; then echo "$@" >> "$FAKE_DIR/calls"; [ -f "$FAKE_DIR/ws" ] && { cat "$FAKE_DIR/ws"; exit 0; }; exit 1; fi
if [ "$1" = tree ]; then echo "$@" >> "$FAKE_DIR/calls"; [ -f "$FAKE_DIR/tree" ] && { cat "$FAKE_DIR/tree"; exit 0; }; exit 1; fi
''' + base.FAKE_CMUX.split('\n', 1)[1]


T0 = dt.datetime.now().replace(microsecond=0)


def iso(secs, base=None):
    return ((base or dt.datetime.now()) + dt.timedelta(seconds=secs)).isoformat(timespec='seconds')


def ws_json(running=False, needs_input=False):
    return json.dumps({'effective': 'working', 'signals': {'any_agent_running': running, 'any_agent_needs_input': needs_input,
                                                           'is_git_dirty': False}})


def tree_json(*surfaces):
    return json.dumps({'windows': [{'ref': 'window:1', 'workspaces': [{'id': 'WS1', 'panes': [
        {'ref': 'pane:1', 'surface_refs': [f'surface:{i}' for i, _ in enumerate(surfaces)],
         'surfaces': [{'id': s, 'ref': f'surface:{i}', 'type': 'terminal'} for i, s in enumerate(surfaces)]}]}]}]})


class SupervisorU6(unittest.TestCase):
    def setUp(self):
        os.environ.pop('CMUX_WORKSPACE_ID', None)
        base.Supervisor.setUp(self)
        self.env.pop('CMUX_WORKSPACE_ID', None)
        self.env.update(NIGHTLANE_SUP_JITTER_LO='0', NIGHTLANE_SUP_JITTER_HI='0')
        exe = self.env['CMUX_BUNDLED_CLI_PATH']
        _w(exe, FAKE_U6); os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)

    def cmuxfile(self, name, text):
        _w(os.path.join(self.fake, name), text)

    def resumes(self, s='LANE'):
        return self.lane_log(s).count('RESUME by command')

    def setmem(self, **kv):
        p = os.path.join(self.state, 'supervisor', 'mem.json')
        os.makedirs(os.path.dirname(p), exist_ok=True)
        m = _rj(p) if os.path.exists(p) else {}
        m.update(kv); _wj(p, m)

    # ---- usage limits
    def test_no_resume_while_the_limit_has_not_reset(self):
        self.start(); self.patch(status='stalled', limit={'until': iso(1800), 'kind': 'session'})
        self.sup('tick'); self.sup('tick')
        self.assertEqual(self.resumes(), 0)
        self.assertIn('LIMIT NIGHTLANE-one.md cycle 1: session limit', self.suplog())
        self.assertNotIn('read-screen --surface LANE', self.calls())

    def test_one_resume_after_the_reset_outside_the_resume_budget_and_the_quiet_window(self):
        self.start(); self.patch(limit={'until': iso(-5), 'kind': 'session'})  # running, cycle just started
        for _ in range(3):
            self.sup('tick')
        self.assertEqual(self.resumes(), 1)
        self.assertNotIn('resumes', self.mem())
        self.assertIn('after the usage limit', self.suplog())

    def test_jitter_delays_the_resume_after_the_reset(self):
        self.env.update(NIGHTLANE_SUP_JITTER_LO='600', NIGHTLANE_SUP_JITTER_HI='600')
        self.start(); self.patch(limit={'until': iso(-60), 'kind': 'session'})
        self.sup('tick')
        self.assertEqual(self.resumes(), 0)
        self.assertIn('+ 600 s', self.suplog())

    def test_a_working_tab_after_the_reset_is_not_typed_into(self):
        self.start(); self.patch(limit={'until': iso(-5), 'kind': 'session'}); self.screen('LANE', base.BUSY)
        self.sup('tick')
        self.assertEqual(self.resumes(), 0)

    def test_limit_hit_again_in_the_same_cycle_rewaits_three_times_then_alerts(self):
        self.start()
        for i in range(6):
            self.patch(limit={'until': iso(-60 - i, T0), 'kind': 'session'}); self.sup('tick')
        self.assertEqual(self.resumes(), 4)  # first wait + 3 re-waits
        self.assertEqual(self.suplog().count('ALERT limit:NIGHTLANE-one.md:1'), 1)

    def test_a_new_cycle_starts_a_new_limit_episode(self):
        self.start()
        for i in range(4):
            self.patch(limit={'until': iso(-60 - i, T0), 'kind': 'session'}); self.sup('tick')
        self.patch(cycle=2, limit={'until': iso(-50), 'kind': 'session'}); self.sup('tick')
        self.assertEqual(self.resumes(), 5)
        self.assertNotIn('ALERT limit', self.suplog())

    def test_global_breaker_holds_every_resume_while_two_lanes_are_limited(self):
        self.start()
        for s in ('L2', 'L3'):  # one live lane per goal file and per worktree
            self.start(self.mkgoal(f'NIGHTLANE-{s}.md', '- [ ] a\n'), s=s, cwd=tempfile.mkdtemp())
        self.screen('L2', base.IDLE); self.screen('L3', base.IDLE)
        self.patch(limit={'until': iso(600), 'kind': 'session'})
        self.patch(s='L2', limit={'until': iso(3600), 'kind': 'session'})
        self.patch(s='L3', status='stalled')
        self.sup('tick')
        self.assertEqual(self.resumes('L3'), 0)
        self.assertIn('BREAKER: 2 lanes in a usage limit', self.suplog())
        self.patch(limit={'until': iso(-5), 'kind': 'session'}); self.patch(s='L2', limit={'until': iso(-5), 'kind': 'session'})
        self.setmem(**{'~breaker': {'until': time.time() - 1}})
        self.sup('tick')
        self.assertIn('BREAKER off', self.suplog())
        self.assertEqual((self.resumes('L3'), self.resumes(), self.resumes('L2')), (1, 1, 1))

    def start(self, goal=None, *extra, s='LANE', cwd=None):
        r = self.ap('start', goal or self.goal, *extra, s=s, cwd=cwd); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    # ---- attention
    def test_a_lane_waiting_for_the_owner_is_never_typed_into(self):
        self.start(); self.sup('manager', 'MGR')
        self.patch(status='stalled', attention={'kind': 'permission_prompt', 'message': 'Bash rm', 'ts': 123})
        for _ in range(3):
            self.sup('tick')
        self.assertEqual(self.resumes(), 0)
        self.assertEqual(self.suplog().count('ALERT attention:NIGHTLANE-one.md:123'), 1)
        self.assertNotIn('paste', self.calls())
        self.assertNotIn('read-screen --surface LANE', self.calls())

    def test_attention_wins_over_a_reset_limit(self):
        self.start(); self.patch(limit={'until': iso(-5)}, attention={'kind': 'limit_stale', 'ts': 9})
        self.sup('tick')
        self.assertEqual(self.resumes(), 0)

    # ---- sleep
    def test_a_long_tick_gap_means_the_mac_slept_no_resume_then_timers_restart(self):
        self.start(); self.patch(status='stalled')
        self.setmem(**{'~tick': {'at': time.time() - 1000}})
        self.sup('tick')
        self.assertRegex(self.suplog(), r'slept \d+ s')
        self.assertEqual(self.resumes(), 0)
        self.env['NIGHTLANE_SUP_STALL_GRACE'] = '300'
        self.sup('tick')
        self.assertEqual(self.resumes(), 0)  # quiet is measured from the wake, not from before the sleep
        self.env['NIGHTLANE_SUP_STALL_GRACE'] = '0'
        self.sup('tick')
        self.assertEqual(self.resumes(), 1)

    def test_heartbeat_counts_as_activity(self):
        self.start(); self.env['NIGHTLANE_SUP_SILENT'] = '600'
        self.patch(cycle_started=0, heartbeat=int(time.time()))
        os.utime(os.path.join(self.state, 'LANE.json'), (0, 0)); os.utime(os.path.join(self.state, 'LANE.log'), (0, 0))
        self.sup('tick')
        self.assertEqual(self.resumes(), 0)

    # ---- readiness
    def test_start_stores_the_cmux_workspace(self):
        self.env['CMUX_WORKSPACE_ID'] = 'WS1'; self.start()
        self.assertEqual(self.st()['workspace'], 'WS1')

    def test_workspace_signals_are_preferred_over_the_screen(self):
        self.env['CMUX_WORKSPACE_ID'] = 'WS1'; self.start(); self.patch(status='stalled')
        self.cmuxfile('ws', ws_json(running=True))
        self.sup('tick')
        self.assertEqual(self.resumes(), 0)
        self.assertIn('workspace status --workspace WS1 --json', self.calls())
        self.assertNotIn('read-screen --surface LANE', self.calls())
        self.cmuxfile('ws', ws_json(running=False)); self.screen('LANE', base.BUSY)
        self.sup('tick')
        self.assertEqual(self.resumes(), 1)

    def test_needs_input_signal_alerts_and_does_not_type(self):
        self.env['CMUX_WORKSPACE_ID'] = 'WS1'; self.start(); self.patch(status='stalled')
        self.cmuxfile('ws', ws_json(needs_input=True))
        self.sup('tick'); self.sup('tick')
        self.assertEqual(self.resumes(), 0)
        self.assertEqual(self.suplog().count('ALERT input:'), 1)

    def test_garbage_workspace_status_falls_back_to_read_screen(self):
        self.env['CMUX_WORKSPACE_ID'] = 'WS1'; self.start(); self.patch(status='stalled')
        self.cmuxfile('ws', 'Error: unknown subcommand')
        self.screen('LANE', base.BUSY); self.sup('tick')
        self.assertEqual(self.resumes(), 0)
        self.assertIn('read-screen', self.calls())
        self.screen('LANE', base.IDLE); self.sup('tick')
        self.assertEqual(self.resumes(), 1)

    # ---- closed tab
    def test_closed_tab_alerts_once_and_is_not_resumed(self):
        self.start(); self.patch(status='stalled')
        self.cmuxfile('tree', tree_json('OTHER', 'MGR'))
        self.sup('tick'); self.sup('tick')
        self.assertEqual(self.resumes(), 0)
        self.assertEqual(self.suplog().count('ALERT closed:NIGHTLANE-one.md'), 1)
        self.assertIn('tree --all --json --id-format both', self.calls())

    def test_tab_listed_in_the_tree_is_resumed(self):
        self.start(); self.patch(status='stalled'); self.cmuxfile('tree', tree_json('OTHER', 'LANE'))
        self.sup('tick')
        self.assertEqual(self.resumes(), 1)

    def test_v1_state_without_workspace_and_no_tree_still_resumes(self):
        self.start(); d = self.st(); d.pop('workspace', None); d.pop('heartbeat', None)
        _wj(os.path.join(self.state, 'LANE.json'), d); self.patch(status='stalled')
        self.sup('tick')
        self.assertEqual(self.resumes(), 1)


for _n, _f in vars(base.Supervisor).items():  # borrow the helpers, not the tests
    if callable(_f) and not _n.startswith('test_') and _n not in SupervisorU6.__dict__:
        setattr(SupervisorU6, _n, _f)

if __name__ == '__main__':
    unittest.main()
