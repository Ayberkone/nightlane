"""Hook-notify (attention), hook-stopfail (limit / blocked), reset-time parsing, clearing on the next move."""
import datetime as dt, importlib.util, json, os, subprocess, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _rj, _w, _wj  # noqa: E402

HOOK = os.environ.get('NIGHTLANE_HOOK_UNDER_TEST') or os.path.join(os.path.dirname(__file__), '..', 'nightlane', 'core.py')


def load_module():
    spec = importlib.util.spec_from_file_location('ap_attention_under_test', HOOK)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


AP = load_module()
BASE = dt.datetime(2026, 11, 27, 14, 0)  # a Friday


class ParseReset(unittest.TestCase):
    def p(self, text, base=BASE):
        return AP.parse_reset(text, base)

    def test_today_pm(self):
        self.assertEqual(self.p("You've hit your session limit · resets 3:45pm"), (BASE.replace(hour=15, minute=45), 'session'))

    def test_time_already_passed_is_tomorrow(self):
        at, kind = self.p("You've hit your Opus limit · resets 9am")
        self.assertEqual((at, kind), (dt.datetime(2026, 11, 28, 9, 0), 'opus'))

    def test_weekday_midnight(self):
        at, kind = self.p("You’ve hit your weekly limit · resets Mon 12:00am")  # curly apostrophe
        self.assertEqual((at, kind), (dt.datetime(2026, 11, 30, 0, 0), 'weekly'))

    def test_same_weekday_earlier_time_is_next_week(self):
        at, _ = self.p("You've hit your weekly limit · resets Fri 1pm")
        self.assertEqual(at, dt.datetime(2026, 12, 4, 13, 0))

    def test_ansi_and_timezone_suffix(self):
        at, kind = self.p("\x1b[31mYou've hit your Sonnet limit\x1b[0m · resets 11pm (Europe/Istanbul)")
        self.assertEqual((at, kind), (BASE.replace(hour=23), 'sonnet'))

    def test_legacy_wording(self):
        at, kind = self.p('Claude usage limit reached. Your limit will reset at 3pm (Europe/Istanbul).')
        self.assertEqual((at, kind), (BASE.replace(hour=15), 'legacy'))

    def test_legacy_epoch(self):
        ts = int((BASE + dt.timedelta(hours=2)).timestamp())
        self.assertEqual(self.p(f'Claude AI usage limit reached|{ts}'), (BASE + dt.timedelta(hours=2), 'legacy'))

    def test_24h_clock(self):
        self.assertEqual(self.p("You've hit your session limit · resets 18:30")[0], BASE.replace(hour=18, minute=30))

    def test_garbage(self):
        for t in ('', 'Repeated 529 Overloaded', "You've hit your session limit · resets soon", 'resets 25:99',
                  'resets 13pm', None):
            self.assertIsNone(self.p(t)[0], t)


class Hooks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp, CMUX_SURFACE_ID='SURF-AT', NIGHTLANE_DRY_SPAWN='1',
                        NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_NO_CAFFEINATE='1')
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md'); _w(self.goal, '# goal\n')
        self.assertEqual(self.run_('start', self.goal, '--for', '6h').returncode, 0)

    def run_(self, *args, payload=None):
        return subprocess.run([sys.executable, HOOK, *args], input=json.dumps(payload or {}), capture_output=True,
                              text=True, env=self.env, cwd=self.tmp)

    def state(self):
        return _rj(os.path.join(self.tmp, 'SURF-AT.json'))

    def events(self, kind=None):
        p = os.path.join(self.tmp, 'SURF-AT.events.jsonl')
        ev = [json.loads(l) for l in _r(p).splitlines(True)] if os.path.exists(p) else []
        return [e for e in ev if kind is None or e['kind'] == kind]

    def notify(self, ntype, msg='m'):
        r = self.run_('hook-notify', payload={'hook_event_name': 'Notification', 'notification_type': ntype, 'message': msg})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def fail(self, error, msg='', details=None):
        r = self.run_('hook-stopfail', payload={'hook_event_name': 'StopFailure', 'error': error,
                                                'last_assistant_message': msg, 'error_details': details})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    # ---- Notification
    def test_attention_types_set_attention_one_event_per_episode(self):
        for ntype in ('permission_prompt', 'agent_needs_input', 'elicitation_dialog'):
            with self.subTest(ntype):
                self.notify(ntype, 'Claude needs your permission to use Bash')
                self.notify(ntype, 'again')  # same episode → no second alert
                att = self.state()['attention']
                self.assertEqual(att['kind'], ntype)
                self.assertEqual(att['message'], 'Claude needs your permission to use Bash')
                self.assertEqual(sum(1 for e in self.events('attention') if e['detail'].startswith(ntype)), 1)
                self.run_('hook-tool', payload={'tool_name': 'Bash'})  # the next move clears it
                self.assertNotIn('attention', self.state())
        self.assertEqual(sum(1 for e in self.events('attention') if 'cleared' in e['detail']), 3)

    def test_quota_notifications(self):
        self.notify('quota_auto_resume_fired', 'resumed')
        self.assertNotIn('attention', self.state())
        self.assertTrue(any('auto resume fired' in e['detail'] for e in self.events('limit')))
        self.notify('quota_auto_resume_stale', '')
        self.assertEqual(self.state()['attention']['kind'], 'limit_stale')
        self.notify('quota_auto_resume_disabled', '')
        self.assertEqual(self.state()['attention']['kind'], 'limit_parked')  # a new kind = a new episode

    def test_idle_prompt_and_unknown_are_ignored(self):
        self.notify('idle_prompt'); self.notify('something_new')
        self.assertNotIn('attention', self.state())
        self.assertEqual(self.events('attention'), [])

    def test_prompt_clears_attention(self):
        self.notify('permission_prompt')
        self.run_('hook-prompt', payload={'prompt': 'yes go on'})
        self.assertNotIn('attention', self.state())

    def test_no_lane_or_finished_lane_is_untouched(self):
        self.run_('stop')
        self.notify('permission_prompt'); self.fail('rate_limit', "You've hit your session limit · resets 3pm")
        st = self.state()
        self.assertNotIn('attention', st); self.assertNotIn('limit', st); self.assertEqual(st['status'], 'finished')

    def test_outside_cmux_and_bad_stdin_exit_0(self):
        env = dict(self.env); env.pop('CMUX_SURFACE_ID', None); env.pop('TMUX_PANE', None); env.pop('TMUX', None); env.pop('HERDR_PANE_ID', None)
        for cmd in ('hook-notify', 'hook-stopfail', 'hook-tool'):
            self.assertEqual(subprocess.run([sys.executable, HOOK, cmd], input='{', capture_output=True, text=True,
                                            env=env).returncode, 0)
            self.assertEqual(self.run_(cmd).returncode, 0)

    # ---- StopFailure
    def test_rate_limit_parsed(self):
        self.fail('rate_limit', "You've hit your session limit · resets 11:59pm")
        lim = self.state()['limit']
        self.assertEqual((lim['kind'], lim['parsed'], lim['until'][11:16]), ('session', True, '23:59'))
        self.assertEqual(self.state()['status'], 'running')
        self.fail('rate_limit', "You've hit your session limit · resets 11:59pm")  # same episode
        self.assertEqual(len([e for e in self.events('limit') if 'until' in e['detail']]), 1)

    def test_rate_limit_from_error_details_object(self):
        self.fail('rate_limit', '', {'message': "You've hit your weekly limit · resets Mon 12:00am"})
        self.assertEqual(self.state()['limit']['kind'], 'weekly')
        self.assertTrue(self.state()['limit']['parsed'])

    def test_rate_limit_fallback_45_min(self):
        self.fail('rate_limit', 'Rate limited.')
        lim = self.state()['limit']
        left = (dt.datetime.fromisoformat(lim['until']) - dt.datetime.now()).total_seconds()
        self.assertFalse(lim['parsed']); self.assertTrue(40 * 60 < left <= 45 * 60 + 5, left)
        self.assertIn('(fallback)', self.events('limit')[-1]['detail'])

    def test_tool_use_clears_limit(self):
        self.fail('rate_limit', "You've hit your session limit · resets 11:59pm")
        self.run_('hook-tool', payload={'tool_name': 'Read'})
        self.assertNotIn('limit', self.state())

    def test_blocking_errors_block_and_resume_lifts(self):
        for err, msg in (('billing_error', ''), ('authentication_failed', ''), ('account_on_hold', ''),
                         ('rate_limit', "You've hit your spend limit")):
            with self.subTest(err):
                self.fail(err, msg)
                st = self.state()
                self.assertEqual(st['status'], 'blocked'); self.assertEqual(st['blocked']['error'], err)
                self.assertIsNone(st['spawn'])
                self.assertNotIn('limit', st)
                self.run_('hook-stop', payload={'last_assistant_message': 'NIGHTLANE: CONTINUE'})
                self.assertEqual(self.state()['cycle'], 1)  # a blocked lane schedules nothing
                self.assertEqual(self.run_('start', self.goal).returncode, 1)  # still owns the tab
                r = self.run_('resume')
                self.assertEqual(r.returncode, 0, r.stdout)
                st = self.state()
                self.assertEqual(st['status'], 'running'); self.assertNotIn('blocked', st)
        self.assertEqual(len([e for e in self.events('attention') if e['detail'].startswith('blocked')]), 4)

    def test_blocked_lane_can_be_stopped(self):
        self.fail('billing_error')
        self.run_('stop')
        self.assertEqual(self.state()['status'], 'finished')

    def test_server_error_logged_only(self):
        self.fail('server_error', 'Repeated 529 Overloaded')
        st = self.state()
        self.assertEqual(st['status'], 'running'); self.assertNotIn('limit', st); self.assertNotIn('attention', st)
        self.assertIn('StopFailure server_error', _r(os.path.join(self.tmp, 'SURF-AT.log')))

    def test_v1_state_without_new_fields_still_works(self):
        st = self.state()
        for k in ('heartbeat', 'repo', 'start_sha'):
            st.pop(k, None)
        _wj(os.path.join(self.tmp, 'SURF-AT.json'), st)
        self.notify('permission_prompt'); self.fail('rate_limit', 'resets 3pm')
        st = self.state()
        self.assertIn('attention', st); self.assertIn('limit', st)


class Examples(unittest.TestCase):
    def test_settings_example_wires_the_new_hooks(self):
        root = os.path.join(os.path.dirname(__file__), '..', 'examples')
        hooks = _rj(os.path.join(root, 'claude-settings-hooks.json'))['hooks']
        cmds = json.dumps(hooks)
        for ev, cmd in (('Notification', 'hook-notify'), ('StopFailure', 'hook-stopfail'), ('PostToolUse', 'hook-tool')):
            self.assertIn(ev, hooks); self.assertIn(cmd, cmds)
        self.assertIn('export CLAUDE_CODE_RETRY_WATCHDOG=1', _r(os.path.join(root, 'launch-lane.sh')))


if __name__ == '__main__':
    unittest.main()
